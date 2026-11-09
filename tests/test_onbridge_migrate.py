"""onbridge_migrate.py: the classic On-Bridge nodes move onto service chains (SYSTEM_PROFILE_SPEC.md 15.6).

`chains_model.make_onbridge_chain` (owner: another part of the work) is replaced by a stub that follows the contract
of build/onbridge_chains_brief.md; `RealChainsModelTest` runs the same move with the real one once it exists."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import chains_model
import onbridge_migrate as om


def cfg(sid, port, url, **kw):
    out = {"sid": sid, "listen": f"127.0.0.1:{port}", "url": url, "name": kw.pop("name", f"node {port}")}
    out.update(kw)
    return out


VLESS = "vless://00000000-0000-0000-0000-000000000000@example.invalid:443?security=reality#x"
SOCKS = "socks5://u:p@example.invalid:1080"
WG = "wireguard://key@example.invalid:51820?publickey=x#wg"
AWG = "amneziawg://key@example.invalid:51820#awg"
OVPN = "openvpn://example.invalid#ovpn"


def sample_cfgs():
    """Like the user's data on 08.11.2026: 3 bridges, On-Bridge nodes SOCKS5 / WireGuard / AmneziaWG."""
    return [
        cfg("Proxy-9", 1021, VLESS, bridge=True),
        cfg("Proxy-191", 1261, VLESS, bridge=True),
        cfg("Proxy-192", 1262, VLESS, bridge=True),
        cfg("Proxy-6", 1306, SOCKS, on_bridge=True),
        cfg("Proxy-237", 1308, SOCKS, on_bridge=True, bridge_pref=1261, bridge_strict=False),
        cfg("Proxy-239", 1309, OVPN, on_bridge=True, bridge_pref=1021),
        cfg("Proxy-240", 1310, WG, on_bridge=True, bridge_pref=1021, bridge_strict=True),
        cfg("Proxy-241", 1311, WG, on_bridge=True),
        cfg("Proxy-300", 1400, VLESS),                                  # neither
    ]


def stub_make_onbridge_chain(data, node_sid, nodes=(), pref="", exclude=()):
    """The contract: an existing one is returned; pool = bridges in NODE_LIST order, pref first, minus exclude and
    the node; ref = pref, else the first of the pool; no bridges / own-process proto -> ValueError."""
    for c in data.get("chains", []):
        if c.get("service") == "on_bridge" and c.get("node") == node_sid:
            return c
    node = next((n for n in nodes if n.get("sid") == node_sid), {})
    if node.get("proto") in ("openvpn",):
        raise ValueError(f"{chains_model.proto_title(node['proto'])}: On-Bridge через цепочку пока не поддерживается")
    bridges = [n["sid"] for n in nodes if n.get("bridge") and n["sid"] != node_sid]
    if not bridges:
        raise ValueError("нет мостов: отметьте прокси флагом 🌉 Bridge")
    pool = ([pref] if pref in bridges else []) + [b for b in bridges if b != pref and b not in exclude]
    data["counter"] = int(data.get("counter", 0)) + 1
    chain = {"id": f"chain-{data['counter']}", "name": f"On-Bridge · {node.get('name', node_sid)}", "named": True,
             "auto": True, "owner": "", "service": "on_bridge", "node": node_sid, "node_hop": 1, "exit_node": True,
             "hops": [{"kind": "proxy", "ref": pool[0], "auto": True, "pool": pool, "pool_source": "bridge",
                       "pool_exclude": list(exclude), "pref": pref},
                      {"kind": "proxy", "ref": node_sid}]}
    data.setdefault("chains", []).append(chain)
    return chain


class StubbedTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(chains_model, "make_onbridge_chain", side_effect=stub_make_onbridge_chain, create=True)
        self.make = p.start()
        self.addCleanup(p.stop)


