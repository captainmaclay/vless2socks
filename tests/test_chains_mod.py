"""Mod "chains" (mods/chains): the manifest, the host client, the picker, the Watcher with a fake host and a fake
chain runtime (no xray, no probes on the network), and the window built withdrawn with demo data: its editing and
its control protocol. The mod's control port is a free one (V2S_MOD_PORT_CHAINS), the data files are the temp ones
of tests/__init__; chains_model.notify is faked (nothing reaches the host or the mod apps)."""

import json
import os
import re
import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

if not os.environ.get("V2S_MOD_PORT_CHAINS"):        # never the running app's 10196
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["V2S_MOD_PORT_CHAINS"] = str(_s.getsockname()[1])

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "chains"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

import apps_model  # noqa: E402
import chains_model  # noqa: E402
import chains_host  # noqa: E402
try:
    import chains_picker  # noqa: E402
except ImportError:
    chains_picker = None  # removed with Tkinter UI
import chains_texts  # noqa: E402
import chains_watcher  # noqa: E402

_PARALLEL0 = chains_watcher.PARALLEL


def setUpModule():                       # scenarios check the order of starts; parallel: test_chains_parallel
    chains_watcher.PARALLEL = False


def tearDownModule():
    chains_watcher.PARALLEL = _PARALLEL0

import chains_console  # noqa: E402
import globe_check  # noqa: E402
import mod_host  # noqa: E402


def fire(widget, sequence: str) -> None:
    """Run the Tk binding of `widget` for `sequence` as a click would (the root is never shown)."""
    script = widget.bind(sequence)
    assert script, f"no binding {sequence} on {widget}"
    widget.tk.eval(re.sub(r"%.", "0", script))


def node(sid, port, name, proto="vless", running=True, **kw):
    return dict({"sid": sid, "port": port, "name": name, "running": running, "transitioning": False,
                 "proto": proto}, **kw)


NODES = [node("Proxy-1", 1262, "Финляндия"),
         node("Proxy-2", 1310, "Нидерланды"),
         node("Proxy-240", 1340, "wg-NL-FREE-257", proto="wireguard", running=False),   # free: dialled by the chain
         node("Proxy-7", 1307, "ovpn дом", proto="openvpn"),
         node("Proxy-77", 1377, "us-socks-5", proto="socks5", running=False)]
URLS = {"Proxy-240": "wireguard://secret@1.2.3.4:51820", "Proxy-77": "socks5://u:p@5.6.7.8:1080",
        "Proxy-2": "vless://uuid@9.9.9.9:443"}


def demo_apps(watcher=True):
    d = apps_model.empty()
    d["watcher"] = watcher
    inst = apps_model.add_instance(d)
    app = apps_model.add_app(d, inst["id"], r"C:\Apps\Discord.exe", "Discord")
    apps_model.set_proxies(app, "vless", ["Proxy-1", "Proxy-2"])
    return apps_model.normalize(d)


def demo_chains():
    d = chains_model.empty()
    c1 = chains_model.new_chain(d, hops=[chains_model.hop("group", "discord1.vless"),
                                         chains_model.hop("proxy", "Proxy-240")],
                                owner="discord1", nodes=NODES, apps_data=demo_apps(), app_name="Discord")
    c1["port"] = 1903
    c2 = chains_model.new_chain(d, hops=[chains_model.hop("proxy", "Proxy-2"), chains_model.hop("proxy", "Proxy-77")],
                                nodes=NODES, auto=False)
    c2["port"] = 1904
    return chains_model.normalize(d)


# ── fakes ──

def menu_index(menu) -> dict:
    """label -> index of the entries of a tk.Menu (separators skipped)."""
    out = {}
    for i in range((menu.index("end") or 0) + 1):
        if menu.type(i) != "separator":
            out[str(menu.entrycget(i, "label"))] = i
    return out

class FakeHost:
    def __init__(self, nodes=NODES):
        self.nodes = None if nodes is None else [dict(n) for n in nodes]     # NODE_CHAIN_BRIDGE changes them
        self.started = []
        self.confs = []
        self.urls = dict(URLS)
        self.bridges = []
        self.restarts = []
        self.old = False

    def node_list(self):
        return None if self.nodes is None else [dict(n) for n in self.nodes]

    def node_start(self, port):
        self.started.append(port)
        return {"ok": True}

    def node_restart(self, port):
        self.restarts.append(port)
        return {"ok": True, "running": True}

    def node_conf(self, sid):
        self.confs.append(sid)
        if sid not in self.urls:
            return {"ok": False, "error": "no such node"}
        return {"ok": True, "sid": sid, "name": sid, "proto": "x", "url": self.urls[sid]}

    def node_chain_bridge(self, sid, cid, port):
        self.bridges.append((sid, cid, port))
        if self.old:
            return {"ok": False, "old": True, "error": "UNKNOWN"}
        for n in self.nodes or []:
            if n["sid"] == sid:
                n["chain_bridge"] = {"chain": cid, "port": port, "name": cid} if port else None
        return {"ok": True}

    def clear_chain_bridge(self, sid):
        return self.node_chain_bridge(sid, "-", 0)

    def refresh(self):
        return "OK"


class FakeProcess:
    def __init__(self, rt, chain_id, runtime_dir):
        self.rt, self.chain_id, self.dir = rt, chain_id, runtime_dir
        self.up = False
        self.config = None
        self.pid = None

    def start(self, config):
        if self.rt.start_error:
            raise RuntimeError(self.rt.start_error)
        self.config = config
        self.up = True
        self.pid = 4242
        self.rt.started.append((self.chain_id, config))

    def stop(self):
        self.up = False
        self.rt.stopped.append(self.chain_id)

    def running(self):
        return self.up


