"""The page "Приложения цепочки" (13.11.2026): "+ App.exe" of a chain in the mods "apps" and "chains" opens the list
of the programs going through the chain on the whole window, "‹ back" returns to the view it came from.

- apps_model: the stored path of a program, attach_chain / detach_chain / apps_of_chain;
- app_paths: the order of the path sources, the threaded resolver (cache, one request per key);
- app_list_page: rows_of, the middle ellipsis, PageHost (the window's children hidden / packed back in order),
  the page on one canvas (a path that arrives changes one text item, the rows are not rebuilt);
- both consoles, withdrawn: the button, the page on the window, back, attach / detach, the status line.
"""

import tkinter as tk
import unittest
from unittest import mock

from tests.test_apps_mod import (FakeHost as AppsFakeHost, FakeTun, NODES as APPS_NODES, _tk_patches as apps_tk,
                                 _inline_threads, demo_data, apps_console, apps_model, apps_watcher)
from tests.test_chains_mod import (FakeHost as ChainsFakeHost, FakeWatcher, NODES as CHAIN_NODES,
                                   _tk_patches as chains_tk, chains_console, chains_model, demo_apps, demo_chains)
import app_list_page as page_mod
import app_paths


def fake_found(path="C:\\Apps\\Discord.exe", source=app_paths.SOURCE_RUNNING, exists=True):
    return app_paths.Found(path, source, exists)


# ── the model ──
class ModelTest(unittest.TestCase):
    def test_exe_path_only_for_absolute_paths(self):
        self.assertEqual(apps_model.exe_path(r"C:\Apps\Discord.exe"), r"C:\Apps\Discord.exe")
        self.assertEqual(apps_model.exe_path("Discord.exe"), "")
        self.assertEqual(apps_model.exe_path("discord"), "")
        self.assertEqual(apps_model.exe_path(r"Apps\Discord.exe"), "")

    def test_add_app_keeps_the_picked_path_and_normalize_keeps_it(self):
        d = apps_model.empty()
        inst = apps_model.add_instance(d)
        a = apps_model.add_app(d, inst["id"], r"C:\Apps\Discord.exe")
        b = apps_model.add_app(d, inst["id"], "telegram")
        self.assertEqual(a["path"], r"C:\Apps\Discord.exe")
        self.assertNotIn("path", b)                         # old data / a typed name: no key at all
        n = apps_model.normalize(d)
        self.assertEqual(n["instances"][0]["apps"][0]["path"], r"C:\Apps\Discord.exe")
        self.assertNotIn("path", n["instances"][0]["apps"][1])

    def test_normalize_drops_a_path_of_another_exe(self):
        d = apps_model.empty()
        inst = apps_model.add_instance(d)
        a = apps_model.add_app(d, inst["id"], "Discord.exe")
        a["path"] = r"C:\Other\Slack.exe"
        self.assertNotIn("path", apps_model.normalize(d)["instances"][0]["apps"][0])

    def test_attach_new_program_goes_first_through_the_chain(self):
        d = apps_model.empty()
        app, created = apps_model.attach_chain(d, "chain-3", r"C:\Apps\Slack.exe")
        self.assertTrue(created)
        self.assertEqual(len(d["instances"]), 1)            # no instance yet: one is made
        self.assertEqual(app["subs"], [{"proto": "chain", "proxies": ["chain-3"]}])
        self.assertEqual(app["path"], r"C:\Apps\Slack.exe")

    def test_attach_known_program_gets_the_chain_first_in_its_fallback_order(self):
        d = demo_data(watcher=False)
        iid2 = d["instances"][1]["id"]
        app, created = apps_model.attach_chain(d, "chain-9", "discord.exe", iid=iid2)
        self.assertFalse(created)
        self.assertEqual(app["sys"], "discord2")            # the copy in the asked instance first
        self.assertEqual(app["subs"][0], {"proto": "chain", "proxies": ["chain-9"]})
        app1, _ = apps_model.attach_chain(d, "chain-9", "Discord.exe")
        self.assertEqual(app1["sys"], "discord1")           # no instance asked: the first one in the data
        self.assertEqual([a["sys"] for _i, a in apps_model.apps_of_chain(d, "chain-9")], ["discord1", "discord2"])

    def test_attach_puts_the_new_chain_before_the_old_ones(self):
        d = demo_data(watcher=False)
        apps_model.attach_chain(d, "chain-1", "Telegram.exe")
        app, _ = apps_model.attach_chain(d, "chain-2", "Telegram.exe")
        self.assertEqual(app["subs"][0]["proxies"], ["chain-2", "chain-1"])
        self.assertEqual(app["subs"][1]["proto"], "vless")

    def test_attach_empty_name_raises(self):
        with self.assertRaises(ValueError):
            apps_model.attach_chain(apps_model.empty(), "chain-1", "  ")

    def test_detach_removes_the_chain_and_an_empty_subgroup(self):
        d = demo_data(watcher=False)
        app, _ = apps_model.attach_chain(d, "chain-1", "Telegram.exe")
        apps_model.attach_chain(d, "chain-2", "Telegram.exe")
        self.assertTrue(apps_model.detach_chain(app, "chain-2"))
        self.assertEqual(app["subs"][0]["proxies"], ["chain-1"])
        self.assertTrue(apps_model.detach_chain(app, "chain-1"))
        self.assertEqual([s["proto"] for s in app["subs"]], ["vless"])
        self.assertFalse(apps_model.detach_chain(app, "chain-1"))


