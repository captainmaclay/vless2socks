"""dup_vps_model: settings (sanitize / load / save), WireGuard keys (X25519), bridge_extra_dests, the xray hook of the
exit node (runner.write_config) - the ordinary mode untouched."""

from __future__ import annotations

import base64
import dataclasses
import json
import tempfile
from pathlib import Path

import pytest

from vless2socks import dup_vps_model as m
from vless2socks.config import load_config
from vless2socks.xray import runner
from vless2socks.xray.config_builder import build_xray_config

UUID = "11111111-2222-3333-4444-555555555555"
URL = f"vless://{UUID}@srv.example:443?security=tls&type=tcp&sni=srv.example"
CHAIN = {"id": "c1", "bridge_port": 2005, "hops": []}
OTHER = {"id": "c2", "bridge_port": 2006, "hops": []}


def _ready(**over) -> dict:
    cfg = m.gen_keys({"vps_host": "VPS.Example.com", "engarde_port": 59401, "chains": ["c1"]})
    cfg["enabled"] = True
    cfg.update(over)
    return m.sanitize(cfg)


@pytest.fixture()
def tmpdir_path():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


# ── settings ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_sanitize_defaults_and_junk():
    d = m.sanitize(None)
    assert d == m.default_settings() and d["enabled"] is False
    bad = m.sanitize({"enabled": True, "vps_host": "bad host!", "engarde_port": 70000, "wg_port": "x",
                      "listen": "0.0.0.0:51999", "client_private_key": "nope", "mtu": 9000, "keepalive": -1,
                      "client_address": "999.1.1.1/32", "chains": "c1", "junk": 1})
    assert bad["vps_host"] == "" and bad["engarde_port"] == 59401 and bad["wg_port"] == 51820
    assert bad["listen"] == "127.0.0.1:51999"                # never open to the LAN
    assert bad["client_private_key"] == "" and bad["mtu"] == 1280 and bad["keepalive"] == 25
    assert bad["client_address"] == "10.77.0.2/32" and bad["chains"] == ["c1"]
    assert "junk" not in bad
    assert bad["enabled"] is False                            # not ready -> stored off
    assert m.problems(bad)


def test_sanitize_hosts_ports_chains():
    c = m.sanitize({"vps_host": " [2001:DB8::1] ", "listen": "127.0.0.1:52000", "chains": ["a", "a", " b ", ""]})
    assert c["vps_host"] == "2001:db8::1" and c["listen"] == "127.0.0.1:52000" and c["chains"] == ["a", "b"]
    assert m.sanitize({"vps_host": "Мой-сервер.рф"})["vps_host"].startswith("xn--")
    assert m.sanitize({"chain_id": "x"})["chains"] == ["x"]
    r = _ready()
    assert r["enabled"] is True and r["vps_host"] == "vps.example.com" and not m.problems(r)


def test_load_save_roundtrip_and_broken_file(tmpdir_path):
    f = tmpdir_path / "dup_vps.json"
    assert m.load(f) == m.default_settings()                  # missing
    f.write_text("{broken", encoding="utf-8")
    assert m.load(f) == m.default_settings()                  # broken
    stored = m.save(_ready(mtu=1300), f)
    assert m.load(f) == stored and stored["mtu"] == 1300 and stored["enabled"]
    assert json.loads(f.read_text(encoding="utf-8"))["vps_host"] == "vps.example.com"
    assert not (tmpdir_path / "dup_vps.json.tmp").exists()


def test_default_path_is_next_to_settings():
    import settings_manager
    assert m.path() == Path(settings_manager.SETTINGS_FILE).parent / "dup_vps.json"


# ── keys ───────────────────────────────────────────────────────────────────────────────────────────────────────
def test_x25519_rfc7748_vectors():
    alice = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
    bob = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
    base = (9).to_bytes(32, "little")
    assert m._x25519_pure(alice, base).hex() == "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
    assert m._x25519_pure(bob, base).hex() == "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f"
    shared = "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"
    assert m._x25519_pure(alice, m._x25519_pure(bob, base)).hex() == shared
    assert m.public_key(base64.b64encode(alice).decode()) == \
        base64.b64encode(bytes.fromhex("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")).decode()
    assert m.public_key("junk") == ""