class FakeRuntime:
    """vless2socks.chain_runtime without xray and network: probe answers from `alive` (port -> ms)."""

    def __init__(self):
        self.alive: dict[int, int] = {1262: 50, 1310: 60}
        self.started, self.stopped, self.probed = [], [], []
        self.start_error = ""
        self.geo = {"ip": "185.184.195.70", "country": "Netherlands", "flag": "🇳🇱"}
        self.geo_calls = 0
        self.orphans = 0
        self._next = 21500
        self.probe_hop: dict[int, int] = {}          # probe port -> hop index (of the configs built)
        self.hop_alive: dict[int, int] = {}          # hop index -> ms: a probe through that hop answers
        self.fail_once: set = set()                  # ports whose next probe fails (a timeout once)
        self.cand_port_url: dict[int, str] = {}      # auto-pick candidate probe port -> its URL
        self.cand_alive: dict[str, int] = {}         # URL -> ms: that candidate answers through the chain

    def signature(self, chain, via, urls, exit_port=None, bridge_port=None, node_hop=None, candidate_urls=None,
                  bridge_dests=None):
        return json.dumps([chain["hops"], via, chain.get("port"), urls, exit_port, bridge_port, node_hop,
                           candidate_urls] + ([sorted((int(i), [list(d) for d in v]) for i, v in bridge_dests.items())]
                                              if bridge_dests else []))

    def free_port(self):
        self._next += 1
        return self._next

    def build_chain_config(self, chain, hop1_port, urls, probe_ports, exit_port=None, bridge_port=None,
                           node_hop=None, candidates=None, bridge_dests=None):
        self.bridge_dests = bridge_dests                 # SPEC 15.7: the servers the bridge port may reach
        self.probe_hop.update({p: k for k, p in enumerate(probe_ports)})
        self.cands = candidates
        for items in (candidates or {}).values():
            self.cand_port_url.update({p: u for u, p in items})
        return {"chain": chain["id"], "via": hop1_port, "n_urls": len(urls), "probes": list(probe_ports),
                "exit_port": exit_port, "bridge_port": bridge_port, "node_hop": node_hop}

    def ChainProcess(self, chain_id, runtime_dir):
        return FakeProcess(self, chain_id, runtime_dir)

    def probe(self, port, timeout=8.0):
        self.probed.append(port)
        if port in self.fail_once:
            self.fail_once.discard(port)
            return False, None
        if port in self.cand_port_url:
            url = self.cand_port_url[port]
            return (True, self.cand_alive[url]) if url in self.cand_alive else (False, None)
        if port in self.probe_hop:
            k = self.probe_hop[port]
            return (True, self.hop_alive[k]) if k in self.hop_alive else (False, None)
        return (True, self.alive[port]) if port in self.alive else (False, None)

    def exit_ip(self, port, timeout=10.0):
        self.geo_calls += 1
        return dict(self.geo)

    def kill_orphans(self, runtime_dir):
        self.orphans += 1
        return 0


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# ── manifest / texts / host ──
class ManifestTest(unittest.TestCase):
    def test_manifest_loads(self):
        m = mod_host.load_manifest(MOD_DIR)
        self.assertEqual(m.id, "chains")
        self.assertEqual(m.api, 2)
        self.assertEqual(m.version, "1.0.0")
        self.assertTrue(m.service)
        self.assertEqual(m.icon, "⛓")
        self.assertEqual(m.name["ru"], "Цепочки")
        self.assertEqual(m.name["en"], "Chains")
        self.assertEqual(m.backup_files, ())
        self.assertEqual(m.ipc_commands, ())
        raw = json.loads((MOD_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["control_port"], 10196)
        self.assertEqual(m.control_port, int(os.environ["V2S_MOD_PORT_CHAINS"]))   # isolated in tests
        self.assertNotEqual(chains_console.CONSOLE_PORT, 10196)

    def test_texts_both_languages(self):
        ru, en = chains_texts.TEXTS["ru"], chains_texts.TEXTS["en"]
        self.assertEqual(set(ru), set(en))
        for text in ru.values():
            self.assertNotIn("«", text)
            self.assertNotIn("—", text)

    def test_modules_have_the_prefix(self):
        for f in MOD_DIR.glob("*.py"):
            self.assertTrue(f.name == "main.py" or f.name.startswith("chains_"), f.name)


class HostApiTest(unittest.TestCase):
    def test_node_conf_and_down(self):
        lines = []

        def send(line, timeout):
            lines.append(line)
            if line == "NODE_CONF Proxy-240":
                return json.dumps({"ok": True, "sid": "Proxy-240", "url": "wireguard://x"})
            if line == "NODE_LIST":
                return json.dumps({"ok": True, "nodes": [{"sid": "Proxy-1"}, "bad"]})
            return "UNKNOWN"
        h = chains_host.HostAPI(send)
        self.assertEqual(h.node_conf("Proxy-240")["url"], "wireguard://x")
        self.assertEqual(h.node_list(), [{"sid": "Proxy-1"}])
        self.assertIsNone(h.node_conf("Proxy-9"))                       # older host: UNKNOWN
        self.assertFalse(h.node_conf("a b")["ok"])                       # never sends a second argument
        self.assertNotIn("NODE_CONF a b", lines)
        down = chains_host.HostAPI(lambda line, timeout: None)
        self.assertIsNone(down.node_list())
        self.assertIsNone(down.node_conf("Proxy-1"))

    def test_node_conf_busy_host_gives_the_last_good_answer(self):
        """17.11.2026: a busy host (timeout / "gui busy") - the last good NODE_CONF; "no such node" is not covered."""
        replies = iter([json.dumps({"ok": True, "sid": "Proxy-7", "url": "wireguard://w"}), None,
                        json.dumps({"ok": False, "error": "gui busy"}),
                        json.dumps({"ok": False, "error": "no such node"})])
        h = chains_host.HostAPI(lambda line, timeout: next(replies))
        self.assertEqual(h.node_conf("Proxy-7")["url"], "wireguard://w")
        self.assertEqual(h.node_conf("Proxy-7")["url"], "wireguard://w")           # timeout
        self.assertEqual(h.node_conf("Proxy-7")["url"], "wireguard://w")           # gui busy
        self.assertEqual(h.node_conf("Proxy-7"), {"ok": False, "error": "no such node"})
        self.assertIsNone(chains_host.HostAPI(lambda line, timeout: None).node_conf("Proxy-7"))   # nothing cached

    def test_node_chain_bridge(self):
        lines = []
        answers = {"NODE_CHAIN_BRIDGE Proxy-240 chain-1 2000": json.dumps({"ok": True}),
                   "NODE_CHAIN_BRIDGE Proxy-240 - 0": json.dumps({"ok": True}),
                   "NODE_CHAIN_BRIDGE Proxy-9 chain-1 2000": json.dumps({"ok": False, "error": "no such node"})}

        def send(line, timeout):
            lines.append(line)
            return answers.get(line, "UNKNOWN")
        h = chains_host.HostAPI(send)
        self.assertEqual(h.node_chain_bridge("Proxy-240", "chain-1", 2000), {"ok": True})
        self.assertEqual(h.clear_chain_bridge("Proxy-240"), {"ok": True})
        self.assertEqual(h.node_chain_bridge("Proxy-9", "chain-1", 2000)["error"], "no such node")
        self.assertTrue(h.node_chain_bridge("Proxy-240", "chain-2", 2001)["old"])       # older host: UNKNOWN
        self.assertFalse(h.node_chain_bridge("Proxy 1", "chain-1", 2000)["ok"])          # never sent
        self.assertEqual(len(lines), 4)
        self.assertIsNone(chains_host.HostAPI(lambda line, timeout: None).clear_chain_bridge("Proxy-240"))


    def test_node_restart(self):
        lines = []
        h = chains_host.HostAPI(lambda line, timeout: (lines.append(line), json.dumps({"ok": True}))[1])
        self.assertEqual(h.node_restart(1311), {"ok": True})
        self.assertEqual(lines, ["NODE_RESTART 1311"])
        self.assertIsNone(chains_host.HostAPI(lambda line, timeout: None).node_restart(1311))


# ── picker ──
class PickerLogicTest(unittest.TestCase):
    def test_place_zero_has_groups_first(self):
        items = chains_picker.items([], 0, "insert", NODES, demo_apps())
        self.assertTrue(items[0].group)
        self.assertEqual(items[0].hop, {"kind": "group", "ref": "discord1.vless"})
        self.assertEqual(items[0].label, "Приложение1 › Discord · VLESS")
        self.assertTrue(all(not it.problem for it in items))             # anything can be bridge1

    def test_later_places_refuse_own_process_protos(self):
        hops = [chains_model.hop("proxy", "Proxy-1")]
        items = {it.key: it for it in chains_picker.items(hops, 1, "insert", NODES, demo_apps())}
        self.assertNotIn("group:discord1.vless", items)
        self.assertIn("своём процессе", items["proxy:Proxy-7"].problem)
        self.assertEqual(items["proxy:Proxy-240"].problem, "")
        self.assertIn("уже есть", items["proxy:Proxy-1"].problem)
        shown = chains_picker.filter_items(list(items.values()))
        self.assertEqual({it.key for it in shown[-2:]}, {"proxy:Proxy-1", "proxy:Proxy-7"})   # not allowed: last
        self.assertEqual([it.key for it in chains_picker.filter_items(list(items.values()), proto="wireguard")],
                         ["proxy:Proxy-240"])
        self.assertEqual([it.key for it in chains_picker.filter_items(list(items.values()), query="socks")],
                         ["proxy:Proxy-77"])

    def test_replace_keeps_the_hop_itself_allowed(self):
        hops = [chains_model.hop("proxy", "Proxy-1"), chains_model.hop("proxy", "Proxy-240")]
        items = {it.key: it for it in chains_picker.items(hops, 1, "replace", NODES, None)}
        self.assertEqual(items["proxy:Proxy-240"].problem, "")
        self.assertTrue(items["proxy:Proxy-1"].problem)


# ── Watcher ──
class WatcherTest(unittest.TestCase):
    def make(self, chains=None, apps=None, nodes=NODES):
        self.data = chains or demo_chains()
        self.apps = apps if apps is not None else demo_apps()
        self.host = FakeHost(nodes)
        self.rt = FakeRuntime()
        self.clock = Clock()
        self.saved_state = []
        self.saved = []
        self.slept = []
        self.w = chains_watcher.Watcher(
            self.host, load=lambda: json.loads(json.dumps(self.data)), load_apps=lambda: self.apps, rt=self.rt,
            runtime_dir=lambda: Path("rt"), save=self.save, save_state=lambda st: self.saved_state.append(
                json.loads(json.dumps(st))), load_state=lambda: {}, notify=lambda src: None, clock=self.clock,
            now_text=lambda: "2026-11-08T01:31:22", port_free=lambda p: True, sleep=self.slept.append)
        return self.w

    def save(self, data):
        self.data = chains_model.normalize(data)
        self.saved.append(self.data)
        return self.data

    def ids(self):
        return [c["id"] for c in self.data["chains"]]

    def test_starts_the_auto_chain_only_and_writes_state(self):
        w = self.make()
        self.rt.alive[1903] = 412
        self.assertEqual(w.step(), "done")
        c1, c2 = self.ids()
        self.assertEqual([s[0] for s in self.rt.started], [c1])          # c2 has no auto
        config = self.rt.started[0][1]
        self.assertEqual(config["via"], 1262)                             # first live proxy of discord1.vless
        self.assertEqual(len(config["probes"]), 2)                        # one probe port per hop
        st = self.saved_state[-1][c1]
        self.assertEqual((st["ok"], st["ping_ms"], st["hops"], st["via"], st["error"], st["ip"], st["flag"]),
                         (True, 412, [True, True], 1262, "", "185.184.195.70", "🇳🇱"))
        self.assertTrue(st["running"])
        self.assertEqual(st["at"], "2026-11-08T01:31:22")
        self.assertNotIn(c2, self.saved_state[-1])
        self.assertEqual(self.host.confs, ["Proxy-240"])

    def test_ping_of_the_chain_port(self):
        w = self.make()
        self.rt.alive[1903] = 412
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertEqual(st["ping_ms"], 412)
        self.assertTrue(st["ok"])

    def test_same_signature_no_restart_and_exit_ip_not_every_step(self):
        w = self.make()
        self.rt.alive[1903] = 400
        w.step()
        w.step()
        self.assertEqual(len(self.rt.started), 1)
        self.assertEqual(self.rt.geo_calls, 1)
        self.clock.now += chains_watcher.EXIT_IP_EVERY
        w.step()
        self.assertEqual(self.rt.geo_calls, 2)

    def test_restart_when_the_signature_changes(self):
        w = self.make()
        self.rt.alive[1903] = 400
        w.step()
        self.host.urls["Proxy-240"] = "wireguard://other@1.2.3.4:51820"
        w.step()
        self.assertEqual(len(self.rt.started), 2)
        self.assertEqual(self.rt.stopped, [self.ids()[0]])

    def test_via_falls_back_to_the_next_live_one(self):
        w = self.make()
        self.rt.alive[1903] = 400
        del self.rt.alive[1262]                                         # Proxy-1 dead, Proxy-2 alive
        w.step()
        self.assertEqual(self.rt.started[0][1]["via"], 1310)
        self.rt.alive[1262] = 10                                        # back: the current via is kept
        w.step()
        self.assertEqual(len(self.rt.started), 1)
        del self.rt.alive[1310]                                         # the current one dies: the next live one
        w.step()
        self.assertEqual(len(self.rt.started), 2)
        self.assertEqual(self.rt.started[1][1]["via"], 1262)
        self.assertEqual(self.saved_state[-1][self.ids()[0]]["via"], 1262)

    def test_changed_hops_with_dead_bridge_stop_the_old_process(self):
        # live 08.11.2026: bridge1 and the exit replaced, the new bridge1 dead - the old process kept :1901 going to
        # the old exit; now it is stopped and the state says why
        w = self.make()
        self.rt.alive[1903] = 400
        w.step()
        c1 = self.ids()[0]
        self.assertTrue(w.is_running(c1))
        chain = chains_model.find(self.data, c1)
        chain["hops"][0] = chains_model.hop("proxy", "Proxy-2")          # a new bridge1 that does not answer
        del self.rt.alive[1310]
        self.clock.now += 1000
        w.step()
        self.assertFalse(w.is_running(c1))
        self.assertIn(c1, self.rt.stopped)
        st = self.saved_state[-1][c1]
        self.assertFalse(st["ok"])
        self.assertFalse(st["running"])
        self.assertIn("bridge1", st["error"])

    def test_same_hops_with_dead_bridge_keep_the_process(self):
        w = self.make()
        self.rt.alive[1903] = 400
        w.step()
        c1 = self.ids()[0]
        self.rt.alive.pop(1262)
        self.rt.alive.pop(1310)
        self.clock.now += 1000
        w.step()
        self.assertTrue(w.is_running(c1))                                # the same chain: its via may come back
        self.assertNotIn(c1, self.rt.stopped)

    def test_auto_pick_exit_takes_the_lowest_ping(self):
        """Auto-pick (08.11.2026): the exit of chain 1 fails - the pool candidates are probed through the chain and
        the live one with the lowest ping becomes the exit; the chain restarts at once."""
        w = self.make()
        c1 = self.ids()[0]
        chain = chains_model.find(self.data, c1)
        chain["hops"][1] = {"kind": "proxy", "ref": "Proxy-240", "auto": True,
                            "pool": ["Proxy-240", "Proxy-77", "Proxy-2", "Proxy-7"]}
        self.rt.hop_alive = {0: 50}                                       # bridge1 answers, the exit does not
        self.rt.cand_alive = {URLS["Proxy-77"]: 300, URLS["Proxy-2"]: 90}
        w.step()
        self.assertEqual(sorted(u for u, _p in self.rt.cands[1]), sorted([URLS["Proxy-77"], URLS["Proxy-2"]]))
        self.assertNotIn("Proxy-7", self.host.confs)                      # OpenVPN: not a candidate
        chain = chains_model.find(self.data, c1)
        self.assertEqual(chain["hops"][1]["ref"], "Proxy-2")             # 90 ms < 300 ms
        self.assertTrue(chains_model.hop_auto(chain["hops"][1]))          # the pool stays
        st = self.saved_state[-1][c1]
        self.assertIn("автоподбор: Proxy-2", st["error"])
        self.assertNotIn(c1, w._retry_at)                                 # no back-off
        self.rt.alive[1903] = 120                                         # the new chain answers
        w.step()
        self.assertEqual(len(self.rt.started), 2)                         # restarted with the new exit
        self.assertTrue(self.saved_state[-1][c1]["ok"])
        self.assertEqual(sorted(u for u, _p in self.rt.cands[1]), sorted([URLS["Proxy-240"], URLS["Proxy-77"]]))

    def test_locked_hop_is_never_auto_picked(self):
        """🔒 (09.11.2026): the pinned exit fails - no candidates in xray, no repick, the usual error."""
        w = self.make()
        c1 = self.ids()[0]
        chains_model.find(self.data, c1)["hops"][1] = {"kind": "proxy", "ref": "Proxy-240", "auto": True,
                                                      "pool": ["Proxy-240", "Proxy-77", "Proxy-2"], "lock": True}
        self.rt.hop_alive = {0: 50}
        self.rt.cand_alive = {URLS["Proxy-77"]: 300, URLS["Proxy-2"]: 90}
        w.step()
        chain = chains_model.find(self.data, c1)
        self.assertEqual(chain["hops"][1]["ref"], "Proxy-240")
        self.assertFalse((self.rt.cands or {}).get(1))                  # no candidates in xray
        self.assertEqual(self.saved_state[-1][c1]["error"], "выход не отвечает")
        self.assertEqual(chain["hops"][1]["pool"], ["Proxy-240", "Proxy-77", "Proxy-2"])   # kept for later

    def test_auto_pick_with_no_live_candidate_backs_off(self):
        w = self.make()
        c1 = self.ids()[0]
        chains_model.find(self.data, c1)["hops"][1] = {"kind": "proxy", "ref": "Proxy-240", "auto": True,
                                                      "pool": ["Proxy-240", "Proxy-77"]}
        self.rt.hop_alive = {0: 50}
        w.step()
        self.assertEqual(chains_model.find(self.data, c1)["hops"][1]["ref"], "Proxy-240")
        self.assertIn("ни один прокси пула", self.saved_state[-1][c1]["error"])
        self.assertIn(c1, w._retry_at)

    def test_auto_pick_bridge1_takes_the_lowest_ping(self):
        nodes = NODES + [node("Proxy-3", 1263, "Швеция")]
        w = self.make(nodes=nodes)
        c2 = self.ids()[1]
        chain = chains_model.find(self.data, c2)
        chain["auto"] = True
        chain["hops"][0] = {"kind": "proxy", "ref": "Proxy-2", "auto": True,
                            "pool": ["Proxy-2", "Proxy-1", "Proxy-3"]}
        self.rt.alive = {1262: 200, 1263: 70, 1904: 100}                  # Proxy-2 (:1310) is dead
        w.step()
        chain = chains_model.find(self.data, c2)
        self.assertEqual(chain["hops"][0]["ref"], "Proxy-3")              # 70 ms < 200 ms
        started = [cfg for cid, cfg in self.rt.started if cid == c2]
        self.assertEqual(started[-1]["via"], 1263)
        self.assertTrue(self.saved_state[-1][c2]["ok"])

    def test_no_live_bridge_backs_off(self):
        w = self.make()
        self.rt.alive.clear()
        w.step()
        c1 = self.ids()[0]
        self.assertEqual(self.rt.started, [])
        self.assertIn("bridge1", self.saved_state[-1][c1]["error"])
        self.assertFalse(self.saved_state[-1][c1]["ok"])
        n = len(self.rt.probed)
        w.step()
        self.assertEqual(len(self.rt.probed), n)                        # backing off: no probes at all
        self.clock.now += 30
        w.step()
        self.assertGreater(len(self.rt.probed), n)

    def test_start_error_backoff_30_60_120_300(self):
        w = self.make()
        self.rt.start_error = "xray: config error"
        delays = []
        for _ in range(5):
            w.step()
            cid = self.ids()[0]
            delays.append(w._retry_at[cid] - self.clock.now)
            self.clock.now = w._retry_at[cid]
        self.assertEqual(delays, [30.0, 60.0, 120.0, 300.0, 300.0])
        self.assertEqual(self.saved_state[-1][self.ids()[0]]["error"], "xray: config error")
        self.rt.start_error = ""
        self.rt.alive[1903] = 100
        w.step()
        self.assertNotIn(self.ids()[0], w._retry_at)
        self.assertEqual(self.saved_state[-1][self.ids()[0]]["error"], "")

    def test_dead_exit_named_and_restarted_after_the_back_off(self):
        w = self.make()
        w.step()                                                         # 1903 does not answer
        c1 = self.ids()[0]
        st = self.saved_state[-1][c1]
        self.assertEqual(st["hops"], [False, False])                     # the probe ports do not answer either
        self.assertEqual(st["error"], "bridge1 не отвечает")
        self.rt.hop_alive[0] = 70                                        # hop 1 answers, the exit not
        w.step()
        self.assertEqual(len(self.rt.started), 1)                        # backing off
        self.clock.now += 30
        w.step()
        self.assertEqual(len(self.rt.started), 2)                        # restarted after the back-off
        st = self.saved_state[-1][c1]
        self.assertEqual(st["hops"], [True, False])
        self.assertEqual(st["error"], "выход не отвечает")

    def test_missing_url_is_an_error(self):
        w = self.make()
        del self.host.urls["Proxy-240"]
        w.step()
        self.assertEqual(self.rt.started, [])
        self.assertEqual(self.saved_state[-1][self.ids()[0]]["error"], "выход: нет в vless2socks")

    def test_host_down_changes_nothing(self):
        w = self.make(nodes=None)
        self.assertEqual(w.step(), "host_down")
        self.assertEqual(self.rt.started, [])
        self.assertEqual(self.saved_state, [])

    def test_stopped_hop1_node_started_once_a_minute(self):
        nodes = [dict(n, running=False) if n["sid"] == "Proxy-1" else n for n in NODES]
        w = self.make(nodes=nodes)
        w.step()
        w.step()
        self.assertEqual(self.host.started, [1262])
        self.clock.now += chains_watcher.START_GAP
        w.step()
        self.assertEqual(self.host.started, [1262, 1262])
        self.assertEqual(self.rt.started[0][1]["via"], 1310)            # meanwhile through the running one

    def test_hand_start_and_stop(self):
        w = self.make()
        c1, c2 = self.ids()
        w.manual_start(c2)
        w.step()
        self.assertEqual(sorted(s[0] for s in self.rt.started), sorted([c1, c2]))
        started_c2 = [s for s in self.rt.started if s[0] == c2]         # chains start in parallel: any order
        self.assertEqual(started_c2[-1][1]["via"], 1310)                 # Proxy-2 is hop 1 of c2
        w.manual_stop(c1)                                               # auto, but stopped by hand: stays down
        self.assertIn(c1, self.rt.stopped)
        self.assertFalse(w.state_of(c1)["running"])
        w.step()
        self.assertFalse(w.is_running(c1))
        w.manual_start(c1)
        w.step()
        self.assertTrue(w.is_running(c1))

    def test_chain_not_needed_or_deleted_is_stopped(self):
        w = self.make()
        self.rt.alive[1903] = 1
        w.step()
        c1 = self.ids()[0]
        self.data["chains"][0]["auto"] = False
        w.step()
        self.assertEqual(self.rt.stopped, [c1])
        self.data["chains"][0]["auto"] = True
        w.step()
        chains_model.remove_chain(self.data, c1)
        w.step()
        self.assertEqual(self.rt.stopped, [c1, c1])
        self.assertNotIn(c1, self.saved_state[-1])

    def test_chain_used_by_an_auto_app_is_kept_up(self):
        chains = demo_chains()
        c2 = chains["chains"][1]["id"]
        apps = demo_apps()
        app = apps["instances"][0]["apps"][0]
        app["subs"].append({"proto": "chain", "proxies": [c2]})
        w = self.make(chains=chains, apps=apps)
        w.step()
        self.assertIn(c2, [s[0] for s in self.rt.started])
        apps["watcher"] = False                                         # the apps Watcher off: not needed
        w.step()
        self.assertIn(c2, self.rt.stopped)

    def test_port_given_at_the_first_start(self):
        chains = demo_chains()
        chains["chains"][0]["port"] = 0
        w = self.make(chains=chains)
        w.step()
        self.assertEqual(self.data["chains"][0]["port"], 1900)
        self.assertEqual(len(self.saved), 1)

    def test_check_skips_the_back_off(self):
        w = self.make()
        self.rt.alive.clear()
        w.step()
        n = len(self.rt.probed)
        w.check(self.ids()[0])
        w.step()
        self.assertGreater(len(self.rt.probed), n)

    def test_loop_kills_orphans_first_and_stop_stops_all(self):
        w = self.make()
        w._stop.set()
        w.run_loop()
        self.assertEqual(self.rt.orphans, 1)
        w._stop.clear()
        w.step()
        w.stop()
        self.assertEqual(self.rt.stopped, [self.ids()[0]])
        self.assertFalse(self.saved_state[-1][self.ids()[0]]["running"])

    def test_url_never_logged(self):
        logs = []
        w = self.make()
        w.log = logs.append
        self.rt.alive[1903] = 1
        w.step()
        self.host.urls["Proxy-240"] = "wireguard://second@1.2.3.4:1"
        w.step()
        self.assertFalse([m for m in logs if "secret" in m or "://" in m])


class ExitNodeWatcherTest(unittest.TestCase):
    """MODS_CONTRACT "Exit node": a busy WireGuard exit rides the chain on its own socket."""
    make, save, ids = WatcherTest.make, WatcherTest.save, WatcherTest.ids

    def make_busy(self, **kw):
        nodes = [dict(n, running=True, **kw) if n["sid"] == "Proxy-240" else dict(n) for n in NODES]
        w = self.make(nodes=nodes)
        self.rt.alive[1903] = 300
        return w

    def exit_node(self):
        return next(n for n in self.host.nodes if n["sid"] == "Proxy-240")

    def test_busy_exit_rides_the_chain(self):
        w = self.make_busy()
        self.assertEqual(w.step(), "done")
        c1 = self.ids()[0]
        chain = chains_model.find(self.data, c1)
        self.assertTrue(chain["exit_node"])
        self.assertEqual(chain["bridge_port"], 2000)                       # allocated and saved
        self.assertEqual(self.host.bridges, [("Proxy-240", c1, 2000)])
        config = self.rt.started[-1][1]
        self.assertEqual((config["exit_port"], config["bridge_port"], config["n_urls"]), (1340, 2000, 0))
        self.assertEqual(config["n_urls"], 0)                             # the exit is not dialled by the chain;
        self.assertIn("Proxy-240", self.host.confs)                       # its link: only bridge-in's server (15.7)
        st = self.saved_state[-1][c1]
        self.assertEqual((st["error"], st["ok"], st["hops"]), ("", True, [True, True]))
        self.assertEqual(self.host.started, [])                           # the node runs already
        w.step()                                                          # NODE_LIST shows the bridge: nothing new
        self.assertEqual(self.host.bridges, [("Proxy-240", c1, 2000)])
        self.assertEqual(len(self.rt.started), 1)

    def test_probe_n_goes_through_the_exit_node(self):
        w = self.make_busy()
        del self.rt.alive[1903]
        self.rt.hop_alive = {0: 40}                                       # bridge1 answers, the exit node does not
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertEqual((st["hops"], st["error"]), ([True, False], "выход не отвечает"))

    def test_stopped_exit_node_is_started_once_a_minute(self):
        w = self.make_busy(chain_bridge={"chain": "chain-1", "port": 2000, "name": "x"})
        self.exit_node()["running"] = False
        self.data["chains"][0]["bridge_port"] = 2000
        w.step()
        self.assertTrue(chains_model.find(self.data, "chain-1")["exit_node"])   # rides this chain: still the mode
        self.assertEqual(self.host.bridges, [])
        self.assertEqual(self.host.started.count(1340), 1)
        self.clock.now += 30
        w.check()
        w.step()
        self.assertEqual(self.host.started.count(1340), 1)
        self.clock.now += 31
        w.check()
        w.step()
        self.assertEqual(self.host.started.count(1340), 2)

    def test_hand_stop_clears_and_hand_start_sets_again(self):
        w = self.make_busy()
        w.step()
        c1 = self.ids()[0]
        w.manual_stop(c1)
        self.assertEqual(self.host.bridges[-1], ("Proxy-240", "-", 0))
        self.assertIsNone(self.exit_node().get("chain_bridge"))
        self.clock.now += 61
        w.step()
        self.assertEqual(len(self.host.bridges), 2)                        # held: not set again
        w.manual_start(c1)
        w.step()
        self.assertEqual(self.host.bridges[-1], ("Proxy-240", c1, 2000))

    def test_new_exit_or_deleted_chain_clears(self):
        w = self.make_busy()
        w.step()
        c1 = self.ids()[0]
        self.data["chains"][0]["hops"][1] = chains_model.hop("proxy", "Proxy-77")   # the exit changed
        w.step()
        self.assertEqual(self.host.bridges[-1], ("Proxy-240", "-", 0))
        self.assertFalse(chains_model.find(self.data, c1)["exit_node"])
        self.exit_node()["chain_bridge"] = {"chain": c1, "port": 2000, "name": "x"}
        self.data["chains"] = self.data["chains"][1:]                      # deleted
        self.clock.now += 61
        w.step()
        self.assertEqual(self.host.bridges[-1], ("Proxy-240", "-", 0))
        self.assertEqual(len(self.host.bridges), 3)

    def test_sole_bridge_removed_the_exit_alone_runs_via_its_socket(self):
        """13.11.2026: the only bridge removed - the chain of one hop (the exit node) leaves exit-node mode, the
        node leaves the chain bridge, the chain runs with bridge1 = the node's own socket."""
        w = self.make_busy()
        w.step()
        c1 = self.ids()[0]
        self.assertEqual(self.host.bridges, [("Proxy-240", c1, 2000)])
        self.data["chains"][0]["hops"] = self.data["chains"][0]["hops"][1:]
        self.rt.alive[1340] = 80                                          # the node answers on its own route
        w.step()
        chain = chains_model.find(self.data, c1)
        self.assertEqual([h["ref"] for h in chain["hops"]], ["Proxy-240"])
        self.assertFalse(chain["exit_node"])
        self.assertEqual(chains_model.node_index(chain), 0)
        self.assertEqual(self.host.bridges[-1], ("Proxy-240", "-", 0))       # the node goes its own route
        config = self.rt.started[-1][1]
        self.assertEqual((config["via"], config["exit_port"], config["n_urls"]), (1340, None, 0))
        st = self.saved_state[-1][c1]
        self.assertEqual((st["error"], st["ok"], st["hops"]), ("", True, [True]))

    def test_mod_exit_keeps_the_bridge(self):
        w = self.make_busy()
        w.step()
        n = len(self.host.bridges)
        w.stop()
        self.assertEqual(len(self.host.bridges), n)
        self.assertEqual(self.exit_node()["chain_bridge"]["chain"], self.ids()[0])

    def test_old_host_without_the_command(self):
        w = self.make_busy()
        self.host.old = True
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertEqual(st["error"], "vless2socks старый: нет NODE_CHAIN_BRIDGE")
        self.assertEqual(self.rt.started, [])

    def test_exit_node_is_restarted_after_every_chain_start(self):
        """Live bug 08.11.2026: after a (re)start of the chain the exit node kept a dead WireGuard session to the
        bridge port until it was restarted by hand."""
        w = self.make_busy()
        w.step()
        self.assertEqual(self.host.restarts, [1340])                      # the chain started: NODE_RESTART
        n = len(self.rt.started)
        self.clock.now += 61
        w.check()
        w.step()                                                          # no restart of the chain: no node restart
        self.assertEqual(len(self.rt.started), n)
        self.assertEqual(self.host.restarts, [1340])
        self.w.procs[self.ids()[0]].up = False                            # the chain process died: started again
        self.clock.now += 61
        w.check()
        w.step()
        self.assertEqual(len(self.rt.started), n + 1)
        self.assertEqual(self.host.restarts, [1340, 1340])

    def test_exit_node_restart_waits_for_a_transitioning_node(self):
        w = self.make_busy()
        node = self.exit_node()
        node["transitioning"] = True                                      # NODE_CHAIN_BRIDGE restarts it now
        calls = []

        def settle(sec):
            calls.append(sec)
            if len(calls) == 3:
                node["transitioning"] = False
        w.sleep = settle
        w.step()
        self.assertEqual(self.host.restarts, [1340])
        self.assertGreaterEqual(len(calls), 3)

    def test_busy_wg_in_the_middle_rides_the_chain(self):
        """Variant 2 (live 08.11.2026: ARGENTINA -> wg-NL-FREE-30 (node :1312 runs) -> SystemProxy_PaidGermany):
        the WireGuard hop in the middle is the node - bridged, its URL not asked, the exit dialled through it."""
        w = self.make_busy()
        chain = chains_model.find(self.data, self.ids()[0])
        chain["hops"] = [chains_model.hop("group", "discord1.vless"), chains_model.hop("proxy", "Proxy-240"),
                         chains_model.hop("proxy", "Proxy-77")]
        w.step()
        chain = chains_model.find(self.data, self.ids()[0])
        self.assertEqual((chain["node_hop"], chain["exit_node"]), (1, True))
        cfg = self.rt.started[-1][1]
        self.assertEqual((cfg["exit_port"], cfg["node_hop"], cfg["n_urls"]), (1340, 1, 1))   # only Proxy-77 dialled
        self.assertIn("Proxy-240", self.host.confs)                       # the node: only bridge-in's server (15.7)
        self.assertIn("Proxy-77", self.host.confs)
        self.assertEqual(self.host.bridges[-1], ("Proxy-240", chain["id"], chain["bridge_port"]))
        self.assertEqual(self.host.restarts, [1340])                     # the node after the chain start
        w.step()
        self.assertEqual(len(self.rt.started), 1)                          # stable: no restart loop
        self.assertFalse([b for b in self.host.bridges if b[2] == 0])     # its bridge is never cleared

    def test_amneziawg_in_the_middle_is_the_node_hop(self):
        """08.11.2026: an AmneziaWG hop 2..N (stopped or not) is the node hop - its own mihomo dials through the
        chain's bridge port; its URL is never asked (the chain's xray does not dial it)."""
        nodes = NODES + [node("Proxy-88", 1388, "WARPv2_65", proto="amneziawg", running=False)]
        w = self.make(nodes=nodes)
        self.host.urls["Proxy-88"] = "amneziawg://k@203.0.113.88:4500"
        self.rt.alive[1903] = 300
        chain = chains_model.find(self.data, self.ids()[0])
        chain["hops"] = [chains_model.hop("group", "discord1.vless"), chains_model.hop("proxy", "Proxy-88"),
                         chains_model.hop("proxy", "Proxy-77")]
        w.step()
        chain = chains_model.find(self.data, self.ids()[0])
        self.assertEqual(chain["node_hop"], 1)
        cfg = self.rt.started[-1][1]
        self.assertEqual((cfg["exit_port"], cfg["node_hop"], cfg["n_urls"]), (1388, 1, 1))
        self.assertEqual(self.rt.bridge_dests, {1: [("203.0.113.88", 4500)]})   # its link: only for bridge-in (15.7)
        self.assertEqual(self.host.bridges[-1], ("Proxy-88", chain["id"], chain["bridge_port"]))
        self.assertIn(1388, self.host.started)                           # the stopped node is started

    def test_stopped_exit_node_is_not_restarted(self):
        w = self.make_busy(chain_bridge={"chain": "chain-1", "port": 2000, "name": "x"})
        self.exit_node()["running"] = False                               # rides this chain, stopped
        self.data["chains"][0]["bridge_port"] = 2000
        w.step()
        self.assertEqual(self.host.restarts, [])
        self.assertIn(1340, self.host.started)                            # NODE_START instead

    def test_free_exit_is_never_restarted(self):
        w = self.make()
        self.rt.alive[1903] = 300
        w.step()
        self.assertEqual(self.host.restarts, [])

    def test_exit_riding_another_chain_is_refused(self):
        w = self.make_busy(chain_bridge={"chain": "chain-2", "port": 2001, "name": "B"})
        self.data["chains"][1]["hops"][1] = chains_model.hop("proxy", "Proxy-240")   # chain-2: the same exit
        self.data["chains"][1]["auto"] = True
        w.step()
        st = self.saved_state[-1]
        self.assertIn("уже едет по цепочке", st["chain-1"]["error"])
        self.assertEqual(self.host.bridges, [("Proxy-240", "chain-2", 2000)])   # chain-2 keeps its exit node


BRIDGE_NODES = [dict(n, bridge=n["sid"] in ("Proxy-1", "Proxy-2")) for n in NODES]   # NODE_LIST "bridge"


def onbridge_chains(node_sid="Proxy-77", nodes=BRIDGE_NODES, **kw):
    d = chains_model.empty()
    chains_model.make_onbridge_chain(d, node_sid, nodes, **kw)
    return chains_model.normalize(d)


class OnBridgeWatcherTest(unittest.TestCase):
    """On-Bridge via chains (stage 2): the service chain of a node - node mode, the bridge auto-picked from the
    dynamic pool, strict without a live bridge."""
    make, save, ids = WatcherTest.make, WatcherTest.save, WatcherTest.ids

    def make_ob(self, **kw):
        w = self.make(chains=onbridge_chains(**kw), nodes=BRIDGE_NODES)
        self.rt.alive[1900] = 120
        return w

    def chain(self):
        return self.data["chains"][0]

    def node(self, sid):
        return next(n for n in self.host.nodes if n["sid"] == sid)

    def test_service_chain_runs_in_node_mode(self):
        w = self.make_ob()
        self.assertEqual(w.step(), "done")
        cid = self.ids()[0]
        self.assertEqual(self.host.bridges, [("Proxy-77", cid, 2000)])           # the node rides the chain
        self.assertEqual(self.host.started, [1377])                               # the stopped node is started
        config = self.rt.started[-1][1]
        self.assertEqual((config["via"], config["exit_port"], config["bridge_port"], config["node_hop"],
                          config["n_urls"]), (1262, 1377, 2000, 1, 0))
        # the node is not dialled (n_urls 0): its link is read only for the server bridge-in may reach (SPEC 15.7)
        self.assertEqual(self.host.confs, ["Proxy-77"])
        self.assertEqual(self.rt.bridge_dests, {1: [("5.6.7.8", 1080)]})
        st = self.saved_state[-1][cid]
        self.assertEqual((st["ok"], st["error"]), (True, ""))

    def test_node_without_link_does_not_open_the_bridge(self):
        """SPEC 15.7, fail closed: no link of the node hop - no server for bridge-in - the chain does not start."""
        w = self.make_ob()
        del self.host.urls["Proxy-77"]
        w.step()
        self.assertEqual(self.rt.started, [])
        st = self.saved_state[-1][self.ids()[0]]
        self.assertFalse(st["ok"])
        self.assertIn("нет данных прокси", st["error"])

    def test_dead_bridge_is_repicked_by_ping(self):
        w = self.make_ob()
        w.step()
        del self.rt.alive[1262]
        self.clock.now += 61
        w.check()
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-2")             # saved
        self.assertEqual(self.rt.started[-1][1]["via"], 1310)
        self.assertEqual(self.chain()["hops"][0]["pool_source"], "bridge")       # the pool keys stay

    def test_sp_node_never_rides_a_russian_bridge(self):
        """08.11.2026: the service chain of a System_Proxy node sat on 02-Russia - the geo rule moves it to an
        allowed bridge at once."""
        nodes = [dict(n, country="Germany", flag="🇩🇪") for n in BRIDGE_NODES]
        nodes = [dict(n, country="Russia", flag="🇷🇺") if n["sid"] == "Proxy-1" else
                 dict(n, system_proxy=True) if n["sid"] == "Proxy-77" else n for n in nodes]
        with mock.patch.object(chains_model, "geo_block_on", return_value=True):
            w = self.make(chains=onbridge_chains(nodes=BRIDGE_NODES), nodes=nodes)
            self.rt.alive[1900] = 120
            self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")         # made on the Russian one
            w.step()
            self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-2")
            self.assertEqual(self.rt.started[-1][1]["via"], 1310)
            for n in self.host.nodes:                                          # no allowed bridge left
                if n["sid"] == "Proxy-2":
                    n["country"], n["flag"] = "Belarus", "🇧🇾"
            w.check()
            w.step()
            cid = self.ids()[0]
            self.assertFalse(w.is_running(cid))
            self.assertIn("bridge1", self.saved_state[-1][cid]["error"])
        with mock.patch.object(chains_model, "geo_block_on", return_value=False):   # protection off: allowed
            self.clock.now += 600
            w.check()
            w.step()
            self.assertTrue(w.is_running(self.ids()[0]))

    def test_manual_forbidden_hop_stops_an_sp_chain(self):
        w = self.make()
        c1 = self.ids()[0]
        chains_model.find(self.data, c1)["hops"] = [chains_model.hop("proxy", "Proxy-1"),
                                                    chains_model.hop("proxy", "Proxy-77")]
        for n in self.host.nodes:
            n["country"], n["flag"] = ("Russia", "🇷🇺") if n["sid"] == "Proxy-1" else ("Germany", "🇩🇪")
            if n["sid"] == "Proxy-77":
                n["system_proxy"] = True
        self.rt.alive[1903] = 100
        with mock.patch.object(chains_model, "geo_block_on", return_value=True):
            w.step()
        self.assertFalse(w.is_running(c1))
        self.assertIn("запрещено для цепочек SystemProfile", self.saved_state[-1][c1]["error"])

    def test_hand_stop_of_a_service_chain_keeps_the_node_on_the_bridge(self):
        w = self.make_ob()
        w.step()
        cid = self.ids()[0]
        self.assertEqual(self.node("Proxy-77")["chain_bridge"]["chain"], cid)
        w.manual_stop(cid)
        self.clock.now += 61
        w.step()
        self.assertFalse(w.is_running(cid))
        self.assertEqual(self.node("Proxy-77")["chain_bridge"]["chain"], cid)   # waits on the bridge, never direct
        self.assertFalse([b for b in self.host.bridges if b[2] == 0])

    def test_bridge_that_does_not_carry_the_node_is_rotated(self):
        """Live 08.11.2026: the bridge answers, the node behind it does not (WireGuard blocked on that bridge) -
        the bridge is marked for this chain and the next live bridge of the pool takes its place at once."""
        w = self.make_ob()
        w.step()
        cid = self.ids()[0]
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")
        del self.rt.alive[1900]                                                   # the chain does not answer
        self.rt.hop_alive = {0: 40}                                               # bridge1 does, the node not
        self.clock.now += 61
        w.check()
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-2")             # the other live bridge
        self.assertIn("мост не довозит узел", self.saved_state[-1][cid]["error"])
        self.assertNotIn(cid, w._retry_at)                                        # no back-off
        self.rt.alive[1900] = 150                                                 # carried now
        self.rt.hop_alive = {0: 40, 1: 150}
        w.step()
        self.assertEqual(self.rt.started[-1][1]["via"], 1310)
        self.assertTrue(self.saved_state[-1][cid]["ok"])
        del self.rt.alive[1900]                                                   # this one fails too
        self.rt.hop_alive = {0: 40}
        self.clock.now += 61
        w.check()
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-2")             # Proxy-1 is still marked
        self.assertIn("ни один другой живой мост", self.saved_state[-1][cid]["error"])
        self.clock.now += 601                                                     # the mark expires
        self.assertNotIn("Proxy-1", w._bad(cid))

    def test_bridge_that_left_the_pool_is_replaced_at_once(self):
        w = self.make_ob()
        w.step()
        self.node("Proxy-1")["bridge"] = False                                    # the flag Bridge taken off
        self.clock.now += 1                                                       # no check(), no back-off wait
        w.step()
        first = self.chain()["hops"][0]
        self.assertEqual((first["ref"], first["pool"]), ("Proxy-2", ["Proxy-2"]))
        self.assertEqual(self.rt.started[-1][1]["via"], 1310)
        self.node("Proxy-1")["bridge"] = True                                     # back: joins the pool again
        w.step()
        self.assertEqual(self.chain()["hops"][0]["pool"], ["Proxy-1", "Proxy-2"])
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-2")             # the working bridge stays

    def test_excluded_bridge_is_replaced(self):
        w = self.make_ob()
        w.step()
        chains_model.set_onbridge_pool(self.data, "Proxy-77", exclude=["Proxy-1", "Proxy-2"])
        self.data["chains"][0]["hops"][0]["ref"] = "Proxy-1"                     # as if it stayed
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertTrue(st["error"].startswith("bridge1: нет живого моста - в пуле нет мостов"), st["error"])

    def test_no_live_bridge_the_node_waits_on_the_chain(self):
        w = self.make_ob()
        self.rt.alive = {}
        w.step()
        cid = self.ids()[0]
        st = self.saved_state[-1][cid]
        self.assertTrue(st["error"].startswith("bridge1: нет живого моста"), st["error"])
        self.assertIn("другие мосты пула не отвечают", st["error"])
        self.assertEqual(self.host.bridges, [("Proxy-77", cid, 2000)])          # strict: never direct
        self.assertEqual(self.host.started, [])                                   # not started onto nothing
        self.assertEqual(self.rt.started, [])
        self.rt.alive = {1310: 70, 1900: 100}                                     # a bridge came back
        self.clock.now += 31
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-2")
        self.assertEqual(self.rt.started[-1][1]["via"], 1310)
        self.assertEqual(self.saved_state[-1][cid]["error"], "")

    def test_deleted_service_chain_clears_the_bridge(self):
        w = self.make_ob()
        w.step()
        chains_model.remove_onbridge_chain(self.data, "Proxy-77")
        self.clock.now += 61
        w.step()
        self.assertEqual(self.host.bridges[-1], ("Proxy-77", "-", 0))


class ProbeAgreementTest(unittest.TestCase):
    """A probe is tried up to PROBE_TRIES times within PROBE_BUDGET_S; the result, the hops and the error agree (live 08.11.2026: "hops":
    [true, true] with "ok": false and "выход не отвечает")."""
    make, save, ids = WatcherTest.make, WatcherTest.save, WatcherTest.ids

    def test_one_timeout_is_tried_again(self):
        w = self.make()
        self.rt.alive[1903] = 412
        self.rt.fail_once.add(1903)
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertEqual((st["ok"], st["hops"], st["error"], st["ping_ms"]), (True, [True, True], "", 412))
        self.assertEqual(self.rt.probed.count(1903), 2)
        self.assertEqual(self.slept, [chains_watcher.PROBE_RETRY_PAUSE_S])

    def test_three_tries_within_the_budget(self):
        """Decision of the user 09.11.2026: 3 tries in all, every try of one probe within 15 s."""
        w = self.make()
        timeouts = []
        real = self.rt.probe

        def probe(port, timeout=8.0):
            timeouts.append(timeout)
            self.clock.now += timeout                                    # a try that times out takes its time
            return False, None
        self.rt.probe = probe
        w.sleep = lambda s: setattr(self.clock, "now", self.clock.now + s)    # a pause takes its time too
        start = self.clock.now
        try:
            self.assertEqual(w._probe(1903, chains_watcher.PROBE_S), (False, None))
        finally:
            self.rt.probe = real
        self.assertEqual(len(timeouts), chains_watcher.PROBE_TRIES)
        self.assertLessEqual(self.clock.now - start, chains_watcher.PROBE_BUDGET_S + 1e-6)
        # 17.11.2026: the first try gets the whole timeout (not budget / 3 = 4.3 s - live bridges answer in 3-6 s
        # under load), the retries share the rest
        self.assertEqual(timeouts[0], chains_watcher.PROBE_S)
        self.assertGreaterEqual(chains_watcher.VIA_PROBE_S, 8.0)
        timeouts.clear()
        calls = iter([(False, None), (True, 210)])
        self.rt.probe = lambda port, timeout=8.0: (timeouts.append(timeout), next(calls))[1]
        try:
            self.assertEqual(w._probe(1903, chains_watcher.VIA_PROBE_S), (True, 210))
        finally:
            self.rt.probe = real
        self.assertEqual(len(timeouts), 2)

    def test_last_hop_answers_so_the_chain_does(self):
        w = self.make()
        self.rt.hop_alive = {0: 40, 1: 300}                               # the chain port never answers
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertEqual((st["ok"], st["hops"], st["error"], st["ping_ms"]), (True, [True, True], "", 300))

    def test_failed_chain_names_the_broken_hop(self):
        w = self.make()
        self.rt.hop_alive = {0: 40}
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertEqual((st["ok"], st["hops"], st["error"]), (False, [True, False], "выход не отвечает"))
        self.assertEqual(self.rt.probed.count(1903), chains_watcher.PROBE_TRIES)


class CheckHopTest(unittest.TestCase):
    """Watcher.check_hop - the manual check of one globe (a click)."""
    make, save, ids = WatcherTest.make, WatcherTest.save, WatcherTest.ids

    def started(self):
        w = self.make()
        self.rt.alive[1903] = 412
        w.step()
        self.cid = self.ids()[0]
        self.probes = w.probe_ports[self.cid]
        self.rt.probed.clear()
        return w

    def test_running_chain(self):
        w = self.started()
        self.assertTrue(w.check_hop(self.cid, -1))
        self.assertEqual(self.rt.probed, [1903])
        self.assertTrue(w.check_hop(self.cid, 0))
        self.assertEqual(self.rt.probed[-1], 1262)                         # via: the hop-1 node port
        self.rt.hop_alive = {0: 40}
        self.assertFalse(w.check_hop(self.cid, 1))
        self.assertEqual(self.rt.probed[-1], self.probes[1])              # probe-2
        st = w.state_of(self.cid)
        self.assertEqual((st["ok"], st["hops"], st["error"]), (False, [True, False], "выход не отвечает"))
        self.assertEqual(self.saved_state[-1][self.cid]["error"], "выход не отвечает")   # stored
        self.rt.hop_alive = {0: 40, 1: 280}
        self.assertTrue(w.check_hop(self.cid, 1))                          # the exit answers: the chain does
        st = w.state_of(self.cid)
        self.assertEqual((st["ok"], st["hops"], st["error"], st["ping_ms"]), (True, [True, True], "", 280))
        del self.rt.alive[1903]
        self.assertFalse(w.check_hop(self.cid, -1))
        st = w.state_of(self.cid)
        self.assertFalse(st["ok"])
        self.assertTrue(st["error"])
        self.assertNotEqual(st["hops"], [True, True])                     # never all true with a dead chain

    def test_stopped_chain(self):
        w = self.make()
        c1, c2 = self.ids()                                               # c2 (no auto) is not running
        self.assertTrue(w.check_hop(c2, 0))                                # hop 1: the node port (Proxy-2, :1310)
        self.assertEqual(self.rt.probed, [1310])
        self.assertFalse(w.check_hop(c2, 1))                               # the others: no chain, failed at once
        self.assertFalse(w.check_hop(c2, -1))
        self.assertEqual(self.rt.probed, [1310])
        self.assertEqual(self.saved_state, [])                            # nothing stored for a stopped chain
        self.assertFalse(w.check_hop("chain-99", 0))
        self.assertFalse(w.check_hop(c2, 5))

    def test_probe_exception_is_a_failure(self):
        w = self.started()
        with mock.patch.object(self.rt, "probe", side_effect=OSError("boom")):
            self.assertFalse(w.check_hop(self.cid, -1))


# ── the window, withdrawn ──
class FakeWatcher:
    def __init__(self):
        self.state = {}
        self.running = set()
        self.calls = []

    def snapshot(self):
        return {"chains": json.loads(json.dumps(self.state)), "result": "", "host": True}

    def is_running(self, cid):
        return cid in self.running

    def wake(self):
        self.calls.append("wake")

    def start(self):
        return self

    def stop(self):
        self.calls.append("stop")

    def manual_start(self, cid):
        self.calls.append(("start", cid))

    def manual_stop(self, cid):
        self.calls.append(("stop", cid))

    def check(self, cid=None):
        self.calls.append(("check", cid))

    def check_hop(self, cid, index):
        self.calls.append(("check_hop", cid, index))
        if isinstance(self.hop_result, Exception):
            raise self.hop_result
        return self.hop_result

    hop_result = True


def _tk_patches(test):
    for p in (mock.patch.object(chains_console.ChainsConsole, "_start_server"),
              mock.patch.object(chains_console.ChainsConsole, "_start_tray"),
              mock.patch.object(chains_console.ChainsConsole, "_start_workers"),
              mock.patch.object(chains_console, "icon_path", return_value=None),
              mock.patch.object(chains_console, "_set_app_id"),
              mock.patch.object(chains_console, "_set_dpi_aware"),
              mock.patch.object(chains_model, "notify")):
        test.mocks = getattr(test, "mocks", []) + [p.start()]
        test.addCleanup(p.stop)


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        _tk_patches(self)
        self.notify = self.mocks[-1]
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(demo_apps())
        chains_model.save(demo_chains())
        self.c1, self.c2 = [c["id"] for c in chains_model.load()["chains"]]
        self.watcher = FakeWatcher()
        self.watcher.state = {self.c1: {"ok": True, "ping_ms": 412, "ip": "185.184.195.70", "flag": "🇳🇱",
                                        "at": "2026-11-08T01:31:22", "hops": [True, True], "via": 1262,
                                        "error": "", "running": True}}
        self.watcher.running = {self.c1}
        self.app = chains_console.ChainsConsole(background=True, host=FakeHost(), watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.addCleanup(self._cancel_timers)
        self.app.nodes = NODES
        self.app.render()

    def saved(self):
        return chains_model.load()

    def _cancel_timers(self):
        """Every pending `after` of this root (FOCUS light, red globes): never fired into a later test's root."""
        root = self.app.root
        for job in root.tk.splitlist(root.tk.call("after", "info")):
            try:
                root.tk.call("after", "cancel", job)     # the command itself goes with its widget
            except Exception:
                pass

    def test_nested_chain_mini_line_focuses_it(self):
        """A chain inside a chain: bridge1 of chain 2 is the exit node of chain 1 (exit-node mode)."""
        a = self.app
        data = chains_model.load()
        c1, c2 = data["chains"]
        c1["exit_node"], c1["bridge_port"] = True, 2000
        c2["hops"][0] = chains_model.hop("proxy", "Proxy-240")
        a.data = chains_model.save(data)
        a._data_json = chains_console._dump(a.data)          # as reload() does (the merge base)
        a.nodes = [dict(n, running=True, chain_bridge={"chain": self.c1, "port": 2000, "name": "x"})
                   if n["sid"] == "Proxy-240" else n for n in NODES]
        a.render()
        s1, s2 = a.strips[self.c1], a.strips[self.c2]
        self.assertEqual(s1.widgets["hop_proto:1"].cget("text"), "WireGuard · свой сокет :1340 · On-Bridge")
        self.assertNotIn("hop_nested:1", s1.widgets)                       # its own exit: not nested
        self.assertNotIn("hop_error:1", s1.widgets)                        # the running node is the exit
        nested = s2.widgets["hop_nested:0"]
        self.assertEqual(nested.cget("text"), "⛓ discord.wireguard: Discord · VLESS → wg-NL-FREE-257")
        self.assertEqual(s2.tips["hop_nested:0"].current_text(), "Цепочка внутри цепочки - открыть")
        with mock.patch.object(a, "focus_chain") as focus:
            nested.event_generate("<Button-1>")
            a.root.update()
        focus.assert_called_once_with(self.c1)

    def test_chrome_button_opens_the_chains_own_chrome(self):
        a = self.app
        b = a.widgets[f"chrome:{self.c1}"]
        self.assertEqual(b.cget("text"), "◎ Chrome")
        calls = []
        with mock.patch.object(a, "_bg", side_effect=lambda fn, name="": fn()):
            self.assertTrue(a.open_chrome(self.c1, launch=lambda cid: calls.append(("launch", cid)) or "Chrome ⛓ x :1903",
                                          ensure=lambda cid: calls.append(("ensure", cid))))
        a.run_jobs()
        self.assertEqual(calls, [("ensure", self.c1), ("launch", self.c1)])
        self.assertNotIn(("start", self.c1), self.watcher.calls)           # it runs already
        self.assertIn("Открыт Chrome ⛓ x :1903", a.lbl_status.cget("text"))

    def test_chrome_of_a_stopped_chain_starts_it_and_reports_a_refusal(self):
        import chrome_launch
        a = self.app

        def refuse(cid):
            raise chrome_launch.ChromeLaunchError("Chrome Chain2 уже открыт с прокси :1262 - закройте его окна")
        with mock.patch.object(a, "_bg", side_effect=lambda fn, name="": fn()), \
             mock.patch.object(chrome_launch, "toast_failure") as toast:
            a.open_chrome(self.c2, launch=refuse, ensure=lambda cid: None, wait_s=0)
        a.run_jobs()
        self.assertIn(("start", self.c2), self.watcher.calls)              # stopped: started by hand first
        toast.assert_called_once()
        self.assertIn("Chrome не открыт", a.lbl_status.cget("text"))
        self.assertFalse(a.open_chrome("chain-99"))

    def test_built_withdrawn_with_cards(self):
        a = self.app
        self.assertEqual(a.root.state(), "withdrawn")
        w = a.widgets
        for key in (f"card:{self.c1}", f"strip:{self.c1}", f"port:{self.c1}", f"run:{self.c1}",
                    f"auto:{self.c1}", f"check:{self.c1}", f"delete:{self.c1}", f"card:{self.c2}"):
            self.assertIn(key, w, key)
        self.assertNotIn(f"owner:{self.c1}", w)          # made for discord1, but no program bound: no "для:"
        self.assertNotIn(f"owner:{self.c2}", w)
        self.assertEqual(w[f"port:{self.c1}"].cget("text"), ":1903")
        self.assertEqual(w[f"run:{self.c1}"].cget("text"), "■ Стоп")
        self.assertEqual(w[f"run:{self.c2}"].cget("text"), "▶ Старт")
        self.assertTrue(w[f"auto:{self.c1}"].var.get())
        self.assertFalse(w[f"auto:{self.c2}"].var.get())
        strip = a.strips[self.c1]
        self.assertEqual(strip.widgets["name"].cget("text"), "discord.wireguard")
        self.assertEqual(strip.widgets["hop_title:0"].cget("text"), "Discord · VLESS")
        self.assertEqual(strip.widgets["hop_proto:0"].cget("text"), "VLESS · через :1262")
        self.assertEqual(strip.widgets["badge:1"].cget("text").strip(), "выход")
        self.assertIn("412 мс", strip.widgets["total"].cget("text"))
        self.assertIn("Служебный id: " + self.c1, strip.tips["name"].current_text())
        self.assertEqual(a.btn_new.cget("text"), "+ Новая цепочка")
        self.assertEqual(a.btn_check_all.cget("text"), "⟳ Проверить все")

    def test_rename_through_the_strip(self):
        strip = self.app.strips[self.c1]
        e = strip.start_rename()
        e.delete(0, "end")
        e.insert(0, "дискорд")
        strip._end_rename(True)
        self.assertEqual(chains_model.find(self.saved(), self.c1)["name"], "дискорд")
        self.assertIn("wake", self.watcher.calls)

    def test_commit_notifies_the_others(self):
        with mock.patch.object(self.app, "_bg", side_effect=lambda fn, name="": fn()):
            self.app.set_auto(self.c2, True)
        self.assertTrue(chains_model.find(self.saved(), self.c2)["auto"])
        self.notify.assert_called_with("chains")

    def test_new_chain_through_the_picker(self):
        calls = []

        def pick(parent, hops, index, mode, nodes, apps, **kw):
            calls.append((list(hops), index, mode))
            return chains_model.hop("proxy", "Proxy-1")
        chain = self.app.new_chain(pick=pick)
        self.assertEqual(calls, [([], 0, "insert")])
        self.assertEqual(chain["hops"], [{"kind": "proxy", "ref": "Proxy-1"}])
        self.assertEqual(chain["name"], "Финляндия.vless")
        self.assertIn(f"card:{chain['id']}", self.app.widgets)
        self.assertEqual(self.app.highlight, chain["id"])
        self.assertIsNone(self.app.new_chain(pick=lambda *a, **k: None))
        self.assertEqual(len(self.saved()["chains"]), 3)

    def test_hops_editing(self):
        a = self.app
        pick = lambda *a_, **k: chains_model.hop("proxy", "Proxy-77")
        self.assertTrue(a.add_hop(self.c1, "right", pick=pick))
        hops = chains_model.find(self.saved(), self.c1)["hops"]
        self.assertEqual([h["ref"] for h in hops], ["discord1.vless", "Proxy-240", "Proxy-77"])
        self.assertFalse(a.add_hop(self.c1, "left", pick=pick))         # a group is hop 1: the left plus is off
        self.assertIn("группа", a.lbl_status.cget("text"))
        self.assertTrue(a.move_hop(self.c1, 2, -1))
        hops = chains_model.find(self.saved(), self.c1)["hops"]
        self.assertEqual([h["ref"] for h in hops], ["discord1.vless", "Proxy-77", "Proxy-240"])
        self.assertFalse(a.move_hop(self.c1, 1, -1))                    # a group never leaves place 1
        seen = []

        def replace(parent, hops, index, mode, nodes, apps, current=None, **kw):
            seen.append((index, mode, current))
            return chains_model.hop("proxy", "Proxy-2")
        self.assertTrue(a.replace_hop(self.c1, 1, pick=replace))
        self.assertEqual(seen, [(1, "replace", {"kind": "proxy", "ref": "Proxy-77"})])
        self.assertTrue(a.remove_hop(self.c1, 1))
        self.assertTrue(a.remove_hop(self.c1, 1))
        self.assertFalse(a.remove_hop(self.c1, 0))                      # the last hop stays
        self.assertEqual(len(chains_model.find(self.saved(), self.c1)["hops"]), 1)

    def test_move_refused_when_the_hop_cannot_go_there(self):
        a = self.app
        d = a.data
        chain = chains_model.find(d, self.c2)
        chain["hops"] = [chains_model.hop("proxy", "Proxy-7"), chains_model.hop("proxy", "Proxy-240")]
        a.commit()
        self.assertFalse(a.move_hop(self.c2, 0, 1))                      # OpenVPN cannot be hop 2
        self.assertIn("своём процессе", a.lbl_status.cget("text"))
        self.assertEqual([h["ref"] for h in chains_model.find(self.saved(), self.c2)["hops"]],
                         ["Proxy-7", "Proxy-240"])

    def _exit_node_chain(self):
        """c1 = bridge1 Proxy-2 -> the exit Proxy-240 (WireGuard) in exit-node mode, the node on the chain bridge."""
        a = self.app
        data = chains_model.load()
        c1 = chains_model.find(data, self.c1)
        c1["hops"][0] = chains_model.hop("proxy", "Proxy-2")
        c1["exit_node"], c1["node_hop"], c1["bridge_port"] = True, 1, 2000
        a.data = chains_model.save(data)
        a._data_json = chains_console._dump(a.data)
        a.nodes = [dict(n, running=True, chain_bridge={"chain": self.c1, "port": 2000, "name": "x"})
                   if n["sid"] == "Proxy-240" else n for n in NODES]
        a.render()
        return a

    def test_sole_bridge_x_removes_it_and_the_exit_stays_alone(self):
        """13.11.2026: "✕" on the only bridge (asked) - the chain is its exit alone (bridge1 via its own socket, no
        node hop), it saves; "( + )" on the left still adds a bridge back."""
        a = self._exit_node_chain()
        strip = a.strips[self.c1]
        self.assertIn("hop_remove:0", strip.widgets)
        self.assertIn("hop_remove:1", strip.widgets)
        self.assertEqual(strip.tips["hop_remove:0"].current_text(), "Удалить звено")
        asked = []
        self.assertFalse(a.ask_remove_hop(self.c1, 0, ask=lambda text: asked.append(text) or False))   # declined
        self.assertIn("единственный мост", asked[0])
        self.assertEqual(len(chains_model.find(self.saved(), self.c1)["hops"]), 2)
        self.assertTrue(a.ask_remove_hop(self.c1, 0, ask=lambda text: True))
        saved = chains_model.find(self.saved(), self.c1)
        self.assertEqual([h["ref"] for h in saved["hops"]], ["Proxy-240"])
        self.assertEqual(chains_model.node_index(saved), 0)                      # no node hop: plain bridge1
        a.render()
        strip = a.strips[self.c1]
        self.assertNotIn("hop_remove:0", strip.widgets)                          # the last hop: no "✕"
        self.assertTrue(strip.widgets["plus_left"].allowed)                     # a bridge can be added back
        self.assertIn("удалено", a.lbl_status.cget("text"))

    def test_sole_bridge_x_click_asks_first(self):
        a = self._exit_node_chain()
        with mock.patch.object(chains_console.ChainsConsole, "_ask", return_value=False) as ask:
            fire(a.strips[self.c1].widgets["hop_remove:0"], "<Button-1>")
        ask.assert_called_once()
        self.assertEqual(len(chains_model.find(self.saved(), self.c1)["hops"]), 2)

    def test_sole_bridge_of_a_chain_with_subs_stays(self):
        """Sub-chains: every unit is its own bridge before the shared exit - the sole bridge is not removed."""
        a = self._exit_node_chain()
        with mock.patch.object(chains_console.chains_failover, "has_subs", return_value=True):
            self.assertFalse(a.ask_remove_hop(self.c1, 0, ask=lambda text: True))
            self.assertFalse(a.remove_hop(self.c1, 0))
        self.assertIn("сабцепочки", a.lbl_status.cget("text"))
        self.assertEqual(len(chains_model.find(self.saved(), self.c1)["hops"]), 2)

    def test_service_chain_has_no_hop_x(self):
        a = self.app
        data = chains_model.load()
        c1 = chains_model.find(data, self.c1)
        c1["hops"][0] = chains_model.hop("proxy", "Proxy-2")
        c1["service"], c1["node"] = chains_model.SERVICE_ONBRIDGE, "Proxy-240"
        a.data = chains_model.save(data)
        a._data_json = chains_console._dump(a.data)
        a.render()
        self.assertTrue(chains_model.is_service(chains_model.find(a.data, self.c1)))
        self.assertFalse([k for k in a.strips[self.c1].widgets if k.startswith("hop_remove")])

    def test_hop_menu_items(self):
        menu = self.app.hop_menu(self.c1, 0, popup=False)
        at = menu_index(menu)
        for label in ("Заменить…", "← Влево", "Вправо →", "🔄 Автоподбор…", "Удалить звено"):
            self.assertIn(label, at)
        self.assertLess(at["Заменить…"], at["← Влево"])
        self.assertLess(at["🔄 Автоподбор…"], at["Удалить звено"])
        self.assertEqual(str(menu.entrycget(at["🔄 Автоподбор…"], "state")), "disabled")   # a group hop
        self.assertEqual(str(menu.entrycget(at["← Влево"], "state")), "disabled")         # hop 1: no "left"
        self.assertEqual(str(menu.entrycget(at["Вправо →"], "state")), "normal")
        menu = self.app.hop_menu(self.c1, 1, popup=False)
        at = menu_index(menu)
        self.assertEqual(str(menu.entrycget(at["Вправо →"], "state")), "disabled")        # the exit: no "right"
        self.assertEqual(str(menu.entrycget(at["🔄 Автоподбор…"], "state")), "normal")     # a proxy hop: auto-pick

    def test_owner_label_shows_the_bound_programs(self):
        """"для: ..." = the programs bound to the chain now (13.11.2026), not the stored owner; none - no label."""
        a = self.app
        apps = apps_model.load()
        inst = apps["instances"][0]
        inst["apps"][0]["subs"].append({"proto": "chain", "proxies": [self.c1]})
        for exe in ("Telegram.exe", r"D:\Games\steam.exe", "Slack.exe", "discord.EXE"):
            app = apps_model.add_app(apps, inst["id"], exe, exe.split("\\")[-1].split(".")[0])
            app["subs"].append({"proto": "chain", "proxies": [self.c2]})
        a.apps = apps
        a.render()
        self.assertEqual(a.widgets[f"owner:{self.c1}"].cget("text"), "для: Discord.exe")
        self.assertEqual(a.widgets[f"owner:{self.c2}"].cget("text"), "для: Telegram.exe, steam.exe, Slack.exe +1")
        self.assertEqual(chains_console.bound_apps(apps, self.c2),
                         ["Telegram.exe", "steam.exe", "Slack.exe", "discord.EXE"])
        inst["apps"][0]["subs"] = [s for s in inst["apps"][0]["subs"] if s.get("proto") != "chain"]
        a.apps = apps
        a.render()                                        # unbound: the label goes with the redraw
        self.assertNotIn(f"owner:{self.c1}", a.widgets)
        self.assertEqual(chains_console.bound_label(None, self.c1), "")

    def test_delete_asks_and_names_the_users(self):
        apps = apps_model.load()
        apps["instances"][0]["apps"][0]["subs"].append({"proto": "chain", "proxies": [self.c1]})
        self.app.apps = apps
        asked = []
        self.assertFalse(self.app.delete(self.c1, ask=lambda text: asked.append(text) or False))
        self.assertIn("Приложение1 › Discord", asked[0])
        self.assertIsNotNone(chains_model.find(self.saved(), self.c1))
        with mock.patch.object(self.app, "_bg", side_effect=lambda fn, name="": fn()):
            self.assertTrue(self.app.delete(self.c1, ask=lambda text: True))
        self.assertIsNone(chains_model.find(self.saved(), self.c1))
        self.assertIn(("stop", self.c1), self.watcher.calls)
        self.assertNotIn(f"card:{self.c1}", self.app.widgets)

    def test_start_stop_check(self):
        a = self.app
        with mock.patch.object(a, "_bg", side_effect=lambda fn, name="": fn()):
            a.toggle_run(self.c1)
            a.toggle_run(self.c2)
        a.check(self.c2)
        a.check_all()
        self.assertEqual(self.watcher.calls, [("stop", self.c1), ("start", self.c2), ("check", self.c2),
                                              ("check", None)])

    def test_globe_click_checks(self):
        a = self.app
        strip = a.strips[self.c1]
        shown = []
        real = strip.show_check
        strip.show_check = lambda i, st: (shown.append((i, st)), real(i, st))
        a.globe_check(self.c1, 1, thread=lambda fn: None)                # the thread never runs: still checking
        self.assertEqual(shown, [(1, "checking")])
        self.assertTrue(strip.widgets["hop_globe:1"].spinner.running)
        self.assertFalse(a.globe_check(self.c1, 1))                       # a second click while it runs: ignored
        a.render()                                                        # a rebuild keeps the wheel
        self.assertTrue(a.strips[self.c1].widgets["hop_globe:1"].spinner.running)
        globe_check._running.discard(("chains", self.c1, 1))
        a.checks.clear()

    def test_globe_click_runs_the_watcher_check(self):
        a = self.app
        jobs = []
        with mock.patch.object(a.root, "after", side_effect=lambda ms, fn=None: jobs.append((ms, fn))):
            fire(a.strips[self.c1].widgets["hop_globe:0"].widget, "<Button-1>")
            import time as _t
            for _ in range(100):
                if jobs:
                    break
                _t.sleep(0.02)
            self.assertEqual(self.watcher.calls[-1], ("check_hop", self.c1, 0))
            ms, finish = jobs.pop(0)
            finish()                                                      # the Tk thread: "ok"
        g = a.strips[self.c1].widgets["hop_globe:0"]
        self.assertEqual(g.cget("fg"), chains_console.C["green"])
        self.assertFalse(g.spinner.running)
        self.watcher.hop_result = RuntimeError("x")                       # an exception counts as a failure
        with mock.patch.object(a.root, "after", side_effect=lambda ms, fn=None: jobs.append((ms, fn))):
            a.globe_check(self.c1, -1, thread=lambda fn: fn())
            ms, finish = jobs.pop(0)
            finish()
        s = a.strips[self.c1]
        self.assertEqual(s.widgets["total_globe"].cget("fg"), chains_console.C["red"])
        self.assertEqual(a.checks[(self.c1, -1)], "fail")
        self.assertEqual(jobs[0][0], globe_check.FAIL_MS)               # gray again after 2 s
        jobs[0][1]()
        self.assertNotIn((self.c1, -1), a.checks)
        self.assertEqual(s.widgets["total_globe"].cget("fg"), chains_console.C["green"])   # the last auto check

    def test_control_check(self):
        a = self.app
        self.assertEqual(json.loads(a.control_reply(f"CHECK {self.c1} 1")), {"ok": True})
        self.assertIn(("check_hop", self.c1, 1), self.watcher.calls)
        self.watcher.hop_result = False
        self.assertEqual(json.loads(a.control_reply(f"CHECK {self.c1} -1")), {"ok": False})
        self.assertFalse(json.loads(a.control_reply("CHECK chain-99 0"))["ok"])
        self.assertIn("usage", json.loads(a.control_reply("CHECK x"))["error"])

    def test_control_views(self):
        """VIEWS: the view of every card in data order + service / owner / users / auto (the mod apps draws it)."""
        import chain_strip
        a = self.app
        apps = demo_apps()
        apps_model.set_proxies(apps["instances"][0]["apps"][0], chains_model.CHAIN_SUB, [self.c2])
        a.apps = apps_model.normalize(apps)
        line = a.control_reply("VIEWS")
        self.assertNotIn("\n", line)
        reply = json.loads(line)
        self.assertTrue(reply["ok"])
        views = reply["views"]
        self.assertEqual([v["id"] for v in views], [c["id"] for c in a.data["chains"]])
        self.assertEqual([v["id"] for v in views], [self.c1, self.c2])
        v1, v2 = views
        self.assertEqual((v1["service"], v1["owner"], v1["users"]), (False, "discord1", []))
        self.assertEqual((v2["service"], v2["owner"]), (False, ""))
        self.assertEqual(v2["users"], ["Приложение1 › Discord"])
        self.assertEqual([v1["auto"], v2["auto"]], [bool(c.get("auto")) for c in a.data["chains"]])
        self.assertFalse(v2["auto"])
        self.assertEqual((v1["ping_ms"], v1["ip"], v1["at"], v1["running"]), (412, "185.184.195.70", "01:31", True))
        for v, chain in zip(views, a.data["chains"]):
            self.assertEqual(chain_strip.view_from_dict(v), a.view(chain))          # the very card picture
            self.assertEqual(chain_strip.view_from_dict(v), a.strips[chain["id"]].view)
        for secret in URLS.values():                                              # no proxy URL in it
            self.assertNotIn(secret.split("://", 1)[1], line)

    def test_control_view_one(self):
        import chain_strip
        a = self.app
        reply = json.loads(a.control_reply(f"VIEW {self.c2}"))
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["view"], json.loads(a.control_reply("VIEWS"))["views"][1])
        self.assertEqual(chain_strip.view_from_dict(reply["view"]), a.view(chains_model.find(a.data, self.c2)))
        self.assertEqual(json.loads(a.control_reply("VIEW chain-99")), {"ok": False, "error": "no such chain"})
        self.assertEqual(json.loads(a.control_reply("VIEW")), {"ok": False, "error": "usage: VIEW <chain id>"})
        self.assertEqual(json.loads(a.control_reply("VIEW   ")), {"ok": False, "error": "usage: VIEW <chain id>"})
        self.assertTrue(json.loads(a.control_reply(f"view {self.c1}\n"))["ok"])

    def test_control_views_from_another_thread_while_tk_is_busy(self):
        """From the control thread: the last committed data, no Tk round trip (a modal open - still answers);
        a change not committed yet is not seen, a commit is."""
        import threading
        a = self.app
        out = {}

        def ask(cmd):
            t = threading.Thread(target=lambda: out.__setitem__(cmd, a.control_reply(cmd)))
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive())
            return json.loads(out[cmd])
        with mock.patch.object(a, "_on_tk", side_effect=AssertionError("no Tk round trip")), \
                mock.patch.object(a, "_ui", side_effect=AssertionError("no Tk work")):
            chains_model.find(a.data, self.c2)["auto"] = True                 # changed in place, not committed
            self.assertFalse(ask(f"VIEW {self.c2}")["view"]["auto"])
        with mock.patch.object(a, "render"):
            a.commit()
        self.assertTrue(ask(f"VIEW {self.c2}")["view"]["auto"])
        self.assertEqual([v["id"] for v in ask("VIEWS")["views"]], [self.c1, self.c2])

    def test_control_views_empty_and_broken(self):
        a = self.app
        with mock.patch.object(chains_console.chain_strip, "view_of", side_effect=RuntimeError("boom")):
            self.assertEqual(json.loads(a.control_reply("VIEWS")), {"ok": False, "error": "boom"})
            self.assertEqual(json.loads(a.control_reply(f"VIEW {self.c1}")), {"ok": False, "error": "boom"})
        a.data = {"chains": []}
        self.assertEqual(json.loads(a.control_reply("VIEWS")), {"ok": True, "views": []})
        self.assertEqual(json.loads(a.control_reply(f"VIEW {self.c1}")), {"ok": False, "error": "no such chain"})

    def test_new_node_list_updates_in_place(self):
        """Bug 08.11.2026: a new NODE_LIST (the exit node restarting) rebuilt every card - the exit box blinked
        empty. Now the same strips and boxes are updated; a node missing for a moment keeps its name."""
        a = self.app
        strip = a.strips[self.c1]
        box = strip.widgets["hop:1"]
        a.host.nodes = [dict(n, running=True) if n["sid"] == "Proxy-240" else dict(n) for n in NODES]
        a.fetch_nodes()
        a.run_jobs()
        self.assertIs(a.strips[self.c1], strip)
        self.assertIs(strip.widgets["hop:1"], box)
        a.host.nodes = [dict(n) for n in NODES if n["sid"] != "Proxy-240"]   # restarting: not in NODE_LIST
        a.fetch_nodes()
        a.run_jobs()
        self.assertIs(strip.widgets["hop:1"], box)
        self.assertEqual(strip.widgets["hop_title:1"].cget("text"), "wg-NL-FREE-257")
        self.assertEqual(strip.widgets["hop_proto:1"].cget("text").split(" · ")[0], "WireGuard")

    def test_update_states_in_place(self):
        a = self.app
        strip = a.strips[self.c2]
        self.watcher.state[self.c2] = {"ok": False, "hops": [True, False], "error": "выход не отвечает",
                                       "running": True, "at": "2026-11-08T01:32:00"}
        self.watcher.running.add(self.c2)
        a.update_states()
        self.assertIs(a.strips[self.c2], strip)                           # not rebuilt
        self.assertEqual(strip.widgets["error"].cget("text"), "выход не отвечает")
        self.assertEqual(a.widgets[f"run:{self.c2}"].cget("text"), "■ Стоп")

    def test_control_protocol(self):
        a = self.app
        self.assertEqual(a.control_reply("PING\n"), "OK")
        self.assertEqual(a.control_reply("VERSION"), chains_console.CODE_STAMP)
        self.assertEqual(a.control_reply("NOPE"), "UNKNOWN")
        with mock.patch.object(a, "show") as show:
            self.assertEqual(a.control_reply(f"FOCUS {self.c2}"), "OK")
            a.run_jobs()
        show.assert_called_once()
        self.assertEqual(a.highlight, self.c2)
        self.assertGreater(int(str(a.widgets[f"card:{self.c2}"].cget("highlightthickness"))), 1)
        self.assertEqual(int(str(a.widgets[f"card:{self.c1}"].cget("highlightthickness"))), 1)
        self.assertEqual(a.control_reply("START chain-99"), "ERR no such chain")
        self.assertEqual(a.control_reply(f"START {self.c2}"), "OK")
        self.assertEqual(a.control_reply(f"STOP {self.c1}"), "OK")
        self.assertIn(("start", self.c2), self.watcher.calls)
        self.assertIn(("stop", self.c1), self.watcher.calls)
        self.assertEqual(json.loads(a.control_reply("STATE"))[self.c1]["ping_ms"], 412)
        with mock.patch.object(a, "refresh_once") as again:
            self.assertEqual(a.control_reply("EVENT backup_restored {}"), "OK")
            self.assertEqual(a.control_reply("REFRESH"), "OK")
        self.assertEqual(again.call_count, 2)
        with mock.patch.object(a, "quit") as quit_:
            self.assertEqual(a.control_reply("QUIT"), "OK")
            a.run_jobs()
        quit_.assert_called_once()

    def test_new_from_the_apps_mod(self):
        a = self.app
        reply = json.loads(a.control_reply("NEW discord1 Proxy-77"))
        self.assertTrue(reply["ok"])
        chain = chains_model.find(self.saved(), reply["id"])
        self.assertEqual(chain["hops"], [{"kind": "group", "ref": "discord1.vless"},
                                         {"kind": "proxy", "ref": "Proxy-77"}])
        self.assertEqual(chain["owner"], "discord1")
        self.assertEqual(chain["name"], "discord.socks5")
        self.assertTrue(re.match(r"^chain-\d+$", reply["id"]))
        self.assertFalse(json.loads(a.control_reply("NEW nobody1 Proxy-77"))["ok"])
        self.assertFalse(json.loads(a.control_reply("NEW discord1"))["ok"])

    def test_new_without_a_vless_group_takes_a_running_vless_proxy(self):
        hops, why = chains_console.new_chain_hops({"instances": [{"name": "П", "apps": [
            {"sys": "steam1", "name": "Steam", "subs": []}]}]}, NODES, "steam1", "Proxy-240")
        self.assertEqual(why, "")
        self.assertEqual(hops, [{"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-240"}])
        hops, why = chains_console.new_chain_hops({"instances": [{"name": "П", "apps": [
            {"sys": "steam1", "name": "Steam", "subs": []}]}]}, [], "steam1", "Proxy-240")
        self.assertEqual(hops, [])
        self.assertTrue(why)

    def test_outside_change_is_reloaded(self):
        d = chains_model.load()
        chains_model.rename(d, self.c2, "снаружи")
        chains_model.save(d)
        self.app.reload(outside=True)
        self.app.run_jobs()
        self.assertEqual(self.app.strips[self.c2].widgets["name"].cget("text"), "снаружи")
        self.assertIn("снаружи", self.app.lbl_status.cget("text"))

    def test_picker_dialog_built_not_shown(self):
        p = chains_picker.HopPicker(self.app.root, [chains_model.hop("proxy", "Proxy-1")], 1, "insert", NODES,
                                    demo_apps(), colors=chains_console.C, workspaces=[], groups=[])
        self.addCleanup(p._close)
        self.assertEqual(p.win.state(), "withdrawn")
        self.assertNotIn("group:discord1.vless", p.rows)
        self.assertFalse(p.choose("proxy:Proxy-7"))                       # grayed: not chosen
        self.assertIsNone(p.chosen)
        p.ok()
        self.assertIsNone(p.result)                                       # nothing chosen: stays open
        p.set_proto("wireguard")
        self.assertEqual(list(p.rows), ["proxy:Proxy-240"])
        self.assertTrue(p.choose("proxy:Proxy-240"))
        self.assertIn("wg-NL-FREE-257", p.lbl_chosen.cget("text"))
        p.ok()
        self.assertEqual(p.result, {"kind": "proxy", "ref": "Proxy-240"})

    def test_pool_dialog_built_not_shown(self):
        chain = chains_model.find(chains_model.load(), self.c1)
        p = chains_picker.PoolPicker(self.app.root, chain, 1, NODES, demo_apps(), colors=chains_console.C,
                                     workspaces=[], groups=[])
        self.addCleanup(p._close)
        self.assertEqual(p.win.state(), "withdrawn")
        self.assertEqual(p.selected, ["Proxy-240"])                       # the current proxy of the exit
        self.assertTrue(p.auto_var.get())
        self.assertFalse(p.choose("proxy:Proxy-240"))                     # it stays in the pool
        self.assertFalse(p.choose("proxy:Proxy-7"))                       # OpenVPN: grayed
        self.assertTrue(p.choose("proxy:Proxy-77"))
        self.assertTrue(p.choose("proxy:Proxy-2"))
        self.assertIn("В пуле: 3", p.lbl_chosen.cget("text"))
        self.assertTrue(p.choose("proxy:Proxy-2"))                        # click again - out of the pool
        p.select_visible(True)
        self.assertNotIn("Proxy-7", p.selected)
        p.ok()
        self.assertEqual(p.result["auto"], True)
        self.assertEqual(p.result["pool"][0], "Proxy-240")
        self.assertIn("Proxy-77", p.result["pool"])

    def test_edit_auto_saves_the_pool_and_shows_it(self):
        a = self.app
        h = a.edit_auto(self.c1, 1, pick=lambda *args, **kw: {"auto": True, "pool": ["Proxy-77"]})
        self.assertEqual(h["pool"], ["Proxy-240", "Proxy-77"])
        saved = chains_model.find(self.saved(), self.c1)["hops"][1]
        self.assertTrue(chains_model.hop_auto(saved))
        self.assertIn("🔄 авто из 2", a.strips[self.c1].widgets["hop_proto:1"].cget("text"))
        self.assertIn("в пуле 2", a.lbl_status.cget("text"))
        self.assertIsNone(a.edit_auto(self.c1, 1, pick=lambda *args, **kw: None))     # cancelled
        menu = a.hop_menu(self.c1, 1, popup=False)
        self.assertIn("🔄 Автоподбор (вкл)…", menu_index(menu))
        a.edit_auto(self.c1, 1, pick=lambda *args, **kw: {"auto": False, "pool": []})
        self.assertEqual(chains_model.find(self.saved(), self.c1)["hops"][1],
                         {"kind": "proxy", "ref": "Proxy-240", "id": "hop-1"})   # the id from the menu stays

    # ── hop id, type, lock, sets (decision of the user 09.11.2026) ──
    def test_menu_gives_the_hop_id_and_shows_type_lock_set(self):
        a = self.app
        menu = a.hop_menu(self.c2, 0, popup=False)
        at = menu_index(menu)
        self.assertIn("Служебный id звена: hop-1", at)
        self.assertEqual(chains_model.find(self.saved(), self.c2)["hops"][0]["id"], "hop-1")
        self.assertIn("Тип звена: VLESS", at)
        self.assertIn("🔒 Закрепить (без автоподбора)", at)
        self.assertEqual(menu.type(at["● Один прокси"]), "radiobutton")            # the mode of the hop
        self.assertEqual(a.mode_var.get(), "proxy")
        a.copy_hop_id("hop-1")
        self.assertEqual(a.root.clipboard_get(), "hop-1")
        menu = a.hop_menu(self.c2, 0, popup=False)                        # the same id the next time
        self.assertIn("Служебный id звена: hop-1", menu_index(menu))
        menu = a.hop_menu(self.c1, 0, popup=False)                        # a group hop: no lock, no set
        at = menu_index(menu)
        lock = next(k for k in at if k.startswith("🔒"))
        self.assertIn("группа", lock)
        self.assertEqual(str(menu.entrycget(at[lock], "state")), "disabled")
        self.assertEqual(str(menu.entrycget(at["⭐ Наборы избранного…"], "state")), "disabled")
        self.assertEqual(str(menu.entrycget(at["● Один прокси"], "state")), "disabled")

    def test_lock_icon_on_the_hop_and_click_unpins(self):
        a = self.app
        self.assertTrue(a.toggle_lock(self.c2, 1))
        self.assertTrue(chains_model.find(self.saved(), self.c2)["hops"][1]["lock"])
        strip = a.strips[self.c2]
        self.assertIn("hop_lock:1", strip.widgets)
        self.assertEqual(strip.view.hops[1].lock, "user")
        self.assertIn("Закреплено", strip._lock_tip(1))
        strip._lock_clicked(1, "user")                                   # a click on 🔒 unpins
        self.assertNotIn("lock", chains_model.find(self.saved(), self.c2)["hops"][1])
        self.assertNotIn("hop_lock:1", a.strips[self.c2].widgets)
        self.assertIn("hop_lock:0", a.strips[self.c1].widgets)           # the group hop: fixed, gray
        self.assertEqual(a.strips[self.c1].view.hops[0].lock, "fixed")

    def test_change_type_picks_a_proxy_of_that_type(self):
        a = self.app
        seen = {}

        def pick(*args, **kw):
            seen.update(kw)
            return chains_model.hop("proxy", "Proxy-240")
        self.assertTrue(a.change_type(self.c2, 1, "wireguard", pick=pick))
        self.assertEqual(seen.get("only_type"), "wireguard")
        h = chains_model.find(self.saved(), self.c2)["hops"][1]
        self.assertEqual((h["ref"], h["type"]), ("Proxy-240", "wireguard"))
        self.assertIn("WireGuard", a.strips[self.c2].widgets["hop_proto:1"].cget("text"))
        self.assertFalse(a.change_type(self.c2, 1, "openvpn", pick=pick))     # OpenVPN: only bridge1
        self.assertFalse(a.change_type(self.c2, 1, "vless", pick=lambda *x, **k: None))   # cancelled

    def test_new_set_is_bound_edited_and_deleted(self):
        a = self.app
        st = a.new_set(self.c2, 0, pick=lambda *args, **kw: {"name": "Мои VLESS", "proxies": ["Proxy-1"]})
        self.assertEqual((st["id"], st["name"], st["type"]), ("set-1", "Мои VLESS", "vless"))
        h = chains_model.find(self.saved(), self.c2)["hops"][0]
        self.assertEqual((h["set"], h["pool"]), ("set-1", ["Proxy-2", "Proxy-1"]))
        self.assertIn('⭐ Мои VLESS · 2', a.strips[self.c2].widgets["hop_proto:0"].cget("text"))
        at = menu_index(a.hop_menu(self.c2, 0, popup=False))
        self.assertIn("Наборы: Мои VLESS · 2", at)
        a.edit_set("set-1", pick=lambda *args, **kw: {"name": "Быстрые", "proxies": []})
        self.assertEqual(chains_model.find(self.saved(), self.c2)["hops"][0]["pool"], ["Proxy-2"])
        self.assertFalse(a.delete_set("set-1", ask=lambda text: False))
        self.assertTrue(a.delete_set("set-1", ask=lambda text: True))
        saved = self.saved()
        self.assertEqual(saved.get("sets"), [])
        self.assertNotIn("set", chains_model.find(saved, self.c2)["hops"][0])
        self.assertTrue(a.bind_set(self.c2, 0, "all:vless"))             # the built-in set
        self.assertEqual(chains_model.find(self.saved(), self.c2)["hops"][0]["pool"], ["Proxy-2", "Proxy-1"])

    # ── a hop via the node's own socket, copies (decision of the user 09.11.2026) ──
    def test_socket_flag_in_the_hop_menu(self):
        a = self.app
        flag = "🔌 Через свой сокет узла"
        menu = a.hop_menu(self.c2, 1, popup=False)
        at = menu_index(menu)
        self.assertEqual(menu.type(at[flag]), "checkbutton")
        self.assertEqual(str(menu.entrycget(at[flag], "state")), "normal")
        self.assertFalse(a.socket_var.get())
        for cid in (self.c2, self.c1):                                    # hop 1 (a proxy / a group): never
            menu = a.hop_menu(cid, 0, popup=False)
            self.assertEqual(str(menu.entrycget(menu_index(menu)[flag], "state")), "disabled")
        # a set (one type) is unbound when the hop goes via the socket: its pool may mix types
        self.assertTrue(a.bind_set(self.c2, 1, "all:socks5"))
        self.assertTrue(a.toggle_socket(self.c2, 1, True))
        h = chains_model.find(self.saved(), self.c2)["hops"][1]
        self.assertTrue(h["socket"])
        self.assertNotIn("set", h)
        self.assertNotIn("type", h)
        text = a.lbl_status.cget("text")
        self.assertIn("узел остаётся на своём маршруте", text)
        self.assertIn("WireGuard, AmneziaWG", text)
        self.assertIn("избранное отвязано", text)
        self.assertFalse(a.toggle_socket(self.c2, 1, True))               # already so
        menu = a.hop_menu(self.c2, 1, popup=False)
        at = menu_index(menu)
        self.assertTrue(a.socket_var.get())
        self.assertEqual(str(menu.entrycget(at["Тип звена: разные (через сокет)"], "state")), "disabled")
        self.assertEqual(str(menu.entrycget(at["Избранное: свой пул (разные типы через сокет)"], "state")),
                         "disabled")
        self.assertIn("через сокет · узел не запущен", a.strips[self.c2].widgets["hop_proto:1"].cget("text"))
        # the replace picker is not limited by the type there, the place stays "via the socket"
        seen = {}
        self.assertTrue(a.replace_hop(self.c2, 1, pick=lambda *x, **kw: seen.update(kw) or
                                      chains_model.hop("proxy", "Proxy-1")))
        self.assertNotIn("type_filter", seen)
        h = chains_model.find(self.saved(), self.c2)["hops"][1]
        self.assertEqual((h["ref"], h.get("socket")), ("Proxy-1", True))
        self.assertIn("через сокет :1262", a.strips[self.c2].widgets["hop_proto:1"].cget("text"))
        self.assertTrue(a.toggle_socket(self.c2, 1, False))
        self.assertNotIn("socket", chains_model.find(self.saved(), self.c2)["hops"][1])
        self.assertIn("через предыдущее звено", a.lbl_status.cget("text"))

    def test_pool_of_a_socket_hop_mixes_types(self):
        a = self.app
        chain = chains_model.find(a.data, self.c2)
        chain["hops"][1]["type"] = "socks5"
        plain = chains_model.find(a.data, self.c2) | {"hops": [dict(h) for h in chain["hops"]]}
        chains_model.set_hop_socket(chain, 1, True)
        self.assertNotIn("type", chain["hops"][1])                        # a socket hop has no type of its own
        p0 = chains_picker.PoolPicker(a.root, plain, 1, NODES, demo_apps(), colors=chains_console.C,
                                      workspaces=[], groups=[])
        self.addCleanup(p0._close)
        self.assertIsNone(p0.lbl_socket)
        self.assertIn("тип звена", next(it.problem for it in p0.all if it.hop["ref"] == "Proxy-1"))
        p = chains_picker.PoolPicker(a.root, chain, 1, NODES, demo_apps(), colors=chains_console.C,
                                     workspaces=[], groups=[])
        self.addCleanup(p._close)
        why = {it.hop["ref"]: it.problem for it in p.all}
        self.assertEqual(why["Proxy-1"], "")                              # VLESS, running: via its socket
        self.assertEqual(why["Proxy-7"], "")                              # OpenVPN, running: via its socket
        self.assertEqual(why["Proxy-240"], "")                            # free WireGuard: dialled
        self.assertEqual(why["Proxy-2"], "это звено уже есть в цепочке")
        self.assertEqual(p.proto, chains_picker.ALL)                      # no type filter first
        self.assertIn("разных типов", p.lbl_socket.cget("text"))
        self.assertTrue(p.choose("proxy:Proxy-7"))
        self.assertTrue(p.choose("proxy:Proxy-240"))
        p.ok()
        self.assertEqual(p.result["pool"], ["Proxy-77", "Proxy-240", "Proxy-7"])

    def test_copy_button_makes_an_ordinary_copy(self):
        a = self.app
        b = a.widgets[f"copy:{self.c2}"]
        self.assertEqual(b.cget("text"), "⧉ Копия")
        src = chains_model.find(self.saved(), self.c2)
        fire(b, "<Button-1>")
        saved = self.saved()
        clone = saved["chains"][-1]
        self.assertEqual((clone["clone_of"], clone["owner"]), (self.c2, ""))
        self.assertNotEqual(clone["id"], self.c2)
        self.assertEqual(clone["hops"], src["hops"])
        self.assertEqual(clone["name"], f"{src['name']} · копия")
        self.assertEqual(a.lbl_status.cget("text"), f"Создана копия {src['name']}: {clone['name']}")
        strip = a.strips[clone["id"]]
        self.assertEqual(strip.widgets["clone"].cget("text"), f"⧉ копия {src['name']}")
        self.assertIn(f"Копия цепочки {src['name']}", strip.tips["name"].current_text())
        self.assertEqual(json.loads(a.control_reply(f"VIEW {clone['id']}"))["view"]["clone_of"], src["name"])
        self.assertEqual(a.highlight, clone["id"])
        self.assertIsNone(a.copy_chain("chain-99"))

    def test_set_picker_lists_only_its_type(self):
        p = chains_picker.SetPicker(self.app.root, "vless", NODES, demo_apps(), colors=chains_console.C,
                                    workspaces=[], groups=[])
        self.addCleanup(p._close)
        self.assertEqual(sorted(p.rows), ["proxy:Proxy-1", "proxy:Proxy-2"])
        self.assertTrue(p.choose("proxy:Proxy-2"))
        p.name_var.set("  Мой   набор ")
        p.ok()
        self.assertEqual(p.result, {"name": "Мой набор", "proxies": ["Proxy-2"], "types": ["vless"]})

    def test_picker_place_zero_lists_the_app_groups(self):
        p = chains_picker.HopPicker(self.app.root, [], 0, "insert", NODES, demo_apps(), colors=chains_console.C,
                                    workspaces=[], groups=[])
        self.addCleanup(p._close)
        self.assertEqual(list(p.rows)[0], "group:discord1.vless")
        p.search_var.set("финл")
        self.assertEqual(list(p.rows), ["proxy:Proxy-1"])


