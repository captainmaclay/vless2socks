"""Parity of the main window web UI: host_web ops <-> sandbox @sb_op <-> main_ui routers, the shell, SSE fan-out.

    webui_proto\\.venv\\Scripts\\python.exe -m pytest webui_proto\\backend\\test_parity.py -q

1. Every host op (host_web.ops(), read in a subprocess from the repo root: the backend stubs settings_manager) has
   a sandbox @sb_op of the same name and back (KNOWN_SANDBOX_ONLY - the mock controls); danger flags match what the
   routers send (a danger op called without danger=True would always get 403 live).
2. Every main_ui router refers only to ops that exist (static: the literal names of ctx.call / ctx.try_call).
3. Every GET /api/main/** of the tab routers (walked per module: include_router of this FastAPI keeps the routes
   inside _IncludedRouter, not in app.routes) answers < 400 in the sandbox.
4. Shell: /api/main/meta lists all 9 tabs; host errors -> HTTP (403 token, 404, 409, 422, 501, 503) with {detail, code};
   danger endpoints refuse without the confirmation before any host call.
5. SSE /api/main/events: two clients at once get the same ctx.emit event and the same poller event (regression:
   per-stream poller loops handed every change to one stream only; now one _poll_loop thread broadcasts).
"""

from __future__ import annotations

import ast
import importlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PROTO = HERE.parent
REPO = PROTO.parent
MAIN_UI = HERE / "main_ui"
sys.path.insert(0, str(HERE))

TABS9 = ("nodes", "app", "overview", "proxies", "mods", "settings", "backup", "wsl", "update")
# web sections of mods (talk to the mod's own control port, not host_web ops - no parity with host_web.TABS)
MOD_TABS = ("mod_profiles", "mod_apps")
# mock controls of the sandbox (e2e / demo): no host counterpart on purpose, live -> 409 in the routers
KNOWN_SANDBOX_ONLY = {"backup.sandbox", "mods.sandbox_set", "update.sandbox", "wsl.sandbox"}
# host ops no router calls (yet): documented here so a new unused op is a conscious decision
KNOWN_UNROUTED = {"app.ping"}                     # ctx.IpcHost.up() sends it raw (host liveness)
# the main node + the system TUN (build/system_tun_brief.md): these host ops belong to the chains API of server.py
# (/api/settings/system_tun*), not to a tab of main_ui: server.py calls direct_* through the IPC and has its own sandbox
# (the imitated probe); get / set / bypass are served by server.py locally and stay on the host for other clients
SERVER_ROUTED = {"settings.system_tun_get", "settings.system_tun_set", "settings.system_tun_bypass",
                 "settings.system_tun_retry",
                 "settings.system_tun_direct_refresh", "settings.system_tun_direct_add",
                 "settings.system_tun_direct_remove"}


# ───────────────────────────── helpers ─────────────────────────────
@pytest.fixture(scope="module")
def host_ops() -> dict:
    """{op: {danger, tk}} of host_web (subprocess: a clean interpreter with the repo root on sys.path)."""
    code = ("import sys, json; sys.path.insert(0, r'%s'); import host_web; host_web.ops(); "
            "print(json.dumps({k: {'danger': v['danger'], 'tk': v['tk']} for k, v in host_web._OPS.items()}))") % REPO
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=str(REPO), capture_output=True, text=True,
                       encoding="utf-8", timeout=120, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def sb_ops() -> set:
    from main_ui import sandbox
    sandbox.seed_all()                                   # imports every sandbox/<tab>.py -> OPS filled
    return set(sandbox.OPS)


def _router_calls() -> list:
    """[(file, op, danger, lineno)] for every ctx.call / ctx.try_call in main_ui/*.py; non-literal names -> op None."""
    out = []
    for f in sorted(MAIN_UI.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("call", "try_call")
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "ctx"):
                name = n.args[0].value if n.args and isinstance(n.args[0], ast.Constant) else None
                danger = any(k.arg == "danger" and isinstance(k.value, ast.Constant) and k.value.value is True
                             for k in n.keywords)
                out.append((f.name, name, danger, n.lineno))
    return out


