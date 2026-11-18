"""Sandbox of the web section of the mod "Приложения" (#/mods/apps): demo settings "apps" / "chains" in memory over
the shared demo nodes (state["nodes"]) and a mocked runtime of the mod (Watcher / TUN, scheduler task, log, traffic,
globe checks). Nothing is started, no file, port, schtasks or UAC is touched. main_ui/mod_apps.py takes this store
when the backend runs in the sandbox (state["mod_apps"], made on first use, again after /sandbox/reset).
"""

from __future__ import annotations

import copy
import time
from typing import Any, Optional

import apps_model
import chains_model as cm

GROUPS = [{"id": "g1", "name": "Европа"}, {"id": "g2", "name": "Резерв"}]
WORKSPACES = [{"id": "ws1", "name": "Работа"}]


def _free(_port: int) -> bool:
    return True                                    # never probes a real socket


def seed(nodes: Optional[list] = None) -> dict:
    """Demo: Приложение1 (auto) - Discord (VLESS Proxy-1, Proxy-2 + WireGuard Proxy-4 + its chain), Telegram
    (VLESS Proxy-2); Приложение2 (no auto) - Steam without proxies. Chains: Discord's own chain, a free chain,
    the service On-Bridge chain of Proxy-8. Favorites: VLESS and WireGuard / AmneziaWG sets."""
    nodes = copy.deepcopy(nodes or [])
    for n in nodes:                                  # the picker's WorkSpace filter needs a membership
        if n.get("sid") in ("Proxy-1", "Proxy-4"):
            n["workspaces"] = ["ws1"]
    apps = apps_model.empty()
    i1 = apps_model.add_instance(apps, "Приложение1")
    i1["id"] = "i1"                                  # stable ids for the e2e
    discord = apps_model.add_app(apps, i1["id"], "Discord.exe")
    apps_model.set_proxies(discord, "vless", ["Proxy-1", "Proxy-2"])
    apps_model.set_proxies(discord, "wireguard", ["Proxy-4"])
    telegram = apps_model.add_app(apps, i1["id"], "Telegram.exe")
    apps_model.set_proxies(telegram, "vless", ["Proxy-2"])
    i2 = apps_model.add_instance(apps, "Приложение2")
    i2["id"] = "i2"
    i2["auto"] = False
    apps_model.add_app(apps, i2["id"], "steam.exe", "Steam")
    apps["watcher"] = True

    chains = cm.empty()
    own = cm.new_chain(chains, [cm.hop("group", f"{discord['sys']}.vless"), cm.hop("proxy", "Proxy-4")],
                       owner=discord["sys"], nodes=nodes, apps_data=apps, app_name=discord["name"])
    cm.allocate_port(chains, own["id"], node_ports=nodes, is_free=_free)
    free = cm.new_chain(chains, [cm.hop("proxy", "Proxy-2"), cm.hop("proxy", "Proxy-5")], name="DE → KZ",
                        nodes=nodes, apps_data=apps)
    cm.allocate_port(chains, free["id"], node_ports=nodes, is_free=_free)
    try:
        svc = cm.make_onbridge_chain(chains, "Proxy-8", nodes)
        cm.allocate_port(chains, svc["id"], node_ports=nodes, is_free=_free)
    except (ValueError, KeyError):
        pass
    cm.new_set(chains, "Быстрые VLESS", "vless", ["Proxy-1", "Proxy-2", "Proxy-3"])
    cm.new_set(chains, "Выходы WG", "wireguard", ["Proxy-4", "Proxy-5"], types=["wireguard", "amneziawg"])
    apps_model.put_chain_first(discord, own["id"])
    cm.refresh(chains, nodes, apps)
    return {"settings": {"apps": apps_model.normalize(apps), "chains": cm.normalize(chains)},
            "nodes_extra": {n["sid"]: {"workspaces": n.get("workspaces") or []} for n in nodes},
            "task": "ok", "log": [], "seq": 0, "status": [], "code_stale": False, "paths": {},
            "chain_ok": {}, "traffic": {}}