# ── favorites, fastest, reserve: the windows (decision of the user 09.11.2026) ──
NODES_WG = NODES + [node("Proxy-241", 1341, "wg-DE-1", proto="wireguard"),
                    node("Proxy-250", 1350, "awg-NL-2", proto="amneziawg"),
                    node("Proxy-252", 1352, "wg-sys", proto="wireguard", running=False, system_proxy=True)]


def submenu(menu, label):
    """The tk.Menu of a cascade entry of `menu`."""
    return menu.nametowidget(str(menu.entrycget(menu_index(menu)[label], "menu")))


class FavoritesConsoleTest(unittest.TestCase):
    """The window of the mod chains: "Избранное ▸" of a hop, the favorites manager, ⚡ fastest and 🛡 reserve in the
    hop menu, gray reserved nodes in the hop picker. The same withdrawn window as ConsoleTest."""
    setUp = ConsoleTest.setUp
    saved = ConsoleTest.saved
    _cancel_timers = ConsoleTest._cancel_timers

    def wg(self):
        """WireGuard / AmneziaWG nodes; hop 2 of chain 1 (wg-NL-FREE-257) with a pool of running ones."""
        a = self.app
        a.nodes = NODES_WG
        chains_model.set_hop_auto(chains_model.find(a.data, self.c1), 1, True, ["Proxy-241", "Proxy-250"])
        a.commit()
        return a

    def test_texts_say_favorites(self):
        for lang, word in (("ru", "Избранное"), ("en", "Favorites")):
            self.assertIn(word, chains_texts.tr("menu_set_none", lang))
            self.assertIn(word.lower() if lang == "en" else "избранное", chains_texts.tr("set_new", lang, type="X"))
        for key, val in chains_texts.TEXTS["ru"].items():
            self.assertIsNone(re.search(r"Набор\b", val), key)     # "Наборы избранного" - the hop mode
            self.assertNotIn("«", val, key)
            self.assertNotIn("—", val, key)
        self.assertEqual(set(chains_texts.TEXTS["ru"]), set(chains_texts.TEXTS["en"]))

    def test_hop_menu_tooltips_explain_socket_fast_reserve(self):
        """Decision of the user 09.11.2026: a tooltip explains "via the node's own socket" (and fast / reserve)."""
        a = self.wg()
        menu = a.hop_menu(self.c1, 1, popup=False)
        tips = a.widgets["hop_menu_tips"]
        self.assertIs(tips.menu, menu)
        self.assertIn("локальный", tips.entry_tip("🔌 Через свой сокет узла"))
        self.assertIn("пинг", tips.entry_tip("⚡ Самый быстрый (по пингу)"))
        self.assertIn("приватные копии", tips.entry_tip("🛡 Резерв (приватная копия WG/AmneziaWG)"))
        self.assertEqual(tips.entry_tip("нет такого пункта"), "")
        at = menu_index(menu)
        menu.activate(at["🔌 Через свой сокет узла"])
        tips._select()
        self.assertIn("сокет", tips.current_text())
        tips.hide()

    def test_hop_menu_has_fast_and_reserve_flags(self):
        a = self.wg()
        fast, reserve = "⚡ Самый быстрый (по пингу)", "🛡 Резерв (приватная копия WG/AmneziaWG)"
        menu = a.hop_menu(self.c1, 1, popup=False)
        at = menu_index(menu)
        self.assertEqual((menu.type(at[fast]), menu.type(at[reserve])), ("checkbutton", "checkbutton"))
        self.assertEqual(str(menu.entrycget(at[reserve], "state")), "normal")     # WireGuard, hop 2
        self.assertEqual(str(menu.entrycget(at[fast], "state")), "normal")
        self.assertFalse(a.fast_var.get() or a.reserve_var.get())
        menu = a.hop_menu(self.c2, 1, popup=False)                               # SOCKS5: no reserve
        self.assertEqual(str(menu.entrycget(menu_index(menu)[reserve], "state")), "disabled")
        menu = a.hop_menu(self.c2, 0, popup=False)                               # hop 1: no reserve, fast yes
        at = menu_index(menu)
        self.assertEqual(str(menu.entrycget(at[reserve], "state")), "disabled")
        self.assertEqual(str(menu.entrycget(at[fast], "state")), "normal")
        menu = a.hop_menu(self.c1, 0, popup=False)                               # a group hop: neither
        at = menu_index(menu)
        self.assertEqual(str(menu.entrycget(at[fast], "state")), "disabled")
        self.assertEqual(str(menu.entrycget(at[reserve], "state")), "disabled")

    def test_fast_flag_is_saved_and_shown(self):
        a = self.app
        self.assertTrue(a.toggle_fast(self.c2, 1, True))
        h = chains_model.find(self.saved(), self.c2)["hops"][1]
        self.assertEqual((h["fast"], h["auto"], h["pool"]), (True, True, ["Proxy-77"]))
        self.assertIn("самый быстрый", a.lbl_status.cget("text"))
        a.hop_menu(self.c2, 1, popup=False)
        self.assertTrue(a.fast_var.get())
        self.assertFalse(a.toggle_fast(self.c2, 1, True))                        # already so
        self.assertTrue(a.toggle_lock(self.c2, 0))
        self.assertTrue(a.toggle_fast(self.c2, 0, True))
        self.assertIn("закреплено", a.lbl_status.cget("text"))                   # works after unpinning
        self.assertTrue(a.toggle_fast(self.c2, 1, False))
        self.assertNotIn("fast", chains_model.find(self.saved(), self.c2)["hops"][1])
        self.assertIn("только при падении", a.lbl_status.cget("text"))
        self.assertFalse(a.toggle_fast(self.c1, 0, True))                        # a group: the model refuses
        self.assertIn("Самый быстрый:", a.lbl_status.cget("text"))

    def test_reserve_asks_for_the_nodes_it_stops_and_excludes_the_socket(self):
        a = self.wg()
        self.assertEqual([x["sid"] for x in a.reserve_stops(self.c1, 1)], ["Proxy-241", "Proxy-250"])
        self.assertTrue(a.toggle_socket(self.c1, 1, True))
        asked = []
        self.assertFalse(a.toggle_reserve(self.c1, 1, True, ask=lambda text: asked.append(text) or False))
        self.assertIn("- wg-DE-1 :1341", asked[0])
        self.assertIn("- awg-NL-2 :1350", asked[0])
        self.assertIn("будут остановлены", asked[0])
        h = chains_model.find(self.saved(), self.c1)["hops"][1]
        self.assertTrue(h["socket"])                                             # refused: nothing changed
        self.assertNotIn("reserve", h)
        self.assertTrue(a.toggle_reserve(self.c1, 1, True, ask=lambda text: True))
        h = chains_model.find(self.saved(), self.c1)["hops"][1]
        self.assertTrue(h["reserve"])
        self.assertNotIn("socket", h)                                            # one excludes the other
        self.assertEqual(h["pool"], ["Proxy-240", "Proxy-241", "Proxy-250"])
        text = a.lbl_status.cget("text")
        self.assertIn("в резерве", text)
        self.assertIn("через сокет выключено", text)
        a.hop_menu(self.c1, 1, popup=False)
        self.assertEqual((a.reserve_var.get(), a.socket_var.get()), (True, False))
        self.assertTrue(a.toggle_socket(self.c1, 1, True))                       # the socket drops the reserve
        self.assertNotIn("reserve", chains_model.find(self.saved(), self.c1)["hops"][1])
        self.assertIn("резерв снят", a.lbl_status.cget("text"))
        self.assertTrue(a.toggle_socket(self.c1, 1, False))
        a.nodes = [dict(n, running=False) for n in NODES_WG]                     # nothing to stop: no question
        self.assertTrue(a.toggle_reserve(self.c1, 1, True, ask=lambda text: self.fail("asked")))
        self.assertTrue(a.toggle_reserve(self.c1, 1, False))
        self.assertNotIn("reserve", chains_model.find(self.saved(), self.c1)["hops"][1])
        self.assertIn("резерв снят", a.lbl_status.cget("text"))
        self.assertFalse(a.toggle_reserve(self.c2, 1, True, ask=lambda text: True))   # SOCKS5: the model's reason
        self.assertIn("Резерв:", a.lbl_status.cget("text"))
        self.assertIn("WireGuard / AmneziaWG", a.lbl_status.cget("text"))
        self.assertNotIn("reserve", chains_model.find(self.saved(), self.c2)["hops"][1])

    def test_favorites_menu_of_a_reserved_hop(self):
        a = self.wg()
        self.assertTrue(a.toggle_reserve(self.c1, 1, True, ask=lambda text: True))
        menu = a.hop_menu(self.c1, 1, popup=False)
        at = menu_index(menu)
        self.assertIn("⭐ Наборы избранного…", at)
        self.assertIn("★ Управление избранным…", at)
        self.assertNotIn("Избранное: нет", at)                                  # the old cascade is gone
        seen = {}

        def pick(parent, type_, nodes, apps, **kw):
            seen.update(kw, type_=type_)
            return {"name": "Discord выходы", "proxies": ["Proxy-241", "Proxy-250"],
                    "types": ["wireguard", "amneziawg"]}
        st = a.new_set(self.c1, 1, pick=pick)
        self.assertEqual((seen["type_"], seen["types"]), ("wireguard", ["wireguard", "amneziawg"]))
        check = seen["reserve_check"]
        self.assertEqual(check("Proxy-241"), "")
        self.assertIn("System_Proxy", check("Proxy-252"))
        self.assertIn("только WireGuard / AmneziaWG", check("Proxy-77"))
        self.assertEqual((st["type"], st["types"]), ("wireguard", ["wireguard", "amneziawg"]))
        h = chains_model.find(self.saved(), self.c1)["hops"][1]
        self.assertEqual((h["set"], h["pool"]), (st["id"], ["Proxy-240", "Proxy-241", "Proxy-250"]))
        menu = a.hop_menu(self.c1, 1, popup=False)
        self.assertIn("Наборы: Discord выходы · 3", menu_index(menu))
        self.assertEqual(a.mode_var.get(), "sets")
        seen.clear()
        a.edit_set(st["id"], pick=pick, cid=self.c1, index=1)
        self.assertEqual(seen["types"], ["wireguard", "amneziawg"])
        self.assertIn("reserve_check", seen)
        self.assertIn("WireGuard + AmneziaWG", seen["title"])
        seen.clear()
        a.edit_set(st["id"], pick=pick)                                          # from the manager: no hop
        self.assertNotIn("reserve_check", seen)

    def test_set_picker_click_does_not_rebuild_the_list(self):
        """Live 09.11.2026: every click rebuilt ~250 rows - the list blinked for ~0.6 s. Rows are cached: a click
        repaints its row, a filter re-packs the same widgets."""
        import time as _time
        a = self.wg()
        many = [dict(n, sid=f"Proxy-{900 + i}", port=3000 + i, name=f"vl-{i}", proto="vless", running=True)
                for i, n in enumerate([NODES_WG[0]] * 250)]
        p = chains_picker.SetPicker(a.root, "vless", nodes=many, apps_data={}, colors=chains_console.C, title="",
                                    scale=1.0, workspaces=[], groups=[])
        self.addCleanup(p._close)
        self.assertEqual(len(p.rows), 250)
        before = {k: str(r) for k, r in p.rows.items()}
        t0 = _time.perf_counter()
        for k in list(p.rows)[:20]:
            self.assertTrue(p.choose(k))
        per_click = (_time.perf_counter() - t0) / 20
        self.assertLess(per_click, 0.05, per_click)                       # was a full rebuild of the list
        self.assertEqual({k: str(r) for k, r in p.rows.items()}, before)  # the same widgets
        row = p.rows["proxy:Proxy-900"]
        self.assertTrue(row.painted)
        self.assertEqual(row.cget("bg"), p._c("hover", "#45475a"))
        p.choose("proxy:Proxy-900")
        self.assertFalse(row.painted)
        self.assertEqual(row.cget("bg"), p._c("card", "#252538"))
        self.assertEqual(p.lbl_chosen.cget("text"), "В избранном: 19")
        p.search_var.set("vl-12")                                        # filter: cached rows re-packed
        self.assertEqual(sorted(p.rows), sorted(f"proxy:Proxy-{900 + i}" for i in (12,) + tuple(range(120, 130))))
        self.assertEqual(str(p.rows["proxy:Proxy-912"]), before["proxy:Proxy-912"])
        p.search_var.set("")
        self.assertEqual(len(p.rows), 250)
        p.select_visible(False)
        self.assertFalse(any(r.painted for r in p.rows.values()))

    def test_set_picker_several_types_and_reserve_check(self):
        a = self.wg()
        p = chains_picker.SetPicker(a.root, "wireguard", nodes=NODES_WG, apps_data=demo_apps(),
                                    colors=chains_console.C, title="", set_={"name": "x", "proxies": ["Proxy-252"]},
                                    types=["wireguard", "amneziawg"],
                                    reserve_check=lambda sid: "нельзя" if sid == "Proxy-252" else "", scale=1.0,
                                    workspaces=[], groups=[])
        self.addCleanup(p._close)
        self.assertEqual(p.set_type, "wireguard")
        self.assertEqual(sorted(p.rows), ["proxy:Proxy-240", "proxy:Proxy-241", "proxy:Proxy-250", "proxy:Proxy-252"])
        self.assertEqual(p.proto, chains_picker.ALL)                             # several types: no filter first
        self.assertEqual(list(p.rows)[-1], "proxy:Proxy-252")                    # gray ones last
        self.assertIsNotNone(p.lbl_reserve)
        self.assertTrue(p.choose("proxy:Proxy-252"))                             # in the set: may be unchecked
        self.assertFalse(p.choose("proxy:Proxy-252"))                            # gray: never checked again
        p.select_visible(True)
        self.assertNotIn("Proxy-252", p.selected)
        p.ok()
        self.assertEqual(p.result, {"name": "x", "proxies": ["Proxy-240", "Proxy-241", "Proxy-250"],
                                    "types": ["wireguard", "amneziawg"]})
        calls = {}
        got = chains_picker.pick_set(a.root, "wireguard", NODES_WG, None, types=["wireguard", "amneziawg"],
                                     reserve_check=len, factory=lambda *x, **kw: calls.update(kw) or
                                     mock.Mock(show=lambda: "done"))
        self.assertEqual(got, "done")
        self.assertEqual((calls["types"], calls["reserve_check"]), (["wireguard", "amneziawg"], len))

    def test_hop_picker_grays_a_node_reserved_by_another_chain(self):
        a = self.app
        nodes = [dict(n, reserved={"chain": self.c2, "name": "Другая"}) if n["sid"] == "Proxy-241" else n
                 for n in NODES_WG]
        hops = chains_model.find(a.data, self.c1)["hops"]
        why = {it.hop["ref"]: it.problem for it in chains_picker.items(hops, 1, "replace", nodes, None, self.c1)}
        self.assertEqual(why["Proxy-241"], "зарезервирован цепочкой Другая")
        why = {it.hop["ref"]: it.problem for it in chains_picker.items(hops, 1, "replace", nodes, None, self.c2)}
        self.assertNotIn("зарезервирован", why["Proxy-241"])                    # its own chain may take it
        p = chains_picker.HopPicker(a.root, hops, 1, "replace", nodes, demo_apps(), colors=chains_console.C,
                                    workspaces=[], groups=[], chain_id=self.c1)
        self.addCleanup(p._close)
        self.assertFalse(p.choose("proxy:Proxy-241"))
        seen = {}
        a.replace_hop(self.c1, 1, pick=lambda *x, **kw: seen.update(kw))       # the window passes its chain
        self.assertEqual(seen["chain_id"], self.c1)
        a.add_hop(self.c2, "right", pick=lambda *x, **kw: seen.update(kw))
        self.assertEqual(seen["chain_id"], self.c2)

    def test_manager_lists_favorites_and_edits_them(self):
        a = self.wg()
        self.assertEqual(a.btn_sets.cget("text"), "★ Избранное")
        pick = lambda parent, type_, *x, **kw: {"name": "", "proxies": ["Proxy-241", "Proxy-250"],
                                                "types": kw["types"]}
        wg = a.create_set(["wireguard", "amneziawg"], pick=pick)
        self.assertEqual((wg["name"], wg["types"]), ("Набор WireGuard + AmneziaWG", ["wireguard", "amneziawg"]))
        vl = a.new_set(self.c2, 0, pick=lambda *x, **kw: {"name": "Мои VLESS", "proxies": ["Proxy-1"],
                                                          "types": kw["types"]})
        rows = {r["id"]: r for r in a.set_rows()}
        self.assertEqual((rows[wg["id"]]["n"], rows[wg["id"]]["users"]), (2, 0))
        self.assertEqual((rows[vl["id"]]["types_title"], rows[vl["id"]]["users"]), ("VLESS", 1))
        mgr = a.manage_sets(show=False)
        self.addCleanup(mgr.close)
        self.assertIs(a.manage_sets(show=False), mgr)                            # one window
        self.assertEqual(mgr.widgets[f"info:{wg['id']}"].cget("text"),
                         "WireGuard + AmneziaWG · прокси: 2 · звеньев: 0")
        self.assertEqual(mgr.widgets[f"info:{vl['id']}"].cget("text"), "VLESS · прокси: 1 · звеньев: 1")
        labels = [mgr.new_menu.entrycget(i, "label") for i in range(mgr.new_menu.index("end") + 1)]
        self.assertEqual(labels[-1], "WireGuard + AmneziaWG")
        self.assertIn("VLESS", labels)
        with mock.patch.object(chains_picker, "pick_set",
                               side_effect=lambda *x, **kw: {"name": "Быстрые", "proxies": [], "types": kw["types"]}):
            fire(mgr.widgets[f"edit:{vl['id']}"], "<Button-1>")
            self.assertEqual(mgr.widgets[f"name:{vl['id']}"].cget("text"), "Быстрые")
            mgr.new(["socks5"])
        self.assertEqual(self.saved()["sets"][-1]["types"], ["socks5"])
        with mock.patch.object(a, "_ask", return_value=True):
            fire(mgr.widgets[f"delete:{vl['id']}"], "<Button-1>")
        self.assertNotIn(f"name:{vl['id']}", mgr.widgets)
        self.assertNotIn("set", chains_model.find(self.saved(), self.c2)["hops"][0])
        self.assertEqual(len(mgr.shown), 2)


