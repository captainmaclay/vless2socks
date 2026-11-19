"""⚙ of the section "Моды -> Приложения" (the dialog apps-settings-dlg): «Подключать к цепочке без дубля» = NOT settings
"apps_chain_clone" (docs/main/api_mod_apps.md; the setting and the API keep the clone meaning) on the sandbox of main_ui/mod_apps.py (demo data in memory, nothing live is read or written).

    webui_proto\\.venv\\Scripts\\python.exe -m pytest webui_proto\\backend\\test_mod_apps_clone.py -q
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

M = "/api/main/mod/apps"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ["PROTO_DATA_DIR"] = str(tmp_path_factory.mktemp("sandbox_apps_clone"))
    import server
    server = importlib.reload(server)
    server.configure("sandbox")
    from fastapi.testclient import TestClient
    c = TestClient(server.app)
    from main_ui import ctx
    assert not ctx.live()
    yield c


@pytest.fixture()
def c(client):
    assert client.post("/api/main/sandbox/reset").status_code == 200
    yield client
    client.post("/api/main/sandbox/reset")


def _apps(c) -> dict:
    st = c.get(f"{M}/state").json()
    return {a["name"]: a for i in st["instances"] for a in i["apps"]}


def _chains(c, sys_name: str) -> dict:
    return {x["id"]: x for x in c.get(f"{M}/chooser", params={"sys": sys_name}).json()["items"]}


def _free_chain(c, sys_name: str) -> dict:
    return next(x for x in _chains(c, sys_name).values() if x["name"] == "DE → KZ")


def _use(c, sys_name: str, cid: str) -> dict:
    r = c.post(f"{M}/action", json={"op": "chain_use", "sys": sys_name, "cid": cid})
    assert r.status_code == 200, r.text
    return r.json()


def test_off_by_default(c):
    assert c.get(f"{M}/chain_clone").json() == {"enabled": False}
    assert c.get(f"{M}/state").json()["chain_clone"] is False
    tg = _apps(c)["Telegram"]["sys"]
    free = _free_chain(c, tg)
    assert free["copy"] is False and free["clone"] == ""
    assert c.get(f"{M}/chooser", params={"sys": tg}).json()["chain_clone"] is False


@pytest.mark.parametrize("body", [{"enabled": "yes"}, {"enabled": 1}, {"enabled": None}, {}, [True]])
def test_put_not_bool_is_422(c, body):
    r = c.put(f"{M}/chain_clone", json=body)
    assert r.status_code == 422
    assert c.get(f"{M}/chain_clone").json() == {"enabled": False}


def test_put_round_trip_and_state(c):
    assert c.put(f"{M}/chain_clone", json={"enabled": True}).json() == {"enabled": True}
    assert c.get(f"{M}/chain_clone").json() == {"enabled": True}
    assert c.get(f"{M}/state").json()["chain_clone"] is True
    assert c.put(f"{M}/chain_clone", json={"enabled": False}).json() == {"enabled": False}
    assert c.get(f"{M}/state").json()["chain_clone"] is False


def test_off_ordinary_chain_is_used_as_is(c):
    tg = _apps(c)["Telegram"]["sys"]
    free = _free_chain(c, tg)
    n = len(_chains(c, tg))
    r = _use(c, tg, free["id"])
    assert r["cid"] == free["id"]
    assert len(_chains(c, tg)) == n
    assert _apps(c)["Telegram"]["chain"]["id"] == free["id"]


def test_on_ordinary_chain_gives_own_copy_and_reuses_it(c):
    c.put(f"{M}/chain_clone", json={"enabled": True})
    tg = _apps(c)["Telegram"]["sys"]
    free = _free_chain(c, tg)
    assert free["copy"] is True and free["clone"] == ""
    n = len(_chains(c, tg))

    r = _use(c, tg, free["id"])
    cid = r["cid"]
    assert cid != free["id"]
    assert "Создан дубль цепочки" in r["status"]
    items = _chains(c, tg)
    assert len(items) == n + 1
    copy_ = items[cid]
    assert copy_["view"]["owner"] == tg and copy_["service"] is False
    assert copy_["name"] == "Telegram · DE → KZ"
    assert copy_["copy"] is False                       # the app's own copy is taken as is
    assert copy_["view"]["port"] and copy_["view"]["port"] != free["view"]["port"]
    assert [h["ref"] for h in copy_["view"]["hops"]] == [h["ref"] for h in free["view"]["hops"]]
    assert items[free["id"]]["clone"] == copy_["name"]   # the picker names the existing copy
    app = _apps(c)["Telegram"]
    assert app["chain"]["id"] == cid
    assert free["id"] not in [x["id"] for s in app["subs"] if s["chain"] for x in s["items"]]

    # the original stays as it was: no owner, its own port
    assert items[free["id"]]["view"]["owner"] == ""
    assert items[free["id"]]["view"]["port"] == free["view"]["port"]

    # choosing the same chain again: the same copy, no new chain
    r2 = _use(c, tg, free["id"])
    assert r2["cid"] == cid
    assert "Дубль" in r2["status"]
    assert len(_chains(c, tg)) == n + 1


def test_on_own_chain_is_used_as_is(c):
    c.put(f"{M}/chain_clone", json={"enabled": True})
    discord = _apps(c)["Discord"]
    own = discord["chain"]
    assert own and own["owner"] == discord["sys"]
    items = _chains(c, discord["sys"])
    assert items[own["id"]]["copy"] is False
    n = len(items)
    # its own chain chosen again: taken as is, no copy
    r = _use(c, discord["sys"], own["id"])
    assert r["cid"] == own["id"]
    assert len(_chains(c, discord["sys"])) == n


def test_on_two_apps_get_two_copies(c):
    c.put(f"{M}/chain_clone", json={"enabled": True})
    apps = _apps(c)
    tg, steam = apps["Telegram"]["sys"], apps["Steam"]["sys"]
    free = _free_chain(c, tg)
    a = _use(c, tg, free["id"])["cid"]
    b = _use(c, steam, free["id"])["cid"]
    assert a != b and free["id"] not in (a, b)
    items = _chains(c, tg)
    assert items[a]["view"]["port"] != items[b]["view"]["port"]
    assert items[b]["view"]["owner"] == steam


def test_switched_off_again_no_copy(c):
    c.put(f"{M}/chain_clone", json={"enabled": True})
    c.put(f"{M}/chain_clone", json={"enabled": False})
    steam = _apps(c)["Steam"]["sys"]
    free = _free_chain(c, steam)
    n = len(_chains(c, steam))
    assert _use(c, steam, free["id"])["cid"] == free["id"]
    assert len(_chains(c, steam)) == n


def test_service_chain_still_copied_when_off(c):
    tg = _apps(c)["Telegram"]["sys"]
    svc = next((x for x in _chains(c, tg).values() if x["service"]), None)
    if svc is None or svc["problem"]:
        pytest.skip("no usable service chain in the demo")
    assert svc["copy"] is True
    r = _use(c, tg, svc["id"])
    assert r["cid"] != svc["id"]
