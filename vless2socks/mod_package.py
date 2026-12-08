"""Universal, self-contained mod package (``.v2smod``) & portable settings backup (``.v2smodbak`` / ``.v2sprof``) library.

Supports all three vless2socks mods across BOTH ``vless2socks`` and ``vless2socksLite``:
- ``chains``   — proxy chains (``settings.json["chains"]``, ``split_probe_targets``, ``system_tun``)
- ``apps``     — per-application TUN routing & groups (``settings.json["apps"]``)
- ``profiles`` — SystemProfiles console (``system_profiles.json``, ``logs/profile_tails.log``)

Package container (``.v2smod`` — deterministic ZIP):
    mod_manifest.json   Package metadata (id, name, version, compatible_hosts, entry, backup_files)
    checksums.json      SHA-256 checksums of every other entry in the archive
    <mod_id>/*          Normalized cross-host mod source files + host ``manifest.json``

Portable backup container (``.v2smodbak`` and compatible ``.v2sprof``):
    - Encrypted (when ``password != ""``):
        ``V2SBAK1`` (7B AAD) || salt (16B) || nonce (12B) || AES-256-GCM(gzip(UTF-8 JSON) || 16B tag)
        Key derivation: PBKDF2-HMAC-SHA256(password, salt, 200_000 iterations, 32 bytes)
    - Plain (when ``password == ""``):
        UTF-8 JSON
    - Auto-detected on import by checking ``b"V2SBAK1"`` magic header.

Zero-Export Guarantee:
    All backups and packages are strictly sanitized and verified. Proxy URLs (``vless://``,
    ``amneziawg://``, ``wireguard://``, ...), keys (``pk``, ``peer_pk``, ``PrivateKey``,
    ``PresharedKey``, ``pbk=``), tokens, secrets, passwords, and vaults are NEVER exported.
"""

from __future__ import annotations

import base64
import copy
import datetime
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import socket
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Optional, Union

from .paths import APP_DIR

__all__ = [
    "SUPPORTED_MODS",
    "COMPATIBLE_HOSTS",
    "MOD_SPECS",
    "DEFAULT_PKG_DIR",
    "MOD_PACKAGE_EXT",
    "MOD_BACKUP_EXT",
    "PROFILES_BACKUP_EXT",
    "MOD_BACKUP_FORMAT",
    "PROFILES_BACKUP_FORMAT",
    "MAGIC",
    "SALT_LEN",
    "NONCE_LEN",
    "KEY_LEN",
    "TAG_LEN",
    "ITERATIONS",
    "MAX_PACKAGE_BYTES",
    "ModPackageError",
    "detect_host_app",
    "package_filename",
    "resolve_package_path",
    "contains_secret_text",
    "sanitize_value",
    "encrypt_v2sbak1",
    "decrypt_v2sbak1",
    "maybe_gunzip",
    "pack_mod",
    "verify_mod_package",
    "install_mod_package",
    "uninstall_mod",
    "list_mods",
    "backup_mod_settings",
    "import_mod_settings",
]

SUPPORTED_MODS: tuple[str, ...] = ("chains", "apps", "profiles")
COMPATIBLE_HOSTS: tuple[str, ...] = ("vless2socks", "vless2socksLite")

MOD_PACKAGE_EXT: str = ".v2smod"
MOD_BACKUP_EXT: str = ".v2smodbak"
PROFILES_BACKUP_EXT: str = ".v2sprof"

MOD_BACKUP_FORMAT: str = "v2s-mod-backup-v1"
PROFILES_BACKUP_FORMAT: str = "v2s-profiles-backup-v1"

DEFAULT_PKG_DIR: Path = Path(r"C:\proj\vless2socks_mods_pkg\dist")
MAX_PACKAGE_BYTES: int = 32 * 1024 * 1024  # 32 MiB safety cap
FIXED_ZIP_TIME: tuple[int, int, int, int, int, int] = (2026, 1, 1, 0, 0, 0)

# V2SBAK1 crypto constants (byte-identical to cloud_crypto.py & profiles_backup.py)
MAGIC: bytes = b"V2SBAK1"
SALT_LEN: int = 16
NONCE_LEN: int = 12
KEY_LEN: int = 32
TAG_LEN: int = 16
ITERATIONS: int = 200_000

_LIVE_DEFAULT_MOD_PORTS: frozenset[int] = frozenset({10196, 10197, 10198, 10296, 10297, 10298})

MOD_SPECS: dict[str, dict[str, Any]] = {
    "chains": {
        "title": "Цепочки",
        "name": {"ru": "Цепочки", "en": "Chains"},
        "description": {
            "ru": "Цепочки прокси: ПК -> bridge1 -> ... -> выход -> интернет.",
            "en": "Proxy chains: PC -> bridge1 -> ... -> exit -> Internet.",
        },
        "icon": "⛓",
        "entry": "main.py",
        "base_control_port": 10196,
        "port_offset": -3,
        "service": True,
        "carries_traffic": True,
        "backup_files": [],
        "settings_keys": ("chains", "split_probe_targets", "system_tun"),
    },
    "apps": {
        "title": "Приложения",
        "name": {"ru": "Приложения", "en": "Applications"},
        "description": {
            "ru": "TUN для приложений: трафик выбранных программ (TCP и UDP) идёт через группы прокси.",
            "en": "TUN for applications: traffic of chosen programs (TCP and UDP) routed through proxy groups.",
        },
        "icon": "📦",
        "entry": "main.py",
        "base_control_port": 10197,
        "port_offset": -2,
        "service": True,
        "carries_traffic": True,
        "backup_files": [],
        "settings_keys": ("apps",),
    },
    "profiles": {
        "title": "Профили",
        "name": {"ru": "Профили", "en": "Profiles"},
        "description": {
            "ru": "Пульт профилей: отдельное компактное окно с профилями SystemProfile.",
            "en": "Profiles console: standalone compact window for SystemProfiles.",
        },
        "icon": "🧩",
        "entry": "main.py",
        "base_control_port": 10198,
        "port_offset": -1,
        "service": True,
        "carries_traffic": False,
        "backup_files": ["system_profiles.json", "logs/profile_tails.log"],
        "settings_keys": (),
    },
}

_ALLOWED_JSON_NAMES: frozenset[str] = frozenset({"manifest.json", "mod_manifest.json"})
_FORBIDDEN_DIR_NAMES: frozenset[str] = frozenset(
    {"__pycache__", ".git", ".pytest_cache", "logs", "runtime", "dist", "tests", ".venv", "node_modules"}
)
_FORBIDDEN_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".log",
        ".v2sprof",
        ".v2smodbak",
        ".v2smod",
        ".v2senc",
        ".v2s",
        ".v2susr",
        ".v2spool",
        ".v2sbup",
        ".v2sbups",
        ".hbak",
        ".env",
        ".tmp",
        ".bak",
    }
)
_FORBIDDEN_USER_STATE_JSON: frozenset[str] = frozenset(
    {
        "system_profiles.json",
        "system_profiles.pre_import.json",
        "settings.json",
        "settings.pre_import.json",
        "instances.json",
        "config.json",
        "sources.json",
        "state.json",
    }
)

_FORBIDDEN_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "url",
        "urls",
        "pk",
        "peer_pk",
        "pbk",
        "conf",
        "raw",
        "raw_conf",
        "raw_config",
        "proxy_conf",
        "private_key",
        "privatekey",
        "preshared_key",
        "presharedkey",
        "public_key",
        "publickey",
        "secret",
        "secrets",
        "secret_key",
        "secretkey",
        "token",
        "tokens",
        "access_token",
        "refresh_token",
        "auth_token",
        "api_key",
        "apikey",
        "password",
        "passwords",
        "passwd",
        "passphrase",
        "backup_password",
        "vault",
        "vault_data",
        "credential",
        "credentials",
        "creds",
        "cookie",
        "cookies",
        "vps_key",
        "wg_key",
        "authorization",
    }
)

_FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "passwd",
    "passphrase",
    "vault",
    "private_key",
    "privatekey",
    "preshared",
    "peer_pk",
    "_pk",
    "pk_",
    "_url",
    "url_",
    "api_key",
    "apikey",
    "credential",
)

# Strict scanner for backup payloads (zero proxy URLs, keys, tokens, or auth credentials)
_SECRET_VALUE_RE = re.compile(
    r"(?i)"
    r"(?:\b(?:vless|amneziawg|awg|wireguard|wg|vmess|trojan|ss|ssr|hysteria2?|tuic)://)"
    r"|(?:\b(?:socks5?|https?)://[^/\s:@]+:[^/\s@]+@)"
    r"|(?:\[Interface\])"
    r"|(?:\b(?:PrivateKey|PresharedKey)\s*=)"
    r"|(?:\bpbk=)"
    r"|(?:\b(?:ghp_|github_pat_|gh[ousr]_)[A-Za-z0-9_]+)"
    r"|(?:\bBearer\s+[A-Za-z0-9._\-+/=]{16,})"
)

# Scanner for packaged .py/.md/.json source files (avoids false positives on URL scheme docstrings like "vless://")
_PKG_SECRET_SCAN_RE = re.compile(
    r"(?i)"
    r"(?:\b(?:vless|amneziawg|wireguard)://[^\s\"'<>{}()\[\]]{8,})"
    r"|(?:\b(?:ghp_|github_pat_|gh[ousr]_)[A-Za-z0-9_]{16,})"
    r"|(?:\b(?:PrivateKey|PresharedKey)\s*=\s*[A-Za-z0-9+/=]{32,})"
)

_KNOWN_STRING_PROFILE_KEYS: frozenset[str] = frozenset(
    {"name", "pinned_sid", "email", "email_manual", "manual_ip"}
)
_PROXY_SID_RE = re.compile(r"^Proxy-\d+$")
_CHAIN_NUM_RE = re.compile(r"^chain-(\d+)$")

_CONSOLE_HOST_RE = re.compile(
    r'^(APP_ID\s*=\s*["\']vless2socks(?:Lite)?\.(ChainsConsole|AppsConsole)["\'][^\n]*\r?\n'
    r'CONSOLE_PORT\s*=\s*env_port\(mod_port_var\(MOD_ID\),\s*(?:10196|10296|10197|10297)\))',
    re.MULTILINE,
)


class ModPackageError(RuntimeError):
    """Raised when mod packaging, verification, installation, uninstallation, or backup/import fails."""

    def __init__(self, message: str, code: str = "bad_args") -> None:
        super().__init__(message)
        self.code = code
        self.detail = message


