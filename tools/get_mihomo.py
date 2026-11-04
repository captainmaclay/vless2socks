#!/usr/bin/env python3
"""Скачать mihomo (Clash.Meta) — движок AmneziaWG с UDP и TUN по процессам.

Нужен двум функциям vless2socks:
  * профили amneziawg:// — xray этот протокол не знает, туннель держит mihomo и
    отдаёт его как локальный SOCKS5 с UDP (голос, игры, QUIC);
  * «TUN для приложений» — трафик выбранных программ (например Discord.exe, вместе
    с UDP) уходит в выбранный прокси, остальная система идёт как раньше.

    python tools/get_mihomo.py              # последний релиз
    python tools/get_mihomo.py --version v1.19.33
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.get_xray import DownloadError, configure_console, fetch  # noqa: E402

REPO = "MetaCubeX/mihomo"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
API_TAG = f"https://api.github.com/repos/{REPO}/releases/tags/{{tag}}"
TARGET = "mihomo.exe" if sys.platform == "win32" else "mihomo"


def _default_dest() -> Path:
    try:
        from vless2socks.paths import APP_DIR
        return APP_DIR / "bin"
    except Exception:
        return PROJECT_ROOT / "bin"


def asset_name(tag: str) -> str:
    machine = platform.machine().lower()
    if sys.platform != "win32":
        raise DownloadError("автозагрузка mihomo сделана только для Windows")
    if machine in ("arm64", "aarch64"):
        return f"mihomo-windows-arm64-{tag}.zip"
    if machine in ("x86", "i386", "i686"):
        return f"mihomo-windows-386-{tag}.zip"
    # compatible: без требований к AVX2 и прочим расширениям - идёт на любом x64
    return f"mihomo-windows-amd64-compatible-{tag}.zip"


def install(version: str | None = None, dest: Path | None = None) -> Path:
    """Скачать и положить mihomo в ``dest``. Возвращает путь к бинарнику."""
    dest = Path(dest) if dest else _default_dest()
    api = API_TAG.format(tag=version if str(version).startswith("v") else f"v{version}") if version else API_LATEST
    try:
        release = json.loads(fetch(api).decode("utf-8"))
    except ValueError as exc:
        raise DownloadError(f"{api}: непонятный ответ GitHub ({exc})") from None
    tag = release.get("tag_name", "")
    wanted = asset_name(tag)
    asset = next((a for a in release.get("assets", []) if a.get("name") == wanted), None)
    if not asset:
        raise DownloadError(f"в релизе {tag} нет файла {wanted}")

    print(f"mihomo {tag}: качаю {wanted}...")
    data = fetch(asset["browser_download_url"], timeout=180.0)
    digest = str(asset.get("digest") or "")
    if digest.startswith("sha256:"):
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest.split(":", 1)[1].lower():
            raise DownloadError(f"{wanted}: контрольная сумма не сошлась")
        print("контрольная сумма SHA-256 совпала")

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next((n for n in zf.namelist() if n.lower().endswith(".exe")), None)
        if member is None:
            raise DownloadError(f"в архиве {wanted} нет .exe")
        payload = zf.read(member)

    dest.mkdir(parents=True, exist_ok=True)
    target = dest / TARGET
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(payload)
    tmp.replace(target)
    print(f"установлен: {target}")
    return target


def main(argv: list[str] | None = None) -> int:
    configure_console()
    parser = argparse.ArgumentParser(description="Скачать mihomo (AmneziaWG с UDP, TUN по процессам)")
    parser.add_argument("--version", help="тег релиза, например v1.19.33 (по умолчанию последний)")
    parser.add_argument("--dest", type=Path, help="куда положить (по умолчанию bin/ рядом с программой)")
    args = parser.parse_args(argv)
    try:
        install(args.version, args.dest)
    except (DownloadError, OSError, zipfile.BadZipFile) as exc:
        print(f"ошибка: {exc}", file=sys.stderr)
        print(f"Скачайте вручную: https://github.com/{REPO}/releases и положите mihomo.exe в bin/", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
