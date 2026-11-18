"""Мод "Приложения": модель данных (apps_model.py) - имена, нумерация, подгруппы, правила TUN, миграция."""

import copy
import unittest

import apps_model as M


def _data_with_discord():
    """Один инстанс, одно приложение discord1 с подгруппами vless (Proxy-3, Proxy-7) и wireguard (Proxy-12)."""
    data = M.empty()
    inst = M.add_instance(data)
    app = M.add_app(data, inst["id"], "Discord.exe")
    M.set_proxies(app, "vless", ["Proxy-3", "Proxy-7"])
    M.set_proxies(app, "wireguard", ["Proxy-12"])
    return data, inst, app


NODES = [{"sid": "Proxy-3", "port": 1303}, {"sid": "Proxy-7", "port": 1307}, {"sid": "Proxy-12", "port": 1312}]


class NormalizeTest(unittest.TestCase):
    def test_garbage_gives_empty_model(self):
        for raw in (None, "", 5, [], "apps", {"instances": "x"}, {"instances": [1, "a", None]}):
            self.assertEqual(M.normalize(raw), M.empty(), raw)

    def test_valid_model_kept(self):
        raw = {"version": 1, "watcher": True, "counters": {"discord": 2},
               "instances": [{"id": "app-1", "name": "Приложение1", "auto": False,
                              "apps": [{"sys": "discord2", "exe": "Discord.exe", "name": "Discord",
                                        "subs": [{"proto": "vless", "proxies": ["Proxy-3", "Proxy-7"]}]}]}]}
        out = M.normalize(copy.deepcopy(raw))
        self.assertEqual(out, raw)

    def test_broken_parts_dropped(self):
        raw = {"watcher": 1, "counters": {"discord": "3", "tg": 0, "x": -1, "ok": 4},
               "instances": [
                   "мусор",
                   {"id": "", "name": "   ", "apps": [
                       "мусор",
                       {"sys": "discord1", "exe": "", "name": "нет exe"},
                       {"sys": "Bad Name", "exe": "a.exe"},
                       {"sys": "discord", "exe": "a.exe"},  # без номера
                       {"sys": "discord1", "exe": r"C:\Apps\Discord", "name": "",
                        "subs": [{"proto": "vless", "proxies": ["Proxy-1", "Proxy-1", "", 5, None, "Proxy-2"]},
                                 {"proto": "vless", "proxies": ["Proxy-9"]},      # тот же тип второй раз
                                 {"proto": "http", "proxies": ["Proxy-8"]},       # неизвестный тип
                                 "мусор"]}]}]}
        out = M.normalize(raw)
        self.assertIs(out["watcher"], True)
        self.assertEqual(out["counters"], {"ok": 4, "discord": 1})
        self.assertEqual(len(out["instances"]), 1)
        inst = out["instances"][0]
        self.assertTrue(inst["id"].startswith("app-"))
        self.assertEqual(inst["name"], "Приложение2")      # номер по месту в сохранённом списке
        self.assertIs(inst["auto"], True)
        self.assertEqual(inst["apps"], [{"sys": "discord1", "exe": "Discord.exe", "name": "Discord",
                                         "subs": [{"proto": "vless", "proxies": ["Proxy-1", "Proxy-2"]}]}])

    def test_duplicate_sys_and_id_dropped(self):
        raw = {"instances": [
            {"id": "app-1", "name": "A", "apps": [{"sys": "discord1", "exe": "Discord.exe",
                                                   "subs": [{"proto": "vless", "proxies": ["Proxy-1"]}]}]},
            {"id": "app-1", "name": "B", "apps": [{"sys": "discord1", "exe": "Other.exe",
                                                   "subs": [{"proto": "vless", "proxies": ["Proxy-2"]}]},
                                                  {"sys": "telegram1", "exe": "Telegram.exe"}]}]}
        out = M.normalize(raw)
        a, b = out["instances"]
        self.assertEqual(a["id"], "app-1")
        self.assertNotEqual(b["id"], "app-1")               # повтор id - новый id
        self.assertEqual([x["sys"] for x in a["apps"]], ["discord1"])
        self.assertEqual([x["sys"] for x in b["apps"]], ["telegram1"])  # повтор служебного имени выброшен
        self.assertNotIn("Proxy-2", M.member_sids(out))

    def test_counters_follow_stored_names(self):
        out = M.normalize({"counters": {"discord": 1},
                           "instances": [{"id": "i", "apps": [{"sys": "discord5", "exe": "Discord.exe"}]}]})
        self.assertEqual(out["counters"]["discord"], 5)

    def test_name_trimmed(self):
        out = M.normalize({"instances": [{"id": "i", "name": "  a   b " + "x" * 100}]})
        self.assertEqual(len(out["instances"][0]["name"]), M.MAX_NAME_LEN)
        self.assertTrue(out["instances"][0]["name"].startswith("a b x"))