# ── the store ──
class SandboxStore:
    """The same interface as main_ui/mod_apps.LiveStore over state["mod_apps"]."""

    live = False

    def __init__(self, state: dict) -> None:
        self.state = state
        if "mod_apps" not in state:
            state["mod_apps"] = seed(state.get("nodes"))
        self.sb = state["mod_apps"]

    # data
    def get(self, key: str, default: Any = None) -> Any:
        return copy.deepcopy(self.sb["settings"].get(key, default))

    def set(self, key: str, value: Any) -> None:
        self.sb["settings"][key] = copy.deepcopy(value)

    def nodes(self) -> list:
        out = []
        for n in self.state.get("nodes") or []:
            d = {k: n.get(k) for k in ("sid", "name", "port", "listen", "running", "transitioning", "proto",
                                       "groups", "reserved", "chain_bridge", "flag", "country", "bridge")}
            d["workspaces"] = (self.sb["nodes_extra"].get(n["sid"]) or {}).get("workspaces") or []
            out.append(d)
        return out

    def after_write(self) -> None:
        pass

    def groups(self) -> list:
        return copy.deepcopy(GROUPS)

    def workspaces(self) -> list:
        return copy.deepcopy(WORKSPACES)

    # runtime of chains (mock): a hop is ok when its proxy runs, a group when one of its proxies runs
    def chain_rt(self, chain: dict, nodes: list, apps: dict) -> dict:
        by = {n["sid"]: n for n in nodes}
        hops = []
        for i, h in enumerate(chain.get("hops") or []):
            if h.get("kind") == "proxy":
                n = by.get(str(h.get("ref") or ""))
                st = ("ok" if n.get("running") else "unknown") if n else "dead"
            else:
                sids = [x for x in _group_sids(apps, str(h.get("ref") or ""))]
                st = "ok" if any((by.get(x) or {}).get("running") for x in sids) else "unknown"
            hops.append({"index": i, "status": st, "ping_ms": 40 + 15 * i if st == "ok" else None})
        forced = self.sb["chain_ok"].get(chain["id"])
        ok = all(h["status"] == "ok" for h in hops) if hops else False
        if forced is not None:
            ok = forced
        return {"state": "up" if ok else "down", "ping_ms": sum(h["ping_ms"] or 0 for h in hops) if ok else None,
                "exit_ip": "203.0.113.200" if ok else None, "hops": hops, "mock": True}

    # runtime of the mod (mock)
    def _log(self, text: str, status: bool = False) -> None:
        self.sb["seq"] += 1
        item = {"seq": self.sb["seq"], "ts": time.strftime("%H:%M:%S"), "text": text,
                "kind": "status" if status else "log"}
        self.sb["log"].append(item)
        del self.sb["log"][:-400]
        if status:
            self.sb["status"].append(item)
            del self.sb["status"][:-20]

    def note(self, text: str) -> None:
        """A status line of an action (the window's status line): into the log of the section."""
        if text:
            self._log(text, status=True)

    def runtime(self) -> dict:
        apps = apps_model.load(self.get)
        chains = cm.load(self.get)
        nodes = [n for n in self.nodes() if not n.get("reserved")]
        on = bool(apps.get("watcher"))
        snap = {"result": "off", "watcher": on, "tun": "stopped", "msg": "", "error": "", "apps": [], "host": True,
                "retry_in": 0}
        if on:
            rules = apps_model.rules(apps, nodes, chains=chains)
            if not rules:
                snap.update(result="empty")
            elif self.sb["task"] == "busy":
                snap.update(result="paused")
            else:
                snap.update(result="kept", tun="running", apps=[r.label for r in rules])
        return {"available": True, "mock": True, "watcher": on, "snapshot": snap, "task": self.sb["task"],
                "host": True, "code_stale": bool(self.sb["code_stale"]), "status": list(self.sb["status"][-5:]),
                "log_seq": self.sb["seq"]}

    def log_lines(self, after: int = 0) -> list:
        return [x for x in self.sb["log"] if x["seq"] > after]

    def task(self, do: str) -> dict:
        if do == "install":
            self.sb["task"] = "ok"
            self._log("Задача планировщика установлена", status=True)
        else:
            self.sb["task"] = "missing"
            self._log("Задача планировщика удалена", status=True)
        return {"started": True, "mock": True}

    def traffic(self, sys_name: str, apps: dict, chains: dict, nodes: list) -> dict:
        _, app = apps_model.find_app(apps, sys_name)
        if app is None:
            raise KeyError(sys_name)
        ports_of = apps_model.node_ports(nodes)
        chain_port = apps_model.chain_ports(chains)
        ports: list = []
        for sub in app["subs"]:
            known = chain_port if sub["proto"] == apps_model.CHAIN else ports_of
            for sid in sub["proxies"]:
                if sid in known and known[sid] not in ports:
                    ports.append(known[sid])
        title = f"Трафик: {app['name']}"
        if not ports:
            return {"title": title, "ports": [], "tcp": 0, "udp": 0, "other": 0, "recent": [],
                    "text": "Прокси приложения сейчас не известны vless2socks - отчёт недоступен."}
        recent = [f"12:00:0{i} [TCP] {app['exe']} -> 203.0.113.{50 + i}:443" for i in range(3)]
        return {"title": title, "ports": ports, "tcp": 3, "udp": 1, "other": 0, "recent": recent,
                "text": "TCP: 3, UDP: 1\nМимо прокси (не должно быть): 0\n\n" + "\n".join(recent)}

    def update(self) -> dict:
        self._log("Обновляю мод - окно откроется заново (песочница: ничего не перезапускается)", status=True)
        self.sb["code_stale"] = False
        return {"started": True, "mock": True}

    def probe(self, port: int, nodes: list, chains: dict) -> bool:
        if any(n.get("port") == port and n.get("running") for n in nodes):
            return True
        c = next((c for c in chains.get("chains") or [] if c.get("port") == port), None)
        return bool(c) and bool(self.chain_rt(c, nodes, apps_model.load(self.get))["state"] == "up")

    def chain_check(self, cid: str, index: int, chain: dict, nodes: list) -> bool:
        rt = self.chain_rt(chain, nodes, apps_model.load(self.get))
        hops = rt["hops"]
        return 0 <= index < len(hops) and hops[index]["status"] == "ok"

    def path_of(self, sys_name: str, exe: str, stored: str) -> dict:
        p = stored or self.sb["paths"].get(sys_name) or ""
        if not p and exe.lower() in ("discord.exe", "telegram.exe"):
            p = f"C:\\Users\\Demo\\AppData\\Local\\{exe[:-4]}\\{exe}"
        return {"path": p or None, "found": bool(p), "source": "песочница" if p else None}

    def reveal(self, path: str) -> dict:
        return {"ok": False, "mock": True, "note": "песочница: проводник не открывается"}

    def sandbox_set(self, body: dict) -> dict:
        for k in ("task", "code_stale"):
            if k in body:
                self.sb[k] = body[k]
        if isinstance(body.get("chain_ok"), dict):
            self.sb["chain_ok"].update(body["chain_ok"])
        if isinstance(body.get("log"), str):
            self._log(body["log"])
        return {"ok": True}


def _group_sids(apps: dict, ref: str) -> list:
    app_sys, _, proto = ref.rpartition(".")
    _, app = apps_model.find_app(apps, app_sys)
    for sub in (app or {}).get("subs") or []:
        if sub.get("proto") == proto:
            return list(sub.get("proxies") or [])
    return []