# ── where a program lives ──
class PathsTest(unittest.TestCase):
    def test_order_stored_running_registry_folder(self):
        calls = []

        def src(name, path):
            def fn(exe):
                calls.append(name)
                return path
            return fn
        with mock.patch("pathlib.Path.is_file", return_value=True):
            f = app_paths.resolve("Discord.exe", r"C:\Apps\Discord.exe", running=src("run", "x"))
        self.assertEqual((f.source, f.exists, calls), (app_paths.SOURCE_STORED, True, []))
        f = app_paths.resolve("Discord.exe", "", running=src("run", ""), registry=src("reg", r"C:\R\Discord.exe"),
                              folders=src("dir", "y"))
        self.assertEqual((f.path, f.source, calls), (r"C:\R\Discord.exe", app_paths.SOURCE_REGISTRY, ["run", "reg"]))

    def test_gone_stored_file_is_reported_when_nothing_else_found(self):
        none = lambda exe: ""
        f = app_paths.resolve("Discord.exe", r"Z:\gone\Discord.exe", running=none, registry=none, folders=none)
        self.assertEqual((f.path, f.source, f.exists), (r"Z:\gone\Discord.exe", app_paths.SOURCE_STORED, False))
        self.assertEqual(app_paths.resolve("X.exe", "", running=none, registry=none, folders=none),
                         app_paths.NOT_FOUND)

    def test_a_failing_source_is_skipped(self):
        def boom(exe):
            raise OSError("access denied")
        f = app_paths.resolve("A.exe", "", running=boom, registry=lambda e: "", folders=lambda e: r"C:\A\A.exe")
        self.assertEqual(f.source, app_paths.SOURCE_FOLDER)

    def test_running_path_reads_the_snapshot(self):
        path = app_paths.running_path("Discord.exe", snapshot=lambda: {"discord.exe": [10, 11]},
                                      image_path=lambda pid: "" if pid == 10 else r"C:\D\Discord.exe")
        self.assertEqual(path, r"C:\D\Discord.exe")

    def test_resolver_answers_once_per_key_and_caches(self):
        done, asked = [], []
        jobs = []
        r = app_paths.PathResolver(lambda k, f: done.append((k, f)),
                                   resolve_fn=lambda exe, stored: asked.append(exe) or fake_found(),
                                   spawn=jobs.append)
        self.assertIsNone(r.request("discord1", "Discord.exe"))
        self.assertIsNone(r.request("discord1", "Discord.exe"))          # on its way: not asked twice
        self.assertEqual(len(jobs), 1)
        jobs.pop()()
        self.assertEqual(done, [("discord1", fake_found())])
        self.assertEqual(r.request("discord1", "Discord.exe"), fake_found())   # cached: at once
        self.assertEqual(asked, ["Discord.exe"])
        r.forget("discord1")
        self.assertIsNone(r.request("discord1", "Discord.exe"))
        self.assertEqual(len(jobs), 1)

    def test_resolver_drops_an_outdated_answer(self):
        done, jobs = [], []
        r = app_paths.PathResolver(lambda k, f: done.append(f.path),
                                   resolve_fn=lambda exe, stored: fake_found(stored or exe), spawn=jobs.append)
        r.request("a1", "A.exe", "")
        r.request("a1", "A.exe", r"C:\new\A.exe")          # the stored path changed meanwhile
        for job in list(jobs):
            job()
        self.assertEqual(done, [r"C:\new\A.exe"])


