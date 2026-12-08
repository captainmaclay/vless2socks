"""Bidirectional portable profiles backup (.v2sprof) for vless2socks <-> vless2socksLite.

Container format (.v2sprof):
- Encrypted (when password != ""):
    V2SBAK1 (7B AAD) || salt (16B) || nonce (12B) || AES-256-GCM(gzip(UTF-8 JSON) || 16B tag)
    Key derivation: PBKDF2-HMAC-SHA256(password, salt, 200_000 iterations, 32 bytes)
- Plain (when password == ""):
    UTF-8 JSON
- Auto-detected on import by checking the ``b"V2SBAK1"`` magic header.

Payload schema:
    {
      "format": "v2s-profiles-backup-v1",
      "createdAtMs": <int>,
      "sourceApp": "vless2socks" | "vless2socksLite",
      "profiles": [...],
      "tails": [...],
      "meta": {"count": N, "retiredCount": M, "schemaVersion": 1}
    }

Zero-Export Guarantee:
    All exported profiles and tails are recursively sanitized before serialization.
    Proxy URLs (vless://, amneziawg://, wireguard://, ...), keys (pk, peer_pk, PrivateKey,
    PresharedKey, pbk=), tokens, secrets, and passwords are NEVER exported.
"""

from __future__ import annotations

import base64
import copy
import datetime
import gzip
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

__all__ = [
    "FORMAT_ID",
    "BACKUP_EXT",
    "MAGIC",
    "SALT_LEN",
    "NONCE_LEN",
    "KEY_LEN",
    "TAG_LEN",
    "ITERATIONS",
    "PRE_IMPORT_FILENAME",
    "ProfilesBackupError",
    "detect_source_app",
    "sanitize_value",
    "sanitize_profile",
    "sanitize_tail",
    "contains_secret_text",
    "encrypt_v2sbak1",
    "decrypt_v2sbak1",
    "maybe_gunzip",
    "build_backup_payload",
    "encode_backup_bytes",
    "decode_backup_bytes",
    "export_profiles_data",
    "export_profiles",
    "reconcile_proxy_refs",
    "merge_profiles_store",
    "import_profiles_data",
    "import_profiles",
]

FORMAT_ID: str = "v2s-profiles-backup-v1"
BACKUP_EXT: str = ".v2sprof"
PRE_IMPORT_FILENAME: str = "system_profiles.pre_import.json"

MAGIC: bytes = b"V2SBAK1"
SALT_LEN: int = 16
NONCE_LEN: int = 12
KEY_LEN: int = 32
TAG_LEN: int = 16
ITERATIONS: int = 200_000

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
        "node",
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

_KNOWN_STRING_PROFILE_KEYS: frozenset[str] = frozenset(
    {"name", "pinned_sid", "email", "email_manual", "manual_ip"}
)


class ProfilesBackupError(ValueError):
    """Error during portable profiles backup export or import."""

    def __init__(self, message: str, code: str = "backup_error") -> None:
        super().__init__(message)
        self.code = code
        self.detail = message


def detect_source_app(explicit: Optional[str] = None) -> str:
    """Detect whether the current host is ``vless2socks`` or ``vless2socksLite``."""
    if explicit:
        s = str(explicit).strip()
        if s.lower() == "vless2sockslite":
            return "vless2socksLite"
        if s.lower() == "vless2socks":
            return "vless2socks"
        return s
    try:
        import host_api  # type: ignore[import-not-found]

        name = str(getattr(host_api, "HOST_NAME", "") or "").strip()
        if name:
            return name
    except Exception:
        pass
    try:
        from vless2socks import ipc_server as _ipc  # type: ignore[import-not-found]

        if str(getattr(_ipc, "IPC_PORT_VAR", "")).startswith("V2SLITE_") or getattr(_ipc, "DEFAULT_IPC_PORT", 10199) == 10299:
            return "vless2socksLite"
    except Exception:
        pass
    if os.environ.get("V2SLITE_IPC_PORT"):
        return "vless2socksLite"
    return "vless2socks"


def _is_forbidden_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if low in _FORBIDDEN_EXACT_KEYS:
        return True
    return any(sub in low for sub in _FORBIDDEN_KEY_SUBSTRINGS)


def contains_secret_text(text: str) -> bool:
    """Return True if ``text`` matches any forbidden proxy URL, key, or token pattern."""
    return bool(_SECRET_VALUE_RE.search(str(text or "")))


