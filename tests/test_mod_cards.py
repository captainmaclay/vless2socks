"""Overview cards pushed by a mod (mod_cards.py, MODS_CONTRACT.md "Stage 3 - MOD_CARDS" and "Stage 4").

Pure module, no tkinter, no sockets: schema validation of the MOD_CARDS JSON, the host command
whitelist and action checks, semantic colors, and the CardsStore (change detection, liveness with an
injected clock, thread safety).
"""

import copy
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

import mod_cards


def _action_host(cmd="node.copy_ip", args=(1306,)):
    return {"kind": "host", "cmd": cmd, "args": list(args)}


def _action_mod(action_id, args=()):
    return {"kind": "mod", "id": action_id, "args": list(args)}


def _card(key="6", **over):
    card = {
        "key": key,
        "order_text": "{%s}" % key, "order_action": _action_mod("logical", [int(key)]),
        "name": "Profile-%s" % key, "rename_action": _action_mod("rename", [int(key)]),
        "node_port": 1300 + int(key),
        "node_label": "SystemProxy",
        "no_node_text": "не привязан",
        "badges": [
            {"text": " 👤 a@b.c ", "color": "peach", "action": None,
             "edit": {"value": "a@b.c", "action": _action_mod("set_email", [int(key)])}},
            {"text": " CLI ✓ ", "color": "green",
             "action": _action_mod("open_component", [int(key), "cli"]), "edit": None},
        ],
        "buttons": [
            {"text": "Chrome", "short": "◎", "name": "sp_chrome", "enabled": True,
             "style": "control", "action": _action_mod("chrome", [int(key)])},
            {"text": "Mine", "short": None, "name": "mod_btn", "enabled": True,
             "style": "accent", "action": {"kind": "mod", "id": "do_it", "args": [key]}},
        ],
        "select": key,
        "context_action": _action_mod("context_menu", [int(key)]),
    }
    card.update(over)
    return card


def _doc(**over):
    data = {
        "api": 1, "mod": "profiles", "rev": 17, "lang": "ru",
        "section": {
            "key": "profiles", "icon": "🧩", "name": "Профили (SystemProfile)", "count_text": "(2)",
            "button": {"text": "+ Профиль", "short": None, "name": "sp_create", "enabled": True,
                       "style": "accent", "action": _action_mod("create")},
            "hint": None,
            "cards": [_card("6"), _card("7", node_port=None)],
        },
    }
    data.update(over)
    return data


def _raw(data):
    return json.dumps(data, ensure_ascii=False)


class ParseValid(unittest.TestCase):
    def test_valid_document_parses(self):
        out = mod_cards.parse(_raw(_doc()), "profiles")
        self.assertIsInstance(out, dict)
        self.assertEqual(out["mod"], "profiles")
        self.assertEqual(out["section"]["key"], "profiles")
        keys = [c["key"] for c in out["section"]["cards"]]
        self.assertEqual(keys, ["6", "7"])  # display order kept
        self.assertEqual(out["section"]["cards"][0]["node_port"], 1306)
        self.assertIsNone(out["section"]["cards"][1]["node_port"])

    def test_unicode_survives(self):
        out = mod_cards.parse(_raw(_doc()), "profiles")
        self.assertEqual(out["section"]["name"], "Профили (SystemProfile)")
        self.assertEqual(out["section"]["cards"][0]["badges"][0]["text"], " 👤 a@b.c ")

    def test_empty_cards_with_hint(self):
        d = _doc()
        d["section"]["cards"] = []
        d["section"]["hint"] = "Профилей нет"
        d["section"]["button"] = None
        out = mod_cards.parse(_raw(d), "profiles")
        self.assertEqual(out["section"]["cards"], [])

    def test_lower_api_ok(self):
        # api 1 is the current host API; anything <= host is accepted
        mod_cards.parse(_raw(_doc(api=1)), "profiles")