class NamesTest(unittest.TestCase):
    def test_numbering_never_reused(self):
        data = M.empty()
        inst = M.add_instance(data)
        self.assertEqual(inst["name"], "Приложение1")
        self.assertEqual(M.next_sys(data, "Discord.exe"), "discord1")
        a1 = M.add_app(data, inst["id"], "Discord.exe")
        a2 = M.add_app(data, inst["id"], r"C:\Apps\discord.EXE", "Второй")
        self.assertEqual((a1["sys"], a2["sys"]), ("discord1", "discord2"))
        self.assertEqual((a1["name"], a2["name"]), ("Discord", "Второй"))
        self.assertTrue(M.remove_app(data, "discord2"))
        self.assertFalse(M.remove_app(data, "discord2"))
        self.assertEqual(M.next_sys(data, "Discord.exe"), "discord3")
        a3 = M.add_app(data, inst["id"], "Discord.exe")
        self.assertEqual(a3["sys"], "discord3")
        self.assertEqual(data["counters"]["discord"], 3)
        # и после сохранения/загрузки
        self.assertEqual(M.next_sys(M.normalize(copy.deepcopy(data)), "Discord.exe"), "discord4")

    def test_counter_survives_removal_of_all(self):
        data = M.empty()
        inst = M.add_instance(data)
        M.add_app(data, inst["id"], "Discord.exe")
        M.remove_instance(data, inst["id"])
        self.assertEqual(M.next_sys(M.normalize(data), "Discord.exe"), "discord2")

    def test_stem_and_default_name(self):
        data = M.empty()
        inst = M.add_instance(data)
        app = M.add_app(data, inst["id"], "My App2.exe")
        self.assertEqual(app["sys"], "myapp1")
        self.assertEqual(app["exe"], "My App2.exe")
        self.assertEqual(app["name"], "My App2")
        self.assertEqual(M.stem_of("Телеграм.exe"), "app")
        self.assertEqual(M.stem_of("123.exe"), "app")
        self.assertEqual(M.exe_name("telegram"), "telegram.exe")

    def test_stems_do_not_mix(self):
        data = M.empty()
        inst = M.add_instance(data)
        M.add_app(data, inst["id"], "app.exe")
        self.assertEqual(M.next_sys(data, "apps.exe"), "apps1")
        self.assertEqual(M.next_sys(data, "app.exe"), "app2")

    def test_empty_name_is_error(self):
        data = M.empty()
        inst = M.add_instance(data)
        for bad in ("", "   ", None, '""'):
            with self.assertRaises(ValueError):
                M.add_app(data, inst["id"], bad)
        with self.assertRaises(KeyError):
            M.add_app(data, "app-nope", "Discord.exe")
        self.assertEqual(inst["apps"], [])
        self.assertEqual(data["counters"], {})

    def test_instance_names(self):
        data = M.empty()
        a = M.add_instance(data)
        b = M.add_instance(data, "  Игры  ")
        c = M.add_instance(data)
        self.assertEqual((a["name"], b["name"], c["name"]), ("Приложение1", "Игры", "Приложение3"))
        M.remove_instance(data, a["id"])
        self.assertEqual(M.add_instance(data)["name"], "Приложение4")  # "Приложение3" занято
        self.assertIs(a["auto"], True)