# ── the page's logic ──
class RowsTest(unittest.TestCase):
    def test_rows_of_a_chain(self):
        d = demo_data(watcher=False)
        apps_model.attach_chain(d, "chain-1", "Telegram.exe")
        apps_model.attach_chain(d, "chain-1", r"C:\Apps\Discord.exe")
        apps_model.attach_chain(d, "chain-2", r"C:\Apps\Discord.exe")
        rows = page_mod.rows_of(d, "chain-1")
        self.assertEqual([(r.key, r.instance, r.others, r.state) for r in rows],
                         [("discord1", "Приложение1", 1, page_mod.SEARCHING),
                          ("telegram1", "Приложение1", 0, page_mod.SEARCHING)])
        self.assertEqual(rows[0].stored, r"C:\Apps\Discord.exe")
        self.assertEqual(page_mod.rows_of(None, "chain-1"), [])

    def test_with_found(self):
        row = page_mod.AppRow("a1", "A", "A.exe", "I")
        self.assertEqual(page_mod.with_found(row, fake_found(r"C:\A.exe")).state, page_mod.FOUND)
        self.assertEqual(page_mod.with_found(row, fake_found(r"C:\A.exe", exists=False)).state, page_mod.MISSING)
        self.assertEqual(page_mod.with_found(row, app_paths.NOT_FOUND).state, page_mod.UNKNOWN)

    def test_ellipsize_middle(self):
        fits = lambda s: len(s) <= 12
        text = r"C:\Users\Admin\AppData\Local\Discord\Discord.exe"
        out = page_mod.ellipsize_middle(text, fits)
        self.assertLessEqual(len(out), 12)
        self.assertIn("…", out)
        self.assertTrue(text.startswith(out.split("…")[0]) and text.endswith(out.split("…")[1]))
        self.assertEqual(page_mod.ellipsize_middle("short", fits), "short")

    def test_avatar_and_initial(self):
        C = chains_console.C
        self.assertEqual(page_mod.avatar_color("Discord.exe", C), page_mod.avatar_color("DISCORD.EXE", C))
        self.assertEqual(page_mod.initial("  discord"), "D")
        self.assertEqual(page_mod.initial("…"), "?")