class ParseRejects(unittest.TestCase):
    def assertRejects(self, raw, mod_id="profiles"):
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.parse(raw, mod_id)

    def test_cards_error_is_value_error(self):
        self.assertTrue(issubclass(mod_cards.CardsError, ValueError))

    def test_bad_json(self):
        self.assertRejects("{not json")
        self.assertRejects("")

    def test_not_an_object(self):
        self.assertRejects("[1, 2]")

    def test_too_big(self):
        d = _doc()
        d["section"]["hint"] = "x" * (mod_cards.MAX_BYTES + 10)
        self.assertRejects(_raw(d))

    def test_max_bytes_constant(self):
        self.assertEqual(mod_cards.MAX_BYTES, 256 * 1024)

    def test_wrong_mod_id(self):
        self.assertRejects(_raw(_doc(mod="other")))
        self.assertRejects(_raw(_doc()), mod_id="other")

    def test_api_too_new(self):
        self.assertRejects(_raw(_doc(api=99)))

    def test_missing_section(self):
        d = _doc()
        del d["section"]
        self.assertRejects(_raw(d))

    def test_missing_cards(self):
        d = _doc()
        del d["section"]["cards"]
        self.assertRejects(_raw(d))

    def test_cards_not_list(self):
        d = _doc()
        d["section"]["cards"] = {"6": _card("6")}
        self.assertRejects(_raw(d))

    def test_missing_card_key(self):
        d = _doc()
        del d["section"]["cards"][0]["key"]
        self.assertRejects(_raw(d))

    def test_duplicate_card_keys(self):
        d = _doc()
        d["section"]["cards"] = [_card("6"), _card("6")]
        self.assertRejects(_raw(d))

    def test_node_port_not_int(self):
        for bad in ("1306", 13.06, [1306], {"p": 1}):
            d = _doc()
            d["section"]["cards"][0]["node_port"] = bad
            with self.subTest(node_port=bad):
                self.assertRejects(_raw(d))

    def test_node_port_bool_rejected(self):
        d = _doc()
        d["section"]["cards"][0]["node_port"] = True
        self.assertRejects(_raw(d))

    def test_badges_not_list(self):
        d = _doc()
        d["section"]["cards"][0]["badges"] = {"text": "x", "color": "text"}
        self.assertRejects(_raw(d))

    def test_buttons_not_list(self):
        d = _doc()
        d["section"]["cards"][0]["buttons"] = "Chrome"
        self.assertRejects(_raw(d))

    def test_unknown_action_kind_in_card(self):
        d = _doc()
        d["section"]["cards"][0]["buttons"][0]["action"] = {"kind": "shell", "cmd": "rm", "args": []}
        self.assertRejects(_raw(d))


class CheckAction(unittest.TestCase):
    def test_host_action_tuple(self):
        kind, name, args = mod_cards.check_action(_action_host("node.show", [1306]))
        self.assertEqual((kind, name, args), ("host", "node.show", [1306]))

    def test_mod_action_tuple(self):
        kind, name, args = mod_cards.check_action({"kind": "mod", "id": "x1", "args": ["a", 2]})
        self.assertEqual((kind, name, args), ("mod", "x1", ["a", 2]))

    def test_returns_tuple_type(self):
        res = mod_cards.check_action(_action_host("view.section", ["sys:profile"]))
        self.assertIsInstance(res, tuple)
        self.assertEqual(len(res), 3)
        self.assertIsInstance(res[2], list)

    def test_every_whitelisted_cmd_accepts_its_counts(self):
        for cmd, counts in mod_cards.HOST_COMMANDS.items():
            for n in counts:
                with self.subTest(cmd=cmd, n=n):
                    args = [1] * n
                    self.assertEqual(mod_cards.check_action(_action_host(cmd, args)), ("host", cmd, args))

    def test_whitelist_matches_contract(self):
        self.assertEqual(mod_cards.HOST_COMMANDS, {"node.copy_ip": (1,), "node.bridge_setup": (1,),
                                                   "node.show": (1,), "view.section": (1,)})

    def test_stage3_sp_commands_are_refused(self):
        for cmd, args in (("sp.create", []), ("sp.chrome", [6]), ("sp.open_component", [6, "cli"])):
            with self.subTest(cmd=cmd), self.assertRaises(mod_cards.CardsError):
                mod_cards.check_action(_action_host(cmd, args))

    def test_unknown_kind(self):
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.check_action({"kind": "shell", "cmd": "node.show", "args": [6]})

    def test_not_a_dict(self):
        for bad in (None, "sp.chrome", ["host"]):
            with self.subTest(bad=bad), self.assertRaises(mod_cards.CardsError):
                mod_cards.check_action(bad)

    def test_host_cmd_not_whitelisted(self):
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.check_action(_action_host("os.system", ["calc"]))

    def test_wrong_arg_count(self):
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.check_action(_action_host("node.show", []))
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.check_action(_action_host("view.section", ["a", "b"]))

    def test_args_not_list(self):
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.check_action({"kind": "host", "cmd": "node.show", "args": 6})

    def test_mod_action_needs_id(self):
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.check_action({"kind": "mod", "args": []})


