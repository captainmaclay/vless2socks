#!/usr/bin/env python3
"""Скачать awg-wireproxy (bropines/awg-wireproxy на amneziawg-go v3.1).

Опциональный запасной движок AmneziaWG (~12 МБ, прямое подключение без via и interface-name).
Кладёт бинарник в ``bin/awg-wireproxy.exe`` с проверкой SHA-256 (если в релизе указан digest
или опубликован файл контрольных сумм) и безопасной атомарной заменой.

    python tools/get_awg_wireproxy.py              # последний релиз
    python tools/get_awg_wireproxy.py --check      # проверить, установлен ли бинарник
    python tools/get_awg_wireproxy.py --version v2.1.0
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.get_xray import DownloadError, configure_console, fetch  # noqa: E402

REPO = "bropines/awg-wireproxy"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
API_TAG = f"https://api.github.com/repos/{REPO}/releases/tags/{{tag}}"
TARGET = "awg-wireproxy.exe" if sys.platform == "win32" else "awg-wireproxy"


def _default_dest() -> Path:
    try:
        from vless2socks.paths import APP_DIR
        return APP_DIR / "bin"
    except Exception:
        return PROJECT_ROOT / "bin"


def _arch_tokens() -> tuple[str, ...]:
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return ("arm64", "aarch64")
    if machine in ("x86", "i386", "i686"):
        return ("386", "x86", "i386")
    return ("amd64", "x86_64", "x64")


def _is_checksum_asset(name: str) -> bool:
    low = name.lower()
    return (
        "checksum" in low
        or "sha256" in low
        or low.endswith((".sha256", ".sha256sum", ".dgst"))
    )


def pick_asset(release: dict[str, Any]) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Выбрать архив/бинарник Windows и (если есть) файл контрольных сумм."""
    if sys.platform != "win32":
        raise DownloadError("автозагрузка awg-wireproxy сделана только для Windows")

    assets = [a for a in release.get("assets", []) if isinstance(a, dict) and a.get("name")]
    arch_tokens = _arch_tokens()

    candidates: list[dict[str, Any]] = []
    for asset in assets:
        low = str(asset["name"]).lower()
        if _is_checksum_asset(low) or low.endswith((".sig", ".asc", ".txt")):
            continue
        if "windows" not in low and "win" not in low:
            continue
        if not any(tok in low for tok in arch_tokens):
            continue
        if low.endswith((".zip", ".exe")):
            candidates.append(asset)

    if not candidates:
        tag = release.get("tag_name", "?")
        avail = ", ".join(a["name"] for a in assets) or "нет файлов"
        raise DownloadError(f"в релизе {tag} нет Windows-сборки awg-wireproxy ({avail})")

    # Предпочитаем .zip, затем .exe
    candidates.sort(key=lambda a: 0 if str(a["name"]).lower().endswith(".zip") else 1)
    chosen = candidates[0]
    chosen_name = str(chosen["name"]).lower()

    checksum_asset = next(
        (a for a in assets if str(a["name"]).lower() == f"{chosen_name}.sha256"),
        None,
    )
    if checksum_asset is None:
        checksum_asset = next(
            (a for a in assets if _is_checksum_asset(str(a["name"]))),
            None,
        )
    return chosen, checksum_asset


def parse_checksums(text: str, filename: str) -> Optional[str]:
    """Найти SHA-256 для ``filename`` в файле контрольных сумм (checksums.txt / *.sha256)."""
    target_low = filename.lower()
    hex_re = re.compile(r"\b([0-9a-fA-F]{64})\b")
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]

    for line in lines:
        if target_low in line.lower():
            m = hex_re.search(line)
            if m:
                return m.group(1).lower()

    if len(lines) == 1:
        m = hex_re.search(lines[0])
        if m:
            return m.group(1).lower()
    return None


def _extract_binary(data: bytes, asset_name: str) -> bytes:
    if asset_name.lower().endswith(".exe"):
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = [
            m for m in zf.infolist()
            if not m.is_dir() and Path(m.filename).name.lower().endswith(".exe")
        ]
        if not members:
            raise DownloadError(f"в архиве {asset_name} нет .exe")
        preferred = next(
            (m for m in members if "wireproxy" in Path(m.filename).name.lower()),
            members[0],
        )
        return zf.read(preferred)


def check_installed(dest: Path | None = None) -> Optional[Path]:
    """Вернуть путь к установленному ``awg-wireproxy``, если файл существует."""
    target = (Path(dest) if dest else _default_dest()) / TARGET
    return target.resolve() if target.is_file() else None


def install(version: str | None = None, dest: Path | None = None) -> Path:
    """Скачать и атомарно установить ``awg-wireproxy`` в ``dest``."""
    dest = Path(dest) if dest else _default_dest()
    if version:
        tag = version if str(version).startswith("v") else f"v{version}"
        api = API_TAG.format(tag=tag)
    else:
        api = API_LATEST

    try:
        release = json.loads(fetch(api).decode("utf-8"))
    except ValueError as exc:
        raise DownloadError(f"{api}: непонятный ответ GitHub ({exc})") from None

    tag = release.get("tag_name", "?")
    asset, checksum_asset = pick_asset(release)
    wanted = str(asset["name"])

    print(f"awg-wireproxy {tag}: качаю {wanted}...")
    data = fetch(asset["browser_download_url"], timeout=180.0)
    actual = hashlib.sha256(data).hexdigest()

    expected: Optional[str] = None
    digest = str(asset.get("digest") or "")
    if digest.startswith("sha256:"):
        expected = digest.split(":", 1)[1].strip().lower()
    elif checksum_asset is not None:
        raw_sum = fetch(checksum_asset["browser_download_url"], timeout=60.0).decode("utf-8", "replace")
        expected = parse_checksums(raw_sum, wanted)

    if expected is not None:
        if actual != expected:
            raise DownloadError(
                f"{wanted}: контрольная сумма SHA-256 не сошлась "
                f"(ожидалась {expected[:16]}..., получена {actual[:16]}...)"
            )
        print("контрольная сумма SHA-256 совпала")

    payload = _extract_binary(data, wanted)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / TARGET
    tmp = target.with_name(f"{target.name}.{os.getpid()}.part")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, target)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    print(f"установлен: {target}")
    return target


def main(argv: list[str] | None = None) -> int:
    configure_console()
    parser = argparse.ArgumentParser(
        description="Скачать awg-wireproxy (запасной движок AmneziaWG на amneziawg-go)",
    )
    parser.add_argument("--version", help="тег релиза, например v2.1.0 (по умолчанию последний)")
    parser.add_argument("--dest", type=Path, help="куда положить (по умолчанию bin/ рядом с программой)")
    parser.add_argument("--check", action="store_true", help="проверить наличие бинарника и выйти")
    args = parser.parse_args(argv)

    if args.check:
        found = check_installed(args.dest)
        if found:
            print(f"установлен: {found} ({found.stat().st_size:,} байт)")
            return 0
        print(f"не установлен: {(Path(args.dest) if args.dest else _default_dest()) / TARGET}")
        return 1

    try:
        install(args.version, args.dest)
    except (DownloadError, OSError, zipfile.BadZipFile) as exc:
        print(f"ошибка: {exc}", file=sys.stderr)
        print(
            f"Скачайте вручную: https://github.com/{REPO}/releases и положите {TARGET} в bin/",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
