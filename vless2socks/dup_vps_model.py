"""Packet duplication through the user's VPS (engarde-like + WireGuard) for the exit node of an On-Bridge chain.

    node xray: primary outbound --dialerProxy--> "dup-wg" (wireguard, endpoint 127.0.0.1:51999)
    udp_dup 127.0.0.1:51999 --> socks5 127.0.0.1:<system_tun_port> (main node)   --> VPS engarde-server --> wg0 --> NAT
                            \\-> socks5 127.0.0.1:<chain bridge_port> (bridge-in) -/

Every WireGuard datagram goes over both paths at once; the replies are deduplicated by udp_dup; one dead path costs
no packet. The settings live in dup_vps.json next to settings.json (keys inside: never committed, .gitignore).

Public API (pure, no network):
    path() / load(path=None) / save(cfg, path=None) / sanitize(raw) / default_settings()
    gen_keys(cfg, *, psk=True, force=False) -> cfg with WireGuard keys; keypair() / public_key(priv)
    enabled_for(chain_or_id, cfg=None) -> bool
    bridge_extra_dests(chain, cfg=None) -> [(host, port)]   (the format of chains_watcher bridge_dests items)
    wireguard_outbound(cfg) -> xray outbound "dup-wg"
    chain_for_bridge_port(port, cfg=None, chains=None) -> chain dict | None
    apply_to_xray(data, bridge_via, cfg=None, chains=None) -> xray config (changed copy, or `data` itself)
    udp_dup_argv(chain, cfg=None, main_port=None) -> CLI args of `python -m vless2socks.udp_dup`
    server_wg_conf(cfg) / engarde_server_yml(cfg) -> text for the VPS (deploy/vps_engarde)
"""

from __future__ import annotations

import base64
import copy
import ipaddress
import json
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

FILE_NAME = "dup_vps.json"
WG_TAG = "dup-wg"
BRIDGE_HOP_TAG = "bridge-hop"            # vless2socks.bridge.OUTBOUND_TAG (not imported: keep this module light)
DEFAULT_LISTEN = "127.0.0.1:51999"       # udp_dup.DEFAULT_LISTEN
DEFAULT_ENGARDE_PORT = 59401
DEFAULT_WG_PORT = 51820
DEFAULT_CLIENT_ADDRESS = "10.77.0.2/32"
DEFAULT_SERVER_ADDRESS = "10.77.0.1/24"
DEFAULT_MTU = 1280                       # WG inside UDP-over-SOCKS inside VLESS/...: leave room for the headers
DEFAULT_KEEPALIVE = 25

_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")
_KEY_FIELDS = ("client_private_key", "client_public_key", "server_private_key", "server_public_key",
               "preshared_key")


def default_settings() -> dict:
    return {"enabled": False, "vps_host": "", "engarde_port": DEFAULT_ENGARDE_PORT, "wg_port": DEFAULT_WG_PORT,
            "listen": DEFAULT_LISTEN, "client_private_key": "", "client_public_key": "",
            "server_private_key": "", "server_public_key": "", "preshared_key": "",
            "client_address": DEFAULT_CLIENT_ADDRESS, "server_address": DEFAULT_SERVER_ADDRESS,
            "mtu": DEFAULT_MTU, "keepalive": DEFAULT_KEEPALIVE, "chains": []}


# ── sanitizing ─────────────────────────────────────────────────────────────────────────────────────────────────
def _host(value: Any) -> str:
    text = str(value or "").strip().strip("[]").lower().rstrip(".")
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    try:
        text = text.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return text if _HOST_RE.match(text) else ""