class OnBridgeConsoleTest(unittest.TestCase):
    """The window and a service On-Bridge chain: marked, hop 2 locked (with the reason), only the bridge changes,
    deleted after a question."""
    _cancel_timers, saved = ConsoleTest._cancel_timers, ConsoleTest.saved

    def setUp(self):
        ConsoleTest.setUp(self)
        data = chains_model.load()
        self.sc = chains_model.make_onbridge_chain(data, "Proxy-77", BRIDGE_NODES)["id"]
        chains_model.save(data)
        a = self.app
        a.data = chains_model.load()
        a._data_json = chains_console._dump(a.data)          # as reload() does (the merge base)
        a.nodes = BRIDGE_NODES
        a.render()

    def test_control_view_of_the_service_chain(self):
        import chain_strip
        a = self.app
        reply = json.loads(a.control_reply("VIEWS"))
        self.assertEqual([v["id"] for v in reply["views"]], [self.c1, self.c2, self.sc])
        self.assertEqual([v["service"] for v in reply["views"]], [False, False, True])
        v = json.loads(a.control_reply(f"VIEW {self.sc}"))["view"]
        self.assertTrue(v["service"])
        self.assertTrue(v["auto"])
        self.assertEqual(v["can_right"], [False, "служебная цепочка On-Bridge: меняется из Обзора"])
        self.assertEqual(chain_strip.view_from_dict(v), a.strips[self.sc].view)

    def test_card_is_marked(self):
        lbl = self.app.widgets[f"service:{self.sc}"]
        self.assertEqual(lbl.cget("text"), "служебная · On-Bridge узла us-socks-5")
        self.assertNotIn(f"service:{self.c1}", self.app.widgets)
        strip = self.app.strips[self.sc]
        self.assertIn("🔄 авто из 2", strip.widgets["hop_proto:0"].cget("text"))    # the bridges of NODE_LIST
        self.assertIn("свой сокет :1377", strip.widgets["hop_proto:1"].cget("text"))
        self.assertNotIn("hop_error:1", strip.widgets)                             # the node itself is fine
        self.assertFalse(strip.view.can_right[0])
        self.assertEqual(strip.view.can_right[1], "служебная цепочка On-Bridge: меняется из Обзора")

    def test_hop_2_is_locked_with_the_reason(self):
        a = self.app
        locked = "служебная цепочка On-Bridge: меняется из Обзора"
        picks = []
        self.assertFalse(a.replace_hop(self.sc, 1, pick=lambda *args, **kw: picks.append(1)))
        self.assertEqual(picks, [])                                                 # no picker at all
        self.assertEqual(a.lbl_status.cget("text"), locked)
        a.status("")
        self.assertFalse(a.add_hop(self.sc, "right", pick=lambda *args, **kw: picks.append(1)))
        self.assertEqual(a.lbl_status.cget("text"), locked)
        self.assertFalse(a.remove_hop(self.sc, 1))
        self.assertFalse(a.move_hop(self.sc, 0, 1))
        self.assertIsNone(a.edit_auto(self.sc, 1, pick=lambda *args, **kw: picks.append(1)))
        self.assertEqual(picks, [])
        self.assertEqual(len(chains_model.find(self.saved(), self.sc)["hops"]), 2)
        menu = a.hop_menu(self.sc, 1, popup=False)
        self.assertEqual(menu.entrycget(0, "label"), locked)
        self.assertEqual(menu.entrycget(0, "state"), "disabled")
        labels = {menu.entrycget(i, "label"): menu.entrycget(i, "state") for i in range(menu.index("end") + 1)
                  if menu.type(i) == "command"}
        self.assertEqual(labels["Заменить…"], "disabled")
        self.assertEqual(labels["Удалить звено"], "disabled")
        self.assertEqual(labels["← Влево"], "disabled")
        menu0 = a.hop_menu(self.sc, 0, popup=False)
        labels0 = {menu0.entrycget(i, "label"): menu0.entrycget(i, "state") for i in range(menu0.index("end") + 1)
                   if menu0.type(i) == "command"}
        self.assertEqual(labels0["Заменить…"], "normal")
        self.assertEqual(labels0["🔄 Автоподбор (вкл)…"], "normal")
        self.assertEqual(labels0["Вправо →"], "disabled")

    def test_bridge_changes_through_the_pool(self):
        a = self.app
        seen = {}

        def pick(root, chain, index, nodes, apps, **kw):
            seen["sids"] = [n["sid"] for n in nodes]
            return {"auto": True, "pool": ["Proxy-1"]}
        first = a.edit_auto(self.sc, 0, pick=pick)
        self.assertEqual(seen["sids"], ["Proxy-1", "Proxy-2"])                    # only the bridges are offered
        self.assertEqual(first["pool_exclude"], ["Proxy-2"])
        saved = chains_model.find(self.saved(), self.sc)["hops"][0]
        self.assertEqual((saved["pool_source"], saved["pool_exclude"]), ("bridge", ["Proxy-2"]))
        self.assertIn("в пуле 1", a.lbl_status.cget("text"))
        # replace by hand: the chosen bridge becomes the preferred one, the pool keys stay
        self.assertTrue(a.replace_hop(self.sc, 0, pick=lambda *args, **kw: chains_model.hop("proxy", "Proxy-2")))
        saved = chains_model.find(self.saved(), self.sc)["hops"][0]
        self.assertEqual((saved["ref"], saved["pref"], saved["pool_source"], saved["pool_exclude"]),
                         ("Proxy-2", "Proxy-2", "bridge", []))

    def test_service_chain_copy_and_no_socket_flag(self):
        a = self.app
        menu = a.hop_menu(self.sc, 1, popup=False)
        self.assertEqual(str(menu.entrycget(menu_index(menu)["🔌 Через свой сокет узла"], "state")), "disabled")
        self.assertFalse(a.toggle_socket(self.sc, 1, True))
        self.assertIn("служебная", a.lbl_status.cget("text"))
        self.assertIn(f"copy:{self.sc}", a.widgets)
        clone = a.copy_chain(self.sc)
        stored = chains_model.find(self.saved(), clone["id"])
        self.assertFalse(chains_model.is_service(stored))
        self.assertEqual((stored["clone_of"], stored["owner"]), (self.sc, ""))
        self.assertEqual(stored["hops"][1], {"kind": "proxy", "ref": "Proxy-77", "socket": True})
        self.assertTrue(stored["hops"][0]["auto"])
        self.assertEqual(stored["hops"][0]["pool"], ["Proxy-1", "Proxy-2"])      # the bridges, own pool now
        self.assertTrue(chains_model.is_service(chains_model.find(self.saved(), self.sc)))   # the original stays
        menu = a.hop_menu(clone["id"], 1, popup=False)                            # the copy: an ordinary chain
        self.assertEqual(str(menu.entrycget(menu_index(menu)["🔌 Через свой сокет узла"], "state")), "normal")

    def test_delete_asks(self):
        asked = []
        self.assertFalse(self.app.delete(self.sc, ask=lambda text: asked.append(text) or False))
        self.assertIn("служебную цепочку", asked[0])
        self.assertIn("us-socks-5", asked[0])
        self.assertIsNotNone(chains_model.find(self.saved(), self.sc))
        with mock.patch.object(self.app, "_bg", side_effect=lambda fn, name="": fn()):
            self.assertTrue(self.app.delete(self.sc, ask=lambda text: True))
        self.assertIsNone(chains_model.onbridge_chain(self.saved(), "Proxy-77"))
        self.assertIn(("stop", self.sc), self.watcher.calls)


