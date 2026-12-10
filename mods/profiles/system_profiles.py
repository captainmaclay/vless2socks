"""SystemProfile: a Vendor C instance (CLI in Windows + Claude Desktop GUI in WSL + its Chrome) as a
vless2socks entity. Spec: SYSTEM_PROFILE_SPEC.md.

A SystemProfile has a service number ``id`` (given once, never changed or reused: it names
``~/.claude-<id>``, ``claude-gui-<id>``, ``google-chrome-profile-<id>``, ``Cli-Profile-<id>``) and a
logical number ``logical`` (GUI order and the ``{L}`` prefix of shortcut names, unique, swapped on
conflict). It is pinned to one node with the System_Proxy flag by that node's port - the port is the
source of truth about a node, and a pinned node cannot change its port. A SystemProfile listens on no
port and runs no process: CLI and GUI go straight to the pinned node's port.

Stored in ``system_profiles.json`` next to ``instances.json``. This module only reads, checks and
writes that data; the GUI owns the file while it runs (external tools go through IPC).
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from vless2socks.paths import APP_DIR

MOD_DIR = Path(__file__).resolve().parent
STORE_FILE = APP_DIR / "system_profiles.json"
VERSION = 1


def _asset(primary: Path, fallback: Path) -> Path:
    """Prefer host APP_DIR asset (e.g. new_claude/prompts/*), falling back to the mod's bundled copy."""
    return primary if primary.exists() else (fallback if fallback.exists() else primary)

_AGY_HOME_RE = re.compile(r"^\.agy-\d+$", re.I)


def real_user_home() -> Path:
    """Real user home (~), even when running inside agy where USERPROFILE=HOME=<real_home>/.agy-N."""
    raw = os.environ.get("USERPROFILE") or os.environ.get("HOME") or os.path.expanduser("~")
    p = Path(os.path.expandvars(raw))
    return p.parent if _AGY_HOME_RE.match(p.name) else p


USER_HOME = real_user_home()

# Where add_vendor_c_*_instance.py put shortcuts: Desktop, C:\MyFiles\Proxy\ink, <project>\proxys\ink
SHORTCUT_DIRS = (
    USER_HOME / "Desktop",
    Path(r"C:\MyFiles\Proxy\ink"),
    APP_DIR / "proxys" / "ink",
)
SHORTCUT_RE = re.compile(r"^(\d+)_(CLI|GUI|WSL_CLI)\.lnk$")      # {L}_CLI / {L}_GUI / {L}_WSL_CLI
# settings.json flag (so it is in backups and restores): new set shortcuts also go to the Desktop (the first of
# SHORTCUT_DIRS). Off: only the ink folders; shortcuts already on the Desktop are left as they are.
DESKTOP_SHORTCUTS_KEY = "vendor_desktop_shortcuts"


def desktop_shortcuts_enabled() -> bool:
    import settings_manager                      # lazy: installers import this module before settings exist
    return bool(settings_manager.get_setting(DESKTOP_SHORTCUTS_KEY, True))


def create_shortcut_dirs() -> list[Path]:
    """Folders a Vendor C set installer creates its shortcuts in: SHORTCUT_DIRS, without the Desktop when the
    "Create Vendor instance shortcuts on the Desktop" option is off. Search / rename still look in all of them."""
    desktop_on = desktop_shortcuts_enabled()
    return [Path(d) for i, d in enumerate(SHORTCUT_DIRS) if i > 0 or desktop_on]
# Windows side of an installed Vendor C set (add_vendor_c_cli_instance.py / add_vendor_c_gui_instance.py)
CLI_BAT_DIR = Path(r"C:\MyFiles\Proxy")
GUI_VBS_DIR = Path(r"C:\MyFiles\herdrCenter")
# root of the Windows CLI work folders Cli-Profile-N (09.11.2026: was %USERPROFILE%\Downloads); tests replace it
CLI_WORKDIR_ROOT = Path(r"C:\Vendor-C-Profiles")
# Change of the pinned SystemProxy: done by an agent only (SYSTEM_PROFILE_REPIN_SPEC.md), the GUI gives the prompt
REPIN_SPEC = APP_DIR / "SYSTEM_PROFILE_REPIN_SPEC.md"
REPIN_TEMPLATE = _asset(APP_DIR / "new_claude" / "prompts" / "system_profile_repin_prompt.md",
                        MOD_DIR / "prompts" / "system_profile_repin_prompt.md")
REPIN_TEMPLATE_CUT = "---8<---"
# Installing the Vendor C set: also by an agent only (new_claude/howToCreate.md 5-7), the same window gives a 2nd prompt
INSTALL_GUIDE = APP_DIR / "new_claude" / "howToCreate.md"
INSTALL_TEMPLATE = _asset(APP_DIR / "new_claude" / "prompts" / "system_profile_install_prompt.md",
                          MOD_DIR / "prompts" / "system_profile_install_prompt.md")
ENV_INSTALL_TEMPLATE = _asset(APP_DIR / "new_claude" / "prompts" / "system_profile_env_install_prompt.md",
                              MOD_DIR / "prompts" / "system_profile_env_install_prompt.md")
ENV_COMPONENTS: tuple[str, ...] = ("claude_win", "claude_gui_wsl", "claude_cli_wsl", "agy", "chrome")
ENV_COMPONENT_LABELS: dict[str, str] = {
    "claude_win": "Claude-Win",
    "claude_gui_wsl": "Claude-Gui-wsl",
    "claude_cli_wsl": "Claude-Cli-wsl",
    "agy": "agy",
    "chrome": "Chrome",
}
TARGET_PLACEHOLDER = "<<ВЫБЕРИТЕ SystemProxy кнопкой \"Выбрать прокси\">>"


class SystemProfileError(ValueError):
    """A rejected operation; ``code`` picks the GUI text, ``detail`` names what is involved."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# ── service name of a profile (SPEC 21; moved here from the host's service_names.py, MODS_STAGE4_PLAN.md 5.B) ──

PROFILE_PREFIX = "Profile-"


def profile_sid(profile: dict[str, Any]) -> str:
    """The permanent service name of a profile: Profile-<id>."""
    return f"{PROFILE_PREFIX}{int(profile['id'])}"


def port_of_profile(pid: int, data: Optional[dict[str, Any]] = None) -> int:
    """The port SystemProfile pid is pinned to - read now, never cached (I1). Moved here from the host's
    chrome_launch.py: a profile that is not pinned raises chrome_launch.ChromeLaunchError (as before), a missing
    profile SystemProfileError."""
    profile = get(data if data is not None else load(), int(pid))
    port = profile.get("pinned_port")
    if port is None:
        try:
            from chrome_launch import ChromeLaunchError      # lazy: no import cycle with the host library
        except ImportError:                                  # pragma: no cover - host library always present
            ChromeLaunchError = RuntimeError
        raise ChromeLaunchError(f"Profile-{pid} не закреплён ни за каким SystemProxy")
    return int(port)


# ── storage ───────────────────────────────────────────────────

def empty() -> dict[str, Any]:
    return {"version": VERSION, "next_id": 1, "profiles": [], "retired": []}


def load(path: Optional[Path] = None) -> dict[str, Any]:
    """The stored data; a missing file is an empty store, a broken one is an error (never silently reset)."""
    path = Path(path or STORE_FILE)
    if not path.exists():
        return empty()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), list):
        raise SystemProfileError("bad_store", str(path))
    data.setdefault("version", VERSION)
    data.setdefault("next_id", max((p["id"] for p in data["profiles"]), default=0) + 1)
    data.setdefault("retired", [])
    return data


# ── numbers of deleted profiles: locked until their tails are gone (SYSTEM_PROFILE_SPEC.md 23) ──

RETIRED_STATES = ("cleaning", "busy", "stuck")


def locked_ids(data: dict[str, Any]) -> set[int]:
    """Numbers of deleted SystemProfiles whose tails are not confirmed gone: never given out."""
    return {int(r["id"]) for r in data.get("retired") or []}


def free_id(data: dict[str, Any]) -> int:
    """The smallest number not used by a SystemProfile and not locked by tails of a deleted one."""
    taken = {int(p["id"]) for p in data["profiles"]} | locked_ids(data)
    n = 1
    while n in taken:
        n += 1
    return n


def retired_entry(data: dict[str, Any], pid: int) -> Optional[dict[str, Any]]:
    return next((r for r in data.get("retired") or [] if int(r["id"]) == int(pid)), None)


def lock_id(data: dict[str, Any], pid: int, state: str, tails: Optional[list] = None, backup: str = "") -> dict[str, Any]:
    """Lock number N (a deleted profile, or tails found on disk before N was given out)."""
    if state not in RETIRED_STATES:
        raise SystemProfileError("bad_state", state)
    r = retired_entry(data, pid)
    if r is None:
        r = {"id": int(pid), "deleted_at": int(time.time())}
        data.setdefault("retired", []).append(r)
    r.update(state=state, tails=list(tails or []), checked_at=int(time.time()))
    if backup:
        r["backup"] = backup
    return r


def tails_result(data: dict[str, Any], pid: int, result: dict[str, Any]) -> bool:
    """Apply a profile_tails.run result: clean -> the number is free again (True), else it stays locked."""
    r = retired_entry(data, pid)
    if result["state"] == "clean":
        if r is not None:
            data["retired"].remove(r)
        return True
    lock_id(data, pid, result["state"], result["tails"], result.get("backup", ""))
    return False


def save(data: dict[str, Any], path: Optional[Path] = None) -> None:
    """Atomic write: a temporary file next to the target, then replace."""
    path = Path(path or STORE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ── nodes (instances.json entries) ────────────────────────────

def node_port(cfg: dict[str, Any]) -> Optional[int]:
    try:
        return int(str(cfg.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return None


def is_system_proxy(cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("system_proxy") or cfg.get("System_Proxy"))


def find_node(nodes: Iterable[dict[str, Any]], port: int) -> dict[str, Any]:
    """The one node listening on ``port``."""
    found = [n for n in nodes if node_port(n) == int(port)]
    if not found:
        raise SystemProfileError("node_not_found", str(port))
    if len(found) > 1:
        raise SystemProfileError("node_ambiguous", str(port))
    return found[0]


# ── profiles ──────────────────────────────────────────────────

def get(data: dict[str, Any], pid: int) -> dict[str, Any]:
    for p in data["profiles"]:
        if p["id"] == int(pid):
            return p
    raise SystemProfileError("no_profile", str(pid))


def ordered(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Profiles by logical number (the default order)."""
    return sorted(data["profiles"], key=lambda p: (p["logical"], p["id"]))


def display_ordered(data: dict[str, Any], default: bool) -> list[dict[str, Any]]:
    """Profiles in the order the cards are shown (SPEC 22): by {L} when "sort by default" is on, else by the
    user's drag positions ("dnd_pos"); never-dragged profiles by {L}."""
    import ordering
    return sorted(data["profiles"], key=lambda p: ordering.sort_key(p.get("dnd_pos"), p["logical"], default, p["id"]))


def set_positions(data: dict[str, Any], positions: dict[int, float]) -> None:
    """Drag-and-drop order of the profile cards: {id: position} (SPEC 22)."""
    for pid, pos in positions.items():
        get(data, pid)["dnd_pos"] = float(pos)


def link_node_sids(data: dict[str, Any], nodes: Iterable[dict[str, Any]]) -> bool:
    """Pins made before service names (SPEC 21): record the sid of the node now on the pinned port.
    Returns True when something was filled in."""
    nodes = list(nodes)
    changed = False
    for p in data["profiles"]:
        if p.get("pinned_port") is None or p.get("pinned_sid"):
            continue
        try:
            sid = str(find_node(nodes, p["pinned_port"]).get("sid") or "")
        except SystemProfileError:
            continue
        if sid:
            p["pinned_sid"] = sid
            changed = True
    return changed


def sid_mismatch(profile: dict[str, Any], node: dict[str, Any]) -> str:
    """'' when the node on the pinned port is the one the profile was pinned to (by service name),
    else a reason. Profiles without a recorded sid are not checked."""
    want = str(profile.get("pinned_sid") or "")
    have = str(node.get("sid") or "")
    if want and have != want:
        return f"на :{profile.get('pinned_port')} теперь {have or 'узел без служебного названия'}, а закреплён {want}"
    return ""


def profile_for_port(data: dict[str, Any], port: int) -> Optional[dict[str, Any]]:
    for p in data["profiles"]:
        if p.get("pinned_port") == int(port):
            return p
    return None


def wslcli_bat(pid: int) -> Path:
    """Windows launcher of WSL CLI Claude N (IP check + console with wsl.exe claude-cli-N), SPEC 18."""
    return CLI_BAT_DIR / f"Vendor_C_WslCli_{int(pid)}.bat"


def installed_wslcli(p: dict[str, Any]) -> bool:
    """WSL CLI Claude N present on the Windows side (its launcher bat). Cheap file check."""
    return wslcli_bat(p["id"]).exists()


def agy_home(pid: int) -> Path:
    """USERPROFILE of Antigravity CLI (agy) of SystemProfile N: its ~/.gemini and the saved sign-in (SPEC 18.3)."""
    return USER_HOME / f".agy-{int(pid)}"


def agy_workdir(pid: int) -> Path:
    """Work folder of agy of SystemProfile N (next to Cli-Profile-N)."""
    return CLI_WORKDIR_ROOT / f"Agy-Profile-{int(pid)}"


def agy_enabled(p: dict[str, Any]) -> bool:
    """The agy button is on the profile's card (right click -> Добавить / Убрать agy)."""
    return bool(p.get("agy"))


def set_agy(data: dict[str, Any], pid: int, on: bool) -> None:
    p = get(data, pid)
    if on:
        p["agy"] = True
    else:
        p.pop("agy", None)
    _touch(p)


def installed(p: dict[str, Any]) -> tuple[bool, bool]:
    """(CLI, GUI) of the Vendor C set present on the Windows side: the CLI bat of the pinned port,
    the GUI's VBS launcher of the profile id. Cheap file checks (the WSL side is not queried)."""
    port = p.get("pinned_port")
    cli = port is not None and (CLI_BAT_DIR / f"Vendor_C_Socket_{port}.bat").exists()
    gui = (GUI_VBS_DIR / f"run_claude_gui_{p['id']}.vbs").exists()
    return cli, gui


def shown_email(p: dict[str, Any]) -> str:
    """Manual email label wins over the detected one; '' means not signed in."""
    return (p.get("email_manual") or p.get("email") or "").strip()


def _touch(p: dict[str, Any]) -> None:
    p["updated_at"] = int(time.time())


def create(data: dict[str, Any], name: str = "", pid: Optional[int] = None,
           logical: Optional[int] = None) -> dict[str, Any]:
    """New SystemProfile, not pinned. ``pid`` only for taking over existing ~/.claude-<N> sets (migration)."""
    if pid is None:
        pid = free_id(data)          # numbers are reused once the tails of a deleted profile are gone (23)
    pid = int(pid)
    if pid < 1:
        raise SystemProfileError("bad_id", str(pid))
    if any(p["id"] == pid for p in data["profiles"]):
        raise SystemProfileError("id_taken", str(pid))
    if pid in locked_ids(data):
        raise SystemProfileError("id_locked", str(pid))
    if logical is None:
        logical = max((p["logical"] for p in data["profiles"]), default=0) + 1
    logical = int(logical)
    if logical < 1:
        raise SystemProfileError("bad_logical", str(logical))
    if any(p["logical"] == logical for p in data["profiles"]):
        raise SystemProfileError("logical_taken", str(logical))
    now = int(time.time())
    p = {"id": pid, "logical": logical, "name": name.strip(), "pinned_port": None, "email": "",
         "email_manual": "", "manual_ip": "", "created_at": now, "updated_at": now}
    data["profiles"].append(p)
    data["next_id"] = max(int(data["next_id"]), pid + 1)   # max + 1, kept for older readers
    return p


def node_ip(node: dict[str, Any]) -> str:
    """The exit IP known for a node (NODE_LIST "ip_shown" - checked or last confirmed, else the geo "ip")."""
    return str(node.get("ip_shown") or node.get("ip") or "").strip()


def i3_conflict(data: dict[str, Any], pid: int, node: dict[str, Any],
                nodes: Iterable[dict[str, Any]], ip: str = "") -> Optional[tuple[str, str]]:
    """I3 beyond the port (decision of the user 10.11.2026): (code, detail) when a node pinned to ANOTHER profile
    dials the same server ("server_key") or has the same exit IP (`ip` - measured now, else node_ip) - two accounts
    on one IP get linked. None - no conflict. Unknown keys / IPs are not compared."""
    nodes = list(nodes)
    key = str(node.get("server_key") or "")
    ip = (ip or node_ip(node)).strip()
    for q in data["profiles"]:
        if q["id"] == int(pid) or q.get("pinned_port") is None:
            continue
        try:
            other = find_node(nodes, q["pinned_port"])
        except SystemProfileError:
            continue
        if key and str(other.get("server_key") or "") == key:
            return "node_same_server", f"Profile-{q['id']} ({other.get('sid') or ':' + str(q['pinned_port'])})"
        if ip and node_ip(other) == ip:
            return "node_same_ip", f"Profile-{q['id']} ({other.get('sid') or ':' + str(q['pinned_port'])}) {ip}"
    return None


def server_twins(node: dict[str, Any], nodes: Iterable[dict[str, Any]]) -> list[str]:
    """Other nodes that dial the same server (duplicates): their sids / ports, for a warning on pin / repin."""
    key = str(node.get("server_key") or "")
    if not key:
        return []
    me = node_port(node)
    return [str(n.get("sid") or f":{node_port(n)}") for n in nodes
            if node_port(n) != me and str(n.get("server_key") or "") == key]


def pin(data: dict[str, Any], pid: int, port: int, nodes: Iterable[dict[str, Any]], ip: str = "") -> dict[str, Any]:
    """Pin the System_Proxy node listening on ``port``. Pinning is permanent at this stage: an already
    pinned profile must be unpinned first (only under SYSTEM_PROFILE_REPIN_SPEC.md). I3 is checked by the port,
    by the server and by the exit IP (i3_conflict; `ip` - an IP measured by the caller)."""
    p = get(data, pid)
    if p.get("pinned_port") is not None:
        raise SystemProfileError("already_pinned", str(p["pinned_port"]))
    nodes = list(nodes)
    node = find_node(nodes, port)
    if not is_system_proxy(node):
        raise SystemProfileError("not_system_proxy", str(port))
    other = profile_for_port(data, port)
    if other is not None:
        raise SystemProfileError("node_taken", str(other["id"]))
    clash = i3_conflict(data, pid, node, nodes, ip)
    if clash is not None:
        raise SystemProfileError(*clash)
    p["pinned_port"] = int(port)
    p["pinned_sid"] = str(node.get("sid") or "")          # the node's service name (SPEC 21): checked at launch
    _touch(p)
    return p


def unpin(data: dict[str, Any], pid: int) -> Optional[int]:
    """Drop the pin and return the old port. Whether the set's processes are stopped is checked by the caller
    (SYSTEM_PROFILE_SPEC.md 7.6) - this is only the data change."""
    p = get(data, pid)
    old = p.get("pinned_port")
    p["pinned_port"] = None
    p["pinned_sid"] = ""
    _touch(p)
    return old


def set_logical(data: dict[str, Any], pid: int, logical: int) -> dict[int, tuple[int, int]]:
    """Set the logical number; a number held by another profile is swapped with it.
    Returns {id: (old, new)} of every changed profile (for renaming shortcuts)."""
    logical = int(logical)
    if logical < 1:
        raise SystemProfileError("bad_logical", str(logical))
    p = get(data, pid)
    old = p["logical"]
    if old == logical:
        return {}
    changes = {p["id"]: (old, logical)}
    for q in data["profiles"]:
        if q is not p and q["logical"] == logical:
            q["logical"] = old
            _touch(q)
            changes[q["id"]] = (logical, old)
    p["logical"] = logical
    _touch(p)
    return changes


def set_name(data: dict[str, Any], pid: int, name: str) -> None:
    p = get(data, pid)
    p["name"] = (name or "").strip()
    _touch(p)


def set_email(data: dict[str, Any], pid: int, email: str) -> None:
    """Detected account email (vendor_c_sync from the CLI profile)."""
    p = get(data, pid)
    p["email"] = (email or "").strip()
    _touch(p)


def set_email_manual(data: dict[str, Any], pid: int, email: str) -> None:
    """Manual email label; empty restores the detected one."""
    p = get(data, pid)
    p["email_manual"] = (email or "").strip()
    _touch(p)


def set_manual_ip(data: dict[str, Any], pid: int, ip: str) -> None:
    """IP typed by hand (later: "similar proxies"); empty clears it."""
    ip = (ip or "").strip()
    if ip:
        try:
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            raise SystemProfileError("bad_ip", ip) from None
    p = get(data, pid)
    p["manual_ip"] = ip
    _touch(p)


def delete(data: dict[str, Any], pid: int) -> None:
    """Remove a profile that has no pinned node. Its number is locked (retired, state "cleaning") until
    profile_tails confirms nothing of it is left on disk (SYSTEM_PROFILE_SPEC.md 23)."""
    p = get(data, pid)
    if p.get("pinned_port") is not None:
        raise SystemProfileError("pinned", str(p["pinned_port"]))
    data["profiles"].remove(p)
    lock_id(data, pid, "cleaning")


def validate(data: dict[str, Any], nodes: Optional[Iterable[dict[str, Any]]] = None) -> list[str]:
    """Problems of stored data (SYSTEM_PROFILE_SPEC.md 4.3) as 'code: detail' strings; [] = consistent."""
    problems = []
    ids = [p["id"] for p in data["profiles"]]
    logicals = [p["logical"] for p in data["profiles"]]
    ports = [p["pinned_port"] for p in data["profiles"] if p.get("pinned_port") is not None]
    for name, values in (("id", ids), ("logical", logicals), ("pinned_port", ports)):
        dup = sorted({v for v in values if values.count(v) > 1})
        if dup:
            problems.append(f"duplicate_{name}: {dup}")
    if ids and int(data["next_id"]) <= max(ids):
        problems.append(f"next_id_too_low: {data['next_id']} <= {max(ids)}")
    both = sorted(set(ids) & locked_ids(data))
    if both:
        problems.append(f"locked_id_in_use: {both}")
    if nodes is not None:
        nodes = list(nodes)
        for p in data["profiles"]:
            port = p.get("pinned_port")
            if port is None:
                continue
            try:
                node = find_node(nodes, port)
            except SystemProfileError as e:
                problems.append(f"{e.code}: profile {p['id']} port {port}")
                continue
            if not is_system_proxy(node):
                problems.append(f"not_system_proxy: profile {p['id']} port {port}")
    return problems


# ── install parameters of a SystemProfile (add_vendor_c_*_instance.py --profile N, SYSTEM_PROFILE_SPEC.md 5, 7.2) ──

def cli_workdir(pid: int) -> Path:
    """Work folder of the Windows CLI of SystemProfile N: CLI_WORKDIR_ROOT/Cli-Profile-N (by id, not logical)."""
    return CLI_WORKDIR_ROOT / f"Cli-Profile-{int(pid)}"


def set_params(pid: int, data: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """id, pinned port and names of the Vendor C set of SystemProfile N. A set is installed only for a pinned
    profile (I2): an unpinned one is an error."""
    data = data if data is not None else load()
    p = get(data, pid)
    if p.get("pinned_port") is None:
        raise SystemProfileError("not_pinned", f"Profile-{p['id']}")
    pid, logical = int(p["id"]), int(p["logical"])
    return {
        "id": pid,
        "port": int(p["pinned_port"]),
        "logical": logical,
        "cli_shortcut": shortcut_name("cli", logical, pid)[:-4],
        "gui_shortcut": shortcut_name("gui", logical, pid)[:-4],
        "wslcli_shortcut": shortcut_name("wslcli", logical, pid)[:-4],
        "workdir": str(cli_workdir(pid)),
    }


def verify_profile_arg(instance_id: Any) -> str:
    """' --profile N' for verify_and_notify when the id is a SystemProfile number, '' otherwise."""
    return f" --profile {int(instance_id)}" if str(instance_id).strip().isdigit() else ""


# ── the set's processes (unpin only while they are stopped, SYSTEM_PROFILE_SPEC.md 7.6) ──

def gui_launcher_settings(pid: int) -> dict[str, str]:
    """DISTRO / WSL_USER written into run_claude_gui_<id>.vbs by add_vendor_c_gui_instance.py ({} if absent)."""
    vbs = GUI_VBS_DIR / f"run_claude_gui_{int(pid)}.vbs"
    try:
        text = vbs.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return dict(re.findall(r'^\s*Const\s+(DISTRO|WSL_USER)\s*=\s*"([^"]*)"', text, re.M))


def running_set_processes(pid: int, timeout: float = 20.0) -> list[str]:
    """What of Vendor C set N runs now: the CLI holding %USERPROFILE%\\.claude-N (seen as a failed rename,
    rolled back at once) and the WSL GUI (launcher claude-gui-N, Claude Desktop / Chrome / crashpad with
    data in /home/<user>/.claude-N/). [] = stopped. A check that cannot run counts as running."""
    pid = int(pid)
    found = []
    profile = USER_HOME / f".claude-{pid}"
    if profile.is_dir():
        probe = profile.with_name(f"{profile.name}.unpin-check-{os.getpid()}")
        try:
            profile.rename(probe)
        except OSError as e:
            found.append(f"Windows: CLI uses {profile} ({e.strerror or e})")
        else:
            probe.rename(profile)
    conf = gui_launcher_settings(pid)
    if conf:                                     # GUI set installed: ask WSL
        distro = conf.get("DISTRO") or "Ubuntu-24.04"
        pattern = rf"(--user-data-dir=|--database=)/home/[^/ ]+/\.claude-{pid}/|/usr/local/bin/claude-gui-{pid}( |$)"
        try:
            r = subprocess.run(["wsl.exe", "-d", distro, "-u", "root", "--", "bash", "-c",
                                f"ps -eo pid=,args= | grep -E -- '{pattern}' | grep -v grep | cut -c1-140"],
                               capture_output=True, timeout=timeout,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            found += [f"WSL: {line.strip()}" for line in r.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError) as e:
            found.append(f"WSL: check failed ({e})")
    return found


# ── prompt of the "Change SystemProxy" window (SYSTEM_PROFILE_SPEC.md 8.4) ──

def repin_values(p: dict[str, Any], current_node: str, target: str = "", now: Optional[str] = None) -> dict[str, str]:
    """Placeholder values of the repin prompt for profile p; current_node = '<name> (порт P, IP X)' or ''."""
    pid = int(p["id"])
    wsl_user = gui_launcher_settings(pid).get("WSL_USER") or "<wsl_user>"
    wsl_home = f"/home/{wsl_user}/.claude-{pid}"
    email = shown_email(p)
    return {
        "SP_ID": str(pid),
        "SP_LOGICAL": str(p["logical"]),
        "SP_NAME": p.get("name") or f"Profile-{pid}",
        "SP_EMAIL": email or "не авторизован",
        "SP_MANUAL_IP": p.get("manual_ip") or "не задан",
        "CUR_NODE": current_node or "не закреплён",
        "CUR_PORT": str(p["pinned_port"]) if p.get("pinned_port") is not None else "-",
        "WIN_PROFILE": str(USER_HOME / f".claude-{pid}"),
        "WSL_HOME": wsl_home,
        "CHROME_PROFILE": f"{wsl_home}/.config/google-chrome-profile-{pid}",
        "TARGET_SYSTEM_PROXY": target.strip() or TARGET_PLACEHOLDER,
        "SPEC_PATH": str(REPIN_SPEC),
        "PROJECT_DIR": str(APP_DIR),
        "DATE": now or time.strftime("%d.%m.%Y %H:%M"),
    }


def render_repin_prompt(values: dict[str, str], template: Optional[str] = None) -> str:
    """The prompt text: the template part after '---8<---' with {{NAME}} replaced. An unknown placeholder
    is an error (the template and the GUI must agree)."""
    if template is None:
        template = REPIN_TEMPLATE.read_text(encoding="utf-8")
    # the cut is a line of its own (the template's comment mentions the marker in its text)
    parts = re.split(rf"^{re.escape(REPIN_TEMPLATE_CUT)}[ \t]*\r?$", template, maxsplit=1, flags=re.M)
    if len(parts) == 2:
        template = parts[1]

    def sub(m: "re.Match[str]") -> str:
        if m.group(1) not in values:
            raise SystemProfileError("bad_template", m.group(0))
        return values[m.group(1)]

    return re.sub(r"\{\{([A-Z_]+)\}\}", sub, template).strip() + "\n"


def install_values(p: dict[str, Any], current_node: str, now: Optional[str] = None) -> dict[str, str]:
    """Placeholder values of the "install the set" prompt (SPEC 8.4): the repin values plus what is installed,
    the set's shortcuts and folders. Only for a pinned profile (I2)."""
    v = repin_values(p, current_node, now=now)
    params = set_params(int(p["id"]), {"profiles": [p]})
    cli, gui = installed(p)
    marks = (("CLI", cli), ("GUI", gui), ("WSL-CLI", installed_wslcli(p)))
    v.update({
        "INSTALLED": ", ".join(f"{n} {'✓' if ok else '-'}" for n, ok in marks),
        "CLI_WORKDIR": params["workdir"],
        "SHORTCUTS": ", ".join(f"{params[k]}.lnk" for k in ("cli_shortcut", "gui_shortcut", "wslcli_shortcut")),
        "HOWTO_PATH": str(INSTALL_GUIDE),
        "NEW_CLAUDE_DIR": str(APP_DIR / "new_claude"),
    })
    return v


def render_install_prompt(values: dict[str, str], template: Optional[str] = None) -> str:
    """The "install the set" prompt: INSTALL_TEMPLATE rendered like the repin one."""
    if template is None:
        template = INSTALL_TEMPLATE.read_text(encoding="utf-8")
    return render_repin_prompt(values, template)


def normalize_env_components(components: Iterable[str]) -> list[str]:
    """Validate and order selected environment components; empty or unknown raises SystemProfileError."""
    raw = [str(c).strip().lower() for c in components if str(c).strip()]
    unknown = [c for c in raw if c not in ENV_COMPONENT_LABELS]
    if unknown:
        raise SystemProfileError("bad_components", ", ".join(unknown))
    selected = [c for c in ENV_COMPONENTS if c in raw]
    if not selected:
        raise SystemProfileError("bad_components", "выберите хотя бы один компонент")
    return selected


def env_install_values(
    p: dict[str, Any],
    current_node: str,
    components: Iterable[str],
    *,
    target: str = "",
    target_port: Optional[int] = None,
    now: Optional[str] = None,
    host_name: str = "vless2socks",
) -> dict[str, str]:
    """Placeholder values for the custom environment builder prompt (Claude-Win, Claude-Gui-wsl,
    Claude-Cli-wsl, agy, Chrome). Works for both pinned and unpinned profiles."""
    selected = normalize_env_components(components)
    sel_set = set(selected)
    pid = int(p["id"])
    logical = int(p["logical"])
    pinned_port = p.get("pinned_port")
    eff_port = pinned_port if pinned_port is not None else target_port
    port_str = str(eff_port) if eff_port is not None else "<PORT>"
    v = repin_values(p, current_node, target=target, now=now)

    cli, gui = installed(p)
    wslcli = installed_wslcli(p)
    agy_on = agy_enabled(p)
    chrome_ok = pinned_port is not None
    marks = (
        ("Claude-Win", cli),
        ("Claude-Gui-wsl", gui),
        ("Claude-Cli-wsl", wslcli),
        ("agy", agy_on),
        ("Chrome", chrome_ok),
    )

    labels = [ENV_COMPONENT_LABELS[c] for c in selected]
    components_list = ", ".join(labels)

    if pinned_port is not None:
        proxy_block = (
            f"Закреплённый SystemProxy: {v['CUR_NODE']}. "
            f"Все выбранные компоненты ходят в сеть только через порт {port_str}."
        )
    elif target.strip():
        proxy_block = (
            f"Текущий SystemProxy: не закреплён.\n"
            f"Новый SystemProxy для закрепления: {target.strip()}.\n"
            f"Сначала закрепи этот узел за профилем, затем устанавливай выбранные компоненты строго через порт {port_str}."
        )
    else:
        proxy_block = (
            f"Текущий SystemProxy: не закреплён.\n"
            f"Новый SystemProxy: {TARGET_PLACEHOLDER}\n"
            f"Сначала выбери и закрепи SystemProxy за профилем, затем устанавливай выбранные компоненты строго через порт его узла."
        )

    has_claude_set = bool(sel_set & {"claude_win", "claude_gui_wsl", "claude_cli_wsl"})
    spec_sections = ["3", "5"]
    if has_claude_set:
        spec_sections.append("7.2")
    if pinned_port is None:
        spec_sections.extend(["7.3", "15.6"])
    spec_sections.append("14")
    if has_claude_set:
        spec_sections.append("18")
    if "agy" in sel_set:
        spec_sections.append("18.3")
    if "chrome" in sel_set:
        spec_sections.append("19")
    spec_sec_text = ", ".join(spec_sections)
    if has_claude_set:
        specs_block = (
            f"Работай строго по {INSTALL_GUIDE} (разделы 5-7) и {APP_DIR}\\SYSTEM_PROFILE_SPEC.md "
            f"(разделы {spec_sec_text}) - прочитай их. Ничего не делай \"по смыслу\" сверх спек."
        )
    else:
        specs_block = (
            f"Работай строго по {APP_DIR}\\SYSTEM_PROFILE_SPEC.md "
            f"(разделы {spec_sec_text}) - прочитай их. Ничего не делай \"по смыслу\" сверх спеки."
        )

    paths_lines: list[str] = []
    if "claude_win" in sel_set:
        paths_lines.append(
            f"- Claude-Win: профиль {v['WIN_PROFILE']}, рабочая папка {cli_workdir(pid)}, "
            f"ярлык {shortcut_name('cli', logical)}"
        )
    if sel_set & {"claude_gui_wsl", "claude_cli_wsl"}:
        wsl_sc = []
        if "claude_gui_wsl" in sel_set:
            wsl_sc.append(shortcut_name("gui", logical))
        if "claude_cli_wsl" in sel_set:
            wsl_sc.append(shortcut_name("wslcli", logical))
        paths_lines.append(
            f"- WSL ({' / '.join(ENV_COMPONENT_LABELS[c] for c in ('claude_gui_wsl', 'claude_cli_wsl') if c in sel_set)}): "
            f"домашний каталог {v['WSL_HOME']}, Chrome-профиль WSL {v['CHROME_PROFILE']}, ярлыки {', '.join(wsl_sc)}"
        )
    if "agy" in sel_set:
        paths_lines.append(
            f"- agy (Antigravity CLI): каталог {agy_home(pid)}, рабочая папка {agy_workdir(pid)}, "
            f"бинарник %LOCALAPPDATA%\\agy\\bin\\agy.exe"
        )
    if "chrome" in sel_set:
        paths_lines.append(
            f"- Chrome (Windows): профиль %LOCALAPPDATA%\\Google\\Chrome\\Proxy{port_str}, "
            f"батник Chrome_Socket_{port_str}.bat, ярлык Chrome Socket {port_str}.lnk"
        )

    if pinned_port is not None:
        proxy_check_step = (
            f"Узел определяй по служебному названию Proxy-n (`pinned_sid`), не по имени. Перед установкой проверь: "
            f"узел запущен, на порту {port_str} именно он, имеет флаг System_Proxy, выходной IP через порт не пустой "
            f"и отличается от прямого (замер по разделу 14). Иначе остановись и сообщи."
        )
    else:
        proxy_check_step = (
            f"Узел определяй по служебному названию Proxy-n (`sid` в instances.json), не по имени. "
            f"Проверь, что выбранный SystemProxy имеет флаг System_Proxy, запущен, не закреплён ни за каким SystemProfile "
            f"(при необходимости включи On-Bridge через цепочку `NODE_SET_ON_BRIDGE <Proxy-n> 1`), выходной IP через порт "
            f"{port_str} не пустой и отличается от прямого; затем закрепи его за Profile-{pid} (`SP_PIN`). Иначе остановись и сообщи."
        )

    new_claude_dir = APP_DIR / "new_claude"
    step_items: list[str] = []
    if "claude_win" in sel_set:
        step_items.append(
            f"   - Claude-Win: установи мастером `python \"{new_claude_dir}\\add_vendor_c_cli_instance.py\" --profile {pid}` "
            f"(уже установленный компонент не переставляй)."
        )
    if "claude_gui_wsl" in sel_set:
        step_items.append(
            f"   - Claude-Gui-wsl: установи мастером `python \"{new_claude_dir}\\add_vendor_c_gui_instance.py\" --profile {pid}` "
            f"(уже установленный компонент не переставляй)."
        )
    if "claude_cli_wsl" in sel_set:
        step_items.append(
            f"   - Claude-Cli-wsl: установи мастером `python \"{new_claude_dir}\\add_vendor_c_wslcli_instance.py\" --profile {pid}` "
            f"(уже установленный компонент не переставляй)."
        )
    if "agy" in sel_set:
        step_items.append(
            f"   - agy: проверь `%LOCALAPPDATA%\\agy\\bin\\agy.exe` (при отсутствии установи официальным установщиком "
            f"`https://antigravity.google/cli/install.ps1` через порт {port_str}), включи флаг `\"agy\": true` у Profile-{pid} "
            f"(`system_profiles.set_agy` / кнопка на карточке) и проверь готовность каталогов `{agy_home(pid)}` и `{agy_workdir(pid)}` "
            f"(запуск строго через `mods\\profiles\\agy_launch.py --profile {pid}`)."
        )
    if "chrome" in sel_set:
        step_items.append(
            f"   - Chrome: создай/проверь изолированный экземпляр Windows Chrome для порта {port_str} командой "
            f"`python \"{APP_DIR}\\chrome_launch.py\" --ensure {port_str}` (не перезаписывает существующие файлы; "
            f"трафик и DNS строго через `socks5://127.0.0.1:{port_str}`, WebRTC только через прокси)."
        )
    install_header = "Установи ТОЛЬКО выбранные компоненты (невыбранные не трогай):"
    if has_claude_set:
        step_items.append(
            f"   - До и после установки набора Claude выполни `python \"{new_claude_dir}\\leak_check.py\" --baseline` и повторный замер."
        )
    install_steps = install_header + "\n" + "\n".join(step_items)

    left_for_user: list[str] = []
    if "claude_win" in sel_set:
        left_for_user.append("вход `/login` в Claude-Win")
    if "claude_gui_wsl" in sel_set:
        left_for_user.append("вход Google в Claude-Gui-wsl")
    if "claude_cli_wsl" in sel_set:
        left_for_user.append("вход `/login` в Claude-Cli-wsl")
    if "agy" in sel_set:
        left_for_user.append("первый вход в agy по ссылке через ◎ Chrome этого профиля")
    if "chrome" in sel_set:
        left_for_user.append("проверка/вход в окне ◎ Chrome профиля")
    report_step = (
        f"В конце дай отчёт: что установлено (пути и ярлыки), выходной IP каждого установленного компонента "
        f"через порт {port_str}, актуальные бейджи/кнопки карточки профиля, что осталось мне ({', '.join(left_for_user)})."
    )

    v.update({
        "HOST_NAME": host_name or "vless2socks",
        "COMPONENTS_LIST": components_list,
        "PROXY_BLOCK": proxy_block,
        "SPECS_BLOCK": specs_block,
        "INSTALLED": ", ".join(f"{n} {'✓' if ok else '-'}" for n, ok in marks),
        "PATHS_BLOCK": "\n".join(paths_lines),
        "PROXY_CHECK_STEP": proxy_check_step,
        "INSTALL_STEPS": install_steps,
        "REPORT_STEP": report_step,
    })
    return v


def render_env_install_prompt(values: dict[str, str], template: Optional[str] = None) -> str:
    """The custom environment builder prompt: ENV_INSTALL_TEMPLATE rendered like the repin one."""
    if template is None:
        template = ENV_INSTALL_TEMPLATE.read_text(encoding="utf-8")
    return render_repin_prompt(values, template)


# ── shortcuts {L}_CLI / {L}_GUI / {L}_WSL_CLI (SYSTEM_PROFILE_SPEC.md 5, 18; user's naming 02.11.2026) ──

SHORTCUT_WORDS = {"cli": "CLI", "gui": "GUI", "wslcli": "WSL_CLI"}


def find_shortcut(kind: str, logical: int, dirs=None) -> Optional[Path]:
    """The {L}_CLI / {L}_GUI / {L}_WSL_CLI shortcut of a profile: the first of the shortcut folders that has it
    (Desktop first) - what the CLI / GUI / WSL-CLI badges of the card start (SPEC 8, 19)."""
    name = shortcut_name(kind, logical)
    for d in dirs or SHORTCUT_DIRS:
        p = Path(d) / name
        if p.is_file():
            return p
    return None


def shortcut_name(kind: str, logical: int, pid: int = 0) -> str:
    """'cli' / 'gui' / 'wslcli' -> '{L}_CLI.lnk' / '{L}_GUI.lnk' / '{L}_WSL_CLI.lnk', L without braces
    (Claude Code CLI N on Windows, WSL GUI Claude N, WSL CLI Claude N). The logical number L is unique, so the
    name alone tells the profile; `pid` is kept for callers and is not part of the name."""
    return f"{int(logical)}_{SHORTCUT_WORDS[kind.lower()]}.lnk"


def rename_shortcuts(changes: dict[int, tuple[int, int]], dirs: Optional[Iterable[Path]] = None) -> list[tuple[Path, Path]]:
    """Give the shortcuts of changed profiles their new L prefix in every shortcut folder.

    Two phases (all to temporary names, then all to final names), so swapping 1 <-> 3 never collides.
    Any failure rolls every file back to its old name and raises SystemProfileError('shortcut_rename').
    A profile's shortcuts are found by their old L ('3_CLI.lnk' of a profile going from 3 to 1 -> '1_CLI.lnk').
    Returns [(old path, new path)]."""
    dirs = [Path(d) for d in (dirs if dirs is not None else SHORTCUT_DIRS)]
    by_old = {int(old): int(new) for old, new in changes.values() if int(old) != int(new)}
    plan = []
    for d in dirs:
        if not d.is_dir():
            continue
        for f in d.iterdir():
            m = SHORTCUT_RE.match(f.name)
            if m and int(m.group(1)) in by_old:
                target = d / f"{by_old[int(m.group(1))]}_{m.group(2)}.lnk"
                if target != f:
                    plan.append((f, target))
    done_tmp, done_final = [], []
    try:
        for src, _ in plan:
            tmp = src.with_name(f"~tmp-{os.getpid()}-{src.name}")
            src.rename(tmp)
            done_tmp.append((src, tmp))
        for (src, tmp), (_, dst) in zip(done_tmp, plan):
            if dst.exists():
                raise FileExistsError(str(dst))
            tmp.rename(dst)
            done_final.append((src, tmp, dst))
    except OSError as e:
        for src, tmp, dst in reversed(done_final):
            try:
                dst.rename(tmp)
            except OSError:
                pass
        for src, tmp in reversed(done_tmp):
            try:
                tmp.rename(src)
            except OSError:
                pass
        raise SystemProfileError("shortcut_rename", str(e)) from None
    return [(src, dst) for src, dst in plan]
