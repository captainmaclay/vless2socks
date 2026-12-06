"""Unit tests for Chain-as-Telegram-Proxy across chains_model, telegram_proxy, gui, and host_web.overview.

Isolated: temp settings.json, patched load_state, no live IPC, no live vless2socks.
"""

from __future__ import annotations

import inspect
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chains_model
import gui
import host_web
import proxy_groups
import proxy_watcher
import settings_manager
from host_web import overview as hov
from tests.test_proxy_groups import _GroupsTestApp, _release_tk
from vless2socks import telegram_proxy


class ChainsModelTelegramProxyTest(unittest.TestCase):
    def _sample_data(self) -> dict:
        return chains_model.normalize({
            "version": 1,
            "counter": 2,
            "chains": [
                {
                    "id": "chain-1",
                    "name": "TG Route",
                    "port": 1901,
                    "hops": [{"kind": "proxy", "ref": "Proxy-1"}],
                },
                {
                    "id": "chain-2",
                    "name": "Other",
                    "port": 1902,
                    "hops": [{"kind": "proxy", "ref": "Proxy-2"}],
                },
            ],
        })

    def test_helpers_and_key(self):
        self.assertEqual(chains_model.TELEGRAM_PROXY_KEY, "telegram_proxy")
        data = self._sample_data()
        c1 = chains_model.find(data, "chain-1")
        self.assertFalse(chains_model.is_telegram_proxy(c1))
        self.assertFalse(chains_model.is_telegram_proxy(None))
        self.assertFalse(chains_model.is_telegram_proxy({"telegram_proxy": "true"}))
        self.assertFalse(chains_model.is_telegram_proxy({"telegram_proxy": 1}))
        self.assertEqual(chains_model.telegram_proxy_chains(data), [])
        self.assertEqual(chains_model.telegram_proxy_chains(None), [])

        res = chains_model.set_telegram_proxy(data, "chain-1", True)
        self.assertIs(res, c1)
        self.assertTrue(c1.get("telegram_proxy") is True)
        self.assertTrue(chains_model.is_telegram_proxy(c1))
        self.assertEqual([c["id"] for c in chains_model.telegram_proxy_chains(data)], ["chain-1"])

        chains_model.set_telegram_proxy(data, "chain-1", False)
        self.assertNotIn("telegram_proxy", c1)
        self.assertFalse(chains_model.is_telegram_proxy(c1))
        self.assertEqual(chains_model.telegram_proxy_chains(data), [])

        with self.assertRaises(KeyError):
            chains_model.set_telegram_proxy(data, "chain-999", True)

    def test_normalize_preserves_true_and_drops_false_or_invalid(self):
        raw = {
            "version": 1,
            "counter": 3,
            "chains": [
                {"id": "chain-1", "name": "Keep", "port": 1901, "telegram_proxy": True,
                 "hops": [{"kind": "proxy", "ref": "Proxy-1"}]},
                {"id": "chain-2", "name": "DropFalse", "port": 1902, "telegram_proxy": False,
                 "hops": [{"kind": "proxy", "ref": "Proxy-2"}]},
                {"id": "chain-3", "name": "DropStr", "port": 1903, "telegram_proxy": "yes",
                 "hops": [{"kind": "proxy", "ref": "Proxy-3"}]},
            ],
        }
        norm = chains_model.normalize(raw)
        by_id = {c["id"]: c for c in norm["chains"]}
        self.assertTrue(by_id["chain-1"].get("telegram_proxy") is True)
        self.assertNotIn("telegram_proxy", by_id["chain-2"])
        self.assertNotIn("telegram_proxy", by_id["chain-3"])
        self.assertEqual([c["id"] for c in chains_model.telegram_proxy_chains(norm)], ["chain-1"])

    def test_clone_does_not_inherit_telegram_proxy(self):
        data = self._sample_data()
        chains_model.set_telegram_proxy(data, "chain-1", True)
        cloned = chains_model.clone_chain(data, "chain-1")
        self.assertFalse(chains_model.is_telegram_proxy(cloned))
        self.assertNotIn("telegram_proxy", cloned)

    def test_needed_includes_telegram_proxy_even_when_auto_false(self):
        raw = {
            "version": 1,
            "counter": 4,
            "chains": [
                {"id": "chain-1", "name": "TG Only", "port": 1901, "auto": False, "telegram_proxy": True,
                 "hops": [{"kind": "proxy", "ref": "Proxy-1"}]},
                {"id": "chain-2", "name": "Manual Off", "port": 1902, "auto": False, "telegram_proxy": False,
                 "hops": [{"kind": "proxy", "ref": "Proxy-2"}]},
                {"id": "chain-3", "name": "Auto On", "port": 1903, "auto": True,
                 "hops": [{"kind": "proxy", "ref": "Proxy-3"}]},
                {"id": "chain-4", "name": "Invalid Flag", "port": 1904, "auto": False, "telegram_proxy": "true",
                 "hops": [{"kind": "proxy", "ref": "Proxy-4"}]},
            ],
        }
        self.assertEqual(chains_model.needed(raw, None), ["chain-1", "chain-3"])
        norm = chains_model.normalize(raw)
        self.assertEqual(chains_model.needed(norm, None), ["chain-1", "chain-3"])