class SubsTest(unittest.TestCase):
    def test_add_set_remove_move(self):
        data, inst, app = _data_with_discord()
        self.assertEqual([s["proto"] for s in app["subs"]], ["vless", "wireguard"])
        self.assertIs(M.add_sub(app, "vless"), app["subs"][0])              # уже есть - та же
        sub = M.set_proxies(app, "vless", ["Proxy-7", "Proxy-3", "Proxy-7", ""])
        self.assertEqual(sub["proxies"], ["Proxy-7", "Proxy-3"])
        with self.assertRaises(ValueError):
            M.add_sub(app, "http")
        M.add_sub(app, "socks5")
        self.assertEqual([s["proto"] for s in app["subs"]], ["vless", "wireguard", "socks5"])  # новая - в конец
        self.assertTrue(M.move(app["subs"], 2, -1))      # вверх на одну позицию - обмен с соседом
        self.assertTrue(M.move(app["subs"], 1, -1))
        self.assertEqual([s["proto"] for s in app["subs"]], ["socks5", "vless", "wireguard"])
        self.assertFalse(M.move(app["subs"], 0, -1))
        self.assertFalse(M.move(app["subs"], 2, 1))
        self.assertFalse(M.move(app["subs"], 5, -1))
        self.assertTrue(M.remove_sub(app, "socks5"))
        self.assertFalse(M.remove_sub(app, "socks5"))
        self.assertEqual(M.sub_sys(app, "vless"), "discord1.vless")
        self.assertEqual(M.sub_title(app, "vless"), "Discord · VLESS")

    def test_proto_of_url(self):
        self.assertEqual(M.proto_of_url("VLESS://x@y:1"), "vless")
        self.assertEqual(M.proto_of_url("wg://x"), "wireguard")
        self.assertEqual(M.proto_of_url("awg://x"), "amneziawg")
        self.assertEqual(M.proto_of_url("socks://x"), "socks5")
        self.assertEqual(M.proto_of_url("ovpn://x"), "openvpn")
        self.assertEqual(M.proto_of_url("http://x"), "")
        self.assertEqual(M.proto_of_url(None), "")
        self.assertEqual(M.proto_title("wireguard"), "WireGuard")
        self.assertEqual(M.proto_title("zzz"), "zzz")


class MembershipTest(unittest.TestCase):
    def test_memberships_and_title(self):
        data, inst, app = _data_with_discord()
        tg = M.add_app(data, inst["id"], "Telegram.exe")
        M.set_proxies(tg, "vless", ["Proxy-7"])
        ms = M.memberships(data)
        self.assertEqual(set(ms), {"Proxy-3", "Proxy-7", "Proxy-12"})
        self.assertEqual(M.member_sids(data), {"Proxy-3", "Proxy-7", "Proxy-12"})
        p7 = ms["Proxy-7"]
        self.assertEqual([(m.app_sys, m.proto, m.position) for m in p7],
                         [("discord1", "vless", 2), ("telegram1", "vless", 1)])
        m = p7[0]
        self.assertEqual((m.instance_id, m.instance_name, m.app_name, m.exe),
                         (inst["id"], "Приложение1", "Discord", "Discord.exe"))
        self.assertEqual(m.sub_sys, "discord1.vless")
        self.assertEqual(m.title, "Приложение1 › Discord · VLESS")
        self.assertNotIn("discord1", m.title)          # показ - только пользовательские имена

    def test_subgroups(self):
        data, inst, app = _data_with_discord()
        inst["auto"] = False
        views = M.subgroups(data)
        self.assertEqual([v.sys for v in views], ["discord1.vless", "discord1.wireguard"])
        self.assertEqual(views[0].sids, ("Proxy-3", "Proxy-7"))
        self.assertEqual(views[1].title, "Приложение1 › Discord · WireGuard")
        self.assertFalse(views[0].auto)
        self.assertEqual(views[0].exe, "Discord.exe")