# ── Host detection & path helpers ──


def package_filename(mod_id: str) -> str:
    """Return canonical package filename ``vless2socks-<mod_id>-mod.v2smod``."""
    mid = _require_single_mod_id(mod_id)
    return f"vless2socks-{mid}-mod{MOD_PACKAGE_EXT}"


def _require_single_mod_id(mod_id: str) -> str:
    mid = str(mod_id or "").strip().lower()
    if mid not in SUPPORTED_MODS:
        raise ModPackageError(
            f"Неизвестный мод: {mod_id!r} (поддерживаются: {', '.join(SUPPORTED_MODS)})",
            code="bad_args",
        )
    return mid


def _require_mod_or_all(mod_id: str) -> str:
    mid = str(mod_id or "").strip().lower()
    if mid == "all" or mid in SUPPORTED_MODS:
        return mid
    raise ModPackageError(
        f"Неизвестный мод: {mod_id!r} (ожидается chains, apps, profiles или all)",
        code="bad_args",
    )


def detect_host_app(app_dir: Optional[Union[Path, str]] = None, *, explicit: Optional[str] = None) -> str:
    """Detect whether ``app_dir`` (or the current host) is ``vless2socks`` or ``vless2socksLite``."""
    if explicit:
        low = str(explicit).strip().lower()
        if low in ("vless2sockslite", "lite"):
            return "vless2socksLite"
        if low in ("vless2socks", "full"):
            return "vless2socks"
        return str(explicit).strip()

    if app_dir is not None:
        root = Path(app_dir)
        ipc_py = root / "vless2socks" / "ipc_server.py"
        if ipc_py.is_file():
            try:
                head = ipc_py.read_text(encoding="utf-8", errors="ignore")[:4096]
                if "V2SLITE_IPC_PORT" in head or "10299" in head:
                    return "vless2socksLite"
                return "vless2socks"
            except OSError:
                pass
        if (root / "vless2socks" / "cloud_backups.py").is_file() or (root / "vless2socks" / "cloud_auth.py").is_file():
            return "vless2socksLite"
        if "lite" in root.name.lower():
            return "vless2socksLite"
        if "vless2socks" in root.name.lower():
            return "vless2socks"

    try:
        from . import ipc_server as _ipc

        if str(getattr(_ipc, "IPC_PORT_VAR", "")).startswith("V2SLITE_") or getattr(_ipc, "DEFAULT_IPC_PORT", 10199) == 10299:
            return "vless2socksLite"
    except Exception:
        pass
    if os.environ.get("V2SLITE_IPC_PORT"):
        return "vless2socksLite"
    return "vless2socks"


def resolve_package_path(
    target: Union[Path, str],
    *,
    pkg_dir: Optional[Union[Path, str]] = None,
    app_dir: Optional[Union[Path, str]] = None,
) -> Path:
    """Resolve a mod id (``chains``/``apps``/``profiles``) or file path to an existing ``.v2smod`` file."""
    raw = str(target or "").strip()
    if not raw:
        raise ModPackageError("Не указан путь к пакету или имя мода", code="bad_args")

    cand_path = Path(raw)
    if cand_path.is_file():
        return cand_path.resolve()

    low = raw.lower()
    if low in SUPPORTED_MODS:
        fname = package_filename(low)
        search_dirs: list[Path] = []
        if pkg_dir is not None:
            search_dirs.append(Path(pkg_dir))
        search_dirs.append(DEFAULT_PKG_DIR)
        if app_dir is not None:
            ad = Path(app_dir)
            search_dirs.append(ad / "dist")
            search_dirs.append(ad.parent / "vless2socks_mods_pkg" / "dist")
        search_dirs.append(Path(APP_DIR) / "dist")
        search_dirs.append(Path(APP_DIR).parent / "vless2socks_mods_pkg" / "dist")
        if low == "profiles":
            search_dirs.append(Path(r"C:\proj\vless2socks_profiles_mod\dist"))
        for d in search_dirs:
            p = d / fname
            if p.is_file():
                return p.resolve()
        raise ModPackageError(
            f"Пакет {fname} не найден (проверены: {', '.join(str(x) for x in dict.fromkeys(search_dirs))})",
            code="not_found",
        )

    raise ModPackageError(f"Файл пакета не найден: {target}", code="not_found")


def _is_safe_rel_path(raw: str) -> Optional[str]:
    """Return normalized POSIX relative path or None if unsafe (path traversal / absolute / drive / null)."""
    s = str(raw or "")
    if not s or "\x00" in s or "\\" in s or s.startswith("/") or ":" in s:
        return None
    parts = s.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    raw = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(path, raw)


# ── Zero-Export Sanitizer & V2SBAK1 Crypto ──


def _is_forbidden_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if low in _FORBIDDEN_EXACT_KEYS:
        return True
    return any(sub in low for sub in _FORBIDDEN_KEY_SUBSTRINGS)


def contains_secret_text(text: str) -> bool:
    """Return True if ``text`` matches any forbidden proxy URL, key, or token pattern."""
    return bool(_SECRET_VALUE_RE.search(str(text or "")))


def _scan_pkg_no_secrets(arcname: str, data: bytes) -> None:
    text = data.decode("utf-8", errors="ignore")
    if _PKG_SECRET_SCAN_RE.search(text):
        raise ModPackageError(f"Обнаружен секрет в файле пакета: {arcname}", code="secret_detected")