class DispatcherChainPoolTest(unittest.TestCase):
    def test_set_pool_dict_health_tracking(self):
        disp = telegram_proxy.TelegramProxyDispatcher()
        disp.set_pool([
            {"host": "127.0.0.1", "port": 1901, "name": "⛓ Up", "telegram_proxy": True,
             "running": True, "healthy": True},
            {"host": "127.0.0.1", "port": 1902, "name": "⛓ Unhealthy", "telegram_proxy": True,
             "running": True, "healthy": False},
            {"host": "127.0.0.1", "port": 1903, "name": "⛓ Down", "telegram_proxy": True,
             "running": False, "healthy": True},
            {"host": "127.0.0.1", "port": 1904, "name": "⛓ RunningOnly", "telegram_proxy": True,
             "running": True},
            {"host": "127.0.0.1", "port": 1905, "name": "⛓ NoRunning", "telegram_proxy": True},
            {"host": "127.0.0.1", "port": 0, "name": "⛓ NoPort", "telegram_proxy": True, "running": True},
            {"host": "127.0.0.1", "port": 1906, "name": "⛓ NotTG", "telegram_proxy": False, "running": True},
        ])
        ports = [p["port"] for p in disp.get_pool()]
        self.assertEqual(ports, [1901, 1902, 1903, 1904, 1905])
        self.assertTrue(disp._health[("127.0.0.1", 1901)])
        self.assertFalse(disp._health[("127.0.0.1", 1902)])
        self.assertFalse(disp._health[("127.0.0.1", 1903)])
        self.assertTrue(disp._health[("127.0.0.1", 1904)])
        self.assertNotIn(("127.0.0.1", 1905), disp._health)

    def test_get_active_proxy_prefers_healthy_reachable_chain(self):
        s_bad = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s_good = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s_bad.bind(("127.0.0.1", 0))
            s_bad.listen(5)
            p_bad = s_bad.getsockname()[1]

            s_good.bind(("127.0.0.1", 0))
            s_good.listen(5)
            p_good = s_good.getsockname()[1]

            disp = telegram_proxy.TelegramProxyDispatcher()
            disp.set_pool([
                {"host": "127.0.0.1", "port": p_bad, "name": "⛓ Bad", "telegram_proxy": True,
                 "running": True, "healthy": False},
                {"host": "127.0.0.1", "port": p_good, "name": "⛓ Good", "telegram_proxy": True,
                 "running": True, "healthy": True},
            ])
            chosen = disp.get_active_proxy()
            self.assertIsNotNone(chosen)
            self.assertEqual(chosen["port"], p_good)
            self.assertEqual(chosen["name"], "⛓ Good")
        finally:
            s_bad.close()
            s_good.close()