class RulesTest(unittest.TestCase):
    def test_order_subgroups_then_proxies(self):
        data, inst, app = _data_with_discord()
        M.move(app["subs"], 1, -1)                       # wireguard первым
        rules = M.rules(data, NODES)
        self.assertEqual(len(rules), 1)
        r = rules[0]
        self.assertEqual((r.group, r.apps, r.ports, r.sids),
                         ("discord1", ["Discord.exe"], [1312, 1303, 1307], ["Proxy-12", "Proxy-3", "Proxy-7"]))
        self.assertEqual(r.label, "Приложение1 › Discord")

    def test_only_auto(self):
        data, inst, app = _data_with_discord()
        inst["auto"] = False
        self.assertEqual(M.rules(data, NODES), [])
        self.assertEqual(len(M.rules(data, NODES, only_auto=False)), 1)
        self.assertEqual(M.needed_sids(data), [])
        self.assertEqual(M.needed_sids(data, only_auto=False), ["Proxy-3", "Proxy-7", "Proxy-12"])

    def test_unknown_sids_skipped(self):
        data, inst, app = _data_with_discord()
        nodes = [{"sid": "Proxy-7", "port": 1307}, {"sid": "", "port": 1}, {"sid": "Proxy-3", "port": "x"},
                 {"sid": "Proxy-99", "port": 0}, {"port": 5}]
        r = M.rules(data, nodes)[0]
        self.assertEqual((r.ports, r.sids), ([1307], ["Proxy-7"]))
        self.assertEqual(M.rules(data, []), [])          # ни одного известного прокси - правила нет

    def test_same_exe_in_two_apps_first_wins(self):
        data, inst, app = _data_with_discord()
        inst2 = M.add_instance(data)
        other = M.add_app(data, inst2["id"], "discord.exe")
        M.set_proxies(other, "vless", ["Proxy-7"])
        self.assertEqual(other["sys"], "discord2")
        self.assertEqual([r.group for r in M.rules(data, NODES)], ["discord1"])
        self.assertEqual(M.duplicate_exes(data), {"discord.exe": ["discord1", "discord2"]})
        # первое без живых прокси - правило берётся из второго
        app["subs"] = []
        self.assertEqual([r.group for r in M.rules(data, NODES)], ["discord2"])

    def test_needed_sids_no_repeats(self):
        data, inst, app = _data_with_discord()
        tg = M.add_app(data, inst["id"], "Telegram.exe")
        M.set_proxies(tg, "vless", ["Proxy-7", "Proxy-1"])
        self.assertEqual(M.needed_sids(data), ["Proxy-3", "Proxy-7", "Proxy-12", "Proxy-1"])
        self.assertEqual(M.duplicate_exes(data), {})

    def test_signature(self):
        data, inst, app = _data_with_discord()
        s1 = M.signature(M.rules(data, NODES))
        self.assertEqual(s1, [["discord1", ["discord.exe"], [1303, 1307, 1312]]])
        app["name"] = "Другое имя"                      # имя для показа не меняет конфиг TUN
        self.assertEqual(M.signature(M.rules(data, NODES)), s1)
        M.move(app["subs"][0]["proxies"], 0, 1)          # порядок резерва - меняет
        self.assertNotEqual(M.signature(M.rules(data, NODES)), s1)


class MigrateLegacyTest(unittest.TestCase):
    def test_app_tun_field_to_instance(self):
        data = M.empty()
        cfgs = [
            {"sid": "Proxy-3", "name": "  Мой   VLESS ", "url": "vless://u@h:443", "appTun": "Discord, telegram"},
            {"name": "без sid", "url": "vless://u@h:443", "appTun": "Steam"},
            {"sid": "Proxy-4", "name": "пусто", "url": "vless://u@h:443", "appTun": ""},
            {"sid": "Proxy-5", "name": "нет поля", "url": "vless://u@h:443"},
            {"sid": "Proxy-6", "name": "", "url": "wg://x", "appTun": "game.exe"},
        ]
        touched = M.migrate_legacy(data, cfgs)
        self.assertEqual([c.get("name") for c in touched], ["  Мой   VLESS ", "без sid", "пусто", ""])
        self.assertEqual([i["name"] for i in data["instances"]], ["TUN: Мой VLESS", "TUN: Proxy-6"])
        inst = data["instances"][0]
        self.assertEqual([(a["sys"], a["exe"], a["name"]) for a in inst["apps"]],
                         [("discord1", "Discord.exe", "Discord"), ("telegram1", "telegram.exe", "Telegram")])
        for a in inst["apps"]:
            self.assertEqual(a["subs"], [{"proto": "vless", "proxies": ["Proxy-3"]}])
        self.assertEqual(data["instances"][1]["apps"][0]["subs"], [{"proto": "wireguard", "proxies": ["Proxy-6"]}])
        self.assertNotIn("Steam.exe", [a["exe"] for i in data["instances"] for a in i["apps"]])
        self.assertEqual(M.normalize(copy.deepcopy(data)), data)   # результат - валидная модель

    def test_long_name_cut(self):
        data = M.empty()
        M.migrate_legacy(data, [{"sid": "Proxy-1", "name": "x" * 80, "url": "", "appTun": "a"}])
        self.assertEqual(len(data["instances"][0]["name"]), M.MAX_NAME_LEN)
        self.assertEqual(data["instances"][0]["apps"][0]["subs"][0]["proto"], "vless")  # тип неизвестен - vless