def test_gen_keys_fills_missing_and_keeps_existing():
    a = m.gen_keys({})
    for k in ("client_private_key", "client_public_key", "server_private_key", "server_public_key", "preshared_key"):
        assert len(base64.b64decode(a[k])) == 32
    assert m.public_key(a["client_private_key"]) == a["client_public_key"]
    assert a["client_private_key"] != a["server_private_key"]
    b = m.gen_keys(a)
    assert b["client_private_key"] == a["client_private_key"]
    c = m.gen_keys(a, force=True)
    assert c["client_private_key"] != a["client_private_key"]
    # a private key alone: sanitize derives the public one
    assert m.sanitize({"client_private_key": a["client_private_key"]})["client_public_key"] == a["client_public_key"]


# ── chains ─────────────────────────────────────────────────────────────────────────────────────────────────────
def test_bridge_extra_dests_format():
    cfg = _ready()
    assert m.bridge_extra_dests(CHAIN, cfg) == [("vps.example.com", 59401)]
    assert m.bridge_extra_dests(OTHER, cfg) == []
    assert m.bridge_extra_dests(CHAIN, dict(cfg, enabled=False)) == []
    assert m.bridge_extra_dests(None, cfg) == []
    assert m.enabled_for("c1", cfg) and not m.enabled_for("c2", cfg)
    # the items go into chain_runtime as bridge_dests (host, port) - the same shape server_dest returns
    from vless2socks import chain_runtime
    assert chain_runtime._bridge_dests_of({0: m.bridge_extra_dests(CHAIN, cfg)}, 0) == [("vps.example.com", 59401)]


def test_bridge_extra_dests_reads_the_file_by_default(tmpdir_path, monkeypatch):
    monkeypatch.setattr(m, "path", lambda: tmpdir_path / "dup_vps.json")
    assert m.bridge_extra_dests(CHAIN) == []
    m.save(_ready())
    assert m.bridge_extra_dests(CHAIN) == [("vps.example.com", 59401)]


def test_chain_for_bridge_port():
    cfg = _ready()
    assert m.chain_for_bridge_port(2005, cfg, [OTHER, CHAIN]) is CHAIN
    assert m.chain_for_bridge_port("2005", cfg, [CHAIN]) is CHAIN
    assert m.chain_for_bridge_port(2006, cfg, [OTHER, CHAIN]) is None       # c2 not in the dup chains
    assert m.chain_for_bridge_port(2005, dict(cfg, enabled=False), [CHAIN]) is None
    assert m.chain_for_bridge_port("x", cfg, [CHAIN]) is None


def test_udp_dup_argv_and_vps_texts():
    cfg = _ready()
    argv = m.udp_dup_argv(CHAIN, cfg, main_port=1888)
    assert argv == ["--listen", "127.0.0.1:51999", "--remote", "vps.example.com:59401",
                    "--upstream", "socks5://127.0.0.1:1888", "--upstream", "socks5://127.0.0.1:2005"]
    from vless2socks import udp_dup
    assert udp_dup.parse_hostport(argv[3]) == ("vps.example.com", 59401)
    wg = m.server_wg_conf(cfg, "ens3")
    assert f"PrivateKey = {cfg['server_private_key']}" in wg and f"PublicKey = {cfg['client_public_key']}" in wg
    assert "ListenPort = 51820" in wg and "AllowedIPs = 10.77.0.2/32" in wg and "-o ens3 -j MASQUERADE" in wg
    yml = m.engarde_server_yml(cfg)
    for key in ('listenAddr: "0.0.0.0:59401"', 'dstAddr: "127.0.0.1:51820"', "clientTimeout:", "writeTimeout:"):
        assert key in yml


def test_wireguard_outbound():
    cfg = _ready()
    ob = m.wireguard_outbound(cfg)
    assert ob["tag"] == "dup-wg" and ob["protocol"] == "wireguard"
    s = ob["settings"]
    assert s["secretKey"] == cfg["client_private_key"] and s["address"] == ["10.77.0.2/32"] and s["mtu"] == 1280
    peer = s["peers"][0]
    assert peer["endpoint"] == "127.0.0.1:51999" and peer["publicKey"] == cfg["server_public_key"]
    assert peer["preSharedKey"] == cfg["preshared_key"] and peer["keepAlive"] == 25
    assert "sendThrough" not in ob