def sanitize_value(value: Any, *, key_hint: str = "") -> Any:
    """Recursively strip forbidden keys and secret-bearing string values (Zero-Export guarantee)."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if _is_forbidden_key(ks):
                continue
            if isinstance(v, str) and contains_secret_text(v):
                if ks in _KNOWN_STRING_PROFILE_KEYS:
                    cleaned[ks] = ""
                continue
            cleaned[ks] = sanitize_value(v, key_hint=ks)
        return cleaned
    if isinstance(value, list):
        out_list = []
        for item in value:
            if isinstance(item, str) and contains_secret_text(item):
                continue
            out_list.append(sanitize_value(item))
        return out_list
    if isinstance(value, str):
        if contains_secret_text(value):
            return ""
        return value
    return copy.deepcopy(value)


def _derive_key(password: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    if not isinstance(password, str) or not password:
        raise ModPackageError("Пароль не может быть пустым", code="password_required")
    if len(salt) != SALT_LEN:
        raise ModPackageError("Некорректная длина salt", code="decrypt_failed")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations), dklen=KEY_LEN)


def _get_aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM
    except ImportError as exc:
        raise ModPackageError(
            "Для шифрования V2SBAK1 требуется пакет cryptography", code="crypto_unavailable"
        ) from exc


def encrypt_v2sbak1(password: str, plain: bytes, iterations: int = ITERATIONS) -> bytes:
    """Encrypt bytes into the V2SBAK1 container format (PBKDF2-200k + AES-256-GCM, AAD=V2SBAK1)."""
    AESGCM = _get_aesgcm()
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_key(password, salt, iterations=iterations)
    ct_and_tag = AESGCM(key).encrypt(nonce, bytes(plain), MAGIC)
    return MAGIC + salt + nonce + ct_and_tag


def decrypt_v2sbak1(password: str, data: bytes, iterations: int = ITERATIONS) -> bytes:
    """Decrypt and authenticate a V2SBAK1 container."""
    raw = bytes(data)
    min_len = len(MAGIC) + SALT_LEN + NONCE_LEN + TAG_LEN
    if len(raw) < min_len or not raw.startswith(MAGIC):
        raise ModPackageError("Некорректный или повреждённый заголовок V2SBAK1", code="decrypt_failed")
    if not password:
        raise ModPackageError("Бэкап зашифрован — укажите пароль", code="password_required")
    AESGCM = _get_aesgcm()
    offset = len(MAGIC)
    salt = raw[offset : offset + SALT_LEN]
    offset += SALT_LEN
    nonce = raw[offset : offset + NONCE_LEN]
    offset += NONCE_LEN
    ct_and_tag = raw[offset:]
    key = _derive_key(password, salt, iterations=iterations)
    try:
        return AESGCM(key).decrypt(nonce, ct_and_tag, MAGIC)
    except Exception as exc:
        raise ModPackageError("Неверный пароль или повреждённый файл бэкапа", code="decrypt_failed") from exc


def maybe_gunzip(data: bytes) -> bytes:
    """Decompress gzipped payload if gzip magic bytes ``0x1f 0x8b`` are present, else return as-is."""
    raw = bytes(data)
    if len(raw) >= 2 and raw[0] == 0x1F and raw[1] == 0x8B:
        try:
            return gzip.decompress(raw)
        except OSError as exc:
            raise ModPackageError(f"Повреждённый gzip-контейнер бэкапа: {exc}", code="bad_format") from exc
    return raw


# ── Control Port Communication (NEVER kills by image name!) ──


def _resolve_mod_control_port(
    mod_id: str,
    app_dir: Path,
    *,
    host_app: Optional[str] = None,
) -> tuple[Optional[int], bool]:
    """Return ``(port, env_overridden)`` for ``mod_id`` on ``app_dir``."""
    mid = _require_single_mod_id(mod_id)
    host = detect_host_app(app_dir, explicit=host_app)
    suffix = re.sub(r"[^A-Z0-9]", "_", mid.upper())
    env_candidates = (f"V2SLITE_MOD_PORT_{suffix}", f"V2S_MOD_PORT_{suffix}") if host == "vless2socksLite" else (f"V2S_MOD_PORT_{suffix}",)
    for var in env_candidates:
        val = os.environ.get(var, "").strip()
        if val.isdigit() and 1 <= int(val) <= 65535:
            return int(val), True

    manifest_path = Path(app_dir) / "mods" / mid / "manifest.json"
    raw_port: Optional[int] = None
    if manifest_path.is_file():
        try:
            mdata = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if isinstance(mdata, dict) and isinstance(mdata.get("control_port"), int):
                raw_port = int(mdata["control_port"])
        except (OSError, ValueError):
            pass

    if raw_port is None:
        raw_port = int(MOD_SPECS[mid]["base_control_port"])

    if host == "vless2socksLite" and 10190 <= raw_port <= 10198:
        return raw_port + 100, False
    return raw_port, False


def _may_contact_control_port(app_dir: Path, port: Optional[int], env_overridden: bool) -> bool:
    """Guard against accidentally contacting/stopping live host mods when operating on an isolated temp dir."""
    if port is None or not (1 <= port <= 65535):
        return False
    if env_overridden or port not in _LIVE_DEFAULT_MOD_PORTS:
        return True
    try:
        return Path(app_dir).resolve() == Path(APP_DIR).resolve()
    except OSError:
        return False


def _ping_mod_control_port(mod_id: str, app_dir: Path, *, host_app: Optional[str] = None) -> bool:
    port, env_overridden = _resolve_mod_control_port(mod_id, app_dir, host_app=host_app)
    if not _may_contact_control_port(app_dir, port, env_overridden):
        return False
    assert port is not None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.35) as sock:
            sock.settimeout(0.5)
            sock.sendall(b"PING\n")
            resp = sock.recv(64).decode("utf-8", errors="replace").strip()
            return resp.upper() == "OK"
    except OSError:
        return False


def _stop_mod_cleanly(mod_id: str, app_dir: Path, *, host_app: Optional[str] = None, wait_s: float = 2.0) -> bool:
    """Stop a running mod cleanly via its control port ``QUIT`` command (best-effort, NEVER kills by image name)."""
    port, env_overridden = _resolve_mod_control_port(mod_id, app_dir, host_app=host_app)
    if not _may_contact_control_port(app_dir, port, env_overridden):
        return False
    assert port is not None
    sent = False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4) as sock:
            sock.settimeout(0.8)
            sock.sendall(b"QUIT\n")
            sock.recv(64)
            sent = True
    except OSError:
        return False

    if sent and wait_s > 0:
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2) as sock:
                    sock.settimeout(0.2)
                    sock.sendall(b"PING\n")
                    sock.recv(32)
            except OSError:
                break
            time.sleep(0.15)
    return sent


# ── Cross-host source normalization (in-memory only, never modifies source files on disk!) ──


def _normalize_console_source(mod_id: str, rel_posix: str, raw: bytes) -> bytes:
    """Make ``chains_console.py`` and ``apps_console.py`` host-aware in-memory when packing."""
    if (mod_id, rel_posix) not in (("chains", "chains_console.py"), ("apps", "apps_console.py")):
        return raw
    text = raw.decode("utf-8-sig")
    if "_HOST_NAME" in text and "DEFAULT_IPC_PORT" in text:
        return raw

    offset = int(MOD_SPECS[mod_id]["port_offset"])

    def _repl(m: re.Match[str]) -> str:
        cls_suffix = m.group(2)
        return (
            "from vless2socks import ipc_server as _ipc_server  # noqa: E402\n"
            '_HOST_NAME = "vless2socksLite" if (str(getattr(_ipc_server, "IPC_PORT_VAR", "")).startswith("V2SLITE_") '
            'or getattr(_ipc_server, "DEFAULT_IPC_PORT", 10199) == 10299) else "vless2socks"\n'
            f'APP_ID = f"{{_HOST_NAME}}.{cls_suffix}"            # its own taskbar group (host-aware)\n'
            f'CONSOLE_PORT = env_port(mod_port_var(MOD_ID), int(getattr(_ipc_server, "DEFAULT_IPC_PORT", 10199)) - {abs(offset)})'
        )

    patched, count = _CONSOLE_HOST_RE.subn(_repl, text, count=1)
    if count == 0:
        return raw
    # Verify patched Python compiles cleanly before accepting
    compile(patched, rel_posix, "exec")
    return patched.encode("utf-8")


def _normalize_host_manifest(mod_id: str, raw: bytes, version_override: Optional[str]) -> tuple[bytes, dict[str, Any]]:
    """Normalize ``<mod_id>/manifest.json`` to canonical base control_port (10196/10197/10198) so BOTH hosts work."""
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ModPackageError(f"Повреждённый manifest.json мода {mod_id}: {exc}", code="bad_manifest") from exc
    if not isinstance(doc, dict):
        raise ModPackageError(f"manifest.json мода {mod_id} должен быть JSON-объектом", code="bad_manifest")

    doc = dict(doc)
    doc["id"] = mod_id
    doc["control_port"] = int(MOD_SPECS[mod_id]["base_control_port"])
    if version_override:
        doc["version"] = str(version_override).strip()
    elif not str(doc.get("version") or "").strip():
        doc["version"] = "1.0.0"

    out_bytes = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return out_bytes, doc


def _is_allowed_source_file(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if any(p in _FORBIDDEN_DIR_NAMES for p in parts):
        return False
    name = rel.name
    low_name = name.lower()
    suffix = rel.suffix.lower()
    if suffix in _FORBIDDEN_SUFFIXES or low_name.startswith(".env"):
        return False
    if low_name in _FORBIDDEN_USER_STATE_JSON or low_name.endswith(".pre_import.json"):
        return False
    if len(parts) == 1:
        return suffix == ".py" or name in _ALLOWED_JSON_NAMES
    if len(parts) == 2 and parts[0] == "prompts" and suffix == ".md":
        return True
    return False


def _validate_mod_manifest(manifest: dict[str, Any], *, expected_id: Optional[str] = None) -> None:
    if not isinstance(manifest, dict):
        raise ModPackageError("mod_manifest.json должен быть JSON-объектом", code="bad_manifest")
    mid = str(manifest.get("id") or "").strip()
    if mid not in SUPPORTED_MODS:
        raise ModPackageError(
            f"Неподдерживаемый id мода в mod_manifest.json: {mid!r}",
            code="bad_manifest",
        )
    if expected_id and mid != expected_id:
        raise ModPackageError(
            f"Несовпадение id мода: ожидается {expected_id!r}, получено {mid!r}",
            code="bad_manifest",
        )
    if not str(manifest.get("version") or "").strip():
        raise ModPackageError("В mod_manifest.json отсутствует version", code="bad_manifest")
    entry = str(manifest.get("entry") or "").strip()
    if not entry or _is_safe_rel_path(entry) is None:
        raise ModPackageError(f"Некорректный entry в mod_manifest.json: {entry!r}", code="bad_manifest")
    hosts = manifest.get("compatible_hosts")
    if not isinstance(hosts, list) or not any(h in COMPATIBLE_HOSTS for h in hosts):
        raise ModPackageError(
            "mod_manifest.json должен содержать compatible_hosts (vless2socks / vless2socksLite)",
            code="bad_manifest",
        )
    bfiles = manifest.get("backup_files", [])
    if not isinstance(bfiles, list):
        raise ModPackageError("Поле backup_files в mod_manifest.json должно быть списком", code="bad_manifest")
    for bf in bfiles:
        if not isinstance(bf, str) or _is_safe_rel_path(bf) is None:
            raise ModPackageError(f"Небезопасный путь в backup_files: {bf!r}", code="bad_manifest")


# ── 1. Pack ──


def pack_mod(
    mod_id: str,
    source_root: Union[Path, str],
    out_path: Union[Path, str],
    *,
    version: Optional[str] = None,
) -> dict[str, Any]:
    """Pack ``<source_root>/mods/<mod_id>/`` (read-only) into ``vless2socks-<mod_id>-mod.v2smod``.

    When ``mod_id == "all"``, packs ``chains``, ``apps``, and ``profiles`` into directory ``out_path``.
    """
    target_mod = _require_mod_or_all(mod_id)
    src_root = Path(source_root).resolve()
    out_p = Path(out_path).resolve()

    if target_mod == "all":
        out_p.mkdir(parents=True, exist_ok=True)
        results: dict[str, Any] = {}
        for mid in SUPPORTED_MODS:
            results[mid] = pack_mod(mid, src_root, out_p / package_filename(mid), version=version)
        return {
            "ok": True,
            "id": "all",
            "out_dir": str(out_p),
            "packages": results,
        }

    # Locate mod source dir read-only
    mod_src = src_root / "mods" / target_mod
    if not mod_src.is_dir():
        if (src_root / "manifest.json").is_file() and src_root.name.lower() == target_mod:
            mod_src = src_root
        else:
            raise ModPackageError(f"Каталог исходников мода не найден: {mod_src}", code="not_found")

    # Resolve output file path
    if out_p.is_dir() or out_p.suffix.lower() not in (MOD_PACKAGE_EXT, ".zip"):
        out_file = out_p / package_filename(target_mod)
    else:
        out_file = out_p

    host_manifest_path = mod_src / "manifest.json"
    if not host_manifest_path.is_file():
        raise ModPackageError(f"Отсутствует {host_manifest_path}", code="bad_manifest")

    norm_host_manifest_bytes, host_manifest_doc = _normalize_host_manifest(
        target_mod, host_manifest_path.read_bytes(), version
    )

    spec = MOD_SPECS[target_mod]
    pkg_version = str(version or host_manifest_doc.get("version") or "1.0.0").strip()
    pkg_entry = str(host_manifest_doc.get("entry") or spec["entry"]).strip()
    raw_backup_files = host_manifest_doc.get("backup_files")
    backup_files = list(raw_backup_files) if isinstance(raw_backup_files, list) else list(spec["backup_files"])

    # Preserve existing mod_manifest.json title if present, else use spec title
    pkg_name = str(spec["title"])
    existing_mm = mod_src / "mod_manifest.json"
    if existing_mm.is_file():
        try:
            emm_doc = json.loads(existing_mm.read_text(encoding="utf-8-sig"))
            if isinstance(emm_doc, dict) and isinstance(emm_doc.get("name"), str) and emm_doc["name"].strip():
                pkg_name = emm_doc["name"].strip()
        except (OSError, ValueError):
            pass

    mod_manifest_doc: dict[str, Any] = {
        "id": target_mod,
        "name": pkg_name,
        "version": pkg_version,
        "compatible_hosts": list(COMPATIBLE_HOSTS),
        "entry": pkg_entry,
        "backup_files": backup_files,
    }
    _validate_mod_manifest(mod_manifest_doc, expected_id=target_mod)
    mod_manifest_bytes = (json.dumps(mod_manifest_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    entries: dict[str, bytes] = {
        "mod_manifest.json": mod_manifest_bytes,
        f"{target_mod}/mod_manifest.json": mod_manifest_bytes,
        f"{target_mod}/manifest.json": norm_host_manifest_bytes,
    }

    for path in sorted(mod_src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(mod_src)
        if not _is_allowed_source_file(rel):
            continue
        rel_posix = rel.as_posix()
        if rel_posix in ("manifest.json", "mod_manifest.json"):
            continue
        arcname = f"{target_mod}/{rel_posix}"
        raw = path.read_bytes()
        raw = _normalize_console_source(target_mod, rel_posix, raw)
        _scan_pkg_no_secrets(arcname, raw)
        entries[arcname] = raw

    if f"{target_mod}/{pkg_entry}" not in entries:
        raise ModPackageError(f"В исходниках мода отсутствует точка входа: {target_mod}/{pkg_entry}", code="bad_manifest")

    for arcname, raw in entries.items():
        _scan_pkg_no_secrets(arcname, raw)

    checksums_map = {k: _sha256_bytes(entries[k]) for k in sorted(entries)}
    checksums_doc = {
        "algorithm": "sha256",
        "files": checksums_map,
    }
    checksums_bytes = (json.dumps(checksums_doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        ordered_items = [
            ("mod_manifest.json", entries["mod_manifest.json"]),
            ("checksums.json", checksums_bytes),
        ]
        for arcname in sorted(k for k in entries if k != "mod_manifest.json"):
            ordered_items.append((arcname, entries[arcname]))
        for arcname, raw in ordered_items:
            zi = zipfile.ZipInfo(arcname, date_time=FIXED_ZIP_TIME)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, raw)

    zip_bytes = buf.getvalue()
    _atomic_write_bytes(out_file, zip_bytes)

    return {
        "ok": True,
        "id": target_mod,
        "name": pkg_name,
        "version": pkg_version,
        "entry": pkg_entry,
        "compatible_hosts": list(COMPATIBLE_HOSTS),
        "backup_files": backup_files,
        "output": str(out_file),
        "files_count": len(checksums_map),
        "size_bytes": len(zip_bytes),
        "checksums": checksums_map,
    }


# ── 2. Verify ──


def _read_pkg_bytes(pkg_path: Union[Path, str, bytes, bytearray]) -> tuple[bytes, Optional[str]]:
    if isinstance(pkg_path, (bytes, bytearray)):
        raw = bytes(pkg_path)
        label = None
    else:
        p = Path(pkg_path)
        if not p.is_file():
            raise ModPackageError(f"Файл пакета не найден: {p}", code="not_found")
        raw = p.read_bytes()
        label = str(p.resolve())
    if not raw:
        raise ModPackageError("Пустой файл пакета мода", code="bad_archive")
    if len(raw) > MAX_PACKAGE_BYTES:
        raise ModPackageError("Пакет мода превышает допустимый размер (32 МБ)", code="bad_archive")
    return raw, label


def _inspect_and_verify_zip(pkg_path: Union[Path, str, bytes, bytearray]) -> tuple[dict[str, Any], dict[str, bytes], int, Optional[str]]:
    raw, label = _read_pkg_bytes(pkg_path)
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw), "r")
    except zipfile.BadZipFile as exc:
        raise ModPackageError(f"Некорректный ZIP/.v2smod архив: {exc}", code="bad_archive") from exc

    with zf:
        entries: dict[str, bytes] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            # Reject UNIX symlinks
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ModPackageError(
                    f"Архив содержит запрещённую символическую ссылку: {info.filename}",
                    code="path_traversal",
                )
            safe_rel = _is_safe_rel_path(info.filename)
            if safe_rel is None:
                raise ModPackageError(
                    f"Небезопасный путь в архиве (path traversal): {info.filename}",
                    code="path_traversal",
                )
            parts = safe_rel.split("/")
            low = safe_rel.lower()
            base_low = parts[-1].lower()
            if any(p in _FORBIDDEN_DIR_NAMES for p in parts):
                raise ModPackageError(f"Запрещённый каталог внутри архива: {safe_rel}", code="bad_archive")
            if Path(safe_rel).suffix.lower() in _FORBIDDEN_SUFFIXES or base_low.startswith(".env"):
                raise ModPackageError(f"Запрещённый файл внутри архива: {safe_rel}", code="bad_archive")
            if base_low in _FORBIDDEN_USER_STATE_JSON or base_low.endswith(".pre_import.json"):
                raise ModPackageError(f"Запрещённый пользовательский файл внутри архива: {safe_rel}", code="bad_archive")
            if safe_rel in entries:
                raise ModPackageError(f"Дублирующийся путь в архиве: {safe_rel}", code="bad_archive")
            entries[safe_rel] = zf.read(info)

        if "mod_manifest.json" not in entries:
            raise ModPackageError("В пакете отсутствует mod_manifest.json", code="bad_manifest")
        if "checksums.json" not in entries:
            raise ModPackageError("В пакете отсутствует checksums.json", code="checksum_mismatch")

        try:
            manifest = json.loads(entries["mod_manifest.json"].decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ModPackageError(f"Повреждённый mod_manifest.json: {exc}", code="bad_manifest") from exc
        _validate_mod_manifest(manifest)

        mod_id = str(manifest["id"])
        entry_rel = f"{mod_id}/{manifest['entry']}"
        if entry_rel not in entries:
            raise ModPackageError(f"В пакете отсутствует точка входа: {entry_rel}", code="bad_manifest")

        # Validate host manifest if present inside <mod_id>/manifest.json
        host_manifest_rel = f"{mod_id}/manifest.json"
        if host_manifest_rel in entries:
            try:
                hm = json.loads(entries[host_manifest_rel].decode("utf-8-sig"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ModPackageError(f"Повреждённый {host_manifest_rel}: {exc}", code="bad_manifest") from exc
            if not isinstance(hm, dict) or hm.get("id") != mod_id:
                raise ModPackageError(f"Некорректный id в {host_manifest_rel}", code="bad_manifest")

        # Verify checksums.json strictly covers every other file
        try:
            cs_doc = json.loads(entries["checksums.json"].decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ModPackageError(f"Повреждённый checksums.json: {exc}", code="checksum_mismatch") from exc
        if not isinstance(cs_doc, dict) or cs_doc.get("algorithm") != "sha256":
            raise ModPackageError("Некорректный алгоритм в checksums.json (ожидается sha256)", code="checksum_mismatch")
        files_map = cs_doc.get("files")
        if not isinstance(files_map, dict) or not files_map:
            raise ModPackageError("В checksums.json отсутствует карта files", code="checksum_mismatch")

        expected_names = sorted(k for k in entries if k != "checksums.json")
        recorded_names = sorted(str(k) for k in files_map.keys())
        if expected_names != recorded_names:
            missing = sorted(set(expected_names) - set(recorded_names))
            extra = sorted(set(recorded_names) - set(expected_names))
            raise ModPackageError(
                f"Несовпадение списка файлов в checksums.json (missing={missing}, extra={extra})",
                code="checksum_mismatch",
            )

        for name in expected_names:
            actual = _sha256_bytes(entries[name])
            expected = str(files_map[name]).strip().lower()
            if actual != expected:
                raise ModPackageError(f"Несовпадение SHA-256 для файла {name}", code="checksum_mismatch")
            _scan_pkg_no_secrets(name, entries[name])

    return manifest, entries, len(raw), label


def verify_mod_package(pkg_path: Union[Path, str, bytes, bytearray]) -> dict[str, Any]:
    """Validate ZIP structure, ``mod_manifest.json``, SHA-256 ``checksums.json``, path safety, and Zero-Secret."""
    manifest, entries, size_bytes, label = _inspect_and_verify_zip(pkg_path)
    return {
        "ok": True,
        "id": manifest["id"],
        "name": manifest.get("name") or MOD_SPECS[manifest["id"]]["title"],
        "version": manifest["version"],
        "entry": manifest["entry"],
        "compatible_hosts": list(manifest["compatible_hosts"]),
        "backup_files": list(manifest.get("backup_files") or []),
        "files_verified": len(entries) - 1,  # excluding checksums.json
        "size_bytes": size_bytes,
        "path": label,
    }


# ── 3. Install ──


def _ensure_host_manifest(mod_dir: Path, mod_id: str, mod_manifest: dict[str, Any]) -> None:
    mpath = mod_dir / "manifest.json"
    if mpath.is_file():
        return
    spec = MOD_SPECS[mod_id]
    manifest = {
        "id": mod_id,
        "api": 2,
        "version": str(mod_manifest.get("version") or "1.0.0"),
        "name": spec["name"],
        "description": spec["description"],
        "icon": spec["icon"],
        "entry": str(mod_manifest.get("entry") or spec["entry"]),
        "control_port": int(spec["base_control_port"]),
        "service": bool(spec["service"]),
        "carries_traffic": bool(spec["carries_traffic"]),
        "backup_files": list(mod_manifest.get("backup_files") or spec["backup_files"]),
        "ipc_commands": [],
    }
    _atomic_write_json(mpath, manifest)


def install_mod_package(
    pkg_path: Union[Path, str, bytes, bytearray],
    app_dir: Union[Path, str],
    *,
    host_app: Optional[str] = None,
    force: bool = True,
) -> dict[str, Any]:
    """Verify ``pkg_path``, stop running mod cleanly via ``QUIT``, and atomically install into ``<app_dir>/mods/<id>/``."""
    manifest, entries, _size_bytes, _label = _inspect_and_verify_zip(pkg_path)
    mod_id = str(manifest["id"])
    root = Path(app_dir).resolve()
    resolved_host = detect_host_app(root, explicit=host_app)

    compat = list(manifest.get("compatible_hosts") or [])
    if resolved_host not in compat:
        raise ModPackageError(
            f"Пакет мода {mod_id!r} несовместим с хостом {resolved_host!r} (поддерживаются: {compat})",
            code="incompatible_host",
        )

    mods_root = root / "mods"
    target_dir = (mods_root / mod_id).resolve()
    if target_dir.exists() and not force:
        raise ModPackageError(
            f"Мод {mod_id!r} уже установлен в {target_dir} (передайте force=True для переустановки)",
            code="already_installed",
        )

    prefix = f"{mod_id}/"
    extract_map: dict[str, bytes] = {}
    for rel, data in entries.items():
        if rel == "checksums.json":
            continue
        if rel.startswith(prefix):
            sub = rel[len(prefix) :]
        elif rel == "mod_manifest.json":
            sub = "mod_manifest.json"
        else:
            continue
        clean_sub = _is_safe_rel_path(sub)
        if clean_sub is None:
            raise ModPackageError(f"Небезопасный путь при распаковке: {sub}", code="path_traversal")
        extract_map[clean_sub] = data

    entry_file = str(manifest.get("entry") or "main.py").strip()
    if entry_file not in extract_map:
        raise ModPackageError(f"В пакете отсутствует точка входа мода: {entry_file}", code="bad_manifest")

    mods_root.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".v2s_mod_stage_{mod_id}_", dir=str(mods_root)))
    try:
        stage_resolved = stage_dir.resolve()
        for rel, data in extract_map.items():
            dest = (stage_dir / rel).resolve()
            try:
                dest.relative_to(stage_resolved)
            except ValueError as exc:
                raise ModPackageError(f"Выход за пределы каталога распаковки: {rel}", code="path_traversal") from exc
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        _ensure_host_manifest(stage_dir, mod_id, manifest)
        stopped = _stop_mod_cleanly(mod_id, root, host_app=resolved_host)

        backup_old: Optional[Path] = None
        if target_dir.exists():
            backup_old = mods_root / f".{mod_id}_old_{os.getpid()}_{int(time.time() * 1000)}"
            try:
                target_dir.rename(backup_old)
            except OSError:
                shutil.rmtree(target_dir, ignore_errors=True)
                backup_old = None
        try:
            stage_dir.rename(target_dir)
        except OSError:
            shutil.copytree(stage_dir, target_dir, dirs_exist_ok=True)
            shutil.rmtree(stage_dir, ignore_errors=True)
        finally:
            if backup_old is not None and backup_old.exists():
                shutil.rmtree(backup_old, ignore_errors=True)
    except Exception:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    return {
        "ok": True,
        "id": mod_id,
        "installed": True,
        "version": str(manifest.get("version") or "1.0.0"),
        "host_app": resolved_host,
        "files": len(extract_map),
        "stopped_running": stopped,
        "path": str(target_dir),
        "restartRecommended": False,
    }


# ── 4. Uninstall ──


def uninstall_mod(
    mod_id: str,
    app_dir: Union[Path, str],
    *,
    keep_data: bool = True,
) -> dict[str, Any]:
    """Stop running mod cleanly via ``QUIT`` and remove ``<app_dir>/mods/<mod_id>/``.

    When ``keep_data=True``, preserves user settings/data files and creates a portable backup copy in
    ``<app_dir>/runtime/mod_backups/``. When ``keep_data=False``, also purges mod-specific user data.
    """
    target_mod = _require_mod_or_all(mod_id)
    root = Path(app_dir).resolve()

    if target_mod == "all":
        per_mod = {mid: uninstall_mod(mid, root, keep_data=keep_data) for mid in SUPPORTED_MODS}
        return {
            "ok": True,
            "id": "all",
            "keep_data": bool(keep_data),
            "results": per_mod,
        }

    host_app = detect_host_app(root)
    stopped = _stop_mod_cleanly(target_mod, root, host_app=host_app)
    mod_dir = root / "mods" / target_mod

    backup_path: Optional[Path] = None
    if keep_data:
        # Preserve inner system_profiles.json if any legacy copy exists inside mod_dir
        if target_mod == "profiles":
            inner_sp = mod_dir / "system_profiles.json"
            root_sp = root / "system_profiles.json"
            if inner_sp.is_file() and not root_sp.is_file():
                try:
                    shutil.copy2(inner_sp, root_sp)
                except OSError:
                    pass
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_dir = root / "runtime" / "mod_backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        cand_bak = backup_dir / f"{target_mod}-uninstall-{stamp}{MOD_BACKUP_EXT}"
        try:
            backup_mod_settings(target_mod, root, out_path=cand_bak, source_app=host_app)
            backup_path = cand_bak
        except Exception:
            backup_path = None
    else:
        _purge_mod_user_data(target_mod, root)

    existed = mod_dir.exists()
    if existed:
        shutil.rmtree(mod_dir, ignore_errors=True)

    return {
        "ok": True,
        "id": target_mod,
        "installed": False,
        "removed": existed,
        "stopped_running": stopped,
        "keep_data": bool(keep_data),
        "keepData": bool(keep_data),
        "backup_path": str(backup_path) if backup_path else None,
        "path": str(mod_dir),
    }


def _purge_mod_user_data(mod_id: str, app_dir: Path) -> None:
    if mod_id == "profiles":
        for rel in ("system_profiles.json", "logs/profile_tails.log"):
            p = app_dir / rel
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
    elif mod_id in ("chains", "apps"):
        settings_path = app_dir / "settings.json"
        if settings_path.is_file():
            try:
                data = json.loads(settings_path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    changed = False
                    for k in MOD_SPECS[mod_id]["settings_keys"]:
                        if k in data:
                            data.pop(k, None)
                            changed = True
                    if changed:
                        _atomic_write_json(settings_path, data)
            except (OSError, ValueError):
                pass
    rt_dir = app_dir / "runtime" / "mods" / mod_id
    if rt_dir.exists():
        shutil.rmtree(rt_dir, ignore_errors=True)


# ── 5. List ──


def _read_installed_mod_info(mod_id: str, app_dir: Path, *, check_running: bool, host_app: str) -> dict[str, Any]:
    mod_dir = app_dir / "mods" / mod_id
    manifest_path = mod_dir / "manifest.json"
    mod_manifest_path = mod_dir / "mod_manifest.json"
    installed = manifest_path.is_file() or mod_manifest_path.is_file()

    version: Optional[str] = None
    compat_hosts: list[str] = list(COMPATIBLE_HOSTS)
    backup_files: list[str] = list(MOD_SPECS[mod_id]["backup_files"])
    entry = str(MOD_SPECS[mod_id]["entry"])

    for p in (mod_manifest_path, manifest_path):
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(doc, dict):
                    if version is None and doc.get("version"):
                        version = str(doc["version"])
                    if isinstance(doc.get("compatible_hosts"), list) and doc["compatible_hosts"]:
                        compat_hosts = [str(x) for x in doc["compatible_hosts"]]
                    if isinstance(doc.get("backup_files"), list):
                        backup_files = [str(x) for x in doc["backup_files"]]
                    if doc.get("entry"):
                        entry = str(doc["entry"])
            except (OSError, ValueError):
                pass

    entry_ok = (mod_dir / entry).is_file() if installed else False
    compatible = bool((host_app in compat_hosts) and (entry_ok if installed else True))
    port, _ = _resolve_mod_control_port(mod_id, app_dir, host_app=host_app)
    running = _ping_mod_control_port(mod_id, app_dir, host_app=host_app) if (installed and check_running) else False

    return {
        "id": mod_id,
        "name": MOD_SPECS[mod_id]["title"],
        "installed": bool(installed and entry_ok),
        "version": version if installed else None,
        "running": bool(running),
        "path": str(mod_dir),
        "compatible": compatible,
        "compatible_hosts": compat_hosts,
        "control_port": port,
        "backup_files": backup_files,
        "package_hint": package_filename(mod_id),
    }


def list_mods(
    app_dir: Union[Path, str],
    *,
    check_running: bool = True,
    host_app: Optional[str] = None,
) -> dict[str, Any]:
    """Return status of ``chains``, ``apps``, and ``profiles`` under ``app_dir``."""
    root = Path(app_dir).resolve()
    resolved_host = detect_host_app(root, explicit=host_app)
    items = [
        _read_installed_mod_info(mid, root, check_running=check_running, host_app=resolved_host)
        for mid in SUPPORTED_MODS
    ]
    return {
        "ok": True,
        "app_dir": str(root),
        "host_app": resolved_host,
        "mods": items,
    }


# ── 6. Portable Settings Backup (.v2smodbak) ──


def _read_json_dict_optional(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _sanitize_profile_entry(profile: dict[str, Any]) -> Optional[dict[str, Any]]:
    if not isinstance(profile, dict):
        return None
    raw = sanitize_value(profile)
    try:
        pid = int(raw["id"])
        if pid < 1:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    try:
        logical = int(raw.get("logical") or pid)
        if logical < 1:
            logical = pid
    except (TypeError, ValueError):
        logical = pid

    pinned_port_raw = raw.get("pinned_port")
    pinned_port: Optional[int]
    if pinned_port_raw in (None, ""):
        pinned_port = None
    else:
        try:
            pinned_port = int(pinned_port_raw)
        except (TypeError, ValueError):
            pinned_port = None

    cleaned: dict[str, Any] = {
        "id": pid,
        "logical": logical,
        "name": str(raw.get("name") or "").strip(),
        "pinned_port": pinned_port,
        "pinned_sid": str(raw.get("pinned_sid") or "").strip(),
        "email": str(raw.get("email") or "").strip(),
        "email_manual": str(raw.get("email_manual") or "").strip(),
        "manual_ip": str(raw.get("manual_ip") or "").strip(),
        "agy": bool(raw.get("agy", False)),
    }
    if raw.get("dnd_pos") is not None:
        try:
            cleaned["dnd_pos"] = float(raw["dnd_pos"])
        except (TypeError, ValueError):
            pass
    for extra_k, extra_v in raw.items():
        if extra_k not in cleaned and not str(extra_k).startswith("_"):
            cleaned[extra_k] = extra_v
    return cleaned


def _sanitize_tail_entry(entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    if not isinstance(entry, dict):
        return None
    raw = sanitize_value(entry)
    try:
        pid = int(raw["id"])
        if pid < 1:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    state = str(raw.get("state") or "stuck")
    if state not in ("cleaning", "busy", "stuck"):
        state = "stuck"
    tails_raw = raw.get("tails")
    tails_clean = [t for t in tails_raw if isinstance(t, dict)] if isinstance(tails_raw, list) else []
    out: dict[str, Any] = {"id": pid, "state": state, "tails": tails_clean}
    for ts_key in ("deleted_at", "checked_at"):
        if raw.get(ts_key) is not None:
            try:
                out[ts_key] = int(raw[ts_key])
            except (TypeError, ValueError):
                pass
    return out


def _extract_chains_section(settings: dict[str, Any]) -> dict[str, Any]:
    raw_chains = settings.get("chains")
    if isinstance(raw_chains, dict):
        chains_block = sanitize_value(raw_chains)
    else:
        chains_block = {"version": 1, "counter": 0, "chains": [], "sets": []}
    section: dict[str, Any] = {"chains": chains_block}
    if "split_probe_targets" in settings:
        section["split_probe_targets"] = sanitize_value(settings["split_probe_targets"])
    if "system_tun" in settings:
        section["system_tun"] = sanitize_value(settings["system_tun"])
    return section


def _extract_apps_section(settings: dict[str, Any]) -> dict[str, Any]:
    raw_apps = settings.get("apps")
    if isinstance(raw_apps, dict):
        apps_block = sanitize_value(raw_apps)
    else:
        apps_block = {"version": 1, "watcher": False, "counters": {}, "instances": []}
    return {"apps": apps_block}


def _extract_profiles_section(app_dir: Path) -> dict[str, Any]:
    store = _read_json_dict_optional(app_dir / "system_profiles.json")
    raw_profiles = store.get("profiles") if isinstance(store.get("profiles"), list) else []
    raw_retired = store.get("retired") if isinstance(store.get("retired"), list) else []

    profiles = [p for p in (_sanitize_profile_entry(item) for item in raw_profiles) if p is not None]
    tails = [t for t in (_sanitize_tail_entry(item) for item in raw_retired) if t is not None]

    tails_log: list[str] = []
    log_path = app_dir / "logs" / "profile_tails.log"
    if log_path.is_file():
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]
            for line in lines:
                if not contains_secret_text(line):
                    tails_log.append(line)
        except OSError:
            pass

    return {
        "format": PROFILES_BACKUP_FORMAT,
        "profiles": profiles,
        "tails": tails,
        "tails_log": tails_log,
        "meta": {"count": len(profiles), "retiredCount": len(tails), "schemaVersion": 1},
    }


def _count_section_items(mods_payload: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    if "chains" in mods_payload:
        c_block = mods_payload["chains"].get("chains")
        c_list = c_block.get("chains") if isinstance(c_block, dict) else []
        s_list = c_block.get("sets") if isinstance(c_block, dict) else []
        counts["chains"] = len(c_list) if isinstance(c_list, list) else 0
        counts["chains_sets"] = len(s_list) if isinstance(s_list, list) else 0
    if "apps" in mods_payload:
        a_block = mods_payload["apps"].get("apps")
        insts = a_block.get("instances") if isinstance(a_block, dict) else []
        inst_list = insts if isinstance(insts, list) else []
        app_total = sum(len(i.get("apps") or []) for i in inst_list if isinstance(i, dict))
        counts["apps_instances"] = len(inst_list)
        counts["apps"] = app_total
    if "profiles" in mods_payload:
        p_list = mods_payload["profiles"].get("profiles")
        counts["profiles"] = len(p_list) if isinstance(p_list, list) else 0
    return counts


def backup_mod_settings(
    mod_id: str,
    app_dir: Union[Path, str],
    *,
    out_path: Optional[Union[Path, str]] = None,
    password: str = "",
    source_app: Optional[str] = None,
) -> dict[str, Any]:
    """Create a portable, Zero-Export ``.v2smodbak`` backup for ``chains``, ``apps``, ``profiles``, or ``all``."""
    target_mod = _require_mod_or_all(mod_id)
    root = Path(app_dir).resolve()
    resolved_source = detect_host_app(root, explicit=source_app)
    now_ms = int(time.time() * 1000)

    selected = list(SUPPORTED_MODS) if target_mod == "all" else [target_mod]
    settings = _read_json_dict_optional(root / "settings.json") if any(m in ("chains", "apps") for m in selected) else {}

    mods_payload: dict[str, Any] = {}
    if "chains" in selected:
        mods_payload["chains"] = _extract_chains_section(settings)
    if "apps" in selected:
        mods_payload["apps"] = _extract_apps_section(settings)
    if "profiles" in selected:
        mods_payload["profiles"] = _extract_profiles_section(root)

    counts = _count_section_items(mods_payload)
    doc: dict[str, Any] = {
        "format": MOD_BACKUP_FORMAT,
        "schemaVersion": 1,
        "mod": target_mod,
        "createdAtMs": now_ms,
        "sourceApp": resolved_source,
        "mods": mods_payload,
        "meta": {
            "mods": selected,
            "counts": counts,
        },
    }

    serialized = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if contains_secret_text(serialized):
        raise ModPackageError("Сработала защита Zero-Export: в бэкапе обнаружены секреты", code="secret_detected")
    payload_sha256 = _sha256_bytes(serialized.encode("utf-8"))

    pwd = str(password or "")
    if pwd:
        compact = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(compact, compresslevel=6, mtime=0)
        raw_bytes = encrypt_v2sbak1(pwd, gz)
        encrypted = True
    else:
        raw_bytes = serialized.encode("utf-8")
        encrypted = False

    dt = datetime.datetime.fromtimestamp(now_ms / 1000.0, tz=datetime.timezone.utc)
    filename = f"{resolved_source}-{target_mod}-{dt.strftime('%Y%m%d-%H%M')}{MOD_BACKUP_EXT}"

    written_path: Optional[str] = None
    if out_path is not None:
        dest = Path(out_path).resolve()
        if dest.is_dir():
            dest = dest / filename
        _atomic_write_bytes(dest, raw_bytes)
        written_path = str(dest)

    return {
        "ok": True,
        "format": MOD_BACKUP_FORMAT,
        "mod": target_mod,
        "mods": selected,
        "source_app": resolved_source,
        "encrypted": encrypted,
        "filename": filename,
        "out_path": written_path,
        "size_bytes": len(raw_bytes),
        "counts": counts,
        "payload_sha256": payload_sha256,
        "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
    }


# ── 7. Portable Settings Import (.v2smodbak & .v2sprof auto-detect) ──


def _node_port(node: dict[str, Any]) -> Optional[int]:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        listen = str(node.get("listen") or "")
        if ":" in listen:
            return int(listen.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        return None
    return None


def _load_known_nodes_from_instances(app_dir: Path) -> Optional[list[dict[str, Any]]]:
    """Read ONLY non-secret ``sid`` and ``port`` from ``<app_dir>/instances.json`` if present."""
    inst_path = app_dir / "instances.json"
    if not inst_path.is_file():
        return None
    try:
        raw = json.loads(inst_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    items = raw if isinstance(raw, list) else (raw.get("instances") if isinstance(raw, dict) else None)
    if not isinstance(items, list):
        return None
    nodes: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        sid = str(item.get("sid") or "").strip()
        if sid:
            entry["sid"] = sid
        port = _node_port(item)
        if port is not None:
            entry["port"] = port
        if entry:
            nodes.append(entry)
    return nodes


def _decode_backup_container(raw: bytes, *, password: str = "") -> tuple[dict[str, Any], bool, str]:
    if not raw:
        raise ModPackageError("Пустой файл бэкапа настроек мода", code="bad_format")
    encrypted = raw.startswith(MAGIC)
    if encrypted:
        plain = decrypt_v2sbak1(str(password or ""), raw)
        json_bytes = maybe_gunzip(plain)
    else:
        json_bytes = maybe_gunzip(raw)

    try:
        doc = json.loads(json_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ModPackageError(f"Повреждённый JSON в файле бэкапа: {exc}", code="bad_format") from exc
    if not isinstance(doc, dict):
        raise ModPackageError("Содержимое бэкапа должно быть JSON-объектом", code="bad_format")

    fmt = str(doc.get("format") or "").strip()
    if fmt == MOD_BACKUP_FORMAT:
        if not isinstance(doc.get("mods"), dict):
            raise ModPackageError("В файле .v2smodbak отсутствует объект mods", code="bad_format")
        return doc, encrypted, MOD_BACKUP_FORMAT

    if fmt == PROFILES_BACKUP_FORMAT:
        if not isinstance(doc.get("profiles"), list):
            raise ModPackageError("В файле .v2sprof отсутствует список profiles", code="bad_format")
        wrapped = {
            "format": PROFILES_BACKUP_FORMAT,
            "createdAtMs": doc.get("createdAtMs"),
            "sourceApp": doc.get("sourceApp") or "vless2socks",
            "mods": {
                "profiles": {
                    "format": PROFILES_BACKUP_FORMAT,
                    "profiles": doc.get("profiles") or [],
                    "tails": doc.get("tails") if isinstance(doc.get("tails"), list) else [],
                    "tails_log": doc.get("tails_log") if isinstance(doc.get("tails_log"), list) else [],
                }
            },
        }
        return wrapped, encrypted, PROFILES_BACKUP_FORMAT

    raise ModPackageError(
        f"Неподдерживаемый формат файла бэкапа: {fmt!r} (ожидается {MOD_BACKUP_FORMAT!r} или {PROFILES_BACKUP_FORMAT!r})",
        code="bad_format",
    )


def _known_node_indexes(known_nodes: Optional[list[dict[str, Any]]]) -> tuple[Optional[dict[str, dict[str, Any]]], Optional[dict[int, dict[str, Any]]]]:
    if known_nodes is None:
        return None, None
    by_sid: dict[str, dict[str, Any]] = {}
    by_port: dict[int, dict[str, Any]] = {}
    for n in known_nodes:
        if not isinstance(n, dict):
            continue
        sid = str(n.get("sid") or "").strip()
        port = _node_port(n)
        if sid:
            by_sid[sid] = n
        if port is not None:
            by_port[port] = n
    return by_sid, by_port


def _collect_chain_proxy_refs(chain: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    node_ref = str(chain.get("node") or "").strip()
    if _PROXY_SID_RE.match(node_ref):
        refs.append(node_ref)
    for hop in chain.get("hops") or []:
        if not isinstance(hop, dict):
            continue
        if hop.get("kind") == "proxy":
            ref = str(hop.get("ref") or "").strip()
            if _PROXY_SID_RE.match(ref):
                refs.append(ref)
        for list_key in ("pool", "pref", "pool_exclude"):
            vals = hop.get(list_key)
            if isinstance(vals, list):
                for item in vals:
                    s = str(item or "").strip()
                    if _PROXY_SID_RE.match(s):
                        refs.append(s)
    return list(dict.fromkeys(refs))


def _import_chains_section(
    settings: dict[str, Any],
    incoming_section: dict[str, Any],
    *,
    mode: str,
    by_sid: Optional[dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    clean = sanitize_value(incoming_section) if isinstance(incoming_section, dict) else {}
    inc_chains_doc = clean.get("chains") if isinstance(clean.get("chains"), dict) else {}
    inc_chains = [c for c in (inc_chains_doc.get("chains") or []) if isinstance(c, dict)]
    inc_sets = [s for s in (inc_chains_doc.get("sets") or []) if isinstance(s, dict)]

    existing_doc = settings.get("chains") if isinstance(settings.get("chains"), dict) else {}
    old_chains = [c for c in (existing_doc.get("chains") or []) if isinstance(c, dict)]
    old_sets = [s for s in (existing_doc.get("sets") or []) if isinstance(s, dict)]

    warnings: list[str] = []
    unbound: list[str] = []
    imported = 0
    skipped = 0
    replaced = 0

    if mode == "replace":
        replaced = len(old_chains)
        final_chains = copy.deepcopy(inc_chains)
        final_sets = copy.deepcopy(inc_sets)
        imported = len(final_chains)
        affected_chains = final_chains
        affected_sets = final_sets

        if "split_probe_targets" in clean:
            settings["split_probe_targets"] = copy.deepcopy(clean["split_probe_targets"])
        if "system_tun" in clean:
            settings["system_tun"] = copy.deepcopy(clean["system_tun"])
    else:
        final_chains = copy.deepcopy(old_chains)
        existing_cids = {str(c.get("id") or "") for c in final_chains if c.get("id")}
        affected_chains = []
        for ch in inc_chains:
            cid = str(ch.get("id") or "")
            if cid and cid in existing_cids:
                skipped += 1
                warnings.append(f"Цепочка {cid}: уже существует локально — пропущена (режим merge).")
                continue
            final_chains.append(copy.deepcopy(ch))
            if cid:
                existing_cids.add(cid)
            affected_chains.append(ch)
            imported += 1

        final_sets = copy.deepcopy(old_sets)
        existing_sids = {str(s.get("id") or "") for s in final_sets if s.get("id")}
        affected_sets = []
        for st in inc_sets:
            sid = str(st.get("id") or "")
            if sid and sid in existing_sids:
                continue
            final_sets.append(copy.deepcopy(st))
            if sid:
                existing_sids.add(sid)
            affected_sets.append(st)

        if "split_probe_targets" in clean and isinstance(clean["split_probe_targets"], list):
            cur_targets = list(settings.get("split_probe_targets") or []) if isinstance(settings.get("split_probe_targets"), list) else []
            for item in clean["split_probe_targets"]:
                if item not in cur_targets:
                    cur_targets.append(copy.deepcopy(item))
            settings["split_probe_targets"] = cur_targets

        if "system_tun" in clean and isinstance(clean["system_tun"], dict):
            cur_tun = dict(settings.get("system_tun") or {}) if isinstance(settings.get("system_tun"), dict) else {}
            for k, v in clean["system_tun"].items():
                if k not in cur_tun:
                    cur_tun[k] = copy.deepcopy(v)
            settings["system_tun"] = cur_tun

    max_num = int(existing_doc.get("counter") or 0) if mode == "merge" else 0
    try:
        max_num = max(max_num, int(inc_chains_doc.get("counter") or 0))
    except (TypeError, ValueError):
        pass
    for ch in final_chains:
        m = _CHAIN_NUM_RE.match(str(ch.get("id") or ""))
        if m:
            max_num = max(max_num, int(m.group(1)))

    new_chains_doc = dict(existing_doc) if mode == "merge" else {}
    for k, v in inc_chains_doc.items():
        if k not in ("chains", "sets", "counter", "version") and (mode == "replace" or k not in new_chains_doc):
            new_chains_doc[k] = copy.deepcopy(v)
    new_chains_doc["version"] = int(inc_chains_doc.get("version") or existing_doc.get("version") or 1)
    new_chains_doc["counter"] = max_num
    new_chains_doc["chains"] = final_chains
    if final_sets or "sets" in inc_chains_doc or "sets" in existing_doc:
        new_chains_doc["sets"] = final_sets
    settings["chains"] = new_chains_doc

    # Reconcile proxy references against known_nodes
    if by_sid is not None:
        for ch in affected_chains:
            cid = str(ch.get("id") or ch.get("name") or "chain")
            cname = str(ch.get("name") or "").strip()
            label = f"{cid} («{cname}»)" if cname and cname != cid else cid
            for ref in _collect_chain_proxy_refs(ch):
                if ref not in by_sid:
                    if ref not in unbound:
                        unbound.append(ref)
                    warnings.append(
                        f"Цепочка {label}: прокси {ref} не найден на этом хосте — цепочка сохранена, перепривяжите узел вручную."
                    )
        for st in affected_sets:
            sname = str(st.get("name") or st.get("id") or "set")
            for list_key in ("items", "proxies", "sids", "members"):
                vals = st.get(list_key)
                if not isinstance(vals, list):
                    continue
                for item in vals:
                    ref = str(item or "").strip()
                    if _PROXY_SID_RE.match(ref) and ref not in by_sid:
                        if ref not in unbound:
                            unbound.append(ref)
                        warnings.append(
                            f"Набор избранного «{sname}»: прокси {ref} не найден на этом хосте — сохранён без изменений."
                        )

    return {
        "imported": imported,
        "skipped": skipped,
        "replaced": replaced,
        "unbound_proxies": unbound,
        "warnings": warnings,
    }


def _import_apps_section(
    settings: dict[str, Any],
    incoming_section: dict[str, Any],
    *,
    mode: str,
    by_sid: Optional[dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    clean = sanitize_value(incoming_section) if isinstance(incoming_section, dict) else {}
    inc_apps_doc = clean.get("apps") if isinstance(clean.get("apps"), dict) else {}
    inc_instances = [i for i in (inc_apps_doc.get("instances") or []) if isinstance(i, dict)]

    existing_doc = settings.get("apps") if isinstance(settings.get("apps"), dict) else {}
    old_instances = [i for i in (existing_doc.get("instances") or []) if isinstance(i, dict)]

    warnings: list[str] = []
    unbound: list[str] = []
    imported = 0
    skipped = 0
    replaced = 0

    if mode == "replace":
        replaced = len(old_instances)
        final_instances = copy.deepcopy(inc_instances)
        imported = len(final_instances)
        affected_instances = final_instances
        counters = copy.deepcopy(inc_apps_doc.get("counters") or {}) if isinstance(inc_apps_doc.get("counters"), dict) else {}
        watcher = bool(inc_apps_doc.get("watcher", False))
    else:
        final_instances = copy.deepcopy(old_instances)
        existing_ids = {str(i.get("id") or "") for i in final_instances if i.get("id")}
        affected_instances = []
        for inst in inc_instances:
            iid = str(inst.get("id") or "")
            if iid and iid in existing_ids:
                skipped += 1
                warnings.append(f"Группа приложений {iid}: уже существует локально — пропущена (режим merge).")
                continue
            final_instances.append(copy.deepcopy(inst))
            if iid:
                existing_ids.add(iid)
            affected_instances.append(inst)
            imported += 1

        counters = dict(existing_doc.get("counters") or {}) if isinstance(existing_doc.get("counters"), dict) else {}
        if isinstance(inc_apps_doc.get("counters"), dict):
            for stem, val in inc_apps_doc["counters"].items():
                try:
                    v_int = int(val)
                    counters[stem] = max(int(counters.get(stem, 0)), v_int)
                except (TypeError, ValueError):
                    pass
        watcher = bool(existing_doc.get("watcher", inc_apps_doc.get("watcher", False)))

    new_apps_doc = dict(existing_doc) if mode == "merge" else {}
    for k, v in inc_apps_doc.items():
        if k not in ("version", "watcher", "counters", "instances") and (mode == "replace" or k not in new_apps_doc):
            new_apps_doc[k] = copy.deepcopy(v)
    new_apps_doc["version"] = int(inc_apps_doc.get("version") or existing_doc.get("version") or 1)
    new_apps_doc["watcher"] = watcher
    new_apps_doc["counters"] = counters
    new_apps_doc["instances"] = final_instances
    settings["apps"] = new_apps_doc

    # Reconcile proxy references in imported app instances
    if by_sid is not None:
        for inst in affected_instances:
            for app in inst.get("apps") or []:
                if not isinstance(app, dict):
                    continue
                app_title = str(app.get("name") or app.get("exe") or app.get("sys") or "App")
                app_sys = str(app.get("sys") or app_title)
                for sub in app.get("subs") or []:
                    if not isinstance(sub, dict):
                        continue
                    proto = str(sub.get("proto") or "").strip().lower()
                    if proto == "chain":
                        continue
                    for proxy_ref in sub.get("proxies") or []:
                        ref = str(proxy_ref or "").strip()
                        if ref and ref not in by_sid:
                            if ref not in unbound:
                                unbound.append(ref)
                            warnings.append(
                                f"Приложение {app_title} ({app_sys}.{proto or 'proxy'}): прокси {ref} не найден на этом хосте — правило сохранено, перепривяжите узел вручную."
                            )

    return {
        "imported": imported,
        "skipped": skipped,
        "replaced": replaced,
        "unbound_proxies": unbound,
        "warnings": warnings,
    }


def _import_profiles_section(
    app_dir: Path,
    incoming_section: dict[str, Any],
    *,
    mode: str,
    by_sid: Optional[dict[str, dict[str, Any]]],
    by_port: Optional[dict[int, dict[str, Any]]],
    pre_import_backups: list[str],
) -> dict[str, Any]:
    clean = sanitize_value(incoming_section) if isinstance(incoming_section, dict) else {}
    inc_profiles = [p for p in (_sanitize_profile_entry(item) for item in (clean.get("profiles") or [])) if p is not None]
    inc_tails = [t for t in (_sanitize_tail_entry(item) for item in (clean.get("tails") or [])) if t is not None]
    inc_tails_log = [str(line) for line in (clean.get("tails_log") or []) if isinstance(line, str) and not contains_secret_text(line)]

    store_path = app_dir / "system_profiles.json"
    if store_path.is_file():
        pre_path = app_dir / "system_profiles.pre_import.json"
        shutil.copy2(store_path, pre_path)
        pre_import_backups.append(str(pre_path))
        existing = _read_json_dict_optional(store_path)
    else:
        existing = {"version": 1, "next_id": 1, "profiles": [], "retired": []}

    old_profiles = [p for p in (existing.get("profiles") or []) if isinstance(p, dict)]
    old_retired = [r for r in (existing.get("retired") or []) if isinstance(r, dict)]

    warnings: list[str] = []
    if mode == "replace":
        seen_ids: set[int] = set()
        used_logicals: set[int] = set()
        final_profiles: list[dict[str, Any]] = []
        skipped = 0
        for p in inc_profiles:
            pid = p["id"]
            if pid in seen_ids:
                skipped += 1
                warnings.append(f"Profile-{pid}: дубликат id в файле бэкапа пропущен.")
                continue
            seen_ids.add(pid)
            if p["logical"] in used_logicals:
                new_logical = max(used_logicals, default=0) + 1
                warnings.append(f"Profile-{pid}: логический номер {{{p['logical']}}} уже занят — назначен {{{new_logical}}}.")
                p["logical"] = new_logical
            used_logicals.add(p["logical"])
            final_profiles.append(p)

        final_retired: list[dict[str, Any]] = []
        seen_retired: set[int] = set()
        for t in inc_tails:
            if t["id"] in seen_ids or t["id"] in seen_retired:
                continue
            seen_retired.add(t["id"])
            final_retired.append(t)

        all_ids = [p["id"] for p in final_profiles] + [r["id"] for r in final_retired]
        new_store = {
            "version": int(existing.get("version") or 1),
            "next_id": max(all_ids, default=0) + 1,
            "profiles": final_profiles,
            "retired": final_retired,
        }
        affected = final_profiles
        imported = len(final_profiles)
        replaced = len(old_profiles)
    else:
        final_profiles = copy.deepcopy(old_profiles)
        final_retired = copy.deepcopy(old_retired)
        existing_ids = {int(p["id"]) for p in final_profiles if p.get("id") is not None}
        locked_ids = {int(r["id"]) for r in final_retired if r.get("id") is not None}
        used_logicals = {int(p.get("logical") or p["id"]) for p in final_profiles if p.get("id") is not None}
        affected = []
        skipped = 0
        for p in inc_profiles:
            pid = p["id"]
            if pid in existing_ids:
                skipped += 1
                warnings.append(f"Profile-{pid}: уже существует локально — пропущен (режим merge).")
                continue
            if pid in locked_ids:
                skipped += 1
                warnings.append(f"Profile-{pid}: номер заблокирован хвостами удалённого профиля — пропущен.")
                continue
            if p["logical"] in used_logicals:
                new_logical = max(used_logicals, default=0) + 1
                warnings.append(f"Profile-{pid}: логический номер {{{p['logical']}}} уже занят — назначен {{{new_logical}}}.")
                p["logical"] = new_logical
            existing_ids.add(pid)
            used_logicals.add(p["logical"])
            final_profiles.append(p)
            affected.append(p)

        for t in inc_tails:
            tid = t["id"]
            if tid in existing_ids or tid in locked_ids:
                continue
            locked_ids.add(tid)
            final_retired.append(t)

        all_ids = [int(p["id"]) for p in final_profiles if p.get("id") is not None] + [
            int(r["id"]) for r in final_retired if r.get("id") is not None
        ]
        new_store = {
            "version": int(existing.get("version") or 1),
            "next_id": max(int(existing.get("next_id") or 1), max(all_ids, default=0) + 1),
            "profiles": final_profiles,
            "retired": final_retired,
        }
        imported = len(affected)
        replaced = 0

    _atomic_write_json(store_path, new_store)

    # Restore profile_tails.log if present in backup
    if inc_tails_log:
        log_path = app_dir / "logs" / "profile_tails.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if mode == "replace" or not log_path.is_file():
            _atomic_write_bytes(log_path, ("\n".join(inc_tails_log) + "\n").encode("utf-8"))
        else:
            existing_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            existing_set = set(existing_lines)
            merged_lines = existing_lines + [ln for ln in inc_tails_log if ln not in existing_set]
            _atomic_write_bytes(log_path, ("\n".join(merged_lines) + "\n").encode("utf-8"))

    # Reconcile proxy refs against known_nodes
    unbound: list[int] = []
    if by_sid is not None and by_port is not None:
        for p in affected:
            pid = int(p["id"])
            p_port = p.get("pinned_port")
            p_sid = str(p.get("pinned_sid") or "").strip()
            if p_port is None and not p_sid:
                continue
            matched = False
            if p_sid and p_port is not None:
                n_sid = by_sid.get(p_sid)
                n_port = by_port.get(int(p_port))
                if (n_sid is not None and _node_port(n_sid) == int(p_port)) or (
                    n_port is not None and str(n_port.get("sid") or "").strip() == p_sid
                ):
                    matched = True
                elif n_sid is not None:
                    warnings.append(
                        f"Profile-{pid}: узел {p_sid} найден на этом хосте на другом порту (:{_node_port(n_sid)} вместо :{p_port}) — профиль сохранён, проверьте привязку."
                    )
                elif n_port is not None:
                    other_sid = str(n_port.get("sid") or "без sid")
                    warnings.append(
                        f"Profile-{pid}: порт :{p_port} занят другим узлом ({other_sid} вместо {p_sid}) — профиль сохранён, перепривяжите прокси."
                    )
                else:
                    warnings.append(
                        f"Profile-{pid}: закреплённый прокси {p_sid} (:{p_port}) не найден на этом хосте — профиль сохранён, перепривяжите прокси вручную."
                    )
            elif p_sid:
                if p_sid in by_sid:
                    matched = True
                else:
                    warnings.append(
                        f"Profile-{pid}: закреплённый прокси {p_sid} не найден на этом хосте — профиль сохранён, перепривяжите прокси вручную."
                    )
            else:
                if int(p_port) in by_port:
                    matched = True
                else:
                    warnings.append(
                        f"Profile-{pid}: узел на порту :{p_port} не найден на этом хосте — профиль сохранён, перепривяжите прокси вручную."
                    )
            if not matched and pid not in unbound:
                unbound.append(pid)
        unbound.sort()

    return {
        "imported": imported,
        "skipped": skipped,
        "replaced": replaced,
        "unbound_proxies": unbound,
        "warnings": warnings,
    }


def import_mod_settings(
    backup_path_or_bytes: Union[Path, str, bytes, bytearray],
    app_dir: Union[Path, str],
    *,
    mod_id: str = "all",
    mode: str = "merge",
    password: str = "",
    known_nodes: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Import a portable ``.v2smodbak`` or ``.v2sprof`` backup into ``app_dir``.

    - Auto-detects plain JSON vs ``V2SBAK1`` encrypted containers and ``.v2smodbak`` vs ``.v2sprof``.
    - Creates automatic ``*.pre_import.json`` safety copies before modifying existing files.
    - Supports ``merge`` (default) and ``replace`` modes.
    - Reconciles missing proxy/node references cleanly (``unbound_proxies`` + Russian warnings).
    """
    target_mod = _require_mod_or_all(mod_id)
    norm_mode = str(mode or "merge").strip().lower()
    if norm_mode not in ("merge", "replace"):
        raise ModPackageError(
            f"Неизвестный режим импорта: {mode!r} (ожидается merge или replace)",
            code="bad_args",
        )

    if isinstance(backup_path_or_bytes, (bytes, bytearray)):
        raw = bytes(backup_path_or_bytes)
    else:
        p = Path(backup_path_or_bytes)
        if not p.is_file():
            raise ModPackageError(f"Файл бэкапа не найден: {p}", code="not_found")
        raw = p.read_bytes()

    doc, encrypted, detected_format = _decode_backup_container(raw, password=password)
    mods_in_backup = doc.get("mods") or {}
    available_mods = [m for m in SUPPORTED_MODS if m in mods_in_backup]

    if target_mod == "all":
        to_apply = available_mods
    else:
        if target_mod not in mods_in_backup:
            raise ModPackageError(
                f"В файле бэкапа отсутствуют данные для мода {target_mod!r} (доступны: {', '.join(available_mods) or 'нет'})",
                code="bad_format",
            )
        to_apply = [target_mod]

    if not to_apply:
        raise ModPackageError("Файл бэкапа не содержит данных ни одного мода", code="bad_format")

    root = Path(app_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    target_app = detect_host_app(root)
    source_app = str(doc.get("sourceApp") or "vless2socks")

    effective_nodes = known_nodes if known_nodes is not None else _load_known_nodes_from_instances(root)
    by_sid, by_port = _known_node_indexes(effective_nodes)

    pre_import_backups: list[str] = []
    details: dict[str, dict[str, Any]] = {}
    all_warnings: list[str] = []
    all_unbound: list[Any] = []

    # Handle settings.json-backed mods (chains, apps) in a single atomic save with pre_import copy
    settings_mods = [m for m in to_apply if m in ("chains", "apps")]
    if settings_mods:
        settings_path = root / "settings.json"
        if settings_path.is_file():
            pre_settings = root / "settings.pre_import.json"
            shutil.copy2(settings_path, pre_settings)
            pre_import_backups.append(str(pre_settings))
            settings_doc = _read_json_dict_optional(settings_path)
        else:
            settings_doc = {}

        if "chains" in settings_mods:
            d_chains = _import_chains_section(settings_doc, mods_in_backup["chains"], mode=norm_mode, by_sid=by_sid)
            details["chains"] = d_chains
            all_warnings.extend(d_chains["warnings"])
            for u in d_chains["unbound_proxies"]:
                if u not in all_unbound:
                    all_unbound.append(u)

        if "apps" in settings_mods:
            d_apps = _import_apps_section(settings_doc, mods_in_backup["apps"], mode=norm_mode, by_sid=by_sid)
            details["apps"] = d_apps
            all_warnings.extend(d_apps["warnings"])
            for u in d_apps["unbound_proxies"]:
                if u not in all_unbound:
                    all_unbound.append(u)

        _atomic_write_json(settings_path, settings_doc)

    # Handle profiles mod (system_profiles.json + logs/profile_tails.log)
    if "profiles" in to_apply:
        d_prof = _import_profiles_section(
            root,
            mods_in_backup["profiles"],
            mode=norm_mode,
            by_sid=by_sid,
            by_port=by_port,
            pre_import_backups=pre_import_backups,
        )
        details["profiles"] = d_prof
        all_warnings.extend(d_prof["warnings"])
        for u in d_prof["unbound_proxies"]:
            if u not in all_unbound:
                all_unbound.append(u)

    total_imported = sum(int(d.get("imported") or 0) for d in details.values())
    total_skipped = sum(int(d.get("skipped") or 0) for d in details.values())
    total_replaced = sum(int(d.get("replaced") or 0) for d in details.values())

    return {
        "ok": True,
        "format": detected_format,
        "source_app": source_app,
        "target_app": target_app,
        "mode": norm_mode,
        "encrypted": encrypted,
        "applied_mods": to_apply,
        "imported": total_imported,
        "skipped": total_skipped,
        "replaced": total_replaced,
        "unbound_proxies": all_unbound,
        "warnings": all_warnings,
        "pre_import_backups": pre_import_backups,
        "details": details,
    }