class SectionAdditions(unittest.TestCase):
    """Stage 4 fields of a section: topology, reorder_action, bulk_actions, badge edit validate."""

    def section(self, **over):
        data = _doc()
        data["section"].update(over)
        return mod_cards.parse(_raw(data), "profiles")["section"]

    def test_defaults(self):
        sec = self.section()
        self.assertIsNone(sec["topology"])
        self.assertIsNone(sec["reorder_action"])
        self.assertEqual(sec["bulk_actions"], [])

    def test_all_fields(self):
        bulk = {"text": "Del", "short": None, "name": "bulk_delete", "enabled": True, "style": "control",
                "action": _action_mod("bulk_delete"), "min_selected": 2}
        sec = self.section(topology={"label": "Vendor C"}, reorder_action=_action_mod("reorder"), bulk_actions=[bulk])
        self.assertEqual(sec["topology"], {"label": "Vendor C"})
        self.assertEqual(sec["reorder_action"]["id"], "reorder")
        self.assertEqual(sec["bulk_actions"][0]["min_selected"], 2)

    def test_bulk_needs_an_action_and_a_positive_minimum(self):
        base = {"text": "Del", "name": "b", "enabled": True, "style": "control"}
        for bad in (dict(base, action=None), dict(base, action=_action_mod("x"), min_selected=0)):
            with self.subTest(bad=bad), self.assertRaises(mod_cards.CardsError):
                self.section(bulk_actions=[bad])

    def test_badge_validate(self):
        data = _doc()
        badge = data["section"]["cards"][0]["badges"][0]
        badge["edit"]["validate"] = "ip"
        out = mod_cards.parse(_raw(data), "profiles")
        self.assertEqual(out["section"]["cards"][0]["badges"][0]["edit"]["validate"], "ip")
        badge["edit"]["validate"] = "regex"
        with self.assertRaises(mod_cards.CardsError):
            mod_cards.parse(_raw(data), "profiles")


class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_cards_cache_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.doc = mod_cards.parse(_raw(_doc()), "profiles")

    def test_push_is_cached_and_reads_back_not_live(self):
        mod_cards.CardsStore(cache_root=self.tmp, wall=lambda: 1000.0).put("profiles", self.doc)
        store = mod_cards.CardsStore(cache_root=self.tmp)
        store.load_cached(["profiles"])
        self.assertIsNone(store.live("profiles"))
        data, saved_at = store.cached("profiles")
        self.assertEqual(data, self.doc)
        self.assertEqual(saved_at, 1000.0)

    def test_only_listed_mods_are_loaded(self):
        mod_cards.CardsStore(cache_root=self.tmp).put("profiles", self.doc)
        store = mod_cards.CardsStore(cache_root=self.tmp)
        store.load_cached(["other"])
        self.assertIsNone(store.cached("profiles"))

    def test_broken_cache_is_ignored_with_a_log_line(self):
        d = self.tmp / "profiles"
        d.mkdir()
        (d / mod_cards.CACHE_FILE).write_text("{broken", encoding="utf-8")
        said = []
        store = mod_cards.CardsStore(cache_root=self.tmp, log=said.append)
        store.load_cached(["profiles"])
        self.assertIsNone(store.cached("profiles"))
        self.assertEqual(len(said), 1)