def _tab_routes():
    from fastapi.routing import APIRoute
    for tab in TABS9:
        m = importlib.import_module(f"main_ui.{tab}")
        for r in m.router.routes:
            if isinstance(r, APIRoute):
                yield tab, r


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ["PROTO_DATA_DIR"] = str(tmp_path_factory.mktemp("parity_sandbox"))
    import server
    server = importlib.reload(server)
    server.configure("sandbox")
    from fastapi.testclient import TestClient
    from main_ui import ctx
    ctx.set_host(None)
    with TestClient(server.app) as c:
        assert c.post("/api/main/sandbox/reset").status_code == 200
        yield c
    ctx.set_host(None)


# ───────────────────────────── 1-2: ops parity ─────────────────────────────
def test_every_host_op_has_a_sandbox_op_and_back(host_ops, sb_ops):
    host = set(host_ops)
    assert len(host) > 50
    assert sorted(host - sb_ops - SERVER_ROUTED) == [], "host_web ops without a sandbox @sb_op"
    assert SERVER_ROUTED <= host, "stale exceptions in SERVER_ROUTED"
    server_src = (HERE / "server.py").read_text(encoding="utf-8")
    for name in sorted(n for n in SERVER_ROUTED if "_direct_" in n):
        assert f'"{name}"' in server_src, f"server.py does not call {name}"
    assert sorted(sb_ops - host - KNOWN_SANDBOX_ONLY) == [], "sandbox ops the host does not have"
    assert KNOWN_SANDBOX_ONLY <= sb_ops, "stale exceptions in KNOWN_SANDBOX_ONLY"
    assert not (KNOWN_SANDBOX_ONLY & host), "an exception op now exists on the host - drop it from the list"


def test_op_names_are_tab_prefixed(host_ops, sb_ops):
    for name in set(host_ops) | sb_ops:
        assert re.fullmatch(r"[a-z_]+\.[a-z_0-9]+", name), name


def test_routers_refer_only_to_existing_ops(host_ops, sb_ops):
    calls = _router_calls()
    assert len(calls) > 80
    dyn = [(f, ln) for f, op, _, ln in calls if op is None]
    assert dyn == [], f"ctx.call with a non-literal op name (cannot be checked): {dyn}"
    missing = sorted({(f, op) for f, op, _, _ in calls if op not in sb_ops or (op not in host_ops and op not in KNOWN_SANDBOX_ONLY)})
    assert missing == [], f"routers call ops that do not exist: {missing}"


def test_sandbox_only_ops_are_routed_only_by_sandbox_endpoints():
    src = {f.name: f.read_text(encoding="utf-8") for f in MAIN_UI.glob("*.py")}
    for f, op, _, ln in _router_calls():
        if op in KNOWN_SANDBOX_ONLY:
            body = "\n".join(src[f].splitlines()[max(0, ln - 6):ln])
            assert "ctx.live()" in body, f"{f}:{ln} {op} must refuse live (409) before the call"


def test_danger_flags_match_the_routers(host_ops):
    danger_ops = {k for k, v in host_ops.items() if v["danger"]}
    assert {"app.exit", "backup.restore", "backup.wipe", "update.start"} <= danger_ops
    calls = _router_calls()
    for f, op, danger, ln in calls:
        if op in danger_ops:
            assert danger, f"{f}:{ln} calls danger op {op} without danger=True (live -> always 403)"
        elif op in host_ops:
            assert not danger, f"{f}:{ln} sends a token to the non-danger op {op}"
    routed = {op for _, op, _, _ in calls}
    assert sorted(set(host_ops) - routed - KNOWN_UNROUTED - SERVER_ROUTED) == [], "host ops no router calls"