# ── the xray hook ──────────────────────────────────────────────────────────────────────────────────────────────
def _node_config(**over):
    return dataclasses.replace(load_config(None, url=URL, listen="127.0.0.1:1099"), **over)


def test_apply_to_xray_dup_mode():
    data = build_xray_config(_node_config(bridge_via="127.0.0.1:2005"))
    assert data["outbounds"][0]["streamSettings"]["sockopt"]["dialerProxy"] == "bridge-hop"
    data["outbounds"][0]["sendThrough"] = "192.168.1.5"         # whatever a builder may have put there
    before = json.dumps(data, sort_keys=True)
    res = m.apply_to_xray(data, "127.0.0.1:2005", _ready(), [CHAIN])
    assert json.dumps(data, sort_keys=True) == before            # the input is not changed
    tags = [o["tag"] for o in res["outbounds"]]
    assert tags[:2] == ["proxy", "dup-wg"] and "bridge-hop" not in tags and "direct" in tags
    primary = res["outbounds"][0]
    assert primary["streamSettings"]["sockopt"]["dialerProxy"] == "dup-wg" and "sendThrough" not in primary
    assert res["inbounds"] == data["inbounds"]
    # idempotent
    again = m.apply_to_xray(res, "127.0.0.1:2005", _ready(), [CHAIN])
    assert again is res


def test_apply_to_xray_leaves_everything_else():
    data = build_xray_config(_node_config(bridge_via="127.0.0.1:2005"))
    cfg = _ready()
    assert m.apply_to_xray(data, "", cfg, [CHAIN]) is data                     # no bridge
    assert m.apply_to_xray(data, "127.0.0.1:2006", cfg, [CHAIN, OTHER]) is data   # another chain
    assert m.apply_to_xray(data, "127.0.0.1:2005", dict(cfg, enabled=False), [CHAIN]) is data
    assert m.apply_to_xray(data, "10.0.0.1:2005", cfg, [CHAIN]) is data       # not a local bridge port
    plain = build_xray_config(_node_config(send_through="none"))              # not the bridge mode
    assert m.apply_to_xray(plain, "127.0.0.1:2005", cfg, [CHAIN]) is plain


def test_runner_write_config_hook(tmpdir_path, monkeypatch):
    monkeypatch.setattr(m, "path", lambda: tmpdir_path / "dup_vps.json")
    monkeypatch.setattr(m, "_load_chains", lambda: [CHAIN, OTHER])
    node = _node_config(bridge_via="127.0.0.1:2005")
    # off (no file): the ordinary bridge config
    p = runner.write_config(node, tmpdir_path / "rt")
    tags = [o["tag"] for o in json.loads(p.read_text(encoding="utf-8"))["outbounds"]]
    assert "bridge-hop" in tags and "dup-wg" not in tags
    # on for this chain
    m.save(_ready())
    data = json.loads(runner.write_config(node, tmpdir_path / "rt").read_text(encoding="utf-8"))
    tags = [o["tag"] for o in data["outbounds"]]
    assert "dup-wg" in tags and "bridge-hop" not in tags
    assert data["outbounds"][0]["streamSettings"]["sockopt"]["dialerProxy"] == "dup-wg"
    # another chain's node: untouched
    other = _node_config(bridge_via="127.0.0.1:2006", listen_port=1098)
    data = json.loads(runner.write_config(other, tmpdir_path / "rt").read_text(encoding="utf-8"))
    assert "bridge-hop" in [o["tag"] for o in data["outbounds"]]


def test_runner_hook_never_breaks_the_start(monkeypatch):
    node = _node_config(bridge_via="127.0.0.1:2005")
    data = build_xray_config(node)

    def boom(*a, **kw):
        raise RuntimeError("broken dup settings")
    monkeypatch.setattr(m, "apply_to_xray", boom)
    assert runner._apply_dup_vps(node, data) is data
    assert runner._apply_dup_vps(_node_config(send_through="none"), data) is data   # no bridge: not even called