class _FakeGuiHost:
    """Minimal host object using VlessApp's real Telegram/chain methods (no Tk window)."""

    def __init__(self):
        self.instances = []
        self.logs = []
        self.watcher_enabled = True

    def _log(self, msg: str):
        self.logs.append(msg)

    def watcher_allows(self, inst) -> bool:
        return True


for _m in (
    "_telegram_chain_entries",
    "_update_telegram_dispatcher_pool",
    "_telegram_upstream_socket",
    "_get_active_telegram_proxy_socket",
    "_telegram_menu_label",
    "_sync_telegram_dispatcher",
    "_report_telegram_health",
    "_sync_tg_chains_sig",
):
    setattr(_FakeGuiHost, _m, inspect.getattr_static(gui.VlessApp, _m))


class GuiTelegramChainsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_tg_gui_"))
        self.settings_file = self.tmp / "settings.json"
        self.state_file = self.tmp / "state.json"
        self.patches = [
            mock.patch.object(settings_manager, "SETTINGS_FILE", self.settings_file),
            mock.patch.object(chains_model, "state_path", return_value=self.state_file),
        ]
        for p in self.patches:
            p.start()
        chains_model._LOAD_CACHE.update(ver=None, data=None)
        self.host = _FakeGuiHost()

    def tearDown(self):
        chains_model._LOAD_CACHE.update(ver=None, data=None)
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_chain_only_pool_and_labels_and_sig_refresh(self):
        data = chains_model.empty()
        c = chains_model.new_chain(data, hops=[{"kind": "proxy", "ref": "Proxy-1"}], name="TG Chain")
        c["port"] = 1910
        chains_model.set_telegram_proxy(data, c["id"], True)
        chains_model.save(data)
        chains_model.save_state({c["id"]: {"running": True, "ok": True}})

        entries = self.host._telegram_chain_entries(probe=False)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["host"], "127.0.0.1")
        self.assertEqual(entries[0]["port"], 1910)
        self.assertEqual(entries[0]["chain_id"], c["id"])
        self.assertEqual(entries[0]["name"], "⛓ TG Chain")
        self.assertTrue(entries[0]["telegram_proxy"])
        self.assertTrue(entries[0]["running"])
        self.assertTrue(entries[0]["healthy"])

        disp = telegram_proxy.TelegramProxyDispatcher()
        started = []
        stopped = []
        disp.is_running = lambda: bool(started) and not stopped
        disp.start = lambda: started.append(True)
        disp.stop = lambda: stopped.append(True)

        with mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp), \
                mock.patch.object(telegram_proxy, "enable_file_log"), \
                mock.patch.object(gui.threading, "Thread", side_effect=lambda target, daemon=True: mock.Mock(start=target)):
            self.host._update_telegram_dispatcher_pool()
            self.assertEqual(len(started), 1)
            self.assertEqual([p["port"] for p in disp.get_pool()], [1910])
            self.assertEqual(self.host._telegram_upstream_socket(), "127.0.0.1:1910")
            self.assertIn("127.0.0.1:1910", self.host._telegram_menu_label())

            # Unmark chain -> _sync_tg_chains_sig triggers pool update and stops dispatcher
            self.host._tg_chains_sig = ((c["id"], 1910, "TG Chain"),)
            chains_model.set_telegram_proxy(data, c["id"], False)
            chains_model.save(data)
            self.host._sync_tg_chains_sig(chains_model)
            self.assertEqual(self.host._tg_chains_sig, ())
            self.assertEqual(len(stopped), 1)
            self.assertEqual(disp.get_pool(), [])
            self.assertIsNone(self.host._telegram_upstream_socket())

    def test_probe_and_report_telegram_health(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(5)
            open_port = sock.getsockname()[1]

            data = chains_model.empty()
            c = chains_model.new_chain(data, hops=[{"kind": "proxy", "ref": "Proxy-1"}], name="Live Chain")
            c["port"] = 1915
            chains_model.set_telegram_proxy(data, c["id"], True)
            chains_model.save(data)

            # Patch port on normalized data via load_cached to use ephemeral open_port
            patched_data = chains_model.load()
            patched_data["chains"][0]["port"] = open_port

            disp = telegram_proxy.TelegramProxyDispatcher()
            with mock.patch.object(chains_model, "load_cached", return_value=patched_data), \
                    mock.patch.object(telegram_proxy, "get_tg_dispatcher", return_value=disp):
                fut = self.host._report_telegram_health()
                if fut is not None:
                    fut.result(timeout=5.0)
                self.assertTrue(disp._health[("127.0.0.1", open_port)])
        finally:
            sock.close()


class _OverviewApp(_GroupsTestApp):
    def __init__(self):
        super().__init__()
        self.watcher_targets = [proxy_watcher.ALL]
        self.watcher_enabled = False
        self.watcher_reviver = proxy_watcher.Reviver()
        self._watcher_menu_open = False
        self._watcher_pills = {}


class HostWebOverviewTelegramChainsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hweb_tg_"))
        self.settings_file = self.tmp / "settings.json"
        self.state_file = self.tmp / "state.json"
        self.patches = [
            mock.patch.object(settings_manager, "SETTINGS_FILE", self.settings_file),
            mock.patch.object(chains_model, "state_path", return_value=self.state_file),
            mock.patch.object(gui.messagebox, "showerror"),
            mock.patch.object(gui.messagebox, "showinfo"),
            mock.patch.object(gui.messagebox, "askyesno", return_value=False),
            mock.patch.object(host_web, "_loaded", True),
        ]
        for p in self.patches:
            p.start()
        chains_model._LOAD_CACHE.update(ver=None, data=None)
        self.app = _OverviewApp()
        self.p1 = self._add_proxy(1081, "Node1")
        self.p2 = self._add_proxy(1082, "Node2")

    def tearDown(self):
        for i in list(self.app.instances):
            i.running = False
        try:
            self.app.destroy()
        except Exception:
            pass
        _release_tk(self)
        chains_model._LOAD_CACHE.update(ver=None, data=None)
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add_proxy(self, port: int, name: str):
        cfg = {
            "name": name,
            "url": "vless://00000000-0000-0000-0000-000000000000@192.0.2.1:443#Demo",
            "listen": f"127.0.0.1:{port}",
            "order": port - 1080,
            "sid": f"Proxy-{port - 1080}",
        }
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        inst.start_async = mock.Mock()
        inst.stop_async = mock.Mock()
        self.app.instances.append(inst)
        return inst

    def _call(self, op_name: str, **args) -> dict:
        return host_web._OPS[op_name]["fn"](self.app, dict(args))

    def _save_chain(self, name: str = "My TG Chain", port: int = 1920, tg: bool = True, running: bool = True) -> str:
        data = chains_model.load()
        c = chains_model.new_chain(data, hops=[{"kind": "proxy", "ref": "Proxy-1"}], name=name)
        c["port"] = port
        if tg:
            chains_model.set_telegram_proxy(data, c["id"], True)
        chains_model.save(data)
        st = chains_model.load_state()
        st[c["id"]] = {"running": running, "ok": running}
        chains_model.save_state(st)
        return c["id"]

    def test_sys_telegram_tab_with_only_chain(self):
        cid = self._save_chain(name="Alpha TG", port=1921, tg=True, running=True)
        self._call("overview.tabs", open=["sys:telegram"])
        st = self._call("overview.state")

        headers = [r for r in st["rows"] if r["kind"] == "header"]
        cards = [r for r in st["rows"] if r["kind"] == "card"]
        hints = [r for r in st["rows"] if r["kind"] == "hint"]

        self.assertEqual(len(headers), 1)
        hdr = headers[0]
        self.assertEqual(hdr["key"], "sys:telegram")
        self.assertEqual(hdr["count"], 1)
        self.assertEqual(hdr["count_text"], "(1)")
        self.assertEqual(hdr["members"], [])  # plain nodes ONLY!

        self.assertEqual(hints, [])  # empty hint hidden when chain card is present!
        self.assertEqual(st["visible"], [])  # chain:* MUST NOT be in visible!

        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertTrue(card["is_chain"])
        self.assertEqual(card["chain_id"], cid)
        self.assertEqual(card["sid"], f"chain:{cid}")
        self.assertEqual(card["name"], "Alpha TG")
        self.assertEqual(card["port"], 1921)
        self.assertEqual(card["ports"], "SOCKS :1921 · HTTP :11921")
        self.assertEqual(card["dot"], "up")
        self.assertTrue(card["running"])
        self.assertEqual(card["order_text"], "⛓")
        self.assertEqual(card["badges"][0]["click"], {"kind": "chain", "chain": cid})
        self.assertEqual(card["badges"][1]["kind"], "telegram")

        # tab_picker count includes chain
        picker = self._call("overview.tab_picker")
        tg_cat = next(c for c in picker["system"] if c["id"] == "sys:telegram")
        self.assertEqual(tg_cat["count"], 1)

        # watcher flag:telegram pill reflects running chain (1/1, state=ok)
        pill = next(p for p in st["watcher"]["pills"] if p["key"] == "flag:telegram")
        self.assertEqual((pill["up"], pill["total"], pill["state"]), (1, 1, "ok"))

    def test_sys_telegram_tab_with_plain_node_and_chain_and_unmark_updates_rev(self):
        self.p1.cfg["telegram_proxy"] = True
        cid = self._save_chain(name="Beta TG", port=1922, tg=True, running=False)
        self._call("overview.tabs", open=["sys:telegram"])

        st1 = self._call("overview.state")
        rev1 = st1["rev"]
        hdr = next(r for r in st1["rows"] if r["kind"] == "header")
        cards = [r for r in st1["rows"] if r["kind"] == "card"]

        self.assertEqual(hdr["count"], 2)
        self.assertEqual(hdr["count_text"], "(2)")
        self.assertEqual(hdr["members"], ["Proxy-1"])  # plain node ONLY
        self.assertEqual(st1["visible"], ["Proxy-1"])  # plain node ONLY
        self.assertEqual([c["sid"] for c in cards], ["Proxy-1", f"chain:{cid}"])
        self.assertFalse(cards[1]["running"])
        self.assertEqual(cards[1]["dot"], "down")

        picker1 = self._call("overview.tab_picker")
        tg_cat1 = next(c for c in picker1["system"] if c["id"] == "sys:telegram")
        self.assertEqual(tg_cat1["count"], 2)

        # Other system tab (sys:work) does NOT show telegram chain
        self._call("overview.tabs", open=["sys:work"])
        st_work = self._call("overview.state")
        self.assertEqual([r for r in st_work["rows"] if r["kind"] == "card"], [])

        # Switch back to sys:telegram, unmark chain -> rev changes, chain card disappears
        self._call("overview.tabs", open=["sys:telegram"])
        data = chains_model.load()
        chains_model.set_telegram_proxy(data, cid, False)
        chains_model.save(data)

        st2 = self._call("overview.state")
        self.assertNotEqual(st2["rev"], rev1)
        cards2 = [r for r in st2["rows"] if r["kind"] == "card"]
        self.assertEqual([c["sid"] for c in cards2], ["Proxy-1"])

        # Remove plain flag too -> empty hint returns
        self.p1.cfg["telegram_proxy"] = False
        st3 = self._call("overview.state")
        self.assertEqual([r for r in st3["rows"] if r["kind"] == "card"], [])
        self.assertEqual(len([r for r in st3["rows"] if r["kind"] == "hint"]), 1)


if __name__ == "__main__":
    unittest.main()