class NodesTest(unittest.TestCase):
    def test_nodes_from_cfgs(self):
        nodes = om.nodes_from_cfgs(sample_cfgs())
        by = {n["sid"]: n for n in nodes}
        self.assertEqual(by["Proxy-237"]["port"], 1308)
        self.assertEqual(by["Proxy-237"]["proto"], "socks5")
        self.assertEqual(by["Proxy-239"]["proto"], "openvpn")
        self.assertEqual(by["Proxy-240"]["proto"], "wireguard")
        self.assertTrue(by["Proxy-9"]["bridge"])
        self.assertFalse(by["Proxy-237"]["bridge"])
        self.assertFalse(by["Proxy-237"]["running"])
        self.assertEqual(set(by["Proxy-9"]), {"sid", "name", "port", "proto", "running", "bridge", "on_bridge",
                                              "chain_bridge"})

    def test_overview_order(self):
        cfgs = [cfg("A", 1100, VLESS, bridge=True, order=5), cfg("B", 1101, VLESS, bridge=True, order=1),
                cfg("C", 1102, VLESS, bridge=True)]                       # no order -> place 2
        self.assertEqual(om.bridge_sids(om.nodes_from_cfgs(cfgs)), ["B", "C", "A"])

    def test_port_and_proto_edge_cases(self):
        self.assertIsNone(om.port_of({"listen": "127.0.0.1:"}))
        self.assertIsNone(om.port_of({}))
        self.assertEqual(om.proto_of({"url": OVPN}), "openvpn")
        self.assertEqual(om.proto_of({"url": "[Interface]\nPrivateKey = x\n"}), "wireguard")
        self.assertEqual(om.proto_of({"url": "[Interface]\nJc = 4\nPrivateKey = x\n"}), "amneziawg")
        self.assertEqual(om.proto_of({"url": "http://x"}), "")


class PlanTest(StubbedTest):
    def test_plan_rows(self):
        cfgs = sample_cfgs()
        rows = om.plan(cfgs, chains_model.empty(), om.nodes_from_cfgs(cfgs))
        self.assertEqual([r["sid"] for r in rows], ["Proxy-6", "Proxy-237", "Proxy-239", "Proxy-240", "Proxy-241"])
        by = {r["sid"]: r for r in rows}
        self.assertEqual(by["Proxy-237"]["action"], "chain")
        self.assertEqual(by["Proxy-237"]["pref"], "Proxy-191")           # bridge_pref 1261 -> the sid of the bridge
        self.assertEqual(by["Proxy-237"]["port"], 1308)
        self.assertEqual(by["Proxy-6"]["pref"], "")
        self.assertEqual(by["Proxy-240"]["pref"], "Proxy-9")
        self.assertTrue(by["Proxy-240"]["strict"])
        self.assertEqual(by["Proxy-239"]["action"], "skip")
        self.assertIn("OpenVPN", by["Proxy-239"]["why"])
        for sid in ("Proxy-6", "Proxy-237", "Proxy-240", "Proxy-241"):
            self.assertEqual(by[sid]["why"], "")
        self.make.assert_not_called()                                     # plan changes nothing

    def test_plan_does_not_change_inputs(self):
        cfgs, data = sample_cfgs(), chains_model.empty()
        before = copy.deepcopy((cfgs, data))
        om.plan(cfgs, data, om.nodes_from_cfgs(cfgs))
        self.assertEqual((cfgs, data), before)

    def test_skips(self):
        cfgs = [cfg("Proxy-9", 1021, VLESS, bridge=True),
                cfg("", 1300, VLESS, on_bridge=True),                     # no sid
                cfg("Proxy-2", 1302, OVPN, on_bridge=True),
                cfg("Proxy-3", 1303, "http://x", on_bridge=True),
                cfg("Proxy-4", 1304, VLESS, on_bridge=True),
                cfg("Proxy-4", 1305, VLESS, on_bridge=True),              # repeated sid
                cfg("Proxy-5", 1306, WG, on_bridge=True, chain_bridge={"chain": "chain-2", "port": 2000}),
                cfg("Proxy-7", 1307, VLESS, on_bridge=True, bridge=True),  # a bridge itself: not in the plan
                cfg("Proxy-8", 1308, VLESS, on_bridge=False)]
        data = {"version": 1, "counter": 2, "chains": [
            {"id": "chain-1", "name": "On-Bridge · x", "service": "on_bridge", "node": "Proxy-4", "hops": []},
            {"id": "chain-2", "name": "моя цепочка", "hops": []}]}
        rows = om.plan(cfgs, data, om.nodes_from_cfgs(cfgs))
        why = [(r["sid"], r["action"], r["why"]) for r in rows]
        self.assertEqual([w[0] for w in why], ["", "Proxy-2", "Proxy-3", "Proxy-4", "Proxy-4", "Proxy-5"])
        self.assertTrue(all(w[1] == "skip" for w in why))
        self.assertIn("нет sid", why[0][2])
        self.assertIn("OpenVPN", why[1][2])
        self.assertIn("неизвестный тип", why[2][2])
        self.assertIn("chain-1", why[3][2])
        self.assertEqual(why[4][2], om.WHY_DUP_SID)
        self.assertIn("моя цепочка", why[5][2])

    def test_no_bridges(self):
        cfgs = [cfg("Proxy-1", 1301, VLESS, on_bridge=True)]
        rows = om.plan(cfgs, chains_model.empty(), om.nodes_from_cfgs(cfgs))
        self.assertEqual(rows[0]["action"], "skip")
        self.assertIn("🌉 Bridge", rows[0]["why"])

    def test_pref_not_a_bridge_any_more(self):
        cfgs = [cfg("Proxy-9", 1021, VLESS, bridge=True), cfg("Proxy-50", 1122, VLESS),
                cfg("Proxy-1", 1301, VLESS, on_bridge=True, bridge_pref=1122),
                cfg("Proxy-2", 1302, VLESS, on_bridge=True, bridge_pref=1999)]
        rows = om.plan(cfgs, chains_model.empty(), om.nodes_from_cfgs(cfgs))
        self.assertEqual([r["pref"] for r in rows], ["", ""])
        self.assertEqual([r["action"] for r in rows], ["chain", "chain"])
        self.assertIn(":1122", rows[0]["note"])
        self.assertIn(":1999", rows[1]["note"])

    def test_live_nodes_win(self):
        """The host passes NODE_LIST: its proto and name are used, the bridges are its "bridge" flags."""
        cfgs = [cfg("Proxy-1", 1301, "", on_bridge=True)]
        nodes = [{"sid": "Proxy-1", "name": "Живое имя", "port": 1301, "proto": "vless", "bridge": False},
                 {"sid": "Proxy-9", "name": "мост", "port": 1021, "proto": "vless", "bridge": True}]
        row = om.plan(cfgs, chains_model.empty(), nodes)[0]
        self.assertEqual((row["action"], row["name"], row["proto"]), ("chain", "Живое имя", "vless"))