# ── Tk: the window swap and the page ──
class PageTkTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.C = dict(chains_console.C)

    def test_page_host_hides_and_restores_in_order(self):
        a = tk.Frame(self.root)
        a.pack(fill=tk.X)
        b = tk.Label(self.root, text="status")
        b.pack(fill=tk.X, padx=7)
        c = tk.Frame(self.root)
        c.pack(fill=tk.BOTH, expand=True)
        host = page_mod.PageHost(self.root)
        page = tk.Frame(self.root)
        host.push(page)
        self.assertEqual(self.root.pack_slaves(), [page])
        self.assertTrue(host.open)
        host.pop()
        self.assertEqual(self.root.pack_slaves(), [a, b, c])
        self.assertEqual(str(b.pack_info()["padx"]), "7")
        self.assertFalse(page.winfo_exists())
        self.assertFalse(host.open)

    def make_page(self, **kw):
        calls = {"back": 0, "add": [], "detach": [], "reveal": []}
        p = page_mod.AppListPage(self.root, colors=self.C, title="", subtitle="⛓ X", back_text="Цепочки",
                                 on_back=lambda: calls.__setitem__("back", calls["back"] + 1),
                                 on_add=calls["add"].append, on_detach=calls["detach"].append,
                                 on_reveal=calls["reveal"].append, **kw)
        p.frame.pack(fill=tk.BOTH, expand=True)
        self.root.geometry("640x420")
        self.root.update_idletasks()
        return p, calls

    def rows(self):
        d = demo_data(watcher=False)
        apps_model.attach_chain(d, "chain-1", "Telegram.exe")
        apps_model.attach_chain(d, "chain-1", r"C:\Apps\Discord.exe")
        return page_mod.rows_of(d, "chain-1")

    def test_empty_page(self):
        p, _ = self.make_page()
        p.set_rows([])
        p.redraw()
        self.assertTrue(p.canvas.find_withtag("empty"))
        self.assertEqual(p.lbl_title.cget("text"), page_mod.TEXTS_RU["title"])

    def test_rows_and_a_path_changes_one_item(self):
        p, calls = self.make_page()
        self.assertTrue(p.set_rows(self.rows()))
        self.assertFalse(p.set_rows(self.rows()))                   # the same data: not rebuilt
        item = p._items["discord1"]["path"]
        self.assertEqual(p.canvas.itemcget(item, "text"), page_mod.TEXTS_RU["searching"])
        before = set(p.canvas.find_all())
        self.assertTrue(p.set_path("discord1", fake_found(r"C:\Apps\Discord.exe")))
        self.assertEqual(set(p.canvas.find_all()), before)         # nothing drawn anew
        self.assertEqual(p.canvas.itemcget(item, "text"), r"C:\Apps\Discord.exe")
        p.set_path("telegram1", app_paths.NOT_FOUND)
        shown = p.canvas.itemcget(p._items["telegram1"]["path"], "text")    # long: middle-ellipsized to the row
        self.assertEqual(shown[:6], page_mod.TEXTS_RU["unknown"][:6])
        self.assertFalse(p.set_path("nobody", fake_found()))

    def test_known_path_survives_new_rows(self):
        p, _ = self.make_page()
        p.set_rows(self.rows())
        p.set_path("discord1", fake_found(r"C:\Apps\Discord.exe"))
        rows = self.rows()
        p.set_rows(rows[:1])                                        # telegram1 detached
        self.assertEqual(p.row("discord1").state, page_mod.FOUND)
        self.assertIsNone(p.row("telegram1"))

    def test_buttons_call_back(self):
        p, calls = self.make_page()
        p.set_rows(self.rows())
        p.btn_back.invoke()
        p.btn_add.invoke()
        self.assertEqual(calls["back"], 1)
        self.assertEqual(calls["add"], [p.btn_add])
        # a pill: find its item, click at its centre
        p.set_path("discord1", fake_found(r"C:\Apps\Discord.exe"))
        for kind, key in (("detach", "telegram1"), ("reveal", "discord1")):
            x0, y0, x1, y1 = p.canvas.bbox(f"pill:{kind}:{key}")
            p._on_pill(mock.Mock(x=(x0 + x1) / 2, y=(y0 + y1) / 2))
        self.assertEqual(calls["detach"], ["telegram1"])
        self.assertEqual(calls["reveal"], [r"C:\Apps\Discord.exe"])

    def test_reveal_needs_a_found_path(self):
        p, calls = self.make_page()
        p.set_rows(self.rows())                                     # still SEARCHING
        x0, y0, x1, y1 = p.canvas.bbox("pill:reveal:discord1")
        p._on_pill(mock.Mock(x=(x0 + x1) / 2, y=(y0 + y1) / 2))
        self.assertEqual(calls["reveal"], [])

    def test_hover_draws_one_highlight(self):
        p, _ = self.make_page()
        p.set_rows(self.rows())
        p._set_hover("discord1")
        p._set_hover("telegram1")
        self.assertEqual(len(p.canvas.find_withtag("hover")), 1)
        p._set_hover(None)
        self.assertEqual(p.canvas.find_withtag("hover"), ())

    def test_status_line(self):
        p, _ = self.make_page()
        p.set_status("готово")
        self.assertTrue(p.lbl_status.winfo_manager())
        p.set_status("")
        self.assertFalse(p.lbl_status.winfo_manager())


