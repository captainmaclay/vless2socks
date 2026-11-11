"""Mod "chains": hops through the node's own socket (decision of the user 09.11.2026, chains_model.hop_socket) in
the Watcher - the clone of a service On-Bridge chain uses its node through the node's socket (the node keeps riding
its service chain), a stopped AmneziaWG of a socket hop is started, the auto-pick of a socket hop chooses among
running nodes (their sockets) and stopped CHAIN_PROTOS proxies (their URLs) by the lowest ping. The fakes come from
tests/test_chains_mod (no xray, no network, no real ports)."""

import json
import unittest
from pathlib import Path

from tests.test_chains_mod import Clock, FakeHost, FakeRuntime, URLS, node  # noqa: F401 (sets the mod path)

import chains_model  # noqa: E402
import chains_watcher  # noqa: E402

_PARALLEL0 = chains_watcher.PARALLEL


def setUpModule():                       # scenarios check the order of starts; parallel: test_chains_parallel
    chains_watcher.PARALLEL = False


def tearDownModule():
    chains_watcher.PARALLEL = _PARALLEL0


NODES = [node("Proxy-1", 1262, "Финляндия", bridge=True),
         node("Proxy-2", 1310, "Нидерланды", bridge=True),
         node("Proxy-50", 1350, "wg-DE", proto="wireguard"),
         node("Proxy-60", 1360, "awg-PL", proto="amneziawg"),
         node("Proxy-61", 1361, "awg-SE", proto="amneziawg", running=False),
         node("Proxy-3", 1320, "vless-LV", running=False),
         node("Proxy-77", 1377, "us-socks-5", proto="socks5", running=False)]
SOCK_URLS = dict(URLS, **{"Proxy-50": "wireguard://secret@1.2.3.5:51820", "Proxy-3": "vless://uuid@8.8.8.8:443"})


class SocketRuntime(FakeRuntime):
    """FakeRuntime that also takes socket_ports (and records them in the built config)."""

    def signature(self, chain, via, urls, exit_port=None, bridge_port=None, node_hop=None, candidate_urls=None,
                  socket_ports=None, bridge_dests=None):
        return json.dumps([super().signature(chain, via, urls, exit_port, bridge_port, node_hop, candidate_urls,
                                             bridge_dests),
                           sorted((socket_ports or {}).items())])

    def build_chain_config(self, chain, hop1_port, urls, probe_ports, exit_port=None, bridge_port=None,
                           node_hop=None, candidates=None, socket_ports=None, bridge_dests=None):
        config = super().build_chain_config(chain, hop1_port, urls, probe_ports, exit_port, bridge_port, node_hop,
                                            candidates, bridge_dests)
        config["socket_ports"] = dict(socket_ports or {})
        return config