def sanitize_value(value: Any, *, key_hint: str = "") -> Any:
    """Recursively strip forbidden keys and secret-bearing string values."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if _is_forbidden_key(ks):
                continue
            sv = sanitize_value(v, key_hint=ks)
            if isinstance(v, str) and contains_secret_text(v):
                if ks in _KNOWN_STRING_PROFILE_KEYS:
                    cleaned[ks] = ""
                continue
            cleaned[ks] = sv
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


def sanitize_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Sanitize one SystemProfile dict for Zero-Export portability."""
    if not isinstance(profile, dict):
        raise ProfilesBackupError("Элемент профиля должен быть JSON-объектом", code="bad_payload")
    raw = sanitize_value(profile)
    try:
        pid = int(raw["id"])
        if pid < 1:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ProfilesBackupError("У профиля отсутствует корректный числовой id", code="bad_payload") from None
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

    dnd_pos = raw.get("dnd_pos")
    if dnd_pos is not None:
        try:
            dnd_pos = float(dnd_pos)
        except (TypeError, ValueError):
            dnd_pos = None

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
    if dnd_pos is not None:
        cleaned["dnd_pos"] = dnd_pos
    for extra_k, extra_v in raw.items():
        if extra_k not in cleaned and not extra_k.startswith("_"):
            cleaned[extra_k] = extra_v
    return cleaned