def inline_resolver(console, found=None):
    """The console's resolver answers at once through its _ui queue (no threads)."""
    console.paths = app_paths.PathResolver(
        lambda key, f: console._ui(lambda: console._page_path(key, f)),
        resolve_fn=lambda exe, stored: found or fake_found(stored or rf"C:\Apps\{exe}"), spawn=lambda fn: fn())


# ── the mod "apps" ──
class AppsConsolePageTest(unittest.TestCase):
    def setUp(self):
        apps_tk(self)
        _inline_threads(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chains_model.save(chains_model.empty())
        apps_model.save(demo_data(watcher=False))
        self.addCleanup(mock.patch.stopall)
        self.notify = mock.patch.object(chains_model, "notify").start()
        mock.patch.object(chains_model, "load_state", return_value={}).start()
        self.host = AppsFakeHost(APPS_NODES)
        self.watcher = apps_watcher.Watcher(FakeTun(), self.host, spawn=lambda fn: fn())
        self.app = apps_console.AppsConsole(background=True, host=self.host, watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = APPS_NODES
        self.app.port_free = lambda port: True
        inline_resolver(self.app)
        self.app.render()
        # a chain of Discord (as the mini editor makes it: the exit picked with the right plus)
        from tests.test_apps_mod import FakeHopPick
        self.app.toggle_chain("discord1")
        self.chain = self.app.chain_add("discord1", "right", pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-3"}))
        self.cid = self.chain["id"]

    def test_button_in_the_mini_editor_opens_the_page_and_back_returns(self):
        w = self.app.widgets
        self.assertIn("chain_apps:discord1", w)
        self.assertEqual(w["chain_apps:discord1"].cget("text"), "+ App.exe · 1")     # discord1 itself rides it
        self.assertEqual(w["chain_apps:discord1"].master, self.app.chain_strips["discord1"].total)
        before = self.app.root.pack_slaves()
        w["chain_apps:discord1"].event_generate("<Button-1>")
        page = self.app.page
        self.assertIsNotNone(page)
        self.assertEqual(self.app.root.pack_slaves(), [page.frame])
        self.assertEqual(page.btn_back.cget("text") if hasattr(page.btn_back, "cget") else "", page.btn_back.cget("text"))
        self.assertIn("Приложения", page.btn_back._text)
        self.app.run_jobs()                                          # the paths come through the queue
        self.assertEqual([r.key for r in page.rows], ["discord1"])
        self.assertEqual(page.row("discord1").path, r"C:\Apps\Discord.exe")
        page.btn_back.invoke()
        self.assertIsNone(self.app.page)
        self.assertEqual(self.app.root.pack_slaves(), before)

    def test_attach_and_detach_from_the_page(self):
        page = self.app.open_chain_apps(self.cid)
        app = self.app.attach_to_chain(self.cid, r"C:\Apps\Telegram.exe")
        self.assertEqual(app["sys"], "telegram1")                    # the known program got the chain first
        self.assertEqual(app["subs"][0], {"proto": "chain", "proxies": [self.cid]})
        self.app.run_jobs()
        self.assertEqual([r.key for r in page.rows], ["discord1", "telegram1"])
        self.assertEqual(page.row("telegram1").path, r"C:\Apps\Telegram.exe")
        self.assertIn("telegram1", [a["sys"] for _i, a in apps_model.apps_of_chain(apps_model.load(), self.cid)])
        self.assertTrue(page.lbl_status.cget("text"))                  # the status shows on the page
        self.assertTrue(self.app.chain_apps_detach(self.cid, "telegram1", ask=lambda: True))
        self.assertEqual([r.key for r in page.rows], ["discord1"])
        self.assertFalse(self.app.chain_apps_detach(self.cid, "telegram1", ask=lambda: True))

    def test_new_program_goes_into_the_owner_instance(self):
        self.app.open_chain_apps(self.cid)
        app = self.app.attach_to_chain(self.cid, "Slack.exe")
        inst, _ = apps_model.find_app(self.app.data, app["sys"])
        self.assertEqual(inst["name"], "Приложение1")                  # the instance of discord1, the owner

    def test_wheel_scrolls_the_page(self):
        page = self.app.open_chain_apps(self.cid)
        with mock.patch.object(page, "scroll") as sc:
            self.app._on_wheel(mock.Mock(widget=page.canvas, delta=-120))
        sc.assert_called_once_with(1)

    def test_status_after_back_is_packed_again(self):
        self.app.open_chain_apps(self.cid)
        self.app.close_chain_apps()
        self.app.status("ok")                                         # body is packed again: no TclError
        self.assertTrue(self.app.lbl_status.winfo_manager())


# ── the mod "chains" ──
class ChainsConsolePageTest(unittest.TestCase):
    def setUp(self):
        chains_tk(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(demo_apps())
        chains_model.save(demo_chains())
        self.c1, self.c2 = [c["id"] for c in chains_model.load()["chains"]]
        self.watcher = FakeWatcher()
        self.app = chains_console.ChainsConsole(background=True, host=ChainsFakeHost(), watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app._bg = lambda fn, name="": fn()
        self.app.nodes = CHAIN_NODES
        inline_resolver(self.app)
        self.app.render()

    def test_button_on_every_card(self):
        for cid in (self.c1, self.c2):
            self.assertEqual(self.app.widgets[f"capps:{cid}"].cget("text"), "+ App.exe")

    def test_page_attach_count_and_back(self):
        before = self.app.root.pack_slaves()
        self.app.widgets[f"capps:{self.c2}"].event_generate("<Button-1>")
        page = self.app.page
        self.assertEqual(self.app.root.pack_slaves(), [page.frame])
        self.assertIn("Цепочки", page.btn_back._text)
        self.assertEqual(page.rows, [])
        app = self.app.attach_to_chain(self.c2, r"C:\Apps\Discord.exe")
        self.assertEqual(app["sys"], "discord1")
        stored = apps_model.load()
        self.assertEqual(apps_model.find_app(stored, "discord1")[1]["subs"][0],
                         {"proto": "chain", "proxies": [self.c2]})
        self.app.run_jobs()
        self.assertEqual([r.key for r in page.rows], ["discord1"])
        self.assertEqual(page.row("discord1").state, page_mod.FOUND)
        page.btn_back.invoke()
        self.assertEqual(self.app.root.pack_slaves(), before)
        self.assertEqual(self.app.widgets[f"capps:{self.c2}"].cget("text"), "+ App.exe · 1")

    def test_detach(self):
        self.app.attach_to_chain(self.c2, "Discord.exe")
        self.app.open_chain_apps(self.c2)
        self.assertTrue(self.app.chain_apps_detach(self.c2, "discord1", ask=lambda text: True))
        self.assertEqual(apps_model.apps_of_chain(apps_model.load(), self.c2), [])
        self.assertEqual(self.app.page.rows, [])

    def test_page_closes_when_its_chain_is_deleted(self):
        self.app.open_chain_apps(self.c2)
        data = chains_model.load()
        data["chains"] = [c for c in data["chains"] if c["id"] != self.c2]
        self.app.data = chains_model.save(data)
        self.app.render()
        self.assertIsNone(self.app.page)

    def test_service_chain_has_no_button(self):
        data = chains_model.load()
        chain = chains_model.find(data, self.c2)
        with mock.patch.object(chains_model, "is_service", side_effect=lambda c: (c or {}).get("id") == self.c2):
            self.app._drop_card(self.c2)
            self.app._card_keys.pop(self.c2, None)
            self.app.render()
            self.assertNotIn(f"capps:{self.c2}", self.app.widgets)
            self.assertIsNone(self.app.attach_to_chain(self.c2, "A.exe"))
        self.assertIsNotNone(chain)


if __name__ == "__main__":
    unittest.main()