class StoreTest(unittest.TestCase):
    def test_save_load_with_fake_settings(self):
        store = {}

        def get(key, default=None):
            return copy.deepcopy(store.get(key, default))

        def set_(key, value):
            store[key] = value

        self.assertEqual(M.load(get), M.empty())
        data, inst, app = _data_with_discord()
        data["watcher"] = True
        saved = M.save(data, set_)
        self.assertEqual(list(store), [M.SETTINGS_KEY])
        self.assertEqual(saved, data)
        self.assertIsNot(store[M.SETTINGS_KEY], saved)   # хранится копия
        loaded = M.load(get)
        self.assertEqual(loaded, data)
        self.assertTrue(loaded["watcher"])
        store[M.SETTINGS_KEY] = "испорчено"
        self.assertEqual(M.load(get), M.empty())


def _chains(*items):
    """settings.json "chains" with (id, name, port) chains."""
    return {"version": 1, "counter": len(items),
            "chains": [{"id": cid, "name": name, "auto": True, "port": port, "owner": "",
                        "hops": [{"kind": "proxy", "ref": "Proxy-3"}]} for cid, name, port in items]}


class ChainSubgroupTest(unittest.TestCase):
    """Подгруппа типа "chain": в ней id цепочек (chains_model), не sid прокси (MODS_CONTRACT "Mod apps: a chain")."""

    def _data(self):
        data, inst, app = _data_with_discord()
        M.set_proxies(app, "chain", ["chain-3", "chain-1"])
        app["subs"].insert(0, app["subs"].pop())     # chain first, then vless, wireguard
        return M.normalize(data), inst, app

    def test_type_and_titles(self):
        self.assertIn("chain", M.PROTO_IDS)
        self.assertNotIn("chain", M.PROXY_PROTOS)
        self.assertEqual(M.proto_title("chain"), "Цепочка")
        self.assertEqual(M.proto_of_url("chain://x"), "")          # no URL scheme gives a chain
        app = {"sys": "discord1", "name": "Discord"}
        self.assertEqual(M.sub_sys(app, "chain"), "discord1.chain")
        self.assertEqual(M.sub_title(app, "chain"), "Discord · ⛓ Цепочка")
        self.assertEqual(M.sub_title(app, "vless"), "Discord · VLESS")
        chains = _chains(("chain-3", "discord.wireguard", 1903))
        self.assertEqual(M.chain_item_title(app, "chain-3", chains), "Discord · ⛓ discord.wireguard")
        self.assertEqual(M.chain_item_title(app, "chain-9", chains), "Discord · ⛓ chain-9")    # gone: the id
        self.assertEqual(M.chain_name(None, "chain-3"), "chain-3")

    def test_normalize_keeps_a_chain_subgroup_once(self):
        data, _inst, _app = self._data()
        raw = copy.deepcopy(data)
        raw["instances"][0]["apps"][0]["subs"].append({"proto": "chain", "proxies": ["chain-7"]})   # repeated type
        app = M.normalize(raw)["instances"][0]["apps"][0]
        self.assertEqual([s["proto"] for s in app["subs"]], ["chain", "vless", "wireguard"])
        self.assertEqual(app["subs"][0]["proxies"], ["chain-3", "chain-1"])
        self.assertEqual(M.chain_ids(app), ["chain-3", "chain-1"])
        self.assertEqual([s["proto"] for s in M.proxy_subs(app)], ["vless", "wireguard"])

    def test_chains_are_not_proxies(self):
        data, _inst, _app = self._data()
        found = M.memberships(data)
        self.assertEqual(set(found), {"Proxy-3", "Proxy-7", "Proxy-12"})
        self.assertNotIn("chain-3", M.member_sids(data))
        self.assertEqual(M.needed_sids(data), ["Proxy-3", "Proxy-7", "Proxy-12"])
        self.assertEqual([s.proto for s in M.subgroups(data)], ["vless", "wireguard"])

    def test_rules_take_chain_ports_in_the_fallback_order(self):
        data, _inst, _app = self._data()
        chains = _chains(("chain-1", "a", 1901), ("chain-3", "b", 1903))
        r = M.rules(data, NODES, chains=chains)[0]
        self.assertEqual(r.ports, [1903, 1901, 1303, 1307, 1312])   # chain subgroup first, its chains in order
        self.assertEqual(r.chains, ["chain-3", "chain-1"])
        self.assertEqual(r.sids, ["Proxy-3", "Proxy-7", "Proxy-12"])
        self.assertEqual(M.signature([r])[0][2], [1903, 1901, 1303, 1307, 1312])
        # the chain subgroup moved last: the chains after the proxies
        app = data["instances"][0]["apps"][0]
        app["subs"].append(app["subs"].pop(0))
        self.assertEqual(M.rules(data, NODES, chains=chains)[0].ports, [1303, 1307, 1312, 1903, 1901])

    def test_rules_skip_chains_without_port_or_unknown(self):
        data, _inst, _app = self._data()
        chains = _chains(("chain-1", "a", 0), ("chain-3", "b", 1903))
        self.assertEqual(M.rules(data, NODES, chains=chains)[0].ports, [1903, 1303, 1307, 1312])
        self.assertEqual(M.rules(data, NODES)[0].ports, [1303, 1307, 1312])            # no "chains" given
        self.assertEqual(M.rules(data, NODES, chains=_chains())[0].ports, [1303, 1307, 1312])
        # an app with a chain only, the host knows none of its proxies: the chain alone gives the rule
        only = M.rules(data, [], chains=chains)
        self.assertEqual([(x.group, x.ports) for x in only], [("discord1", [1903])])
        self.assertEqual(M.rules(data, [], chains=_chains(("chain-3", "b", 0))), [])

    def test_rules_with_state_leave_out_a_failed_chain(self):
        data, _inst, _app = self._data()
        chains = _chains(("chain-1", "a", 1901), ("chain-3", "b", 1903))
        state = {"chain-3": {"ok": False}, "chain-1": {"ok": True}}
        self.assertEqual(M.rules(data, NODES, chains=chains, chain_state=state)[0].ports, [1901, 1303, 1307, 1312])
        self.assertEqual(M.chain_ports(chains, {}), {"chain-1": 1901, "chain-3": 1903})   # not checked: kept