class HopSetsModeTest(unittest.TestCase):
    """A hop: one proxy or several favorites sets (decision of the user 09.11.2026): the first choice of a new hop
    ("Что поставить в звено?"), the modal SetsChooser (groups by type, the whole group, gray sets, search, a click
    without a rebuild, a new set), the mode block of the hop menu and the reserve question. Windows are built
    withdrawn and driven by direct calls (never shown)."""
    setUp = ConsoleTest.setUp
    saved = ConsoleTest.saved
    _cancel_timers = ConsoleTest._cancel_timers

    def sets(self):
        """WireGuard / AmneziaWG nodes and three user sets: 2 VLESS, one WireGuard + AmneziaWG."""
        a = self.app
        a.nodes = NODES_WG
        mine = chains_model.new_set(a.data, "Мои VLESS", "vless", ["Proxy-1"])
        fast = chains_model.new_set(a.data, "Быстрые VLESS", "vless", ["Proxy-2", "Proxy-1"])
        exits = chains_model.new_set(a.data, "WG выходы", "wireguard", ["Proxy-241", "Proxy-250"],
                                     types=["wireguard", "amneziawg"])
        a.commit()
        return mine["id"], fast["id"], exits["id"]

    def chooser(self, **kw):
        a = self.app
        args = dict(colors=chains_console.C, scale=1.0)
        args.update(kw)
        groups = args.pop("groups", None) or chains_model.sets_by_type(a.data, a.nodes)
        p = chains_picker.SetsChooser(a.root, groups, **args)
        self.addCleanup(p._close)
        return p

    # ── the first choice ──
    def test_first_choice_window(self):
        a = self.app
        k = chains_picker.KindChooser(a.root, colors=chains_console.C, title="Новое звено: выход")
        self.assertEqual(k.lbl_question.cget("text"), "Что поставить в звено?")
        self.assertEqual(k.cards["proxy"].head.cget("text"), "● Один прокси")
        self.assertEqual(k.cards["sets"].head.cget("text"), "⭐ Наборы избранного")
        self.assertIn("наборов", k.cards["sets"].sub.cget("text"))
        fire(k.cards["sets"].sub, "<Button-1>")                                  # the whole card is a button
        self.assertEqual(k.result, "sets")
        self.assertFalse(k.win.winfo_exists())
        k = chains_picker.KindChooser(a.root, colors=chains_console.C)
        self.assertFalse(k.choose("other"))
        k.cancel()
        self.assertIsNone(k.result)
        got = chains_picker.pick_kind(a.root, factory=lambda *x, **kw: mock.Mock(show=lambda: "proxy"))
        self.assertEqual(got, "proxy")

    def test_new_hop_asks_first_then_one_proxy_or_cancel(self):
        a = self.app
        picked = []
        with mock.patch.object(chains_picker, "pick_kind", return_value=None) as kind:
            self.assertFalse(a.add_hop(self.c2, "right"))                        # cancelled: nothing else
            self.assertIsNone(a.new_chain())
        self.assertEqual(kind.call_count, 2)
        self.assertEqual(kind.call_args_list[0].kwargs["title"], "Новое звено: выход")
        self.assertEqual(kind.call_args_list[1].kwargs["title"], "Новая цепочка: первое звено (bridge1)")
        n = len(self.saved()["chains"])
        with mock.patch.object(chains_picker, "pick_kind", return_value="proxy"), \
                mock.patch.object(chains_picker, "pick",
                                  side_effect=lambda *x, **kw: picked.append(kw) or chains_model.hop("proxy",
                                                                                                   "Proxy-1")):
            self.assertTrue(a.add_hop(self.c2, "left"))                          # one proxy: HopPicker as before
        self.assertEqual(chains_model.find(self.saved(), self.c2)["hops"][0], {"kind": "proxy", "ref": "Proxy-1"})
        self.assertEqual(picked[0]["chain_id"], self.c2)
        self.assertEqual(len(self.saved()["chains"]), n)
        self.assertTrue(a.add_hop(self.c2, "right", first=lambda: "proxy",
                                  pick=lambda *x, **kw: chains_model.hop("proxy", "Proxy-240")))

    def test_new_hop_of_several_sets(self):
        a = self.app
        mine, fast, exits = self.sets()
        seen = {}

        def choose(parent, groups, **kw):
            seen.update(kw, groups=groups)
            return [fast, mine]
        self.assertTrue(a.add_hop(self.c2, "left", first="sets", choose=choose))
        self.assertEqual([g for g, _ in seen["groups"]], ["vless", "wireguard", "amneziawg", "socks5", "openvpn"])
        self.assertEqual(seen["selected"], [])
        self.assertEqual(seen["title"], "Наборы избранного: bridge1")
        self.assertEqual(seen["problem"](mine), "")
        self.assertIn("смешивать", seen["problem"](exits))                     # hop 1: no mixed types
        self.assertEqual(seen["size"](fast), 2)
        self.assertEqual(seen["union"]([fast, mine]), 2)
        h = chains_model.find(self.saved(), self.c2)["hops"][0]
        self.assertEqual(h["ref"], "Proxy-1")                                    # Proxy-2 is hop 2 already
        self.assertEqual((h["sets"], h["set"], h["auto"]), ([fast, mine], fast, True))
        self.assertIn("Звено 1 берёт автоподбор из наборов: Быстрые VLESS + Мои VLESS", a.lbl_status.cget("text"))
        seen.clear()
        self.assertFalse(a.add_hop(self.c2, "right", first="sets", choose=lambda *x, **kw: seen.update(kw)))
        self.assertIn("OpenVPN", seen["problem"]("all:openvpn"))               # gray for hops 2..N
        self.assertEqual(len(chains_model.find(self.saved(), self.c2)["hops"]), 3)
        # nothing of the sets can take the place: the reason, nothing stored
        self.assertFalse(a.add_hop(self.c2, "right", first="sets", choose=lambda *x, **kw: [mine]))
        self.assertEqual(a.lbl_status.cget("text"), "В выбранных наборах нет прокси, который может стать этим "
                                                    "звеном")
        self.assertEqual(len(chains_model.find(self.saved(), self.c2)["hops"]), 3)

    def test_new_chain_of_sets_prefers_a_running_proxy(self):
        a = self.app
        a.nodes = [dict(n, running=False) if n["sid"] == "Proxy-1" else n for n in NODES_WG]
        chain = a.new_chain(first="sets", choose=lambda *x, **kw: ["all:vless"])
        self.assertIsNotNone(chain)
        h = chains_model.find(self.saved(), chain["id"])["hops"]
        self.assertEqual(len(h), 1)
        self.assertEqual((h[0]["ref"], h[0]["sets"], h[0]["pool"]), ("Proxy-2", ["all:vless"],
                                                                      ["Proxy-2", "Proxy-1"]))
        self.assertIn("Создана цепочка", a.lbl_status.cget("text"))
        n = len(self.saved()["chains"])
        self.assertIsNone(a.new_chain(first="sets", choose=lambda *x, **kw: None))     # cancelled
        self.assertEqual(len(self.saved()["chains"]), n)

    def test_sets_with_amneziawg_on_hop_2_ask_for_the_reserve(self):
        a = self.app
        _, _, exits = self.sets()
        asked = []
        self.assertFalse(a.add_hop(self.c2, "right", first="sets", choose=lambda *x, **kw: [exits],
                                   ask=lambda text: asked.append(text) or False))
        self.assertIn("Включить резерв?", asked[0])
        self.assertIn("- wg-DE-1 :1341", asked[0])
        self.assertIn("- awg-NL-2 :1350", asked[0])
        self.assertEqual(len(chains_model.find(self.saved(), self.c2)["hops"]), 2)     # "no": no hop
        self.assertTrue(a.add_hop(self.c2, "right", first="sets", choose=lambda *x, **kw: [exits],
                                  ask=lambda text: True))
        h = chains_model.find(self.saved(), self.c2)["hops"][2]
        self.assertTrue(h["reserve"])
        self.assertEqual((h["ref"], h["sets"]), ("Proxy-241", [exits]))
        self.assertEqual(sorted(h["pool"]), ["Proxy-241", "Proxy-250"])
        # the hop menu: the same question for a plain hop 2 (SOCKS5 -> the WG / AmneziaWG favorites)
        asked.clear()
        self.assertFalse(a.choose_sets(self.c1, 1, choose=lambda *x, **kw: [exits],
                                       ask=lambda text: asked.append(text) or False))
        self.assertIn("Включить резерв?", asked[0])
        self.assertNotIn("sets", chains_model.find(self.saved(), self.c1)["hops"][1])
        a.nodes = [dict(n, running=False) for n in NODES_WG]
        self.assertTrue(a.choose_sets(self.c1, 1, choose=lambda *x, **kw: [exits],
                                      ask=lambda text: asked.append(text) or True))
        self.assertIn("Запущенных узлов для остановки нет", asked[-1])
        h = chains_model.find(self.saved(), self.c1)["hops"][1]
        self.assertEqual((h["reserve"], h["sets"]), (True, [exits]))

    # ── the mode block of the hop menu ──
    def test_hop_menu_mode_block(self):
        a = self.app
        mine, fast, _ = self.sets()
        menu = a.hop_menu(self.c2, 0, popup=False)
        at = menu_index(menu)
        self.assertEqual(list(at)[1:4], ["● Один прокси", "⭐ Наборы избранного…", "★ Управление избранным…"])
        self.assertEqual((menu.type(at["● Один прокси"]), menu.type(at["⭐ Наборы избранного…"])),
                         ("radiobutton", "radiobutton"))
        self.assertEqual(a.mode_var.get(), "proxy")
        self.assertFalse(any(k.startswith("Избранное") for k in at))            # the old cascade is gone
        tips = a.widgets["hop_menu_tips"]
        self.assertIn("один прокси", tips.entry_tip("● Один прокси"))
        self.assertIn("объединения", tips.entry_tip("⭐ Наборы избранного…"))
        seen = {}
        self.assertTrue(a.choose_sets(self.c2, 0, choose=lambda *x, **kw: seen.update(kw) or [mine, fast]))
        self.assertEqual(seen["selected"], [])
        h = chains_model.find(self.saved(), self.c2)["hops"][0]
        self.assertEqual((h["ref"], h["sets"], h["pool"]), ("Proxy-2", [mine, fast], ["Proxy-2", "Proxy-1"]))
        menu = a.hop_menu(self.c2, 0, popup=False)
        at = menu_index(menu)
        self.assertEqual(a.mode_var.get(), "sets")
        caption = "Наборы: Мои VLESS + Быстрые VLESS · 2"
        self.assertEqual(str(menu.entrycget(at[caption], "state")), "disabled")
        self.assertFalse(a.choose_sets(self.c2, 0, choose=lambda *x, **kw: seen.update(kw) or None))
        self.assertEqual(seen["selected"], [mine, fast])                         # the current ones checked
        self.assertTrue(a.single_proxy(self.c2, 0))
        h = chains_model.find(self.saved(), self.c2)["hops"][0]
        self.assertNotIn("sets", h)
        self.assertNotIn("set", h)
        self.assertEqual((h["ref"], h["pool"]), ("Proxy-2", ["Proxy-2", "Proxy-1"]))     # the last pool stays
        self.assertIn("один прокси", a.lbl_status.cget("text"))
        self.assertFalse(a.single_proxy(self.c2, 0))                             # already so
        # a refusal of the model goes to the status line
        self.assertFalse(a.choose_sets(self.c2, 1, choose=lambda *x, **kw: ["all:openvpn"]))
        self.assertIn("Избранное:", a.lbl_status.cget("text"))
        self.assertNotIn("sets", chains_model.find(self.saved(), self.c2)["hops"][1])
        # via the socket: both disabled, the reason shown
        self.assertTrue(a.toggle_socket(self.c2, 1, True))
        menu = a.hop_menu(self.c2, 1, popup=False)
        at = menu_index(menu)
        self.assertEqual(str(menu.entrycget(at["⭐ Наборы избранного…"], "state")), "disabled")
        self.assertEqual(str(menu.entrycget(at["Избранное: свой пул (разные типы через сокет)"], "state")),
                         "disabled")
        self.assertFalse(a.choose_sets(self.c2, 1, choose=lambda *x, **kw: self.fail("opened")))

    def test_manager_counts_hops_of_several_sets(self):
        a = self.app
        mine, fast, _ = self.sets()
        self.assertTrue(a.choose_sets(self.c2, 0, choose=lambda *x, **kw: [mine, fast]))
        rows = {r["id"]: r for r in a.set_rows()}
        self.assertEqual((rows[mine]["users"], rows[fast]["users"]), (1, 1))
        mgr = a.manage_sets(show=False)
        self.addCleanup(mgr.close)
        self.assertEqual(mgr.widgets[f"info:{fast}"].cget("text"), "VLESS · прокси: 2 · звеньев: 1")

    # ── SetsChooser ──
    def test_chooser_groups_by_type_and_marks_a_whole_group(self):
        mine, fast, exits = self.sets()
        p = self.chooser(size=lambda sid: chains_model.set_size(self.app.data, sid, NODES_WG),
                         union=lambda ids: len(chains_model.set_union(self.app.data, ids, NODES_WG)))
        self.assertEqual(list(p._headers), ["vless", "wireguard", "amneziawg", "socks5", "openvpn"])
        self.assertEqual(p._headers["vless"].title.cget("text"), "VLESS · 3")
        self.assertEqual(list(p.rows)[:3], ["vless|all:vless", f"vless|{fast}", f"vless|{mine}"])
        self.assertIn(f"wireguard|{exits}", p.rows)
        row = p.rows[f"vless|{fast}"]
        texts = [w.cget("text") for w in (row.check_lbl, row.name_lbl, row.kinds_lbl, row.count_lbl)]
        self.assertEqual(texts, ["☐", "Быстрые VLESS", "VLESS", "2 прокси"])
        self.assertEqual(p.lbl_chosen.cget("text"), "Выбрано: 0 наборов · 0 прокси")
        fire(p._headers["vless"].title, "<Button-1>")                            # the whole group
        self.assertEqual(p.selected, ["all:vless", fast, mine])
        self.assertEqual(p._headers["vless"].btn.cget("text"), "Снять все")
        self.assertEqual(p.lbl_chosen.cget("text"), "Выбрано: 3 наборов · 2 прокси")
        fire(p._headers["vless"].btn, "<Button-1>")
        self.assertEqual(p.selected, [])
        self.assertEqual(p._headers["vless"].btn.cget("text"), "Отметить все")
        p.toggle(exits)
        p.toggle(mine)
        p.ok()
        self.assertEqual(p.result, [exits, mine])                               # in the order of marking

    def test_chooser_click_repaints_only_its_row(self):
        mine, fast, exits = self.sets()
        p = self.chooser()
        before = {k: str(r) for k, r in p.rows.items()}
        row = p.rows[f"vless|{mine}"]
        other = p.rows[f"vless|{fast}"]
        with mock.patch.object(p, "render", side_effect=AssertionError("rebuilt")), \
                mock.patch.object(p, "_paint", wraps=p._paint) as paint:
            fire(row.name_lbl, "<Button-1>")
        self.assertEqual({id(c.args[0]) for c in paint.call_args_list}, {id(row)})
        self.assertTrue(row.painted)
        self.assertEqual(row.check_lbl.cget("text"), "☑")
        self.assertEqual(row.cget("bg"), p._c("hover", "#45475a"))
        self.assertIsNot(other.painted, True)
        self.assertEqual({k: str(r) for k, r in p.rows.items()}, before)       # the same widgets
        p.toggle(mine)
        self.assertFalse(row.painted)
        self.assertEqual(row.check_lbl.cget("text"), "☐")

    def test_chooser_gray_sets_search_and_visible(self):
        mine, fast, exits = self.sets()
        p = self.chooser(selected=[exits], problem=lambda sid: "нельзя смешивать" if sid == exits else "")
        row = p.rows[f"wireguard|{exits}"]
        self.assertEqual(row.bg_parts[-1].cget("text"), "нельзя смешивать")   # the reason under the row
        self.assertTrue(row.painted)                                           # already checked: may be unchecked
        self.assertTrue(p.toggle(exits))
        self.assertFalse(p.toggle(exits))                                      # gray: never checked again
        p.toggle_group("wireguard")                                             # the gray one is skipped
        self.assertEqual(p.selected, ["all:wireguard"])
        p.toggle_group("wireguard")
        self.assertEqual(p.selected, [])
        p.search_var.set("vless")                                               # by name
        self.assertEqual(sorted(p.rows), sorted(["vless|all:vless", f"vless|{fast}", f"vless|{mine}"]))
        self.assertEqual(list(p._headers["vless"].master.pack_slaves())[0], p._headers["vless"])
        p.select_visible(True)
        self.assertEqual(p.selected, ["all:vless", fast, mine])
        p.search_var.set("мои")
        self.assertEqual(list(p.rows), [f"vless|{mine}"])
        p.select_visible(False)
        self.assertEqual(p.selected, ["all:vless", fast])
        p.search_var.set("нет такого")
        self.assertEqual(p.rows, {})
        self.assertEqual(p._extra["none"].cget("text"), "Ничего не найдено")
        p.search_var.set("")
        self.assertEqual(len(p.rows), 8)
        p2 = self.chooser()
        p2.ok()                                                                 # nothing checked: stays open
        self.assertIsNone(p2.result)
        self.assertTrue(p2.win.winfo_exists())
        p2.cancel()
        self.assertIsNone(p2.result)

    def test_chooser_new_set_appears_checked_in_its_group(self):
        a = self.app
        mine, fast, exits = self.sets()
        made = []

        def pick(parent, type_, *x, **kw):
            made.append((parent, kw["types"]))
            return {"name": "Новые SOCKS", "proxies": ["Proxy-77"], "types": kw["types"]}
        with mock.patch.object(chains_picker, "pick_set", side_effect=pick):
            seen = {}

            def choose(parent, groups, **kw):
                p = chains_picker.SetsChooser(parent, groups, **kw)
                self.addCleanup(p._close)
                labels = [p.new_menu.entrycget(i, "label") for i in range(p.new_menu.index("end") + 1)]
                self.assertIn("SOCKS5", labels)
                self.assertIn("WireGuard + AmneziaWG", labels)
                st = p.new(["socks5"])
                seen.update(st=st, rows=list(p.rows), selected=list(p.selected), head=p._headers["socks5"].title.cget("text"))
                p.ok()
                return p.result
            self.assertTrue(a.add_hop(self.c1, "right", first="sets", choose=choose))
        sid = seen["st"]["id"]
        self.assertEqual(seen["selected"], [sid])
        self.assertIn(f"socks5|{sid}", seen["rows"])
        self.assertEqual(seen["head"], "SOCKS5 · 2")
        self.assertEqual(made[0][1], ["socks5"])
        self.assertEqual(chains_model.find_set(self.saved(), sid)["proxies"], ["Proxy-77"])
        h = chains_model.find(self.saved(), self.c1)["hops"]
        self.assertEqual((len(h), h[2]["ref"], h[2]["sets"]), (3, "Proxy-77", [sid]))