class SocketWatcherTest(unittest.TestCase):
    def make(self, data, nodes=NODES):
        self.data = chains_model.normalize(data)
        self.host = FakeHost(nodes)
        self.host.urls = dict(SOCK_URLS)
        self.rt = SocketRuntime()
        self.rt.alive.update({p: 100 for p in range(1900, 1910)})        # every chain port answers
        self.clock = Clock()
        self.saved_state = []
        self.w = chains_watcher.Watcher(
            self.host, load=lambda: json.loads(json.dumps(self.data)), load_apps=lambda: None, rt=self.rt,
            runtime_dir=lambda: Path("rt"), save=self.save, save_state=lambda st: self.saved_state.append(
                json.loads(json.dumps(st))), load_state=lambda: {}, notify=lambda src: None, clock=self.clock,
            now_text=lambda: "2026-11-09T10:00:00", port_free=lambda p: True, sleep=lambda s: None)
        return self.w

    def save(self, data):
        self.data = chains_model.normalize(data)
        return self.data

    def find(self, cid):
        return chains_model.find(self.data, cid)

    def node_now(self, sid):
        return next(n for n in self.host.nodes if n["sid"] == sid)

    def configs(self, cid):
        return [c for k, c in self.rt.started if k == cid]

    @staticmethod
    def plain(hops):
        d = chains_model.empty()
        chains_model.new_chain(d, hops=hops, name="Сокет", auto=True)
        return d

    # ── the clone of a service chain ──
    def test_clone_of_a_service_chain_uses_the_node_socket(self):
        d = chains_model.empty()
        svc = chains_model.make_onbridge_chain(d, "Proxy-50", NODES)["id"]
        clone = chains_model.clone_chain(d, svc, NODES, owner="discord1")
        cl = clone["id"]
        self.assertTrue(chains_model.hop_socket(clone["hops"][1]))
        w = self.make(d)
        self.assertEqual(w.step(), "done")
        svc_cfg, cl_cfg = self.configs(svc)[-1], self.configs(cl)[-1]
        self.assertEqual((svc_cfg["node_hop"], svc_cfg["exit_port"], svc_cfg["bridge_port"]), (1, 1350, 2000))
        self.assertEqual((cl_cfg["socket_ports"], cl_cfg["n_urls"], cl_cfg["exit_port"], cl_cfg["node_hop"]),
                         ({1: 1350}, 0, None, None))
        self.assertEqual(cl_cfg["via"], 1262)
        self.assertEqual(self.host.bridges, [("Proxy-50", svc, 2000)])          # only its service chain
        self.assertEqual(self.node_now("Proxy-50")["chain_bridge"]["chain"], svc)
        # its key is never put into the chain: the link is read only for bridge-in's server (SPEC 15.7)
        self.assertIn("Proxy-50", self.host.confs)
        self.assertEqual(self.host.restarts, [1350])                             # for the service chain only
        self.assertEqual(self.find(cl)["node_hop"], 0)                           # the clone is no node chain
        st = self.saved_state[-1]
        self.assertEqual((st[cl]["ok"], st[cl]["error"]), (True, ""))
        self.assertEqual((st[svc]["ok"], st[svc]["error"]), (True, ""))
        started = len(self.rt.started)
        self.clock.now += 1000
        w.check()
        w.step()                                                                 # nothing changes
        self.assertEqual(len(self.rt.started), started)
        self.assertEqual(self.host.bridges, [("Proxy-50", svc, 2000)])
        w.manual_stop(cl)                                                        # the clone stopped by hand
        self.assertFalse(w.is_running(cl))
        self.assertTrue(w.is_running(svc))
        self.clock.now += 1000
        w.step()
        self.assertEqual(self.host.bridges, [("Proxy-50", svc, 2000)])           # the node keeps its chain
        self.assertEqual(self.node_now("Proxy-50")["chain_bridge"]["chain"], svc)
        self.assertNotIn(svc, self.rt.stopped)

    def test_stopped_wireguard_of_a_socket_hop_is_dialled_then_its_socket(self):
        nodes = [dict(n, running=False) if n["sid"] == "Proxy-50" else n for n in NODES]
        w = self.make(self.plain([chains_model.hop("proxy", "Proxy-1"),
                                  dict(chains_model.hop("proxy", "Proxy-50"), socket=True)]), nodes)
        cid = self.data["chains"][0]["id"]
        w.step()
        cfg = self.configs(cid)[-1]
        self.assertEqual((cfg["socket_ports"], cfg["n_urls"]), ({}, 1))          # a WireGuard nobody holds: dialled
        self.assertEqual(self.host.started, [])                                  # not started for the chain
        self.node_now("Proxy-50")["running"] = True                              # the node came up
        self.clock.now += 1000
        w.check()
        w.step()
        cfg = self.configs(cid)[-1]
        self.assertEqual(len(self.configs(cid)), 2)                              # restarted: its socket now
        self.assertEqual((cfg["socket_ports"], cfg["n_urls"]), ({1: 1350}, 0))
        self.assertEqual(self.host.bridges, [])

    # ── a stopped AmneziaWG ──
    def test_stopped_amneziawg_of_a_socket_hop_is_started(self):
        w = self.make(self.plain([chains_model.hop("proxy", "Proxy-1"),
                                  dict(chains_model.hop("proxy", "Proxy-61"), socket=True)]))
        cid = self.data["chains"][0]["id"]
        w.step()
        self.assertEqual(self.host.started, [1361])
        self.assertFalse(w.is_running(cid))
        self.assertEqual(self.saved_state[-1][cid]["error"], "выход: узел не запущен - запускается")
        self.assertIn(cid, w._retry_at)                                          # the usual back-off
        self.assertNotIn("Proxy-61", self.host.confs)                            # never dialled by its URL
        self.assertEqual(self.host.bridges, [])
        self.clock.now += 31                                                     # after the back-off, in START_GAP
        w.step()
        self.assertEqual(self.host.started, [1361])
        self.clock.now += 60
        w.check()
        w.step()
        self.assertEqual(self.host.started, [1361, 1361])                        # again after START_GAP
        self.node_now("Proxy-61")["running"] = True
        self.clock.now += 1000
        w.check()
        w.step()
        self.assertTrue(w.is_running(cid))
        self.assertEqual(self.configs(cid)[-1]["socket_ports"], {1: 1361})
        self.assertEqual(self.saved_state[-1][cid]["error"], "")

    def test_amneziawg_in_the_middle_starts_too(self):
        w = self.make(self.plain([chains_model.hop("proxy", "Proxy-1"),
                                  dict(chains_model.hop("proxy", "Proxy-61"), socket=True),
                                  chains_model.hop("proxy", "Proxy-77")]))
        cid = self.data["chains"][0]["id"]
        self.assertEqual(self.data["chains"][0]["node_hop"], 0)
        w.step()
        self.assertEqual(self.host.started, [1361])
        self.assertEqual(self.saved_state[-1][cid]["error"], "bridge2: узел не запущен - запускается")
        self.node_now("Proxy-61")["running"] = True
        self.clock.now += 1000
        w.check()
        w.step()
        cfg = self.configs(cid)[-1]
        self.assertEqual((cfg["socket_ports"], cfg["n_urls"]), ({1: 1361}, 1))   # hop 3 dialled through it

    # ── auto-pick of a socket hop ──
    def test_auto_pick_chooses_by_ping_among_sockets_and_urls(self):
        for winner, alive in (("Proxy-60", {"socket:1350": 80, "socket:1360": 40, SOCK_URLS["Proxy-3"]: 60}),
                              ("Proxy-50", {"socket:1350": 30, "socket:1360": 40, SOCK_URLS["Proxy-3"]: 60}),
                              ("Proxy-3", {"socket:1350": 80, SOCK_URLS["Proxy-3"]: 20})):
            with self.subTest(winner=winner):
                exit_ = {"kind": "proxy", "ref": "Proxy-77", "auto": True, "socket": True,
                         "pool": ["Proxy-77", "Proxy-50", "Proxy-60", "Proxy-61", "Proxy-3"]}
                w = self.make(self.plain([chains_model.hop("proxy", "Proxy-1"), exit_]))
                cid = self.data["chains"][0]["id"]
                self.rt.alive.pop(1900)                                          # the chain does not answer
                self.rt.hop_alive = {0: 50}                                      # bridge1 does, the exit does not
                self.rt.cand_alive = dict(alive)
                w.step()
                cfg = self.configs(cid)[0]
                self.assertEqual((cfg["socket_ports"], cfg["n_urls"]), ({}, 1))  # stopped SOCKS5: dialled
                self.assertEqual(sorted(u for u, _p in self.rt.cands[1]),
                                 sorted(["socket:1350", "socket:1360", SOCK_URLS["Proxy-3"]]))  # no stopped AWG
                self.assertNotIn("Proxy-50", self.host.confs)                    # running: through the socket
                self.assertNotIn("Proxy-60", self.host.confs)
                self.assertNotIn("Proxy-61", self.host.confs)
                hop = self.find(cid)["hops"][1]
                self.assertEqual(hop["ref"], winner)
                self.assertTrue(hop["socket"])                                    # the flag stays on the hop
                self.assertTrue(chains_model.hop_auto(hop))
                self.assertIn(f"автоподбор: {winner}", self.saved_state[-1][cid]["error"])
                self.assertNotIn(cid, w._retry_at)                                # no back-off: restart now
                self.rt.alive[1900] = 100
                w.step()
                cfg = self.configs(cid)[-1]
                port = {"Proxy-50": 1350, "Proxy-60": 1360}.get(winner)
                if port:
                    self.assertEqual((cfg["socket_ports"], cfg["n_urls"]), ({1: port}, 0))
                else:
                    self.assertEqual((cfg["socket_ports"], cfg["n_urls"]), ({}, 1))
                self.assertTrue(self.saved_state[-1][cid]["ok"])
                self.assertEqual(self.host.bridges, [])                           # nothing rides the chain
                self.assertEqual(self.host.started, [])


if __name__ == "__main__":
    unittest.main()
