"""The sites of the programs that go through a chain are asked by its probes (13.11.2026: chain-20 / Discord:
a half-dead unit answered the connectivity checks only, Discord did not load, the failover never switched)."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import apps_model  # noqa: E402
import chains_units  # noqa: E402
import chains_watcher  # noqa: E402


class FakeRt:
    def __init__(self, ok=True):
        self.calls = []
        self.ok = ok

    def probe(self, port, timeout=8.0, **kw):
        self.calls.append((port, kw.get("hosts")))
        return (self.ok, 5) if self.ok else (False, None)


def apps_with_discord(cid):
    d = apps_model.empty()
    inst = apps_model.add_instance(d, "A")
    app = apps_model.add_app(d, inst["id"], "Discord.exe")
    apps_model.set_proxies(app, apps_model.CHAIN, [cid])
    return d


class UnitsHostsTest(unittest.TestCase):
    def test_app_hosts(self):
        self.assertEqual(chains_units._app_hosts(apps_with_discord("chain-20"), "chain-20"), ("discord.com",))
        self.assertEqual(chains_units._app_hosts(None, "chain-20"), ())
        self.assertEqual(chains_watcher._app_hosts(apps_with_discord("chain-20"), "chain-8"), ())

    def test_measure_passes_the_hosts(self):
        rt = FakeRt()
        u = chains_units.Units(SimpleNamespace(rt=rt), threads=False)
        self.assertEqual(u.measure(1918, ("probe", 0, ("discord.com",))), (True, 5))
        self.assertEqual(u.measure(1916, ("probe", 0)), (True, 5))
        self.assertEqual(rt.calls, [(1918, ("discord.com",)), (1916, None)])   # no hosts: the old call

    def test_probe_port_ignores_the_hosts(self):
        u = chains_units.Units(SimpleNamespace(rt=FakeRt()), threads=False)
        run, ur = chains_units._Run("c"), chains_units._Unit("unit-1")
        ur.probes = [1, 2, 3]
        run.target = ("probe", 1, ("discord.com",))
        self.assertEqual(u._probe_port(run, ur), 2)


if __name__ == "__main__":
    unittest.main()