def onbridge_set_chains(members=("Proxy-7", "Proxy-2")):
    """A service chain of Proxy-77 whose bridge comes from one favorites set (15.8 B): OpenVPN Proxy-7 + Proxy-2."""
    d = chains_model.empty()
    chains_model.make_onbridge_chain(d, "Proxy-77", BRIDGE_NODES)
    st = chains_model.new_set(d, "Мосты", "openvpn", list(members), types=["openvpn", "vless"])
    chains_model.set_onbridge_source(d, "Proxy-77", chains_model.BRIDGE_SRC_SETS, [st["id"]], BRIDGE_NODES)
    return chains_model.normalize(d)


class OnBridgeSetsWatcherTest(unittest.TestCase):
    """Favorites bridges of a service chain (SYSTEM_PROFILE_SPEC 15.8 B3): the Watcher heals as with the group 🌉
    Bridge - a dead bridge gives way to the live pool member with the lowest ping, none alive - the node waits."""
    make, save, ids = WatcherTest.make, WatcherTest.save, WatcherTest.ids

    def make_sets(self):
        w = self.make(chains=onbridge_set_chains(), nodes=BRIDGE_NODES)
        self.rt.alive.update({1900: 120, 1307: 90, 1310: 50})
        return w

    def chain(self):
        return self.data["chains"][0]

    def test_runs_on_a_favorites_bridge_and_heals_by_ping(self):
        w = self.make_sets()
        w.step()
        first = self.chain()["hops"][0]
        self.assertEqual((first["bridge_src"], first["pool"], first["ref"]), ("sets", ["Proxy-7", "Proxy-2"],
                                                                              "Proxy-7"))
        self.assertEqual(self.rt.started[-1][1]["via"], 1307)                     # an OpenVPN proxy may be a bridge
        cid = self.ids()[0]
        self.assertEqual(self.host.bridges, [("Proxy-77", cid, 2000)])
        del self.rt.alive[1307]                                                   # the bridge died
        self.clock.now += 61
        w.check()
        w.step()
        first = self.chain()["hops"][0]
        self.assertEqual(first["ref"], "Proxy-2")
        self.assertEqual(self.rt.started[-1][1]["via"], 1310)
        self.assertEqual((first["pool_source"], first["bridge_src"]), ("bridge", "sets"))     # the keys stay

    def test_the_lowest_ping_wins_among_live_members(self):
        d = onbridge_set_chains(("Proxy-7", "Proxy-2", "Proxy-1"))
        w = self.make(chains=d, nodes=BRIDGE_NODES)
        self.rt.alive.update({1900: 120, 1310: 80, 1262: 30})                    # Proxy-7 is dead
        w.step()
        self.assertEqual(self.chain()["hops"][0]["ref"], "Proxy-1")
        self.assertEqual(self.rt.started[-1][1]["via"], 1262)

    def test_none_alive_the_node_waits_never_direct(self):
        w = self.make_sets()
        self.rt.alive = {1900: 120}
        w.step()
        cid = self.ids()[0]
        st = self.saved_state[-1][cid]
        self.assertTrue(st["error"].startswith("bridge1: нет живого моста"), st["error"])
        self.assertEqual(self.host.bridges, [("Proxy-77", cid, 2000)])            # strict: on the chain bridge
        self.assertEqual(self.rt.started, [])

    def test_member_leaving_the_set_is_replaced_at_once(self):
        w = self.make_sets()
        w.step()
        st = self.data["sets"][0]
        st["proxies"] = ["Proxy-2"]                                               # the set was edited
        self.clock.now += 1
        w.step()
        first = self.chain()["hops"][0]
        self.assertEqual((first["pool"], first["ref"]), (["Proxy-2"], "Proxy-2"))
        self.assertEqual(self.rt.started[-1][1]["via"], 1310)

    def test_empty_favorites_pool_says_so(self):
        w = self.make_sets()
        w.step()
        self.data["chains"][0]["hops"][0]["pool_exclude"] = ["Proxy-7", "Proxy-2"]   # by hand, past the model
        w.step()
        st = self.saved_state[-1][self.ids()[0]]
        self.assertIn("в наборах избранного нет годных мостов", st["error"])