class Colors(unittest.TestCase):
    PALETTE = {"peach": "#fab387", "muted": "#6c7086", "text": "#cdd6f4", "green": "#a6e3a1",
               "yellow": "#f9e2af", "red": "#f38ba8", "blue": "#89b4fa"}

    def test_known_names(self):
        for name, hexv in self.PALETTE.items():
            with self.subTest(name=name):
                self.assertEqual(mod_cards.color(name, self.PALETTE), hexv)

    def test_unknown_falls_back_to_text(self):
        self.assertEqual(mod_cards.color("magenta", self.PALETTE), self.PALETTE["text"])
        self.assertEqual(mod_cards.color("", self.PALETTE), self.PALETTE["text"])

    def test_bad_input_falls_back_to_text(self):
        self.assertEqual(mod_cards.color(None, self.PALETTE), self.PALETTE["text"])


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Store(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = mod_cards.CardsStore(clock=self.clock)
        self.data = mod_cards.parse(_raw(_doc()), "profiles")

    def test_live_seconds_constant(self):
        self.assertEqual(mod_cards.LIVE_SECONDS, 45)

    def test_live_none_before_put(self):
        self.assertIsNone(self.store.live("profiles"))

    def test_put_changed_then_identical(self):
        self.assertTrue(self.store.put("profiles", self.data))
        self.assertFalse(self.store.put("profiles", copy.deepcopy(self.data)))

    def test_put_rev_change_is_change(self):
        self.store.put("profiles", self.data)
        d2 = copy.deepcopy(self.data)
        d2["rev"] = 18
        self.assertTrue(self.store.put("profiles", d2))

    def test_put_content_change_is_change(self):
        self.store.put("profiles", self.data)
        d2 = copy.deepcopy(self.data)
        d2["section"]["cards"][0]["name"] = "Renamed"
        self.assertTrue(self.store.put("profiles", d2))
        self.assertEqual(self.store.live("profiles")["section"]["cards"][0]["name"], "Renamed")

    def test_mods_are_separate(self):
        self.store.put("profiles", self.data)
        self.assertIsNone(self.store.live("other"))
        self.assertTrue(self.store.put("other", copy.deepcopy(self.data)))

    def test_live_after_put(self):
        self.store.put("profiles", self.data)
        self.assertEqual(self.store.live("profiles"), self.data)

    def test_expires_after_live_seconds(self):
        self.store.put("profiles", self.data)
        self.clock.t += mod_cards.LIVE_SECONDS - 1
        self.assertIsNotNone(self.store.live("profiles"))
        self.clock.t += 2
        self.assertIsNone(self.store.live("profiles"))

    def test_put_after_stale_is_change(self):
        # same JSON again after the cards went stale: the host must redraw (fallback -> mod cards)
        self.store.put("profiles", self.data)
        self.clock.t += mod_cards.LIVE_SECONDS + 1
        self.assertIsNone(self.store.live("profiles"))
        self.assertTrue(self.store.put("profiles", copy.deepcopy(self.data)))
        self.assertIsNotNone(self.store.live("profiles"))

    def test_heartbeat_keeps_live(self):
        self.store.put("profiles", self.data)
        for _ in range(5):
            self.clock.t += 15
            self.assertFalse(self.store.put("profiles", copy.deepcopy(self.data)))  # same JSON
            self.assertIsNotNone(self.store.live("profiles"))

    def test_default_clock(self):
        s = mod_cards.CardsStore()
        self.assertIsNone(s.live("profiles"))
        self.assertTrue(s.put("profiles", self.data))
        self.assertIsNotNone(s.live("profiles"))

    def test_threads_put(self):
        errors = []

        def worker(i):
            try:
                for r in range(200):
                    d = copy.deepcopy(self.data)
                    d["rev"] = i * 1000 + r
                    self.store.put("profiles", d)
                    self.store.live("profiles")
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        live = self.store.live("profiles")
        self.assertIsNotNone(live)
        self.assertIn(live["rev"] // 1000, range(8))
        self.assertIn(live["rev"] % 1000, range(200))
        self.assertEqual(live["section"], self.data["section"])


if __name__ == "__main__":
    unittest.main()
