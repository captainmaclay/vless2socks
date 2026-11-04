"""TUN для приложений: трафик выбранных программ (TCP и UDP) — в выбранный прокси.

Discord и подобные программы ходят в сеть сами, мимо --proxy-server: голос идёт
по UDP из нативного модуля. Перехватить его можно только на уровне системы —
виртуальным адаптером (TUN). Делает это mihomo (тот же бинарник, что держит
AmneziaWG):

* TUN-адаптер ``v2s-apps`` с маршрутами по умолчанию (auto-route);
* правила ``PROCESS-NAME,<программа>,<прокси>`` — соединения программы уходят в
  локальный SOCKS5 прокси vless2socks (127.0.0.1:<порт>, с UDP);
* всё остальное (``MATCH``) — прямо, но через тот же интерфейс, что был основным до
  включения (например туннель Happ), поэтому для остальной системы ничего не меняется;
* системный DNS не трогается (dns-mode: disabled).

TUN-адаптер создаётся только с правами администратора. Поэтому mihomo запускает
маленький помощник PowerShell через UAC (``runas``). Помощник:
  - гасит mihomo, когда появился файл ``stop``, когда закрылся vless2socks (PID
    родителя) или когда пропал основной интерфейс (иначе у системы пропал бы выход в сеть);
  - раз в секунду пишет ``status.json`` — по нему GUI видит, что TUN работает.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .logging_setup import get_logger
from .noconsole import no_window_kwargs
from .paths import APP_DIR

log = get_logger("app_tun")

__all__ = ["AppRule", "AppTunError", "AppTunManager", "TUN_NAME", "build_tun_config", "parse_apps", "previous_egress"]

TUN_NAME = "v2s-apps"
OUT_TAG = "out"
#: Маршруты TUN: четыре /2 - уже, чем /1 у Happ и прочих VPN-клиентов, поэтому выигрывают у них.
SPLIT_ROUTES = ("0.0.0.0/2", "64.0.0.0/2", "128.0.0.0/2", "192.0.0.0/2")
#: Если статус не обновлялся дольше - помощник умер, TUN считаем выключенным.
HEARTBEAT_STALE = 6.0


class AppTunError(RuntimeError):
    """TUN не включился; текст — для пользователя."""


@dataclass
class AppRule:
    """Программы (имена .exe), чей трафик идёт в SOCKS5 host:port."""

    apps: list[str]
    port: int
    host: str = "127.0.0.1"
    label: str = ""

    @property
    def proxy_name(self) -> str:
        return f"socks-{self.port}"


def parse_apps(text: Any) -> list[str]:
    """"Discord.exe, Telegram" -> ["Discord.exe", "Telegram.exe"]; дубликаты убираются."""
    items = text if isinstance(text, (list, tuple)) else str(text or "").replace(";", ",").split(",")
    out: list[str] = []
    for raw in items:
        name = Path(str(raw).strip().strip('"')).name
        if not name:
            continue
        if not name.lower().endswith(".exe"):
            name += ".exe"
        if name.lower() not in {n.lower() for n in out}:
            out.append(name)
    return out


def previous_egress() -> str:
    """Интерфейс, через который система ходит в интернет сейчас (до нашего TUN).

    Find-NetRoute учитывает и маршруты чужих TUN (Happ: 0.0.0.0/1 + 128.0.0.0/1), поэтому
    "остальной" трафик после включения пойдёт ровно туда же, куда шёл раньше.
    """
    if sys.platform != "win32":
        return ""
    cmd = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
           "(Find-NetRoute -RemoteIPAddress 1.1.1.1 -ErrorAction SilentlyContinue | "
           "Where-Object { $_.InterfaceAlias } | Select-Object -First 1).InterfaceAlias")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                           capture_output=True, timeout=20, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError):
        return ""
    alias = r.stdout.decode("utf-8", "replace").strip().lstrip("﻿")
    return "" if alias == TUN_NAME else alias


def build_tun_config(rules: list[AppRule], egress: str = "") -> dict[str, Any]:
    """Конфиг mihomo: TUN, правила по процессам -> SOCKS5 прокси, остальное -> прямо через egress."""
    proxies: list[dict[str, Any]] = []
    lines: list[str] = []
    seen: set[str] = set()
    for rule in rules:
        if rule.proxy_name not in seen:
            seen.add(rule.proxy_name)
            proxies.append({"name": rule.proxy_name, "type": "socks5", "server": rule.host,
                            "port": int(rule.port), "udp": True})
        for app in parse_apps(rule.apps):
            lines.append(f"PROCESS-NAME,{app},{rule.proxy_name}")
    out: dict[str, Any] = {"name": OUT_TAG, "type": "direct", "udp": True}
    if egress:
        # Иначе "прямой" трафик ушёл бы в наш же TUN (петля) или мимо туннеля Happ.
        out["interface-name"] = egress
    proxies.append(out)
    lines.append(f"MATCH,{OUT_TAG}")
    return {
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "find-process-mode": "strict",
        "geo-auto-update": False,
        "profile": {"store-selected": False, "store-fake-ip": False},
        "tun": {
            "enable": True,
            "stack": "mixed",
            "device": TUN_NAME,
            "auto-route": True,
            "auto-detect-interface": not egress,
            "strict-route": False,
            "dns-mode": "disabled",  # системный DNS не трогаем
            "dns-hijack": [],
            # Уже, чем у чужих TUN: Happ ставит 0.0.0.0/1 + 128.0.0.0/1, и наш 0.0.0.0/0 (по умолчанию)
            # проигрывал бы им - трафик в TUN просто не попадал. Локальные сети (/24 и уже) не задеваем.
            "route-address": list(SPLIT_ROUTES),
            "mtu": 9000,
        },
        "proxies": proxies,
        "rules": lines,
    }


HELPER_PS1 = r'''param([string]$Exe, [string]$Dir, [int]$ParentPid, [string]$Egress, [string]$TunName = 'v2s-apps')
# Помощник vless2socks "TUN для приложений": запущен с правами администратора (UAC).
$ErrorActionPreference = 'Continue'
$status = Join-Path $Dir 'status.json'
$stop = Join-Path $Dir 'stop'
$log = Join-Path $Dir 'mihomo.log'
$work = Join-Path $Dir 'work'
function W([string]$state, [string]$msg, [int]$procId) {
    $o = @{ state = $state; msg = $msg; pid = $procId; ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }
    [IO.File]::WriteAllText($status, ($o | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
}
function TunError() {
    $line = Get-Content $log -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object { $_ -match 'level=(error|fatal)' } | Select-Object -Last 1
    if ($line -match 'msg="(.*)"') { return $Matches[1] }
    return $line
}
# Job с KILL_ON_JOB_CLOSE: если помощника убьют, mihomo (а с ним TUN и маршруты) умрёт вместе с ним
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public static class V2sJob {
  [StructLayout(LayoutKind.Sequential)] struct BASIC { public long a; public long b; public uint LimitFlags; public UIntPtr c; public UIntPtr d; public uint e; public UIntPtr f; public uint g; public uint h; }
  [StructLayout(LayoutKind.Sequential)] struct IOC { public ulong a, b, c, d, e, f; }
  [StructLayout(LayoutKind.Sequential)] struct EXT { public BASIC B; public IOC I; public UIntPtr p1, p2, p3, p4; }
  [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr a, string n);
  [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr j, int c, ref EXT i, uint l);
  [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
  public static IntPtr Bind(IntPtr proc) {
    IntPtr j = CreateJobObject(IntPtr.Zero, null);
    EXT e = new EXT(); e.B.LimitFlags = 0x2000;
    SetInformationJobObject(j, 9, ref e, (uint)Marshal.SizeOf(typeof(EXT)));
    AssignProcessToJobObject(j, proc);
    return j;
  }
}
"@
Remove-Item $stop -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $work | Out-Null
W 'starting' 'запуск mihomo' 0
try {
    $p = Start-Process -FilePath $Exe -ArgumentList @('-d', ('"' + $work + '"'), '-f', ('"' + (Join-Path $Dir 'config.yaml') + '"')) `
         -WindowStyle Hidden -PassThru -RedirectStandardOutput $log -RedirectStandardError ($log + '.err')
    $script:job = [V2sJob]::Bind($p.Handle)
} catch {
    W 'stopped' ('mihomo не запустился: ' + $_.Exception.Message) 0
    exit 1
}
$reason = 'остановлен'
$n = 0
$up = $false
try {
    while ($true) {
        if ($p.HasExited) { $reason = 'mihomo завершился (код ' + $p.ExitCode + '): ' + (TunError); break }
        if (Test-Path $stop) { break }
        if (-not (Get-Process -Id $ParentPid -ErrorAction SilentlyContinue)) { $reason = 'vless2socks закрыт'; break }
        $err = TunError
        if ($err -match 'TUN') { $reason = $err; break }
        if ($n % 5 -eq 0) {
            $t = Get-NetAdapter -Name $TunName -ErrorAction SilentlyContinue
            if ($t -and $t.Status -eq 'Up') { $up = $true }
            elseif ($up) { $reason = 'адаптер ' + $TunName + ' пропал'; break }
            if ($Egress) {
                $a = Get-NetAdapter -Name $Egress -ErrorAction SilentlyContinue
                if (-not $a -or $a.Status -ne 'Up') { $reason = 'пропал интерфейс ' + $Egress; break }
            }
        }
        if ($up) { W 'running' '' $p.Id }
        elseif ($n -gt 20) { $reason = 'адаптер ' + $TunName + ' не появился за 20 с'; break }
        else { W 'starting' 'mihomo поднимает адаптер' $p.Id }
        Start-Sleep -Milliseconds 1000
        $n++
    }
} finally {
    if (-not $p.HasExited) {
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        $p.WaitForExit(5000) | Out-Null
    }
    W 'stopped' $reason 0
    Remove-Item $stop -ErrorAction SilentlyContinue
}
'''


@dataclass
class TunStatus:
    state: str = "stopped"  # running | starting | stopped
    msg: str = ""
    pid: int = 0
    rules: list[dict] = field(default_factory=list)

    @property
    def running(self) -> bool:
        return self.state == "running"


class AppTunManager:
    """Один TUN на всё приложение: правила всех прокси собираются в один конфиг mihomo."""

    def __init__(self, base_dir: Path | None = None, exe: str = ""):
        self.dir = Path(base_dir or (APP_DIR / "runtime" / "app-tun"))
        self.exe = exe
        self._starting_since = 0.0
        self.rules: list[AppRule] = []
        self.egress = ""

    # ── состояние ──
    def status(self) -> TunStatus:
        path = self.dir / "status.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        ts = float(data.get("ts") or 0) / 1000
        st = TunStatus(state=str(data.get("state") or "stopped"), msg=str(data.get("msg") or ""),
                       pid=int(data.get("pid") or 0))
        if st.state == "running" and time.time() - ts > HEARTBEAT_STALE:
            st = TunStatus("stopped", "помощник TUN не отвечает")
        if st.state != "running" and self._starting_since and ts < self._starting_since:
            # Свежего статуса ещё нет: пользователь отвечает на UAC или mihomo поднимает адаптер
            if time.time() - self._starting_since < 30:
                st = TunStatus("starting", "ждём подтверждения UAC и запуска TUN")
            else:
                st = TunStatus("stopped", "TUN не запустился за 30 с (UAC не подтверждён?)")
        st.rules = [{"apps": r.apps, "port": r.port, "label": r.label} for r in self.rules]
        return st

    # ── запуск ──
    def start(self, rules: list[AppRule]) -> None:
        """Включить TUN с правилами `rules` (один запрос UAC). Если уже работает - перезапустить."""
        rules = [r for r in rules if parse_apps(r.apps)]
        if not rules:
            raise AppTunError("не указано ни одной программы")
        if sys.platform != "win32":
            raise AppTunError("TUN для приложений сделан только для Windows")
        from .amneziawg import AmneziaWGError, ensure_mihomo
        try:
            exe = Path(self.exe) if self.exe else ensure_mihomo()
        except AmneziaWGError as exc:
            raise AppTunError(str(exc)) from None
        if self.status().state in ("running", "starting"):
            self.stop(wait=8.0)

        self.egress = previous_egress()
        self.rules = rules
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "config.yaml").write_text(
            json.dumps(build_tun_config(rules, self.egress), ensure_ascii=False, indent=1), encoding="utf-8")
        helper = self.dir / "helper.ps1"
        # BOM: Windows PowerShell 5.1 без него читает скрипт в ANSI и портит кириллицу
        helper.write_text(HELPER_PS1, encoding="utf-8-sig")
        for name in ("stop", "status.json"):
            try:
                (self.dir / name).unlink()
            except OSError:
                pass

        args = (f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{helper}" '
                f'-Exe "{exe}" -Dir "{self.dir}" -ParentPid {os.getpid()} -Egress "{self.egress}" -TunName {TUN_NAME}')
        log.info("TUN для приложений: %s; прочий трафик через %s",
                 "; ".join(f"{','.join(parse_apps(r.apps))} -> {r.host}:{r.port}" for r in rules),
                 self.egress or "автовыбор интерфейса")
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", args, str(self.dir), 0)
        if rc <= 32:
            self._starting_since = 0.0
            if rc == 5:
                raise AppTunError("запрос прав администратора (UAC) отклонён — без них TUN не создать")
            raise AppTunError(f"не удалось запустить помощник TUN (код {rc})")
        self._starting_since = time.time()

    def wait_started(self, timeout: float = 30.0) -> TunStatus:
        """Дождаться, пока TUN заработает или помощник сообщит об ошибке."""
        deadline = time.time() + timeout
        st = self.status()
        while time.time() < deadline:
            st = self.status()
            if st.state != "starting":
                break
            time.sleep(0.5)
        if st.state == "running":
            self._starting_since = 0.0
        return st

    def stop(self, wait: float = 8.0) -> None:
        """Попросить помощника погасить TUN (он с правами администратора, сами процесс не убьём)."""
        self._starting_since = 0.0
        if self.status().state != "running":
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "stop").write_text("stop", encoding="utf-8")
        deadline = time.time() + wait
        while time.time() < deadline and self.status().state == "running":
            time.sleep(0.3)

    def log_tail(self, n: int = 15) -> list[str]:
        try:
            lines = (self.dir / "mihomo.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return lines[-n:]

    def traffic_report(self, port: int, last: int = 12) -> "TrafficReport":
        """Что TUN отправил в прокси на `port`: соединения из лога mihomo ("... using socks-<port>")."""
        try:
            with open(self.dir / "mihomo.log", "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 1_000_000))  # хвост: каждое соединение - строка, лог растёт
                text = f.read().decode("utf-8", "replace")
        except OSError:
            text = ""
        return parse_traffic(text, f"socks-{port}", last=last)


@dataclass
class TrafficReport:
    tcp: int = 0
    udp: int = 0
    other: int = 0          # соединения этих же программ, ушедшие НЕ в прокси (не должно быть)
    recent: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.tcp + self.udp


def parse_traffic(text: str, proxy_name: str, last: int = 12) -> TrafficReport:
    """Разбор строк mihomo вида
    ``[UDP] 172.19.0.1:5000(Discord.exe) --> 1.2.3.4:50001 match ProcessName(Discord.exe) using socks-1309``."""
    rep = TrafficReport()
    for line in text.splitlines():
        if " --> " not in line or " match " not in line:
            continue
        msg = line.split('msg="', 1)[-1].rstrip('"')
        if msg.rstrip().endswith(f"using {proxy_name}"):
            if msg.startswith("[UDP]"):
                rep.udp += 1
            else:
                rep.tcp += 1
            rep.recent.append(_short(line, msg, proxy_name))
        elif "ProcessName(" in msg and " using " in msg and not msg.rstrip().endswith(f"using {OUT_TAG}"):
            rep.other += 1
    rep.recent = rep.recent[-last:]
    return rep


def _short(line: str, msg: str, proxy_name: str) -> str:
    """'19:53:24 [UDP] Discord.exe -> 1.2.3.4:50001'"""
    hhmmss = ""
    if 'time="' in line and "T" in line:
        hhmmss = line.split("T", 1)[1][:8]
    net = msg[:5]
    src, _, rest = msg[6:].partition(" --> ")
    app = src[src.find("(") + 1:src.find(")")] if "(" in src else ""
    dst = rest.split(" match ", 1)[0]
    return f"{hhmmss} {net} {app} -> {dst}".strip()


_manager: Optional[AppTunManager] = None


def manager() -> AppTunManager:
    """Общий на процесс менеджер (GUI)."""
    global _manager
    if _manager is None:
        _manager = AppTunManager()
    return _manager
