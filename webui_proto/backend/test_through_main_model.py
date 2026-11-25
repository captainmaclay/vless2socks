"""Unit tests for Through Главный TUN core model & host automation:
- chains_model.MAIN_PARALLEL_ID
- chains_model.through_main_blockers
- chains_model.set_through_main
- host_web.settings op `settings.system_tun_retry`
- gui.VlessApp.clear_node_tun_bypass / system_tun_force_rebind (via lightweight fake app; zero live IO).
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chains_model as cm  # noqa: E402
import host_web  # noqa: E402
from host_web import WebError  # noqa: E402
from host_web import settings as hw_settings  # noqa: E402


def _make_data(main_ref: str = "Proxy-1", ord_ref: str = "Proxy-2", **ord_extra) -> dict:
    data = cm.empty()
    main = cm.new_chain(data, hops=[{"kind": "proxy", "ref": main_ref, "auto": True, "pool": [main_ref]}],
                        name=cm.SYSTEM_TUN_NAME, auto=True)
    main["service"] = cm.SERVICE_SYSTEM_TUN
    main["port"] = 1914
    ord_c = cm.new_chain(data, hops=[{"kind": "proxy", "ref": ord_ref}], name="ordinary", auto=True)
    ord_c.update(ord_extra)
    return data


# ── MAIN_PARALLEL_ID ──

def test_main_parallel_id_never_stored_or_counted():
    assert cm.MAIN_PARALLEL_ID == "@main"
    raw = {
        "version": 1,
        "counter": 1,
        "chains": [{
            "id": "chain-1",
            "name": "c1",
            "auto": True,
            "port": 1901,
            "hops": [
                {"kind": "proxy", "ref": "Proxy-1",
                 "parallel": ["@main", "Proxy-2", "Proxy-3", "Proxy-4"]},
            ],
        }],
    }
    norm = cm.normalize(raw)
    par = norm["chains"][0]["hops"][0]["parallel"]
    assert "@main" not in par
    assert par == ["Proxy-2", "Proxy-3", "Proxy-4"]
    assert len(par) == cm.MAX_PARALLEL

    # Unnormalized dict passed directly to hop_parallel / hop_parallel_nodes
    raw_hop = {"kind": "proxy", "ref": "Proxy-1", "parallel": ["@main", "Proxy-2", "Proxy-3", "Proxy-4"]}
    assert cm.hop_parallel(raw_hop) == ["Proxy-2", "Proxy-3", "Proxy-4"]
    assert cm.hop_parallel_nodes(raw_hop) == ["Proxy-2", "Proxy-3", "Proxy-4"]

    # Group hop 1 also strips @main
    raw_group = {"version": 1, "counter": 1, "chains": [{
        "id": "chain-1", "name": "g1", "auto": True, "port": 1901,
        "hops": [{"kind": "group", "ref": "app1.vless", "parallel": ["@main", "Proxy-2"]}],
    }]}
    assert cm.normalize(raw_group)["chains"][0]["hops"][0]["parallel"] == ["Proxy-2"]

    # parallel_candidate_problem / add_parallel / set_parallel refuse @main
    chain = norm["chains"][0]
    chain["hops"][0]["parallel"] = ["Proxy-2"]
    why = cm.parallel_candidate_problem(chain, 0, "@main", enabled=True)
    assert why
    with pytest.raises(ValueError):
        cm.add_parallel(chain, 0, "@main", enabled=True)
    with pytest.raises(ValueError):
        cm.set_parallel(chain, 0, ["@main"], enabled=True)


# ── through_main_blockers ──

def test_through_main_blockers_clean_and_main_node():
    data = _make_data()
    main, ord_c = data["chains"][0], data["chains"][1]
    assert cm.through_main_blockers(data, main, systun_enabled=False, tun_state="stopped") == []
    assert cm.through_main_blockers(data, None, systun_enabled=False) == []
    assert cm.through_main_blockers(data, ord_c, systun_enabled=True, tun_state="running") == []


def test_through_main_blockers_all_codes():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-1", tun_bypass=True, parallel_main=True)
    ord_c = data["chains"][1]
    nodes = [{"sid": "Proxy-1", "proto": "amneziawg", "tun_bypass": True}]
    blockers = cm.through_main_blockers(
        data,
        ord_c,
        nodes=nodes,
        node_flags=[],
        explicit_send=["Proxy-1"],
        awg_bound=True,
        systun_enabled=False,
        tun_state="stopped",
    )
    by_code = {b["code"]: b for b in blockers}
    assert set(by_code) == {
        "systun_off",
        "tun_stopped",
        "parallel_main_on",
        "tun_bypass_on",
        "node_tun_bypass",
        "main_conflict",
        "awg_bound",
        "explicit_send_through",
    }
    assert by_code["systun_off"]["fixable"] is True
    assert by_code["tun_stopped"]["fixable"] is True
    assert by_code["parallel_main_on"]["fixable"] is True
    assert by_code["tun_bypass_on"]["fixable"] is True
    assert by_code["node_tun_bypass"]["fixable"] is True and by_code["node_tun_bypass"]["sid"] == "Proxy-1"
    assert by_code["main_conflict"]["fixable"] is True and by_code["main_conflict"]["sid"] == "Proxy-1"
    assert by_code["awg_bound"]["fixable"] is False and by_code["awg_bound"]["sid"] == "Proxy-1"
    assert by_code["explicit_send_through"]["fixable"] is False and by_code["explicit_send_through"]["sid"] == "Proxy-1"


def test_through_main_blockers_parallel_default_does_not_emit_tun_bypass_on():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    svc = data["chains"][1]
    svc["service"] = cm.SERVICE_ONBRIDGE
    svc["node"] = "Proxy-3"
    svc["hops"].append({"kind": "proxy", "ref": "Proxy-3"})
    # No own tun_bypass key, no own parallel_main key; default=True makes parallel_main True
    blockers = cm.through_main_blockers(data, svc, systun_enabled=True, tun_state="running", default=True)
    codes = [b["code"] for b in blockers]
    assert codes == ["parallel_main_on"]


def test_through_main_blockers_node_flags_and_awg_vless():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    ord_c = data["chains"][1]
    nodes = [{"sid": "Proxy-2", "proto": "vless"}]
    blockers = cm.through_main_blockers(
        data, ord_c, nodes=nodes, node_flags=["Proxy-2"], awg_bound=True,
        systun_enabled=True, tun_state="running",
    )
    codes = [b["code"] for b in blockers]
    assert codes == ["node_tun_bypass"]  # awg_bound NOT triggered for VLESS


def test_through_main_blockers_reserve_cycle():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    main, r1 = data["chains"][0], data["chains"][1]
    r1[cm.RESERVE_NODE_KEY] = True
    main["hops"][0][cm.PARALLEL_KEY] = [cm.RESERVE_ID]
    blockers = cm.through_main_blockers(data, r1, systun_enabled=True, tun_state="running")
    by_code = {b["code"]: b for b in blockers}
    assert "reserve_cycle" in by_code
    assert by_code["reserve_cycle"]["fixable"] is False
    assert cm.RESERVE_CYCLE_OFF in by_code["reserve_cycle"]["text"]


def test_through_main_blockers_group_hop():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    grp = cm.new_chain(data, hops=[{"kind": "group", "ref": "app1.vless"}], name="grp")
    apps_data = {
        "instances": [{
            "apps": [{
                "sys": "app1",
                "name": "App1",
                "subs": [{"proto": "vless", "proxies": ["Proxy-1", "Proxy-9"]}],
            }],
        }],
    }
    blockers = cm.through_main_blockers(
        data, grp, node_flags=["Proxy-9"], systun_enabled=True, tun_state="running", apps_data=apps_data,
    )
    pairs = {(b["code"], b.get("sid")) for b in blockers}
    assert ("main_conflict", "Proxy-1") in pairs
    assert ("node_tun_bypass", "Proxy-9") in pairs


# ── set_through_main ──

def test_set_through_main_ordinary_on_and_off():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2", tun_bypass=True, parallel_main=True, auto=False)
    cid = data["chains"][1]["id"]

    c = cm.set_through_main(data, cid, True)
    assert c["parallel_main"] is False
    assert "tun_bypass" not in c
    assert c["auto"] is True
    assert cm.parallel_main(c) is False
    assert cm.tun_bypass(c) is False

    # Turn off -> direct mode
    c = cm.set_through_main(data, cid, False)
    assert c["tun_bypass"] is True
    assert c["parallel_main"] is False
    assert cm.tun_bypass(c) is True


def test_set_through_main_ensure_auto_false():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2", tun_bypass=True, auto=False)
    cid = data["chains"][1]["id"]
    c = cm.set_through_main(data, cid, True, ensure_auto=False)
    assert c["auto"] is False
    assert "tun_bypass" not in c


def test_set_through_main_service_beats_parallel_default():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    svc = data["chains"][1]
    svc["service"] = cm.SERVICE_ONBRIDGE
    svc["node"] = "Proxy-3"
    svc["hops"].append({"kind": "proxy", "ref": "Proxy-3"})
    assert cm.parallel_main(svc, default=True) is True

    cm.set_through_main(data, svc["id"], True, default=True)
    assert svc["parallel_main"] is False
    assert cm.parallel_main(svc, default=True) is False
    assert cm.tun_bypass(svc, default=True) is False


def test_set_through_main_errors_and_cycle():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    main, r1 = data["chains"][0], data["chains"][1]

    with pytest.raises(KeyError):
        cm.set_through_main(data, "chain-999", True)

    with pytest.raises(ValueError, match="главный узел"):
        cm.set_through_main(data, main["id"], True)
    with pytest.raises(ValueError, match="главный узел"):
        cm.set_through_main(data, main["id"], False)

    # Reserve cycle refused on True without mutating chain
    r1[cm.RESERVE_NODE_KEY] = True
    r1["tun_bypass"] = True
    main["hops"][0][cm.PARALLEL_KEY] = [cm.RESERVE_ID]
    with pytest.raises(ValueError):
        cm.set_through_main(data, r1["id"], True)
    assert r1["tun_bypass"] is True


def test_backward_compat_set_tun_bypass_and_parallel_main():
    data = _make_data(main_ref="Proxy-1", ord_ref="Proxy-2")
    cid = data["chains"][1]["id"]
    cm.set_parallel_main(data, cid, True)
    assert cm.parallel_main(data["chains"][1]) is True
    assert cm.tun_bypass(data["chains"][1]) is True
    with pytest.raises(ValueError):
        cm.set_tun_bypass(data, cid, False)
    cm.set_parallel_main(data, cid, False)
    cm.set_tun_bypass(data, cid, True)
    assert cm.tun_bypass(data["chains"][1]) is True
    cm.set_tun_bypass(data, cid, False)
    assert cm.tun_bypass(data["chains"][1]) is False


# ── host_web settings.system_tun_retry & gui helpers (isolated fake app) ──

class _FakeInst:
    def __init__(self, sid: str, tun_bypass: bool = False, restart_at: float = 1234.0):
        self.cfg = {"sid": sid, "url": "vless://uuid@1.2.3.4:443#n"}
        if tun_bypass:
            self.cfg["tun_bypass"] = True
        self._system_tun_restart_at = restart_at
        self.logs: list[str] = []

    def _log(self, msg: str) -> None:
        self.logs.append(msg)


class _FakeApp:
    def __init__(self, instances: list[_FakeInst], *, with_tk: bool = False):
        self.instances = instances
        self.logs: list[str] = []
        self.saved = 0
        self.updated_cards: list[str] = []
        self.retried = 0
        self.ticks = 0
        self.rebind_calls: list = []
        self.notified = 0
        self._system_tun_tries = 2
        self._system_tun_start_blocked = "UAC denied"
        self._system_tun_check_at = 9999.0
        self._after_calls: list = []
        if with_tk:
            self.tk = object()
            self.after = self._after

    def _after(self, delay, fn):
        self._after_calls.append((delay, fn))

    def _log(self, msg: str) -> None:
        self.logs.append(msg)

    def save_all(self) -> None:
        self.saved += 1

    def update_overview_card(self, inst) -> None:
        self.updated_cards.append(inst.cfg["sid"])

    def _system_tun_notify_mods(self) -> None:
        self.notified += 1

    def system_tun_retry(self) -> bool:
        self.retried += 1
        self._system_tun_tries = 0
        self._system_tun_start_blocked = ""
        self._system_tun_check_at = -1e9
        return True

    def clear_node_tun_bypass(self, sids) -> list[str]:
        want = {str(s or "").strip() for s in (sids or ()) if str(s or "").strip()}
        cleared = []
        for inst in list(self.instances):
            sid = str(inst.cfg.get("sid") or "")
            if sid in want and inst.cfg.get("tun_bypass") is True:
                inst.cfg.pop("tun_bypass", None)
                cleared.append(sid)
                self.update_overview_card(inst)
        if cleared:
            self.save_all()
        return cleared

    def system_tun_force_rebind(self, sids=None) -> int:
        self.rebind_calls.append(sids)
        want = None if sids is None else {str(s or "").strip() for s in sids if str(s or "").strip()}
        count = 0
        for inst in list(self.instances):
            sid = str(inst.cfg.get("sid") or "")
            if want is not None and sid not in want:
                continue
            inst._system_tun_restart_at = -1e9
            count += 1
        return count

    def _system_tun_tick(self) -> None:
        self.ticks += 1


def _patch_settings_env(monkeypatch, initial_enabled: bool = False):
    state = {"enabled": initial_enabled, "port": 1914, "tun_name": "v2s-system"}
    chains_store = {"data": _make_data()}

    fake_sm = SimpleNamespace(
        SYSTEM_TUN_PORT_MIN=1024,
        SYSTEM_TUN_PORT_MAX=65535,
        get_system_tun=lambda: dict(state),
        set_system_tun=lambda enabled=None, port=None, tun_name=None, **_kw: (
            state.update({
                "enabled": state["enabled"] if enabled is None else bool(enabled),
                "port": state["port"] if port is None else int(port),
                "tun_name": state["tun_name"] if tun_name is None else str(tun_name),
            }) or dict(state)
        ),
        system_tun_port_problem=lambda *a, **kw: "",
    )

    fake_std = SimpleNamespace(
        nodes_of=lambda app: [
            {"sid": i.cfg["sid"], "proto": "vless", "port": 1080 + idx, "running": True,
             "name": i.cfg["sid"], "tun_bypass": i.cfg.get("tun_bypass") is True}
            for idx, i in enumerate(app.instances)
        ],
        view=lambda app: {"nodes": [{"sid": "Proxy-1"}], "probing": False, "checked": None,
                          "alive": 1, "warning": "", "error": ""},
        prober_of=lambda app: None,
        candidates=lambda app: [],
    )

    monkeypatch.setattr(hw_settings, "_sm", lambda: fake_sm)
    monkeypatch.setattr(hw_settings, "_std", lambda: fake_std)
    monkeypatch.setattr(cm, "load", lambda get=None: copy.deepcopy(chains_store["data"]))
    monkeypatch.setattr(cm, "save_merged", lambda base, mine, **_kw: (
        chains_store.__setitem__("data", copy.deepcopy(mine)) or copy.deepcopy(mine)
    ))
    monkeypatch.setattr(cm, "system_tun_problem", lambda data, nodes=(): "")
    return state, chains_store


def test_settings_system_tun_retry_full_automation(monkeypatch):
    state, _ = _patch_settings_env(monkeypatch, initial_enabled=False)
    i1 = _FakeInst("Proxy-1", tun_bypass=False, restart_at=500.0)
    i2 = _FakeInst("Proxy-2", tun_bypass=True, restart_at=500.0)
    i3 = _FakeInst("Proxy-3", tun_bypass=False, restart_at=500.0)
    app = _FakeApp([i1, i2, i3])

    res = host_web.call(app, "settings.system_tun_retry", {
        "enable": True,
        "clear_node_bypass": ["Proxy-2", "Proxy-3"],
        "force_tick": True,
        "urgent_sids": ["Proxy-2"],
    })
    assert res["ok"] is True
    assert res["enabled"] is True
    assert res["retried"] is True
    assert res["cleared_bypass"] == ["Proxy-2"]
    assert res["system_tun"]["enabled"] is True
    assert state["enabled"] is True
    assert "tun_bypass" not in i2.cfg
    assert app.saved == 1
    assert app.updated_cards == ["Proxy-2"]
    assert app.retried == 1
    assert app._system_tun_tries == 0
    assert app._system_tun_start_blocked == ""
    assert app._system_tun_check_at == -1e9
    # Just enabled -> force_rebind resets ALL instances so none wait for cooldown
    assert app.rebind_calls == [None]
    assert i1._system_tun_restart_at == -1e9
    assert i2._system_tun_restart_at == -1e9
    assert i3._system_tun_restart_at == -1e9
    assert app.ticks >= 1


def test_settings_system_tun_retry_targeted_urgent_sids_and_no_tick(monkeypatch):
    _patch_settings_env(monkeypatch, initial_enabled=True)
    i1 = _FakeInst("Proxy-1", tun_bypass=False, restart_at=777.0)
    i2 = _FakeInst("Proxy-2", tun_bypass=False, restart_at=888.0)
    app = _FakeApp([i1, i2])

    res = host_web.call(app, "settings.system_tun_retry", {
        "enable": True,
        "urgent_sids": ["Proxy-2"],
        "force_tick": False,
    })
    assert res["ok"] is True
    assert res["enabled"] is True
    assert res["cleared_bypass"] == []
    assert app.saved == 0
    assert app.ticks == 0
    # Already enabled + specific urgent_sids -> only Proxy-2 cooldown reset
    assert app.rebind_calls == [["Proxy-2"]]
    assert i1._system_tun_restart_at == 777.0
    assert i2._system_tun_restart_at == -1e9


def test_settings_system_tun_retry_tk_after_scheduling(monkeypatch):
    _patch_settings_env(monkeypatch, initial_enabled=True)
    app = _FakeApp([_FakeInst("Proxy-1")], with_tk=True)

    res = host_web.call(app, "settings.system_tun_retry", {"force_tick": True})
    assert res["ok"] is True
    assert app.ticks == 0
    assert len(app._after_calls) == 1
    delay, fn = app._after_calls[0]
    assert delay == 0
    fn()
    assert app.ticks == 1


def test_settings_system_tun_retry_validation(monkeypatch):
    _patch_settings_env(monkeypatch, initial_enabled=True)
    app = _FakeApp([])

    for bad_args in (
        {"enable": "yes"},
        {"force_tick": "no"},
        {"clear_node_bypass": "Proxy-1"},
        {"urgent_sids": 123},
    ):
        with pytest.raises(WebError) as ei:
            host_web.call(app, "settings.system_tun_retry", bad_args)
        assert ei.value.code == "bad_args"


def test_gui_methods_present_and_valid_syntax():
    import ast
    src = (ROOT / "gui.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="gui.py")
    vless_app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "VlessApp")
    methods = {n.name for n in vless_app.body if isinstance(n, ast.FunctionDef)}
    assert "system_tun_retry" in methods
    assert "clear_node_tun_bypass" in methods
    assert "system_tun_force_rebind" in methods