def _port(value: Any, default: int) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def _int_in(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return num if lo <= num <= hi else default


def _key(value: Any) -> str:
    """A WireGuard key: base64 of 32 bytes; anything else -> ""."""
    text = str(value or "").strip()
    try:
        raw = base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        return ""
    return text if len(raw) == 32 else ""


def _iface(value: Any, default: str) -> str:
    try:
        return str(ipaddress.ip_interface(str(value or "").strip()))
    except ValueError:
        return default


def _listen(value: Any) -> str:
    """host:port of udp_dup - loopback only (WireGuard of xray sends there; never open it to the LAN)."""
    text = str(value or "").strip()
    host, _, port = text.rpartition(":")
    host = host.strip("[]")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return DEFAULT_LISTEN
    p = _port(port, 0)
    if not ip.is_loopback or not p:
        return DEFAULT_LISTEN
    return f"[{ip}]:{p}" if ip.version == 6 else f"{ip}:{p}"


def _chain_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    out: list[str] = []
    for item in value if isinstance(value, (list, tuple)) else []:
        cid = str(item or "").strip()
        if cid and cid not in out:
            out.append(cid)
    return out


def sanitize(raw: Any) -> dict:
    """Any input -> a complete, valid settings dict (bad values fall back to the defaults, unknown keys dropped).
    Enabled needs a VPS host, the client private + server public key and a chain: otherwise it is stored off."""
    src = raw if isinstance(raw, dict) else {}
    out = default_settings()
    out["vps_host"] = _host(src.get("vps_host"))
    out["engarde_port"] = _port(src.get("engarde_port"), DEFAULT_ENGARDE_PORT)
    out["wg_port"] = _port(src.get("wg_port"), DEFAULT_WG_PORT)
    out["listen"] = _listen(src.get("listen", DEFAULT_LISTEN))
    for name in _KEY_FIELDS:
        out[name] = _key(src.get(name))
    if out["client_private_key"] and not out["client_public_key"]:
        out["client_public_key"] = public_key(out["client_private_key"])
    if out["server_private_key"] and not out["server_public_key"]:
        out["server_public_key"] = public_key(out["server_private_key"])
    out["client_address"] = _iface(src.get("client_address"), DEFAULT_CLIENT_ADDRESS)
    out["server_address"] = _iface(src.get("server_address"), DEFAULT_SERVER_ADDRESS)
    out["mtu"] = _int_in(src.get("mtu"), 576, 1500, DEFAULT_MTU)
    out["keepalive"] = _int_in(src.get("keepalive"), 0, 600, DEFAULT_KEEPALIVE)
    out["chains"] = _chain_ids(src.get("chains", src.get("chain_ids", src.get("chain_id"))))
    out["enabled"] = bool(src.get("enabled")) and ready(out)
    return out


def problems(cfg: dict) -> list[str]:
    """Why the settings cannot run (empty - ready). Russian: shown to the user as is."""
    out = []
    if not cfg.get("vps_host"):
        out.append("не задан адрес VPS")
    if not cfg.get("client_private_key"):
        out.append("нет ключа клиента WireGuard (gen-keys)")
    if not cfg.get("server_public_key"):
        out.append("нет публичного ключа сервера WireGuard")
    if not cfg.get("chains"):
        out.append("не выбрана цепочка")
    return out


def ready(cfg: dict) -> bool:
    return not problems(cfg)


# ── file ───────────────────────────────────────────────────────────────────────────────────────────────────────
def path() -> Path:
    """dup_vps.json next to settings.json (settings_manager.SETTINGS_FILE: tests redirect it to a temp folder)."""
    try:
        import settings_manager
        return Path(settings_manager.SETTINGS_FILE).parent / FILE_NAME
    except Exception:
        from .paths import APP_DIR
        return Path(APP_DIR) / FILE_NAME


def load(file: Optional[os.PathLike] = None) -> dict:
    """The stored settings (sanitized); defaults when the file is missing or broken."""
    target = Path(file) if file is not None else path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raw = {}
    return sanitize(raw)


def save(cfg: Any, file: Optional[os.PathLike] = None) -> dict:
    """Sanitize and store atomically (0600 on POSIX: private keys inside); returns what was stored."""
    target = Path(file) if file is not None else path()
    data = sanitize(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, target)
    return data


# ── X25519 (WireGuard keys) ────────────────────────────────────────────────────────────────────────────────────
_P = 2 ** 255 - 19
_A24 = 121665


def _x25519_pure(k: bytes, u: bytes) -> bytes:
    """RFC 7748 scalar multiplication (Montgomery ladder). Not constant time: used for key generation only."""
    kb = bytearray(k)
    kb[0] &= 248
    kb[31] &= 127
    kb[31] |= 64
    scalar = int.from_bytes(kb, "little")
    x1 = int.from_bytes(u, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3, swap = 1, 0, x1, 1, 0
    for t in range(254, -1, -1):
        bit = (scalar >> t) & 1
        swap ^= bit
        if swap:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = bit
        a, b = (x2 + z2) % _P, (x2 - z2) % _P
        aa, bb = a * a % _P, b * b % _P
        e = (aa - bb) % _P
        c, d = (x3 + z3) % _P, (x3 - z3) % _P
        da, cb = d * a % _P, c * b % _P
        x3, z3 = (da + cb) ** 2 % _P, x1 * (da - cb) ** 2 % _P
        x2, z2 = aa * bb % _P, e * (aa + _A24 * e) % _P
    if swap:
        x2, z2 = x3, z3
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")


def _public_raw(priv: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key = X25519PrivateKey.from_private_bytes(priv)
        return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    except ImportError:
        return _x25519_pure(priv, (9).to_bytes(32, "little"))


def public_key(private_b64: str) -> str:
    """WireGuard public key of a base64 private key ("" - not a key)."""
    try:
        raw = base64.b64decode(str(private_b64 or "").strip(), validate=True)
    except (ValueError, TypeError):
        return ""
    if len(raw) != 32:
        return ""
    return base64.b64encode(_public_raw(raw)).decode("ascii")


def keypair() -> tuple[str, str]:
    """(private, public) base64, like `wg genkey | tee priv | wg pubkey`."""
    priv = bytearray(secrets.token_bytes(32))
    priv[0] &= 248
    priv[31] = (priv[31] & 127) | 64
    priv_b64 = base64.b64encode(bytes(priv)).decode("ascii")
    return priv_b64, public_key(priv_b64)


def gen_keys(cfg: Any = None, *, psk: bool = True, force: bool = False) -> dict:
    """Fill the missing WireGuard keys (both sides; `force` - new ones for all). Returns the sanitized copy."""
    out = sanitize(cfg)
    if force or not out["client_private_key"]:
        out["client_private_key"], out["client_public_key"] = keypair()
    if force or not out["server_private_key"]:
        out["server_private_key"], out["server_public_key"] = keypair()
    if psk and (force or not out["preshared_key"]):
        out["preshared_key"] = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    return out


# ── chains ─────────────────────────────────────────────────────────────────────────────────────────────────────
def _cfg(cfg: Optional[dict]) -> dict:
    return load() if cfg is None else sanitize(cfg)


def enabled_for(chain: Any, cfg: Optional[dict] = None) -> bool:
    """Duplication is on for this chain (a chain dict or its id)."""
    cid = str((chain or {}).get("id") or "") if isinstance(chain, dict) else str(chain or "")
    if not cid:
        return False
    c = _cfg(cfg)
    return bool(c["enabled"]) and cid in c["chains"]


def bridge_extra_dests(chain: Any, cfg: Optional[dict] = None) -> list:
    """Extra destinations the chain's bridge-in must let through: [(vps host, engarde port)] (udp_dup sends the WG
    datagrams to engarde-server through the bridge port) when duplication is on for the chain, else []. The items
    have the format of chains_watcher `bridge_dests` (chain_runtime.server_dest): (host lower-case, int port)."""
    try:
        c = _cfg(cfg)
        if not enabled_for(chain, c):
            return []
        return [(c["vps_host"], int(c["engarde_port"]))]
    except Exception:                                   # never break the chain start for this
        return []


def _load_chains() -> list:
    try:
        import chains_model
        return list((chains_model.load() or {}).get("chains", []))
    except Exception:
        return []


def chain_for_bridge_port(port: Any, cfg: Optional[dict] = None, chains: Optional[Iterable] = None) -> Optional[dict]:
    """The chain with duplication on whose bridge port is `port` (the exit node dials through it), None - none."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return None
    c = _cfg(cfg)
    if not c["enabled"] or not c["chains"]:
        return None
    for chain in (_load_chains() if chains is None else chains):
        if not isinstance(chain, dict) or str(chain.get("id") or "") not in c["chains"]:
            continue
        try:
            if int(chain.get("bridge_port") or 0) == port:
                return chain
        except (TypeError, ValueError):
            continue
    return None


# ── xray (the exit node) ───────────────────────────────────────────────────────────────────────────────────────
def wireguard_outbound(cfg: dict) -> dict:
    """xray outbound "dup-wg": WireGuard to udp_dup on loopback (no sendThrough: 127.0.0.1 is local anyway)."""
    c = sanitize(cfg)
    peer: dict[str, Any] = {"publicKey": c["server_public_key"], "endpoint": c["listen"],
                            "allowedIPs": ["0.0.0.0/0", "::/0"]}
    if c["preshared_key"]:
        peer["preSharedKey"] = c["preshared_key"]
    if c["keepalive"]:
        peer["keepAlive"] = int(c["keepalive"])
    return {"tag": WG_TAG, "protocol": "wireguard",
            "settings": {"secretKey": c["client_private_key"], "address": [c["client_address"]], "peers": [peer],
                         "mtu": int(c["mtu"]), "noKernelTun": True, "domainStrategy": "ForceIPv4"}}


def _via_port(bridge_via: Any) -> int:
    text = str(bridge_via or "").strip()
    host, _, port = text.rpartition(":")
    try:
        if not ipaddress.ip_address(host.strip("[]") or "127.0.0.1").is_loopback:
            return 0
        return _port(port, 0)
    except ValueError:
        return 0


def apply_to_xray(data: dict, bridge_via: Any, cfg: Optional[dict] = None,
                  chains: Optional[Iterable] = None) -> dict:
    """The exit node's xray config in duplication mode: when the node dials through the bridge port of a chain with
    duplication on (`bridge_via` = 127.0.0.1:<bridge_port>, the primary outbound has dialerProxy "bridge-hop"), the
    primary outbound dials through "dup-wg" instead, its sendThrough and the "bridge-hop" outbound are dropped.
    Anything else - `data` itself, untouched."""
    port = _via_port(bridge_via)
    if not port or not isinstance(data, dict):
        return data
    outbounds = data.get("outbounds") or []
    if not outbounds or not isinstance(outbounds[0], dict):
        return data
    sockopt = ((outbounds[0].get("streamSettings") or {}).get("sockopt") or {})
    if sockopt.get("dialerProxy") != BRIDGE_HOP_TAG:      # not the bridge mode of config_builder: not ours
        return data
    c = _cfg(cfg)
    if not c["enabled"] or chain_for_bridge_port(port, c, chains) is None:
        return data
    res = copy.deepcopy(data)
    primary = res["outbounds"][0]
    primary.pop("sendThrough", None)
    primary["streamSettings"]["sockopt"]["dialerProxy"] = WG_TAG
    res["outbounds"] = [primary] + [o for o in res["outbounds"][1:]
                                    if not (isinstance(o, dict) and o.get("tag") in (BRIDGE_HOP_TAG, WG_TAG))]
    res["outbounds"].insert(1, wireguard_outbound(c))
    return res


# ── the client duplicator and the VPS side ─────────────────────────────────────────────────────────────────────
def _main_port() -> int:
    try:
        import chains_model
        return int(chains_model.system_tun_port())
    except Exception:
        return 1888


def udp_dup_argv(chain: dict, cfg: Optional[dict] = None, main_port: Optional[int] = None) -> list[str]:
    """Args for `python -m vless2socks.udp_dup` of this chain: the main node socket + the chain's bridge port."""
    c = _cfg(cfg)
    bridge = int((chain or {}).get("bridge_port") or 0)
    main = int(main_port or _main_port())
    host = c["vps_host"]
    remote = f"[{host}]:{c['engarde_port']}" if ":" in host else f"{host}:{c['engarde_port']}"
    argv = ["--listen", c["listen"], "--remote", remote, "--upstream", f"socks5://127.0.0.1:{main}"]
    if bridge and bridge != main:
        argv += ["--upstream", f"socks5://127.0.0.1:{bridge}"]
    return argv


def server_wg_conf(cfg: dict, wan_iface: str = "eth0") -> str:
    """/etc/wireguard/wg0.conf for the VPS: NAT of the client to the internet through `wan_iface`; the WG port is
    closed from outside (only engarde-server on 127.0.0.1 talks to it)."""
    c = sanitize(cfg)
    client_ip = str(ipaddress.ip_interface(c["client_address"]).ip)
    lines = ["[Interface]", f"Address = {c['server_address']}", f"ListenPort = {c['wg_port']}",
             f"PrivateKey = {c['server_private_key']}", f"MTU = {c['mtu']}",
             f"PostUp = iptables -t nat -A POSTROUTING -s {client_ip}/32 -o {wan_iface} -j MASQUERADE",
             f"PostUp = iptables -I INPUT -p udp --dport {c['wg_port']} ! -i lo -j DROP",
             f"PostDown = iptables -t nat -D POSTROUTING -s {client_ip}/32 -o {wan_iface} -j MASQUERADE",
             f"PostDown = iptables -D INPUT -p udp --dport {c['wg_port']} ! -i lo -j DROP",
             "", "[Peer]", f"PublicKey = {c['client_public_key']}", f"AllowedIPs = {client_ip}/32"]
    if c["preshared_key"]:
        lines.append(f"PresharedKey = {c['preshared_key']}")
    return "\n".join(lines) + "\n"


def engarde_server_yml(cfg: dict) -> str:
    """engarde-server config: listen on the public port, deliver to the local wg0."""
    c = sanitize(cfg)
    return ("server:\n"
            "  description: \"vless2socks dup\"\n"
            f"  listenAddr: \"0.0.0.0:{c['engarde_port']}\"\n"
            f"  dstAddr: \"127.0.0.1:{c['wg_port']}\"\n"
            "  clientTimeout: 30\n"
            "  writeTimeout: 10\n")


def main(argv: Optional[list[str]] = None) -> int:
    """python -m vless2socks.dup_vps_model gen-keys | show | wg-server | engarde-yml [--file dup_vps.json]"""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m vless2socks.dup_vps_model")
    ap.add_argument("cmd", choices=("gen-keys", "show", "wg-server", "engarde-yml"))
    ap.add_argument("--file", default="")
    ap.add_argument("--force", action="store_true", help="gen-keys: replace existing keys")
    ap.add_argument("--wan", default="eth0", help="wg-server: the VPS internet interface")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):              # Russian problems on a cp1252 / redirected console
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    file = Path(args.file) if args.file else None
    cfg = load(file)
    if args.cmd == "gen-keys":
        cfg = save(gen_keys(cfg, force=args.force), file)
        print(f"client public: {cfg['client_public_key']}\nserver public: {cfg['server_public_key']}")
        print(f"saved: {file or path()}")
    elif args.cmd == "show":
        secret = {"client_private_key", "server_private_key", "preshared_key"}
        safe = {k: "***" if k in secret and v else v for k, v in cfg.items()}
        print(json.dumps(safe, indent=2, ensure_ascii=False))
        for p in problems(cfg):
            print("!", p)
    elif args.cmd == "wg-server":
        print(server_wg_conf(cfg, args.wan), end="")
    else:
        print(engarde_server_yml(cfg), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