class OnBridgeSetsConsoleTest(unittest.TestCase):
    """The hop 1 menu of a service chain (15.8 B4): the source (🌉 group / ⭐ sets), sets added and removed, a
    bridge excluded / taken back, the current bridge removed; the last source is refused with the reason."""
    _cancel_timers, saved = ConsoleTest._cancel_timers, ConsoleTest.saved

    def setUp(self):
        OnBridgeConsoleTest.setUp(self)
        a = self.app
        self.s1 = chains_model.new_set(a.data, "Мосты А", "vless", ["Proxy-1", "Proxy-2"])["id"]
        self.s2 = chains_model.new_set(a.data, "Мосты Б", "openvpn", ["Proxy-7"])["id"]
        a.commit()

    def menu_states(self, menu):
        return {menu.entrycget(i, "label"): str(menu.entrycget(i, "state")) for i in range(menu.index("end") + 1)
                if menu.type(i) != "separator"}

    def first(self):
        return chains_model.find(self.saved(), self.sc)["hops"][0]

    def test_menu_has_the_bridge_block_and_says_why(self):
        a = self.app
        labels = self.menu_states(a.hop_menu(self.sc, 0, popup=False))
        t = chains_texts.t
        self.assertNotIn(t("service_locked"), labels)                              # hop 1 changes here
        self.assertEqual(labels[t("bridge_mode_group")], "normal")
        self.assertEqual(labels[t("bridge_mode_sets")], "normal")
        self.assertEqual(labels[t("bridge_add_sets")], "normal")
        self.assertEqual(labels[t("bridge_sets_only")], "disabled")                # no sets yet - the reason
        self.assertNotIn(t("menu_mode_proxy"), labels)
        self.assertEqual(labels[t("bridge_drop_current", name="Финляндия")], "normal")
        self.assertEqual(a.bridge_src_var.get(), "group")

    def test_switch_to_sets_add_and_remove(self):
        a = self.app
        self.assertTrue(a.bridge_sets(self.sc, choose=lambda *args, **kw: [self.s2]))
        first = self.first()
        self.assertEqual((first["bridge_src"], first["sets"], first["ref"], first["pool"]),
                         ("sets", [self.s2], "Proxy-7", ["Proxy-7"]))
        self.assertIn("Мосты Б", a.lbl_status.cget("text"))
        self.assertTrue(a.add_bridge_sets(self.sc, choose=lambda *args, **kw: [self.s1]))
        self.assertEqual(self.first()["sets"], [self.s2, self.s1])
        menu = a.hop_menu(self.sc, 0, popup=False)
        self.assertEqual(a.bridge_src_var.get(), "sets")
        rm, _ex, _back = a.widgets["bridge_menus"]
        self.assertEqual(rm.index("end"), 1)                                        # two sets to remove
        self.assertTrue(a.remove_bridge_set(self.sc, self.s2))
        self.assertEqual(self.first()["sets"], [self.s1])
        self.assertFalse(a.remove_bridge_set(self.sc, self.s1))                     # the last source
        self.assertIn("последний набор", a.lbl_status.cget("text"))
        self.assertEqual(self.first()["sets"], [self.s1])
        a.hop_menu(self.sc, 0, popup=False)
        rm, _ex, _back = a.widgets["bridge_menus"]
        self.assertEqual(rm.entrycget(0, "state"), "disabled")                     # gray with the reason
        self.assertIn("последний набор", rm.entrycget(0, "label"))
        self.assertTrue(a.bridge_group(self.sc))
        first = self.first()
        self.assertNotIn("sets", first)
        self.assertNotIn("bridge_src", first)
        del menu

    def test_exclude_take_back_and_drop_current(self):
        a = self.app
        self.assertTrue(a.exclude_bridge(self.sc, "Proxy-1"))
        first = self.first()
        self.assertEqual((first["pool_exclude"], first["ref"]), (["Proxy-1"], "Proxy-2"))
        self.assertIn(("check", self.sc), self.watcher.calls)                     # re-pick now
        self.assertFalse(a.exclude_bridge(self.sc, "Proxy-2"))                     # the last bridge of the pool
        self.assertIn("последний мост", a.lbl_status.cget("text"))
        a.hop_menu(self.sc, 0, popup=False)
        _rm, ex, back = a.widgets["bridge_menus"]
        self.assertEqual(back.entrycget(0, "label"), "Финляндия")
        self.assertEqual(ex.entrycget(0, "state"), "disabled")
        self.assertTrue(a.exclude_bridge(self.sc, "Proxy-1", False))
        self.assertEqual(self.first()["pool_exclude"], [])
        self.watcher.calls.clear()
        self.assertTrue(a.drop_bridge(self.sc))                                    # Proxy-2 now -> Proxy-1
        first = self.first()
        self.assertEqual((first["ref"], first["pool_exclude"]), ("Proxy-1", ["Proxy-2"]))
        self.assertIn(("check", self.sc), self.watcher.calls)
        self.assertFalse(a.drop_bridge(self.sc))                                   # the last one stays
        labels = self.menu_states(a.hop_menu(self.sc, 0, popup=False))
        self.assertEqual(labels[chains_texts.t("bridge_drop_last")], "disabled")

    def test_auto_dialog_and_hand_pick_follow_the_sets(self):
        a = self.app
        a.bridge_sets(self.sc, choose=lambda *args, **kw: [self.s2, self.s1])
        seen = {}

        def pick(root, chain, index, nodes, apps, **kw):
            seen["sids"] = [n["sid"] for n in nodes]
            return {"auto": True, "pool": ["Proxy-7", "Proxy-2"]}
        a.edit_auto(self.sc, 0, pick=pick)
        self.assertEqual(seen["sids"], ["Proxy-1", "Proxy-2", "Proxy-7"])           # the set members (NODE_LIST order)
        self.assertEqual(self.first()["pool_exclude"], ["Proxy-1"])
        self.assertFalse(a.replace_hop(self.sc, 0, pick=lambda *args, **kw: chains_model.hop("proxy", "Proxy-240")))
        self.assertIn("не из источника", a.lbl_status.cget("text"))
        self.assertTrue(a.replace_hop(self.sc, 0, pick=lambda *args, **kw: chains_model.hop("proxy", "Proxy-2")))
        first = self.first()
        self.assertEqual((first["ref"], first["pref"], first["bridge_src"]), ("Proxy-2", "Proxy-2", "sets"))


if __name__ == "__main__":
    unittest.main()