def sanitize_tail(entry: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Sanitize one retired/tail entry from ``system_profiles.json['retired']``."""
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
    out: dict[str, Any] = {
        "id": pid,
        "state": state,
        "tails": tails_clean,
    }
    for ts_key in ("deleted_at", "checked_at"):
        if raw.get(ts_key) is not None:
            try:
                out[ts_key] = int(raw[ts_key])
            except (TypeError, ValueError):
                pass
    return out


# ── V2SBAK1 crypto (PBKDF2-HMAC-SHA256 200k + AES-256-GCM, AAD = b"V2SBAK1") ──

def _derive_key(password: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    if not isinstance(password, str) or not password:
        raise ProfilesBackupError("Пароль не может быть пустым", code="password_required")
    if len(salt) != SALT_LEN:
        raise ProfilesBackupError("Некорректная длина salt", code="decrypt_failed")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations), dklen=KEY_LEN)


def _get_aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM
    except ImportError as exc:
        raise ProfilesBackupError(
            "Для шифрования V2SBAK1 требуется пакет cryptography", code="crypto_unavailable"
        ) from exc


def encrypt_v2sbak1(password: str, plain: bytes, iterations: int = ITERATIONS) -> bytes:
    """Encrypt bytes into the V2SBAK1 container format."""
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
        raise ProfilesBackupError("Некорректный или повреждённый заголовок V2SBAK1", code="decrypt_failed")
    if not password:
        raise ProfilesBackupError("Требуется пароль для расшифровки бэкапа профилей", code="password_required")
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
        raise ProfilesBackupError("Неверный пароль или повреждённый файл бэкапа", code="decrypt_failed") from exc


def maybe_gunzip(data: bytes) -> bytes:
    """Decompress gzipped payload if gzip magic bytes are present, else return as-is."""
    raw = bytes(data)
    if len(raw) >= 2 and raw[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(raw)
        except OSError as exc:
            raise ProfilesBackupError(f"Повреждённый gzip-контейнер бэкапа: {exc}", code="bad_payload") from exc
    return raw


# ── Payload build / encode / decode ──

def build_backup_payload(
    store_data: dict[str, Any],
    *,
    source_app: Optional[str] = None,
    created_at_ms: Optional[int] = None,
) -> dict[str, Any]:
    """Build a sanitized ``v2s-profiles-backup-v1`` payload dict from a store dict."""
    if not isinstance(store_data, dict):
        raise ProfilesBackupError("Хранилище профилей должно быть JSON-объектом", code="bad_store")
    raw_profiles = store_data.get("profiles") or []
    if not isinstance(raw_profiles, list):
        raise ProfilesBackupError("Поле profiles должно быть списком", code="bad_store")
    raw_retired = store_data.get("retired") or []
    if not isinstance(raw_retired, list):
        raw_retired = []

    profiles = [sanitize_profile(p) for p in raw_profiles if isinstance(p, dict)]
    tails = [t for t in (sanitize_tail(r) for r in raw_retired) if t is not None]
    app_name = detect_source_app(source_app)
    ts_ms = int(created_at_ms if created_at_ms is not None else time.time() * 1000)

    payload: dict[str, Any] = {
        "format": FORMAT_ID,
        "createdAtMs": ts_ms,
        "sourceApp": app_name,
        "profiles": profiles,
        "tails": tails,
        "meta": {
            "count": len(profiles),
            "retiredCount": len(tails),
            "schemaVersion": 1,
        },
    }
    return payload


def encode_backup_bytes(payload: dict[str, Any], password: str = "") -> tuple[bytes, bool]:
    """Serialize payload to ``.v2sprof`` bytes (encrypted V2SBAK1+gzip if password else plain JSON)."""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if contains_secret_text(serialized):
        raise ProfilesBackupError("Сработала защита Zero-Export: в бэкапе обнаружены секреты", code="secret_detected")
    pwd = str(password or "")
    if pwd:
        compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(compact, compresslevel=6, mtime=0)
        return encrypt_v2sbak1(pwd, gz), True
    return serialized.encode("utf-8"), False


def decode_backup_bytes(raw: bytes, password: str = "") -> tuple[dict[str, Any], bool]:
    """Auto-detect encrypted V2SBAK1 vs plain UTF-8 JSON ``.v2sprof`` and validate schema."""
    if not isinstance(raw, (bytes, bytearray, memoryview)) or not raw:
        raise ProfilesBackupError("Пустой файл бэкапа .v2sprof", code="bad_payload")
    blob = bytes(raw)
    encrypted = blob.startswith(MAGIC)
    if encrypted:
        plain = decrypt_v2sbak1(str(password or ""), blob)
        json_bytes = maybe_gunzip(plain)
    else:
        json_bytes = maybe_gunzip(blob)
    try:
        payload = json.loads(json_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProfilesBackupError(f"Некорректный JSON в файле бэкапа: {exc}", code="bad_payload") from exc
    if not isinstance(payload, dict):
        raise ProfilesBackupError("Содержимое .v2sprof должно быть JSON-объектом", code="bad_payload")
    fmt = payload.get("format")
    if fmt != FORMAT_ID:
        raise ProfilesBackupError(
            f"Неподдерживаемый формат бэкапа: {fmt!r} (ожидается {FORMAT_ID!r})",
            code="bad_format",
        )
    if not isinstance(payload.get("profiles"), list):
        raise ProfilesBackupError("В файле бэкапа отсутствует список profiles", code="bad_payload")
    return payload, encrypted


def _make_filename(source_app: str, created_at_ms: int) -> str:
    dt = datetime.datetime.fromtimestamp(created_at_ms / 1000.0)
    prefix = "vless2socksLite" if source_app == "vless2socksLite" else "vless2socks"
    return f"{prefix}-profiles-{dt.strftime('%Y%m%d-%H%M')}{BACKUP_EXT}"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _default_store_path() -> Path:
    try:
        import system_profiles as sp  # type: ignore[import-not-found]

        return Path(sp.STORE_FILE)
    except Exception:
        return Path.cwd() / "system_profiles.json"


def _load_store_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "next_id": 1, "profiles": [], "retired": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ProfilesBackupError(f"Не удалось прочитать {path.name}: {exc}", code="readonly") from exc
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), list):
        raise ProfilesBackupError(f"Повреждённый файл {path.name}", code="bad_store")
    data.setdefault("version", 1)
    data.setdefault("next_id", max((int(p["id"]) for p in data["profiles"]), default=0) + 1)
    data.setdefault("retired", [])
    return data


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


def reconcile_proxy_refs(
    profiles: list[dict[str, Any]],
    nodes: Optional[list[dict[str, Any]]],
) -> tuple[list[int], list[str]]:
    """Verify each profile's pinned proxy sid/port against target host's known nodes.

    Never drops or crashes on missing proxies: keeps the profile intact and returns
    ``(unbound_profile_ids, warnings)``.
    """
    warnings: list[str] = []
    unbound: list[int] = []
    if nodes is None:
        if any(p.get("pinned_port") is not None or (p.get("pinned_sid") or "").strip() for p in profiles):
            warnings.append(
                "Список узлов целевого хоста недоступен: привязки прокси профилей сохранены без проверки."
            )
        return unbound, warnings

    by_sid: dict[str, dict[str, Any]] = {}
    by_port: dict[int, dict[str, Any]] = {}
    for n in nodes:
        if not isinstance(n, dict):
            continue
        sid = str(n.get("sid") or "").strip()
        port = _node_port(n)
        if sid:
            by_sid[sid] = n
        if port is not None:
            by_port[port] = n

    for p in profiles:
        pid = int(p["id"])
        p_port = p.get("pinned_port")
        p_sid = str(p.get("pinned_sid") or "").strip()
        if p_port is None and not p_sid:
            continue

        matched = False
        if p_sid and p_port is not None:
            n_sid = by_sid.get(p_sid)
            n_port = by_port.get(int(p_port))
            if n_sid is not None and _node_port(n_sid) == int(p_port):
                matched = True
            elif n_port is not None and str(n_port.get("sid") or "").strip() == p_sid:
                matched = True
            elif n_sid is not None:
                warnings.append(
                    f"Profile-{pid}: узел {p_sid} найден на целевом хосте на другом порту "
                    f"(:{_node_port(n_sid)} вместо :{p_port}) — профиль сохранён, проверьте привязку."
                )
            elif n_port is not None:
                other_sid = str(n_port.get("sid") or "без sid")
                warnings.append(
                    f"Profile-{pid}: порт :{p_port} на целевом хосте занят другим узлом ({other_sid} вместо {p_sid}) "
                    f"— профиль сохранён, перепривяжите прокси."
                )
            else:
                warnings.append(
                    f"Profile-{pid}: закреплённый прокси {p_sid} (:{p_port}) не найден на целевом хосте "
                    f"— профиль сохранён, перепривяжите прокси вручную."
                )
        elif p_sid:
            if p_sid in by_sid:
                matched = True
            else:
                warnings.append(
                    f"Profile-{pid}: закреплённый прокси {p_sid} не найден на целевом хосте "
                    f"— профиль сохранён, перепривяжите прокси вручную."
                )
        else:
            if int(p_port) in by_port:
                matched = True
            else:
                warnings.append(
                    f"Profile-{pid}: узел на порту :{p_port} не найден на целевом хосте "
                    f"— профиль сохранён, перепривяжите прокси вручную."
                )

        if not matched and pid not in unbound:
            unbound.append(pid)

    unbound.sort()
    return unbound, warnings


def merge_profiles_store(
    existing: dict[str, Any],
    incoming_profiles: list[dict[str, Any]],
    incoming_tails: list[dict[str, Any]],
    *,
    mode: str = "merge",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply ``merge`` or ``replace`` onto a copy of ``existing`` store data.

    Returns ``(new_store_data, stats)`` where stats has ``imported``, ``skipped``,
    ``replaced``, ``affected_profiles``, and ``warnings``.
    """
    norm_mode = str(mode or "merge").strip().lower()
    if norm_mode not in ("merge", "replace"):
        raise ProfilesBackupError(f"Неизвестный режим импорта: {mode!r} (ожидается merge или replace)", code="bad_args")

    old_profiles = list(existing.get("profiles") or [])
    old_retired = list(existing.get("retired") or [])
    warnings: list[str] = []

    if norm_mode == "replace":
        seen_ids: set[int] = set()
        used_logicals: set[int] = set()
        final_profiles: list[dict[str, Any]] = []
        skipped = 0
        for raw_p in incoming_profiles:
            p = sanitize_profile(raw_p)
            pid = p["id"]
            if pid in seen_ids:
                skipped += 1
                warnings.append(f"Profile-{pid}: дубликат id в файле бэкапа пропущен.")
                continue
            seen_ids.add(pid)
            if p["logical"] in used_logicals:
                new_logical = max(used_logicals, default=0) + 1
                warnings.append(f"Profile-{pid}: номер {{{p['logical']}}} уже занят — назначен {{{new_logical}}}.")
                p["logical"] = new_logical
            used_logicals.add(p["logical"])
            final_profiles.append(p)

        final_retired: list[dict[str, Any]] = []
        seen_retired: set[int] = set()
        for raw_t in incoming_tails:
            t = sanitize_tail(raw_t)
            if t is None or t["id"] in seen_ids or t["id"] in seen_retired:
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
        return new_store, {
            "imported": len(final_profiles),
            "skipped": skipped,
            "replaced": len(old_profiles),
            "affected_profiles": final_profiles,
            "warnings": warnings,
        }

    # merge mode
    result_profiles = copy.deepcopy(old_profiles)
    result_retired = copy.deepcopy(old_retired)
    existing_ids = {int(p["id"]) for p in result_profiles}
    locked_ids = {int(r["id"]) for r in result_retired if isinstance(r, dict) and "id" in r}
    used_logicals = {int(p.get("logical") or p["id"]) for p in result_profiles}
    imported_list: list[dict[str, Any]] = []
    skipped = 0

    for raw_p in incoming_profiles:
        p = sanitize_profile(raw_p)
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
            warnings.append(
                f"Profile-{pid}: логический номер {{{p['logical']}}} уже занят локально — назначен {{{new_logical}}}."
            )
            p["logical"] = new_logical
        existing_ids.add(pid)
        used_logicals.add(p["logical"])
        result_profiles.append(p)
        imported_list.append(p)

    for raw_t in incoming_tails:
        t = sanitize_tail(raw_t)
        if t is None:
            continue
        tid = t["id"]
        if tid in existing_ids or tid in locked_ids:
            continue
        locked_ids.add(tid)
        result_retired.append(t)

    all_ids = [int(p["id"]) for p in result_profiles] + [int(r["id"]) for r in result_retired if "id" in r]
    new_store = {
        "version": int(existing.get("version") or 1),
        "next_id": max(int(existing.get("next_id") or 1), max(all_ids, default=0) + 1),
        "profiles": result_profiles,
        "retired": result_retired,
    }
    return new_store, {
        "imported": len(imported_list),
        "skipped": skipped,
        "replaced": 0,
        "affected_profiles": imported_list,
        "warnings": warnings,
    }


def export_profiles_data(
    store_data: dict[str, Any],
    *,
    password: str = "",
    source_app: Optional[str] = None,
    created_at_ms: Optional[int] = None,
) -> dict[str, Any]:
    """Export an in-memory store dict to a base64-encoded ``.v2sprof`` response dict."""
    payload = build_backup_payload(store_data, source_app=source_app, created_at_ms=created_at_ms)
    raw_bytes, encrypted = encode_backup_bytes(payload, password=password)
    filename = _make_filename(payload["sourceApp"], payload["createdAtMs"])
    return {
        "ok": True,
        "filename": filename,
        "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
        "encrypted": encrypted,
        "profiles_count": payload["meta"]["count"],
        "source_app": payload["sourceApp"],
    }


def export_profiles(
    *,
    password: str = "",
    store_path: Optional[Path] = None,
    source_app: Optional[str] = None,
    created_at_ms: Optional[int] = None,
) -> dict[str, Any]:
    """Load ``system_profiles.json`` from disk and export as ``.v2sprof`` response dict."""
    path = Path(store_path) if store_path is not None else _default_store_path()
    data = _load_store_file(path)
    return export_profiles_data(
        data,
        password=password,
        source_app=source_app,
        created_at_ms=created_at_ms,
    )


def import_profiles_data(
    existing_store: dict[str, Any],
    data_b64: str,
    *,
    password: str = "",
    mode: str = "merge",
    nodes: Optional[list[dict[str, Any]]] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decode ``data_b64`` (.v2sprof), merge/replace into ``existing_store``, and reconcile proxy refs.

    Returns ``(new_store, result_dict)``.
    """
    b64_clean = "".join(str(data_b64 or "").split())
    if not b64_clean:
        raise ProfilesBackupError("Не переданы данные бэкапа (data_b64)", code="bad_args")
    try:
        raw_bytes = base64.b64decode(b64_clean, validate=True)
    except Exception as exc:
        raise ProfilesBackupError(f"Некорректный base64 в data_b64: {exc}", code="bad_args") from exc

    payload, encrypted = decode_backup_bytes(raw_bytes, password=password)
    incoming_profiles = payload.get("profiles") or []
    incoming_tails = payload.get("tails") if isinstance(payload.get("tails"), list) else []

    new_store, stats = merge_profiles_store(
        existing_store,
        incoming_profiles,
        incoming_tails,
        mode=mode,
    )
    unbound, proxy_warnings = reconcile_proxy_refs(stats["affected_profiles"], nodes)
    warnings = list(stats["warnings"]) + proxy_warnings

    result = {
        "ok": True,
        "imported": stats["imported"],
        "skipped": stats["skipped"],
        "replaced": stats["replaced"],
        "unbound_proxies": unbound,
        "warnings": warnings,
        "encrypted": encrypted,
        "source_app": str(payload.get("sourceApp") or ""),
    }
    return new_store, result


def import_profiles(
    data_b64: str,
    *,
    password: str = "",
    mode: str = "merge",
    store_path: Optional[Path] = None,
    nodes: Optional[list[dict[str, Any]]] = None,
    save_fn: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Import ``.v2sprof`` into ``system_profiles.json`` with automatic pre-import safety backup."""
    path = Path(store_path) if store_path is not None else _default_store_path()
    existing = _load_store_file(path)
    new_store, result = import_profiles_data(
        existing,
        data_b64,
        password=password,
        mode=mode,
        nodes=nodes,
    )

    pre_import_path = path.with_name(PRE_IMPORT_FILENAME)
    _atomic_write_json(pre_import_path, existing)

    if save_fn is not None:
        save_fn(new_store)
    else:
        _atomic_write_json(path, new_store)

    result["pre_import_backup"] = str(pre_import_path)
    return result
