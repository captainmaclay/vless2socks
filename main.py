#!/usr/bin/env python3
"""vless2socks — локальный SOCKS5-прокси поверх VLESS (TCP + TLS).

Примеры::

    python main.py -c config.json
    python main.py --url "vless://UUID@host:443?security=tls&sni=host&type=tcp" -l 127.0.0.1:1081
    python main.py -c config.json --test
    python main.py --init-config config.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import signal
import sys
from pathlib import Path

from vless2socks.backend import XRAY, resolve_backend
from vless2socks.config import DEFAULT_CONFIG, AppConfig, load_config
from vless2socks.doctor import format_report, run_diagnostics
from vless2socks.logging_setup import configure_console, get_logger, setup_logging
from vless2socks.amneziawg import AmneziaWGError
from vless2socks.openvpn import OpenVPNError
from vless2socks.selftest import check_tunnel
from vless2socks.socks5 import Socks5Server
from vless2socks.url import ConfigError

log = get_logger("vless2socks")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vless2socks",
        description="Локальный SOCKS5-прокси поверх VLESS (TCP+TLS)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("-c", "--config", metavar="FILE", help="путь к config.json")
    p.add_argument("-u", "--url", metavar="VLESS_URL", help="ссылка vless://...")
    p.add_argument(
        "-l", "--listen", metavar="HOST:PORT",
        help="адрес SOCKS5-сервера (по умолчанию 127.0.0.1:1081)",
    )
    p.add_argument("--username", help="логин для SOCKS5 (включает аутентификацию)")
    p.add_argument("--password", help="пароль для SOCKS5")
    p.add_argument(
        "--no-udp", action="store_true", help="отключить SOCKS5 UDP ASSOCIATE"
    )
    p.add_argument(
        "--log-level",
        choices=["debug", "info", "warning", "error", "none"],
        help="уровень логирования",
    )
    p.add_argument(
        "--test", action="store_true",
        help="проверить туннель и выйти (не поднимая SOCKS5)",
    )
    p.add_argument(
        "--doctor", action="store_true",
        help="подробная диагностика по шагам: параметры, DNS, TCP, TLS, "
             "рукопожатие VLESS, HTTP и UDP через туннель",
    )
    p.add_argument(
        "--test-url", metavar="HOST[:PORT][/PATH]", default=None,
        help="цель для --test (по умолчанию www.gstatic.com:80/generate_204)",
    )
    p.add_argument(
        "--ip", action="store_true",
        help="сравнить внешний IP напрямую и через туннель: показывает, "
             "подменяется ли адрес и что остальная система ходит со своим",
    )
    p.add_argument(
        "--ip-service", metavar="HOST[:PORT][/PATH]", default=None,
        help="свой сервис определения IP для --ip (по умолчанию api.ipify.org "
             "и запасные). Полезно, если стандартные недоступны",
    )
    p.add_argument(
        "--backend", choices=["auto", "python", "xray"],
        help="движок: auto (по умолчанию) — свой клиент, а для reality/xtls/ws "
             "автоматически xray-core; python — только свой; xray — только xray",
    )
    p.add_argument(
        "--xray-path", metavar="FILE",
        help="путь к исполняемому файлу xray (иначе ищется в bin/, рядом и в PATH)",
    )
    p.add_argument(
        "--xray-legacy-config", action="store_true",
        help="писать конфиг xray в старой форме (vnext) — для xray до версии 26. "
             "Обычно не нужно: формат подбирается автоматически",
    )
    p.add_argument(
        "--print-xray-config", action="store_true",
        help="показать сгенерированный конфиг xray (без UUID и паролей) и выйти",
    )
    p.add_argument(
        "--awg-engine",
        choices=["auto", "mihomo", "xray-native", "awg-wireproxy"],
        default=None,
        help="движок AmneziaWG: auto (по умолчанию), mihomo, xray-native, awg-wireproxy",
    )
    p.add_argument(
        "--tun-bypass",
        action="store_true",
        default=False,
        help="направлять прямой UDP AmneziaWG мимо System TUN через физический интерфейс",
    )
    p.add_argument(
        "--bind-interface",
        metavar="NAME",
        default=None,
        help="сетевой интерфейс для прямого UDP AmneziaWG (auto-physical или имя адаптера)",
    )
    p.add_argument(
        "--init-config", metavar="FILE",
        help="записать шаблон config.json и выйти",
    )
    return p


def _parse_probe(value: str | None) -> tuple[str, int, str]:
    if not value:
        return "www.gstatic.com", 80, "/generate_204"
    rest = value
    for prefix in ("http://", "https://"):
        if rest.lower().startswith(prefix):
            rest = rest[len(prefix):]
    hostport, _, path = rest.partition("/")
    host, _, port = hostport.partition(":")
    return host, int(port) if port else 80, "/" + path if path else "/"


def _write_template(path: str) -> int:
    target = Path(path)
    if target.exists():
        print(f"Файл уже существует: {target}", file=sys.stderr)
        return 1
    target.write_text(
        json.dumps(DEFAULT_CONFIG, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Шаблон записан: {target}")
    print("Подставьте свою vless:// ссылку в поле \"url\" и запустите:")
    print(f"  python main.py -c {target}")
    return 0


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows: обработчики сигналов в ProactorEventLoop недоступны,
            # отработает KeyboardInterrupt в main().
            pass


IDLE_TICK_S = 5.0   # safety wake of the idle node loops (they wait on events; see _run_with_python / _run_with_xray)


async def _wait_any(*aws, timeout: float) -> None:
    """Wait until any of `aws` (coroutines / futures) finishes or `timeout` passes; the coroutines' wrapper tasks are
    cancelled, a passed future (the supervisor) is left alone."""
    tasks = [a if isinstance(a, asyncio.Future) else asyncio.ensure_future(a) for a in aws]
    own = [t for t, a in zip(tasks, aws) if t is not a]
    try:
        await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in own:
            t.cancel()


async def run_server(config: AppConfig) -> int:
    try:
        choice = resolve_backend(config)
    except ConfigError as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        print("Полная картина по шагам: запустите с --doctor", file=sys.stderr)
        return 1

    log.info("движок: %s", choice)
    if choice.name == XRAY:
        try:
            async with openvpn_tunnel(config) as tunnel:
                return await _run_with_xray(config, choice, tunnel)
        except (OpenVPNError, AmneziaWGError) as exc:
            log.error("%s: %s", _tunnel_label(exc), exc)
            return 2
    return await _run_with_python(config)


def _read_raw_config_dict(path: str | Path | None) -> dict:
    """Прочитать исходный JSON-словарь config.json для опций, которых нет в полях AppConfig."""
    if not path:
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _apply_awg_options(config: AppConfig, args=None, raw_cfg: dict | None = None) -> None:
    """Перенести опции AmneziaWG (CLI + JSON) в ``config.extra``."""
    raw = raw_cfg if isinstance(raw_cfg, dict) else {}
    extra = config.extra

    cli_engine = getattr(args, "awg_engine", None) if args is not None else None
    cfg_engine = raw.get("awg_engine") or raw.get("awgEngine")
    if cli_engine:
        extra["awg_engine"] = str(cli_engine).strip().lower()
    elif cfg_engine and not extra.get("awg_engine"):
        extra["awg_engine"] = str(cfg_engine).strip().lower()

    cli_bypass = bool(getattr(args, "tun_bypass", False)) if args is not None else False
    cfg_bypass = bool(raw.get("tun_bypass") or raw.get("tunBypass"))
    sys_mode = str(raw.get("system_tun_mode") or raw.get("systemTunMode") or extra.get("system_tun_mode") or "").strip().lower()
    if cli_bypass or cfg_bypass or sys_mode == "direct":
        extra["tun_bypass"] = True
    if sys_mode:
        extra["system_tun_mode"] = sys_mode

    cli_bind = getattr(args, "bind_interface", None) if args is not None else None
    cfg_bind = raw.get("bind_interface")
    if cfg_bind is None:
        cfg_bind = raw.get("bindInterface")
    if cfg_bind is None:
        cfg_bind = raw.get("awg_bind_interface")
    if cli_bind is not None:
        extra["bind_interface"] = str(cli_bind).strip()
    elif cfg_bind is not None and "bind_interface" not in extra:
        extra["bind_interface"] = str(cfg_bind).strip()


async def start_awg_backend(config: AppConfig, *, base_dir: str | Path | None = None):
    """Подобрать и запустить движок AmneziaWG с учётом ``awg_engine``, ``tun_bypass`` и ``bind_interface``.

    При ``awg_engine == "auto"`` автоматически пробует следующий движок из ``fallback_order``,
    если предыдущий не смог подняться. Печатает маркер ``AWG_ENGINE=<engine>`` в stdout.
    """
    from vless2socks import amneziawg, awg_backends

    via = str(getattr(config, "bridge_via", "") or "").strip()
    extra = getattr(config, "extra", None) or {}
    preferred = str(
        extra.get("awg_engine") or getattr(config, "awg_engine", "") or awg_backends.DEFAULT_ENGINE
    ).strip().lower()
    tun_bypass = bool(
        extra.get("tun_bypass")
        or getattr(config, "tun_bypass", False)
        or str(extra.get("system_tun_mode") or getattr(config, "system_tun_mode", "")).strip().lower() == "direct"
    )
    explicit_bind = (
        extra.get("bind_interface")
        if "bind_interface" in extra
        else getattr(config, "bind_interface", None)
    )
    explicit_bind_str = str(explicit_bind or "").strip()

    # Не подставляем bind_interface из tun_bypass до fallback_order:
    # awg-wireproxy обходит System TUN по имени процесса (direct_programs), а xray-native — через sendThrough=auto.
    # Явный пользовательский bind_interface по-прежнему передаётся в fallback_order и отклоняет неподдерживающие движки.
    candidates = awg_backends.fallback_order(
        preferred,
        config.server,
        via=via,
        bind_interface=explicit_bind_str,
        base_dir=base_dir,
    )
    if not candidates:
        if preferred == "auto":
            # Даём mihomo шанс доскачать бинарник через ensure_mihomo() или выдать понятную ошибку.
            candidates = ["mihomo"]
        else:
            raise AmneziaWGError(f"движок AmneziaWG «{preferred}» недоступен")

    supports_bind_map = {
        b["id"]: bool(b.get("supports_bind"))
        for b in awg_backends.available_backends(base_dir=base_dir)
    }

    last_exc: Exception | None = None
    for idx, eng in enumerate(candidates):
        if supports_bind_map.get(eng, False):
            if not via and tun_bypass and not explicit_bind_str:
                eng_bind = amneziawg.BIND_AUTO
            else:
                eng_bind = explicit_bind
        else:
            eng_bind = None

        backend = awg_backends.create_backend(
            eng,
            config.server,
            via=via,
            bind_interface=eng_bind,
            base_dir=base_dir,
        )
        try:
            await backend.start()
        except (AmneziaWGError, OSError) as exc:
            last_exc = exc
            if preferred == "auto" and idx + 1 < len(candidates):
                log.warning(
                    "AmneziaWG: движок %s не запустился (%s) — переключаюсь на %s",
                    eng, exc, candidates[idx + 1],
                )
                continue
            if isinstance(exc, AmneziaWGError):
                raise
            raise AmneziaWGError(str(exc)) from None

        if isinstance(config.extra, dict):
            config.extra["awg_engine"] = backend.engine
        print(f"AWG_ENGINE={backend.engine}", flush=True)
        log.info("AWG_ENGINE=%s", backend.engine)
        return backend

    raise AmneziaWGError(str(last_exc or "не удалось запустить ни один движок AmneziaWG"))


@contextlib.asynccontextmanager
async def openvpn_tunnel(config: AppConfig):
    """Поднять туннель до xray, если он нужен, иначе ничего.

    OpenVPN: xray привязывается к адаптеру туннеля. AmneziaWG: поднимается один из
    движков ``awg_backends`` (``mihomo``, ``xray-native`` или ``awg-wireproxy``).
    """
    from vless2socks.url import AmneziaWGServer, OpenVPNServer

    if isinstance(config.server, AmneziaWGServer):
        awg = await start_awg_backend(config)
        try:
            yield awg
        finally:
            await awg.stop()
        return
    if not isinstance(config.server, OpenVPNServer):
        yield None
        return
    from vless2socks.openvpn import OpenVPNTunnel

    profile = Path(config.server.profile)
    if not profile.is_absolute():
        profile = Path(__file__).resolve().parent / profile
    tunnel = OpenVPNTunnel(profile, via=config.server.via)
    state = await tunnel.start()
    config.server.interface = state.interface
    config.server.dns = state.dns
    try:
        yield tunnel
    finally:
        await tunnel.stop()


def _tunnel_label(exc: BaseException) -> str:
    return "AmneziaWG" if isinstance(exc, AmneziaWGError) else "OpenVPN"


async def _run_with_python(config: AppConfig) -> int:
    server = Socks5Server(config)
    try:
        await server.start()
    except OSError as exc:
        print(
            f"\nНе удалось занять {config.listen_host}:{config.listen_port}: {exc}\n\n"
            f"Порт уже занят другим процессом — возможно, вторым экземпляром\n"
            f"этой же программы или другим VPN-клиентом.\n"
            f"Выберите другой порт: -l 127.0.0.1:1081",
            file=sys.stderr,
        )
        return 1

    log.info("готов: %s", config.describe())
    log.info("проверка: curl -x socks5h://%s:%d https://ifconfig.me",
             config.listen_host, config.listen_port)

    stop = asyncio.Event()
    _install_stop_handlers(stop)
    try:
        # start_server уже принимает соединения. Ждём событие, а не тикаем по 0.5 с (CPU 19.11.2026: ~158 узлов
        # по 2 пробуждения в секунду). Ctrl+C на Windows будит ProactorEventLoop сам (Python 3.8+, wakeup fd);
        # IDLE_TICK_S - лишь страховка.
        while not stop.is_set():
            await _wait_any(stop.wait(), timeout=IDLE_TICK_S)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        server.close()
        log.info("остановлено")
    return 0


async def _run_with_xray(config: AppConfig, choice, tunnel=None) -> int:
    from vless2socks.xray import XrayProcess, XrayStartupError

    if config.listen_port == 0:
        print("Для движка xray нужен конкретный порт, а не 0.", file=sys.stderr)
        return 1

    process = XrayProcess(
        config, xray_path=choice.xray_path,
        legacy_vnext=config.xray_legacy_config,
    )
    try:
        await process.start()
    except XrayStartupError as exc:
        log.error("%s", exc)
        return 2

    log.info("готов: %s", config.describe())
    log.info("проверка: curl -x socks5h://%s:%d https://ifconfig.me",
             config.listen_host, config.listen_port)

    stop = asyncio.Event()
    _install_stop_handlers(stop)
    supervisor = asyncio.ensure_future(process.supervise())
    try:
        # Event-driven (CPU 19.11.2026): wake on the stop event / xray's supervisor ending; the 0.5 s tick only
        # while an external tunnel (OpenVPN / AmneziaWG) is watched - its done() is a poll, and a broken tunnel must exit fast.
        watch_tunnel = tunnel is not None and not getattr(tunnel, "is_in_process", False)
        tick = 0.5 if watch_tunnel else IDLE_TICK_S
        while not stop.is_set() and not supervisor.done():
            if watch_tunnel and tunnel.done():
                label = "AmneziaWG" if (type(tunnel).__name__ == "AmneziaWGTunnel" or hasattr(tunnel, "engine")) else "OpenVPN"
                log.error("%s: туннель оборвался (%s)", label, (tunnel.log_tail() or ["—"])[-1])
                return 2
            await _wait_any(stop.wait(), supervisor, timeout=tick)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        await process.stop()
        log.info("остановлено")
    return 0


async def run_test(config: AppConfig, probe: str | None) -> int:
    host, port, path = _parse_probe(probe)
    try:
        choice = resolve_backend(config)
    except ConfigError as exc:
        log.error("%s", exc)
        return 1

    log.info("движок: %s", choice)
    log.info("проверяю туннель: %s -> %s:%d%s",
             config.server.describe(), host, port, path)

    if choice.name == XRAY:
        try:
            async with openvpn_tunnel(config):
                ok, message = await _test_via_xray(config, choice, host, port, path)
        except (OpenVPNError, AmneziaWGError) as exc:
            ok, message = False, f"{_tunnel_label(exc)}: {exc}"
    else:
        ok, message = await check_tunnel(config, host, port, path)

    if ok:
        log.info("OK: %s", message)
        return 0
    log.error("НЕ РАБОТАЕТ: %s", message)
    log.error("Подробности по шагам: запустите с --doctor")
    return 2


async def _test_via_xray(config, choice, host, port, path) -> tuple[bool, str]:
    """Поднять xray на время проверки и постучаться через его SOCKS5."""
    from vless2socks.selftest import check_through_socks5
    from vless2socks.xray import XrayProcess, XrayStartupError

    if config.listen_port == 0:
        return False, "для движка xray нужен конкретный порт (-l 127.0.0.1:1081)"

    process = XrayProcess(
        config, xray_path=choice.xray_path, restart=False,
        legacy_vnext=config.xray_legacy_config,
    )
    try:
        await process.start()
    except XrayStartupError as exc:
        return False, str(exc)
    try:
        return await check_through_socks5(config, host, port, path)
    finally:
        await process.stop()


@contextlib.asynccontextmanager
async def running_proxy(config: AppConfig, choice):
    """Поднять выбранный движок на время проверки и погасить после.

    Порт нужен настоящий: проверка должна идти ровно тем путём, каким пойдёт
    браузер, — через локальный SOCKS5, а не мимо него.
    """
    if choice.name == XRAY:
        from vless2socks.xray import XrayProcess

        async with openvpn_tunnel(config):
            process = XrayProcess(
                config, xray_path=choice.xray_path, restart=False,
                legacy_vnext=config.xray_legacy_config,
            )
            await process.start()
            try:
                yield config.listen_host, config.listen_port
            finally:
                await process.stop()
        return

    server = Socks5Server(config)
    await server.start()
    try:
        yield config.listen_host, server.port
    finally:
        server.close()


async def run_ip_check(config: AppConfig, service: str | None = None) -> int:
    from vless2socks.ipcheck import DEFAULT_SERVICES, Service, compare_ip, format_ip_report
    from vless2socks.xray import XrayStartupError

    if service:
        host, port, path = _parse_probe(service)
        services = (Service(host, path, port),)
    else:
        services = DEFAULT_SERVICES

    try:
        choice = resolve_backend(config)
    except ConfigError as exc:
        print(f"\n{exc}\n", file=sys.stderr)
        return 1

    log.info("движок: %s", choice)
    log.info("поднимаю прокси на время проверки...")
    try:
        async with running_proxy(config, choice) as (host, port):
            report = await compare_ip(
                host, port,
                username=config.username, password=config.password,
                services=services, backend=str(choice),
            )
    except XrayStartupError as exc:
        log.error("%s", exc)
        return 2
    except OSError as exc:
        print(
            f"\nНе удалось занять {config.listen_host}:{config.listen_port}: {exc}\n"
            f"Если прокси уже запущен в другом окне, проверку можно сделать так:\n"
            f"  curl -x socks5h://{config.listen_host}:{config.listen_port} "
            f"https://ifconfig.me\n"
            f"  curl https://ifconfig.me",
            file=sys.stderr,
        )
        return 1

    print(format_ip_report(report))
    return 0 if report.ok else 2


async def run_doctor(config: AppConfig, probe: str | None) -> int:
    host, port, path = _parse_probe(probe)
    results = await run_diagnostics(
        config, probe_host=host, probe_port=port, probe_path=path
    )
    print(format_report(results))
    return 2 if any(r.failed for r in results) else 0


WEBUI_TABS = ("chains", "main", "profiles")   # tabs that have a web UI (webui_proto/, MODS_CONTRACT.md "web UI")


def webui_backend_dir() -> Path:
    """webui_proto/backend of the project (dev); frozen - its modules are bundled (vless2socks.spec)."""
    return Path(__file__).resolve().parent / "webui_proto" / "backend"


def _webui_streams() -> None:
    """The windowed exe (console=False) has sys.stdout / sys.stderr = None: uvicorn's log config calls
    .isatty() on them and print() fails. Point them at logs/webui.log next to the exe (devnull if it fails)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        logs = Path(sys.executable).resolve().parent / "logs"
        logs.mkdir(exist_ok=True)
        stream = open(logs / "webui.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        import os
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def run_webui(argv: list[str]) -> int:
    """``--webui <tab> [--mode live|sandbox] [--server-only] [--port N]``: the web window of a tab in THIS process.

    Always its own process (pywebview wants the main thread, as Tk does): the chains window starts
    ``vless2socks.exe --webui chains``; no main GUI, no tray. app_window is single-instance itself."""
    i = argv.index("--webui")
    tab = argv[i + 1] if i + 1 < len(argv) else ""
    if tab not in WEBUI_TABS:
        print(f"--webui: неизвестная вкладка {tab!r} (есть: {', '.join(WEBUI_TABS)})", file=sys.stderr)
        return 2
    rest = argv[:i] + argv[i + 2:]
    mode, port = "live", 8765
    if "--mode" in rest and rest.index("--mode") + 1 < len(rest):
        mode = rest[rest.index("--mode") + 1]
    if "--port" in rest and rest.index("--port") + 1 < len(rest):
        try:
            port = int(rest[rest.index("--port") + 1])
        except ValueError:
            print("--port: нужно число", file=sys.stderr)
            return 2
    if not getattr(sys, "frozen", False):
        backend = str(webui_backend_dir())
        if backend not in sys.path:
            sys.path.insert(0, backend)
    _webui_streams()
    import app_window
    kw = {}
    if "--route" in rest and rest.index("--route") + 1 < len(rest):   # host_web/launch.py (SPEC main 15)
        import inspect
        try:
            if "route" in inspect.signature(app_window.run).parameters:
                kw["route"] = rest[rest.index("--route") + 1]
        except (TypeError, ValueError):
            pass
    rc = app_window.run(mode=mode, port=port, server_only="--server-only" in rest, app=tab, **kw)
    return int(rc or 0)


def _load_mod_cli_module():
    """Load ``tools/mod_cli.py`` in dev or frozen builds; return None if unavailable."""
    try:
        from tools import mod_cli as _mc
        return _mc
    except ImportError:
        pass
    import importlib.util
    candidates = [Path(__file__).resolve().parent / "tools" / "mod_cli.py"]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.insert(0, exe_dir / "tools" / "mod_cli.py")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "tools" / "mod_cli.py")
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("vless2socks_mod_cli", cand)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def _run_mod_cli_fallback(rest: list[str]) -> int:
    """Frozen fallback delegating directly to ``vless2socks.mod_package`` if ``tools/mod_cli.py`` is absent."""
    import os
    from vless2socks.mod_package import (
        DEFAULT_PKG_DIR,
        SUPPORTED_MODS,
        ModPackageError,
        backup_mod_settings,
        import_mod_settings,
        install_mod_package,
        list_mods,
        pack_mod,
        resolve_package_path,
        uninstall_mod,
        verify_mod_package,
    )
    from vless2socks.paths import APP_DIR

    as_json = "--json" in rest
    p = argparse.ArgumentParser(prog="vless2socks --mod-cli")
    p.add_argument("--app-dir", default=str(APP_DIR))
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)
    p_ls = sub.add_parser("list")
    p_ls.add_argument("--app-dir", default=argparse.SUPPRESS)
    p_ls.add_argument("--no-ping", action="store_true")
    p_ls.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p_pk = sub.add_parser("pack")
    p_pk.add_argument("mod")
    p_pk.add_argument("--app-dir", default=argparse.SUPPRESS)
    p_pk.add_argument("--out", default=None)
    p_pk.add_argument("--version", default=None)
    p_pk.add_argument("--verify", action="store_true")
    p_pk.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p_vf = sub.add_parser("verify")
    p_vf.add_argument("package")
    p_vf.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p_in = sub.add_parser("install")
    p_in.add_argument("target")
    p_in.add_argument("--app-dir", default=argparse.SUPPRESS)
    p_in.add_argument("--pkg-dir", default=None)
    p_in.add_argument("--host-app", default=None)
    p_in.add_argument("--force", action="store_true", default=True)
    p_in.add_argument("--no-force", dest="force", action="store_false")
    p_in.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p_un = sub.add_parser("uninstall")
    p_un.add_argument("mod")
    p_un.add_argument("--app-dir", default=argparse.SUPPRESS)
    p_un.add_argument("--keep-data", dest="keep_data", action="store_true", default=True)
    p_un.add_argument("--purge-data", dest="keep_data", action="store_false")
    p_un.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p_bk = sub.add_parser("backup")
    p_bk.add_argument("mod")
    p_bk.add_argument("--out", required=True)
    p_bk.add_argument("--app-dir", default=argparse.SUPPRESS)
    p_bk.add_argument("--password", default="")
    p_bk.add_argument("--password-env", default=None)
    p_bk.add_argument("--source-app", default=None)
    p_bk.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p_im = sub.add_parser("import")
    p_im.add_argument("file")
    p_im.add_argument("--mod", default="all")
    p_im.add_argument("--app-dir", default=argparse.SUPPRESS)
    p_im.add_argument("--mode", default="merge")
    p_im.add_argument("--password", default="")
    p_im.add_argument("--password-env", default=None)
    p_im.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    try:
        args = p.parse_args(rest)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        cmd = args.command
        app_dir = Path(args.app_dir).resolve()
        if cmd == "list":
            res = list_mods(app_dir, check_running=not args.no_ping)
        elif cmd == "pack":
            res = pack_mod(args.mod, app_dir, Path(args.out).resolve() if args.out else DEFAULT_PKG_DIR, version=args.version)
            if args.verify:
                res["verified"] = (
                    {m: verify_mod_package(v["output"]) for m, v in res["packages"].items()}
                    if args.mod == "all"
                    else verify_mod_package(res["output"])
                )
        elif cmd == "verify":
            res = verify_mod_package(Path(args.package).resolve())
        elif cmd == "install":
            pkg_dir = Path(args.pkg_dir).resolve() if args.pkg_dir else None
            if args.target.strip().lower() == "all":
                items = {}
                for mid in SUPPORTED_MODS:
                    pkg = resolve_package_path(mid, pkg_dir=pkg_dir, app_dir=app_dir)
                    items[mid] = install_mod_package(pkg, app_dir, host_app=args.host_app, force=args.force)
                res = {"ok": True, "installed": list(items.keys()), "results": items}
            else:
                pkg = resolve_package_path(args.target, pkg_dir=pkg_dir, app_dir=app_dir)
                res = install_mod_package(pkg, app_dir, host_app=args.host_app, force=args.force)
        elif cmd == "uninstall":
            res = uninstall_mod(args.mod, app_dir, keep_data=args.keep_data)
        elif cmd == "backup":
            if args.password_env:
                pwd = os.environ.get(args.password_env)
                if pwd is None:
                    raise ModPackageError(f"Переменная окружения пароля не задана: {args.password_env}", code="password_required")
            else:
                pwd = args.password
            res = backup_mod_settings(args.mod, app_dir, out_path=Path(args.out).resolve(), password=pwd, source_app=args.source_app)
        elif cmd == "import":
            if args.password_env:
                pwd = os.environ.get(args.password_env)
                if pwd is None:
                    raise ModPackageError(f"Переменная окружения пароля не задана: {args.password_env}", code="password_required")
            else:
                pwd = args.password
            res = import_mod_settings(Path(args.file).resolve(), app_dir, mod_id=args.mod, mode=args.mode, password=pwd)
        else:
            return 2
    except ModPackageError as exc:
        if args.json or as_json:
            print(json.dumps({"ok": False, "error": str(exc), "code": exc.code}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"Error [{exc.code}]: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def run_mod_cli(argv: list[str]) -> int:
    """``--mod-cli <cmd> ...``: delegate to ``tools/mod_cli.py`` (or ``vless2socks.mod_package`` when frozen)."""
    i = argv.index("--mod-cli")
    rest = argv[:i] + argv[i + 1:]
    if not getattr(sys, "frozen", False):
        repo_root = str(Path(__file__).resolve().parent)
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
    mod_cli = _load_mod_cli_module()
    if mod_cli is not None and hasattr(mod_cli, "main"):
        return int(mod_cli.main(rest) or 0)
    return _run_mod_cli_fallback(rest)


def main(argv: list[str] | None = None) -> int:
    # Первым делом — до любого print: имя профиля в ссылке вполне может
    # содержать эмодзи, а консоль Windows живёт в cp866/cp1251.
    configure_console()
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--mod-cli" in raw:                    # universal mod package & settings backup CLI
        return run_mod_cli(raw)
    if "--webui" in raw:                      # the web UI of a tab (as gui.py "--mod"): no proxy, no GUI, no tray
        return run_webui(raw)
    args = build_parser().parse_args(argv)

    if args.init_config:
        return _write_template(args.init_config)

    setup_logging(args.log_level or "info")

    try:
        config = load_config(
            args.config,
            url=args.url,
            listen=args.listen,
            username=args.username,
            password=args.password,
            udp=False if args.no_udp else None,
            log_level=args.log_level,
            backend=args.backend,
            xray_path=args.xray_path,
            xray_legacy_config=args.xray_legacy_config or None,
            # Разбираем мягко: решение, потянет ли профиль тот или иной движок,
            # принимает resolve_backend, а не парсер ссылки.
            strict=False,
        )
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        if not args.doctor:
            print("Подробности: запустите с --doctor", file=sys.stderr)
        return 1

    _apply_awg_options(config, args=args, raw_cfg=_read_raw_config_dict(args.config))
    setup_logging(config.log_level)

    if args.print_xray_config:
        from vless2socks.xray import build_xray_config
        from vless2socks.xray.config_builder import redact_config

        print(json.dumps(
            redact_config(
                build_xray_config(config, legacy_vnext=config.xray_legacy_config)
            ),
            indent=2, ensure_ascii=False,
        ))
        return 0

    if args.doctor:
        coro = run_doctor(config, args.test_url)
    elif args.ip:
        coro = run_ip_check(config, args.ip_service)
    elif args.test:
        coro = run_test(config, args.test_url)
    else:
        coro = run_server(config)
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        log.info("остановлено пользователем")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