class MigrateTest(StubbedTest):
    def test_migrate(self):
        cfgs, data = sample_cfgs(), chains_model.empty()
        nodes = om.nodes_from_cfgs(cfgs)
        with mock.patch.object(om, "now_text", return_value="2026-11-08 12:00:00"):
            rows = om.migrate(cfgs, data, nodes)
        res = {r["sid"]: r["result"] for r in rows}
        self.assertEqual(res, {"Proxy-6": "done", "Proxy-237": "done", "Proxy-239": "skip", "Proxy-240": "done",
                               "Proxy-241": "done"})
        self.assertEqual(len(data["chains"]), 4)
        by = {c["node"]: c for c in data["chains"]}
        self.assertEqual(by["Proxy-237"]["hops"][0]["ref"], "Proxy-191")  # pref first
        self.assertEqual(by["Proxy-6"]["hops"][0]["ref"], "Proxy-9")      # auto: the first bridge
        self.assertEqual(by["Proxy-237"]["hops"][1]["ref"], "Proxy-237")
        self.make.assert_any_call(data, "Proxy-237", nodes=nodes, pref="Proxy-191")
        c = {x["sid"]: x for x in cfgs}
        for sid in ("Proxy-6", "Proxy-237", "Proxy-240", "Proxy-241"):
            self.assertIs(c[sid]["on_bridge"], False)
            self.assertEqual(c[sid]["on_bridge_migrated"], "2026-11-08 12:00:00")
        self.assertEqual(c["Proxy-237"]["bridge_pref"], 1261)            # kept for a roll back
        self.assertIs(c["Proxy-240"]["bridge_strict"], True)
        self.assertIs(c["Proxy-239"]["on_bridge"], True)                  # skipped: classic stays
        self.assertNotIn("on_bridge_migrated", c["Proxy-239"])
        done = {r["sid"]: r for r in rows if r["result"] == "done"}
        self.assertEqual(done["Proxy-237"]["bridge"], "Proxy-191")
        self.assertTrue(done["Proxy-237"]["chain"].startswith("chain-"))

    def test_second_run_moves_nothing(self):
        cfgs, data = sample_cfgs(), chains_model.empty()
        om.migrate(cfgs, data, om.nodes_from_cfgs(cfgs))
        rows = om.migrate(cfgs, data, om.nodes_from_cfgs(cfgs))
        self.assertEqual([r["sid"] for r in rows], ["Proxy-239"])
        self.assertEqual(len(data["chains"]), 4)

    def test_dry_run(self):
        cfgs, data = sample_cfgs(), chains_model.empty()
        before = copy.deepcopy((cfgs, data))
        rows = om.migrate(cfgs, data, om.nodes_from_cfgs(cfgs), dry_run=True)
        self.assertEqual((cfgs, data), before)
        self.make.assert_not_called()
        self.assertEqual(sorted({r["result"] for r in rows}), ["dry-run", "skip"])

    def test_error_leaves_the_node_classic(self):
        cfgs, data = sample_cfgs(), chains_model.empty()

        def boom(data_, sid, nodes=(), pref="", exclude=()):
            if sid == "Proxy-241":
                raise ValueError("сломалось")
            return stub_make_onbridge_chain(data_, sid, nodes, pref, exclude)

        self.make.side_effect = boom
        rows = om.migrate(cfgs, data, om.nodes_from_cfgs(cfgs))
        res = {r["sid"]: r["result"] for r in rows}
        self.assertEqual(res["Proxy-241"], "error: сломалось")
        self.assertEqual(res["Proxy-240"], "done")
        c = {x["sid"]: x for x in cfgs}
        self.assertIs(c["Proxy-241"]["on_bridge"], True)
        self.assertNotIn("on_bridge_migrated", c["Proxy-241"])


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="onbridge_test_"))
        self.inst = self.tmp / "instances.json"
        self.sett = self.tmp / "settings.json"
        self.inst.write_text(json.dumps([{"sid": "Proxy-1", "on_bridge": True}]), encoding="utf-8")
        self.sett.write_text(json.dumps({"chains": {"version": 1, "counter": 0, "chains": []}}), encoding="utf-8")
        self.root = self.tmp / "backups"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_backup_and_rollback(self):
        b = om.backup(self.inst, self.sett, root=self.root)
        self.assertEqual(b.parent, self.root)
        self.assertRegex(b.name, r"^onbridge_\d{8}_\d{6}$")
        self.assertEqual((b / "instances.json").read_bytes(), self.inst.read_bytes())
        self.assertEqual((b / "settings.json").read_bytes(), self.sett.read_bytes())
        b2 = om.backup(self.inst, self.sett, root=self.root)              # same second -> _2
        self.assertNotEqual(b, b2)
        old_inst, old_sett = self.inst.read_bytes(), self.sett.read_bytes()
        self.inst.write_text("[]", encoding="utf-8")
        self.sett.write_text("{}", encoding="utf-8")
        om.rollback(b, self.inst, self.sett)
        self.assertEqual(self.inst.read_bytes(), old_inst)
        self.assertEqual(self.sett.read_bytes(), old_sett)
        pre = [p for p in self.root.iterdir() if p.name.startswith(om.PREROLLBACK_PREFIX)]
        self.assertEqual(len(pre), 1)                                     # what was there before the roll back
        self.assertEqual((pre[0] / "instances.json").read_text(encoding="utf-8"), "[]")
        self.assertFalse(list(self.tmp.glob("*.tmp")))

    def test_backup_nothing(self):
        with self.assertRaises(FileNotFoundError):
            om.backup(self.tmp / "no.json", self.tmp / "no2.json", root=self.root)

    def test_rollback_refuses_a_broken_copy(self):
        b = om.backup(self.inst, self.sett, root=self.root)
        (b / "settings.json").write_text("{broken", encoding="utf-8")
        before = self.sett.read_bytes()
        with self.assertRaises(ValueError):
            om.rollback(b, self.inst, self.sett)
        self.assertEqual(self.sett.read_bytes(), before)
        with self.assertRaises(FileNotFoundError):
            om.rollback(self.tmp / "empty", self.inst, self.sett)

    def test_gitignore_has_backups(self):
        text = (Path(om.__file__).parent / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("backups/", text.splitlines())

    def test_gui_running_free_lock(self):
        lock = self.tmp / ".lock"
        self.assertFalse(om.gui_running(lock))
        lock.write_bytes(b"")
        self.assertFalse(om.gui_running(lock))


class CliTest(StubbedTest):
    def test_plan_cli_reads_only(self):
        tmp = Path(tempfile.mkdtemp(prefix="onbridge_cli_"))
        inst, sett = tmp / "instances.json", tmp / "settings.json"
        inst.write_text(json.dumps(sample_cfgs(), ensure_ascii=False), encoding="utf-8")
        sett.write_text(json.dumps({"chains": chains_model.empty()}), encoding="utf-8")
        before = (inst.read_bytes(), sett.read_bytes())
        out = io.StringIO()
        with redirect_stdout(out):
            code = om.main(["--plan", "--instances", str(inst), "--settings", str(sett)])
        self.assertEqual(code, 0)
        self.assertEqual((inst.read_bytes(), sett.read_bytes()), before)
        text = out.getvalue()
        self.assertIn("перенос 4, пропуск 1", text)
        self.assertIn("Proxy-237 :1308", text)
        self.assertIn("мост первым: Proxy-191 :1261", text)
        self.assertIn("звено 1 сейчас: Proxy-191", text)
        self.assertIn("Мосты группы 🌉 Bridge (3)", text)
        for secret in ("vless://", "socks5://", "wireguard://", "amneziawg://", "u:p@"):
            self.assertNotIn(secret, text)
        self.assertEqual(sorted(p.name for p in tmp.iterdir()), ["instances.json", "settings.json"])
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    def test_rollback_cli_refuses_when_gui_runs(self):
        with mock.patch.object(om, "gui_running", return_value=True), \
                mock.patch.object(om, "rollback") as rb, redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(om.main(["--rollback", "x"]), 2)
        rb.assert_not_called()


@unittest.skipUnless(hasattr(chains_model, "make_onbridge_chain"), "chains_model.make_onbridge_chain not yet there")
class RealChainsModelTest(unittest.TestCase):
    """The same move with the real chains_model (stage 2 of the chains model)."""

    def test_migrate_with_real_model(self):
        cfgs, data = sample_cfgs(), chains_model.empty()
        nodes = om.nodes_from_cfgs(cfgs)
        rows = om.migrate(cfgs, data, nodes)
        res = {r["sid"]: r["result"] for r in rows}
        self.assertEqual(res["Proxy-239"], "skip")
        for sid in ("Proxy-6", "Proxy-237", "Proxy-240", "Proxy-241"):
            self.assertEqual(res[sid], "done", rows)
        data = chains_model.normalize(data)
        for sid, pref in (("Proxy-237", "Proxy-191"), ("Proxy-240", "Proxy-9"), ("Proxy-6", "")):
            chain = chains_model.onbridge_chain(data, sid)
            self.assertIsNotNone(chain, sid)
            self.assertTrue(chains_model.is_service(chain))
            self.assertEqual(chain["hops"][1]["ref"], sid)
            self.assertEqual(chain["node_hop"], 1)
            first = chain["hops"][0]
            self.assertEqual(first.get("pref", ""), pref)
            self.assertEqual(first["ref"], pref or "Proxy-9")
            self.assertTrue(first.get("auto"))
        again = om.plan(cfgs, data, nodes)
        self.assertEqual([r["sid"] for r in again], ["Proxy-239"])

    def test_awg_is_moved_too(self):
        """08.11.2026: AmneziaWG rides the bridge port of a chain (its mihomo dials through it)."""
        cfgs = sample_cfgs() + [cfg("Proxy-250", 1350, AWG, on_bridge=True)]
        nodes = om.nodes_from_cfgs(cfgs)
        by = {r["sid"]: r for r in om.plan(cfgs, chains_model.empty(), nodes)}
        self.assertEqual(by["Proxy-250"]["action"], "chain")
        chain = chains_model.make_onbridge_chain(chains_model.empty(), "Proxy-250", nodes=nodes)
        self.assertEqual(chain["hops"][1]["ref"], "Proxy-250")

    def test_plan_matches_model_refusal_for_ovpn(self):
        cfgs = sample_cfgs()
        with self.assertRaises(ValueError):
            chains_model.make_onbridge_chain(chains_model.empty(), "Proxy-239", nodes=om.nodes_from_cfgs(cfgs))


if __name__ == "__main__":
    unittest.main()