# ───────────────────────────── 3-4: endpoints, shell ─────────────────────────────
def test_meta_lists_all_nine_tabs(client):
    import main_ui
    from main_ui import sandbox
    meta = client.get("/api/main/meta").json()
    assert meta["sandbox"] is True and meta["mode"] == "sandbox" and meta["host_up"] is True
    assert meta["tabs"] == list(TABS9) + [t for t in MOD_TABS if t in meta["tabs"]]
    assert tuple(main_ui.TABS) == TABS9 + MOD_TABS and TABS9 == tuple(sandbox.TABS)
    r = subprocess.run([sys.executable, "-X", "utf8", "-c",
                        "import sys; sys.path.insert(0, r'%s'); import host_web; print(','.join(host_web.TABS))" % REPO],
                       cwd=str(REPO), capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == ",".join(TABS9)


def _first_id(d, *keys):
    for k in keys:
        v = d.get(k) if isinstance(d, dict) else None
        if isinstance(v, list) and v:
            x = v[0]
            return str(x.get("sid") or x.get("id")) if isinstance(x, dict) else str(x)
    return None


# GET endpoints of a resource the sandbox seed does not have: made by a POST to the same path first
PREPARE = {"/proxies/{sid}/onbridge": {"on": True}}


def test_every_get_endpoint_answers_in_the_sandbox(client):
    """Path parameters take sandbox ids; a node-specific endpoint (e.g. /proxies/{sid}/onbridge needs a node with an
    On-Bridge chain) passes when it answers for at least one demo node."""
    sids = [str(n["sid"]) for n in client.get("/api/main/nodes").json()["nodes"]]
    gid = _first_id(client.get("/api/main/groups").json(), "groups", "items")
    mods = [m["id"] for m in client.get("/api/main/mods").json()["mods"]]
    assert sids and gid and mods
    seen, bad = [], []
    for tab, r in _tab_routes():
        if "GET" not in r.methods or r.path == "/events":
            continue
        variants = [{"sid": s, "gid": gid, "mod_id": m} for s in sids for m in mods[:1]] if "{sid}" in r.path             else [{"sid": sids[0], "gid": gid, "mod_id": m} for m in mods]
        last = None
        for params in variants:
            path = "/api/main" + re.sub(r"\{(\w+)(:[^}]*)?\}", lambda m: params[m.group(1)], r.path)
            last = (path, client.get(path))
            if last[1].status_code < 400:
                break
        if last[1].status_code == 404 and r.path in PREPARE:      # the resource is made first (seed has none)
            for params in variants:
                path = "/api/main" + re.sub(r"\{(\w+)(:[^}]*)?\}", lambda m: params[m.group(1)], r.path)
                if client.post(path, json=PREPARE[r.path]).status_code < 400:
                    last = (path, client.get(path))
                    break
        seen.append(last[0])
        if last[1].status_code >= 400:
            bad.append((tab, r.path, last[1].status_code, last[1].text[:200]))
    assert len(seen) > 40
    assert bad == []
    client.post("/api/main/sandbox/reset")
    for p in ("/api/main/meta",):
        assert client.get(p).status_code == 200


def test_every_tab_router_route_is_reachable_from_the_app(client):
    """Each tab route (walked per module) is served by the app: an unknown method gives 405, never 404."""
    for tab, r in _tab_routes():
        if r.path == "/events":
            continue
        path = "/api/main" + re.sub(r"\{(\w+)(:[^}]*)?\}", "x", r.path)
        res = client.request("TRACE", path)
        assert res.status_code != 404 or res.json().get("detail") != "Not Found", (tab, r.path)


class _FakeHost:
    mode = "fake"

    def __init__(self, err=None):
        self.err = err
        self.calls: list = []

    def call(self, op, args, danger=False):
        self.calls.append((op, dict(args), danger))
        if self.err:
            from main_ui.ctx import HostError
            raise HostError(*self.err)
        return {"ok": True, "op": op}

    def up(self):
        return self.err is None or self.err[1] != "host_down"


@pytest.mark.parametrize("code,status", [("token", 403), ("not_found", 404), ("busy", 409), ("bad_args", 422),
                                         ("unknown_op", 501), ("host_down", 503), ("", 409)])
def test_host_errors_map_to_http(client, code, status):
    from main_ui import ctx
    ctx.set_host(_FakeHost(("текст отказа", code)))
    try:
        for method, path, body in (("get", "/api/main/backup", None), ("get", "/api/main/mods", None),
                                   ("get", "/api/main/options", None), ("post", "/api/main/update/check", None),
                                   ("get", "/api/main/wsl/log", None), ("get", "/api/main/app/state", None)):
            res = client.request(method.upper(), path, json=body)
            assert res.status_code == status, (path, res.status_code)
            d = res.json()["detail"]
            if code:
                assert d == {"detail": "текст отказа", "code": code}, path
            else:
                assert d == "текст отказа"
    finally:
        ctx.set_host(None)


def test_profiles_window_endpoint(client):
    """POST /api/main/mods/profiles/window (15.11.2026, the Пульт профилей in its own window): sandbox - a mock,
    nothing opens; with a host - the op mods.window {id: profiles}, no danger flag."""
    from main_ui import ctx
    d = client.post("/api/main/mods/profiles/window").json()
    assert d["started"] is True and d["mock"] is True
    fake = _FakeHost()
    ctx.set_host(fake)
    try:
        assert client.post("/api/main/mods/profiles/window", json={}).status_code == 200
        assert fake.calls == [("mods.window", {"id": "profiles"}, False)]
    finally:
        ctx.set_host(None)


DANGER_ENDPOINTS = [
    ("post", "/api/main/app/exit", {"confirm": True}, "app.exit"),
    ("post", "/api/main/tray/action", {"id": "exit", "confirm": True}, "app.exit"),
    ("post", "/api/main/backup/restore", {"path": "C:\\x.hbak"}, "backup.restore"),
    ("post", "/api/main/backup/restore_upload", {"filename": "a.hbak", "data_b64": "SEJBSwE="}, "backup.restore"),
    ("post", "/api/main/backup/wipe", {"confirm": "DELETE"}, "backup.wipe"),
    ("post", "/api/main/update/start", {"confirm": True}, "update.start"),
]


@pytest.mark.parametrize("method,path,body,op", DANGER_ENDPOINTS)
def test_danger_endpoints_send_the_token_flag(client, method, path, body, op):
    from main_ui import ctx
    fake = _FakeHost()
    ctx.set_host(fake)
    try:
        res = client.request(method.upper(), path, json=body)
        assert res.status_code == 200, res.text
        assert [(c[0], c[2]) for c in fake.calls if c[0] == op] == [(op, True)]
    finally:
        ctx.set_host(None)


@pytest.mark.parametrize("path,body", [
    ("/api/main/app/exit", {}), ("/api/main/app/exit", {"confirm": "yes"}), ("/api/main/tray/action", {"id": "exit"}),
    ("/api/main/backup/wipe", {}), ("/api/main/backup/wipe", {"confirm": "delete"}), ("/api/main/backup/restore", {}),
    ("/api/main/update/start", {}), ("/api/main/update/start", {"confirm": 1}),
    ("/api/main/options/onbridge/migrate", {}), ("/api/main/wsl/remove", {"full_clean": True}),
])
def test_danger_endpoints_refuse_without_confirmation_before_the_host(client, path, body):
    from main_ui import ctx
    fake = _FakeHost()
    ctx.set_host(fake)
    try:
        res = client.post(path, json=body)
        assert res.status_code == 422, (path, res.status_code)
        assert fake.calls == [], f"{path} reached the host without a confirmation"
    finally:
        ctx.set_host(None)


def test_ipc_host_token_and_replies(monkeypatch):
    from main_ui import ctx
    sent: list = []
    replies = iter(['{"ok":true,"x":1}', '{"ok":false,"error":"нужно подтверждение (token)","code":"token"}',
                    "UNKNOWN", ""])
    h = ctx.IpcHost(send=lambda line: (sent.append(json.loads(line[4:])), next(replies))[1])
    monkeypatch.setattr(ctx.IpcHost, "_token", lambda self: "T0K")
    assert h.call("backup.get", {})["x"] == 1
    assert "token" not in sent[-1]
    with pytest.raises(ctx.HostError) as e:
        h.call("backup.wipe", {"confirm": "DELETE"}, danger=True)
    assert sent[-1]["token"] == "T0K" and ctx.to_http(e.value).status_code == 403
    with pytest.raises(ctx.HostError) as e:
        h.call("mods.list", {})
    assert e.value.code == "unknown_op" and ctx.to_http(e.value).status_code == 501
    with pytest.raises(ctx.HostError) as e:
        h.call("mods.list", {})
    assert e.value.code == "host_down" and ctx.to_http(e.value).status_code == 503


def test_backup_password_never_comes_back(client):
    from main_ui import ctx
    ctx.set_host(None)
    client.post("/api/main/sandbox/reset")
    assert client.put("/api/main/backup/password", json={"password": "Pw-parity-42"}).status_code == 200
    for path in ("/api/main/backup", "/api/main/backup/list", "/api/main/options", "/api/main/app/state",
                 "/api/main/tray", "/api/main/app/log?limit=500"):
        assert "Pw-parity-42" not in client.get(path).text, path
    ex = client.post("/api/main/backup/export", json={})
    assert ex.status_code == 200 and "Pw-parity-42" not in ex.text
    client.post("/api/main/sandbox/reset")


# ───────────────────────────── 5: SSE fan-out ─────────────────────────────
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """The real server (uvicorn) in the sandbox mode on a free port - SSE needs real streaming."""
    port = _free_port()
    env = dict(os.environ, PROTO_DATA_DIR=str(tmp_path_factory.mktemp("parity_sse")), PYTHONIOENCODING="utf-8",
               NO_PROXY="*", no_proxy="*")
    env.pop("WEBUI_DIST", None)
    p = subprocess.Popen([sys.executable, str(HERE / "app_window.py"), "--mode", "sandbox", "--server-only",
                          "--port", str(port)], cwd=str(PROTO), env=env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    import httpx
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(240):
            try:
                if httpx.get(base + "/api/main/meta", timeout=1, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if p.poll() is not None:
                pytest.fail("server exited")
            time.sleep(0.25)
        else:
            pytest.fail("server did not start")
        yield base
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()


class _SseClient(threading.Thread):
    def __init__(self, base: str):
        super().__init__(daemon=True)
        self.base, self.events, self.ready, self.stop = base, [], threading.Event(), threading.Event()

    def run(self):
        import httpx
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(5, read=None)) as c:
            with c.stream("GET", self.base + "/api/main/events") as r:
                name = None
                for line in r.iter_lines():
                    if self.stop.is_set():
                        return
                    if line.startswith("event:"):
                        name = line[6:].strip()
                    elif line.startswith("data:") and name:
                        self.events.append((name, json.loads(line[5:].strip())))
                        if name == "host":
                            self.ready.set()
                        name = None

    def wait_for(self, pred, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            for e in list(self.events):
                if pred(e):
                    return e
            time.sleep(0.05)
        return None


def test_sse_two_clients_get_the_same_events(live_server):
    import httpx
    hc = httpx.Client(trust_env=False, timeout=10)
    hc.post(live_server + "/api/main/sandbox/reset")
    a, b = _SseClient(live_server), _SseClient(live_server)
    a.start()
    b.start()
    try:
        assert a.ready.wait(10) and b.ready.wait(10), "no initial host event"
        time.sleep(1.5)                                   # pollers took their first look (they emit only changes)
        # ctx.emit straight from a router
        r = hc.post(live_server + "/api/main/mods/chains/show", json={"focus": "parity-cid"}).json()
        assert r["shells"] >= 2
        nav = lambda e: e[0] == "navigate" and e[1] == {"tab": "mods", "sub": ["chains", "parity-cid"]}
        assert a.wait_for(nav) and b.wait_for(nav)
        ex = hc.post(live_server + "/api/main/backup/export", json={}).json()
        exp = lambda e: e[0] == "backup" and e[1].get("event") == "exported" and e[1].get("path") == ex["path"]
        assert a.wait_for(exp) and b.wait_for(exp)
        # a poller change (update.state): one poll, broadcast to both - not handed to one stream
        assert hc.post(live_server + "/api/main/update/check").json()["started"] is True
        upd = lambda e: e[0] == "update" and e[1].get("phase") == "available"
        assert a.wait_for(upd, 12) and b.wait_for(upd, 12), "a poller event reached only one stream"
        # the host log poller too (RestartServices writes lines)
        hc.post(live_server + "/api/main/app/services/restart", json={"only": "wsl"})
        log = lambda e: e[0] == "log" and any("[RestartServices]" in ln["text"] for ln in e[1]["lines"])
        assert a.wait_for(log) and b.wait_for(log)
        hc.post(live_server + "/api/main/app/services/restart", json={})   # may be busy: either way fine
    finally:
        a.stop.set()
        b.stop.set()
        hc.post(live_server + "/api/main/sandbox/reset")
        hc.close()


def test_sse_late_client_still_gets_events(live_server):
    """A stream opened after another one closed: the single poller loop restarts and serves it."""
    import httpx
    hc = httpx.Client(trust_env=False, timeout=10)
    c = _SseClient(live_server)
    c.start()
    try:
        assert c.ready.wait(10)
        time.sleep(1.2)
        hc.post(live_server + "/api/main/mods/chains/show", json={"focus": "late"})
        assert c.wait_for(lambda e: e[0] == "navigate" and e[1]["sub"] == ["chains", "late"])
    finally:
        c.stop.set()
        hc.close()