if __name__ == "__main__":
    unittest.main()


class ProbeHostsTest(unittest.TestCase):
    """13.11.2026: the probe of a chain asks the sites of the programs that go through it (chain-20 / Discord)."""

    def _data(self):
        d = M.empty()
        inst = M.add_instance(d, "A")
        dc = M.add_app(d, inst["id"], "Discord.exe")
        M.set_proxies(dc, M.CHAIN, ["chain-20", "chain-8"])
        tg = M.add_app(d, inst["id"], r"C:\x\Telegram.exe")
        M.set_proxies(tg, M.CHAIN, ["chain-20"])
        kt = M.add_app(d, inst["id"], "ktalk.exe")
        M.set_proxies(kt, M.CHAIN, ["chain-9"])
        return d

    def test_hosts_of_the_chain_programs(self):
        d = self._data()
        self.assertEqual(M.probe_hosts(d, "chain-20"), ("discord.com", "telegram.org"))
        self.assertEqual(M.probe_hosts(d, "chain-8"), ("discord.com",))
        self.assertEqual(M.probe_hosts(d, "chain-9"), ())          # an unknown program: nothing extra
        self.assertEqual(M.probe_hosts(d, "chain-1"), ())

    def test_never_raises(self):
        self.assertEqual(M.probe_hosts(None, "chain-20"), ())
        self.assertEqual(M.probe_hosts({"bad": 1}, "chain-20"), ())
