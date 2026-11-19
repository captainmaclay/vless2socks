"""Speed presets of the chains mod (decision of the user 19.11.2026): how often the health checks / failover of the
chains run - one choice in Web UI "Моды -> Цепочки" -> ⚙ (a slider), settings.json "chains_speed_preset".

The single source of truth: the table PRESETS (every cadence the mod uses) + summary() (what the user sees under the
slider: how fast a silent death is noticed, how old a reserve verdict may be, estimated CPU). Readers:
- mods/chains/chains_units.Units: PROBE_EVERY_S / RESERVE_EVERY_S of the active path / the reserves (live, no
  restart: current() is re-read while the mod runs);
- mods/chains/chains_watcher.Watcher: the step INTERVAL (live);
- vless2socks/chain_runtime (observatory probeInterval of the "Резервный узел" levels) and vless2socks/chain_front
  (burstObservatory of the front, "Главный ∥ мост"): written into the xray config - taken by the NEXT start of that
  xray (POST /api/settings/chains_speed/apply restarts them now; connections of those chains drop for a moment).

"max" = the original constants (PROBE_EVERY_S 10, RESERVE_EVERY_S 10, front 10s, step 20) except the observatory:
5s, not 2s (decision of the user 19.11.2026 by the CPU measurement: 2s cost 0.35-0.62 % per unit, 5s ~0.24 %).
A process exit / connection refused / a network change are noticed at once in every preset (EXIT_HOOKS, refused
probes, power / network events) - the presets change only how fast a SILENT death (no answer) is seen.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

KEY = "chains_speed_preset"
DEFAULT = "max"

# the decision rules of the mod the summary is computed from (== chains_failover.FAIL_SPAN_S / chains_units.PROBE_S
# / chains_units.TICK_S; no import: chains_failover is a root module, chains_units is in mods/chains)
FAIL_SPAN_S = 20.0            # killswitch / via-main out: failures in a row, the first of them this old
PROBE_TIMEOUT_S = 6.0         # one end-to-end probe of a unit / the main node
TICK_S = 2.0                  # the unit runner's tick (a failed path is re-probed every tick until decided)
OBS_TIMEOUT_S = 5.0           # xray observatory: a silent member is marked dead after this
FRONT_SAMPLING = 2            # == chain_front.PAR_PROBE_SAMPLING

# id, label, active-path probe, reserves / parallel members, observatory (s), front burstObservatory (s),
# watcher step (s), est. CPU of the v2s background (% of all cores, lo-hi).
# CPU: estimates by the measurement of 19.11.2026 (the live system, ~20 units, window minimised): "max" with the
# observatory at 2s took 7.2 % on a calm network and 27 % on an unstable one; the observatory alone costs per unit
# 2s 0.35-0.62 %, 5s ~0.24 %, 10s ~0.1 %, 30s ~0.01 %. The presets differ mostly in the observatory and the probe
# cadences; the rest (failover re-probes every tick, restarts, traffic) does not depend on the preset, so the range
# depends far more on how stable the network is (lo - calm, hi - unstable) than on the preset.
_TABLE = (
    ("max", "Максимальная", 10.0, 10.0, 5, 10, 20.0, (5, 22)),
    ("fast", "Быстрая", 20.0, 30.0, 5, 10, 20.0, (4, 20)),
    ("eco", "Экономная", 30.0, 150.0, 10, 20, 30.0, (3, 18)),
    ("min", "Минимальная", 60.0, 600.0, 30, 30, 60.0, (2, 16)),
)

INSTANT = ("выход процесса xray / узла", "соединение отклонено (refused)", "смена сети / пробуждение")


def _row(r: tuple) -> dict:
    pid, label, probe, reserve, obs, front, step, cpu = r
    return {"id": pid, "label": label, "probe_every_s": probe, "reserve_every_s": reserve,
            "observatory_s": obs, "observatory": f"{obs}s", "front_observatory_s": front,
            "front_observatory": f"{front}s", "watcher_s": step, "cpu_pct": [cpu[0], cpu[1]]}


PRESETS: dict[str, dict] = {r[0]: _row(r) for r in _TABLE}
ORDER: tuple[str, ...] = tuple(r[0] for r in _TABLE)


def summary(preset: dict) -> dict:
    """What the slider shows under itself (seconds, rounded up to whole ones):
    detect_silent_s     worst case before a SILENT death of the active path / the main node takes the chain to its
                        reserve: up to one probe period until the next probe + FAIL_SPAN_S of failures in a row +
                        the deciding probe's timeout (best case: FAIL_SPAN_S + timeout);
    reserve_stale_s     how old the last verdict of a standby reserve / parallel member may be (they are probed AT
                        ONCE when the active one fails, so a switch never trusts it blindly);
    observatory_exclusion_s  a silent "Резервный узел" level member leaves the xray ladder within its observatory
                        pause + the observatory timeout;
    front_exclusion_s   the same for the front's participants (via-main / par-*: burstObservatory sampling 2);
    cpu_text            the estimated CPU of the v2s background, "5–22 %" of all cores."""
    probe = float(preset["probe_every_s"])
    lo, hi = preset["cpu_pct"]
    return {
        "detect_silent_s": int(round(probe + FAIL_SPAN_S + PROBE_TIMEOUT_S + TICK_S)),
        "detect_silent_min_s": int(round(FAIL_SPAN_S + PROBE_TIMEOUT_S)),
        "reserve_stale_s": int(round(float(preset["reserve_every_s"]))),
        "observatory_exclusion_s": int(round(preset["observatory_s"] + OBS_TIMEOUT_S)),
        "front_exclusion_s": int(round(preset["front_observatory_s"] * FRONT_SAMPLING + OBS_TIMEOUT_S)),
        "watcher_s": int(round(float(preset["watcher_s"]))),
        "cpu_text": f"{lo:g}–{hi:g} %",
        "instant": list(INSTANT),
    }


def presets_json() -> list[dict]:
    """Every preset in slider order (slowest last) with its summary: [{id, label, ...intervals, summary}]."""
    return [dict(PRESETS[p], summary=summary(PRESETS[p])) for p in ORDER]


def normalize(value: Any) -> str:
    """A stored value -> a known preset id (unknown / missing - DEFAULT)."""
    return value if isinstance(value, str) and value in PRESETS else DEFAULT


# ── the current preset (settings.json, re-read at most every CACHE_S while the file is unchanged) ──
CACHE_S = 2.0
_reader: Optional[Callable[[], Any]] = None
_cache: Optional[tuple] = None              # (monotonic time, settings stamp, preset id)
_lock = threading.Lock()


def set_reader(fn: Optional[Callable[[], Any]]) -> None:
    """Tests / the sandbox: () -> the stored value (None - settings_manager). Drops the cache."""
    global _reader, _cache
    with _lock:
        _reader, _cache = fn, None


def _stamp() -> Any:
    try:
        import settings_manager
        fs = getattr(settings_manager, "file_stamp", None)
        return fs() if fs else None
    except Exception:                       # noqa: BLE001
        return None


def _read() -> Any:
    if _reader is not None:
        return _reader()
    import settings_manager                 # the sandbox backend installs its own stub - read through it as well
    return settings_manager.get_setting(KEY, DEFAULT)


def current_id() -> str:
    """The id of the preset stored now (unreadable - DEFAULT). Cheap: re-checked at most every CACHE_S; through
    settings_manager one stat, a parse only when the settings file changed (mtime / size)."""
    global _cache
    now = time.monotonic()
    with _lock:
        c = _cache
    if c is not None and now - c[0] < CACHE_S:
        return c[2]
    stamp = None if _reader is not None else _stamp()
    if c is not None and stamp is not None and c[1] == stamp:
        pid = c[2]
    else:
        try:
            pid = normalize(_read())
        except Exception:                   # noqa: BLE001 - never costs a probe
            pid = DEFAULT
    with _lock:
        _cache = (now, stamp, pid)
    return pid


def current() -> dict:
    return PRESETS[current_id()]


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def probe_every_s() -> float:
    return float(current()["probe_every_s"])


def reserve_every_s() -> float:
    return float(current()["reserve_every_s"])


def watcher_s() -> float:
    return float(current()["watcher_s"])


def observatory_interval() -> str:
    """chain_runtime: the observatory probeInterval of the "Резервный узел" levels ("5s" ...)."""
    return str(current()["observatory"])


def front_observatory_interval() -> str:
    """chain_front: the burstObservatory interval of the front ("10s" ...)."""
    return str(current()["front_observatory"])


# ── which running xray configs still carry another preset's observatory ──
def config_intervals(config: dict) -> dict:
    """{"observatory": "5s"?, "front": "10s"?} of one xray config (keys only of the observatories it has)."""
    out: dict = {}
    obs = config.get("observatory") if isinstance(config, dict) else None
    if isinstance(obs, dict) and obs.get("probeInterval"):
        out["observatory"] = str(obs["probeInterval"])
    bo = config.get("burstObservatory") if isinstance(config, dict) else None
    ping = bo.get("pingConfig") if isinstance(bo, dict) else None
    if isinstance(ping, dict) and ping.get("interval"):
        out["front"] = str(ping["interval"])
    return out


def config_stale(config: dict, preset: Optional[dict] = None) -> bool:
    """True - the config has an observatory whose interval differs from `preset` (default current())."""
    p = preset or current()
    iv = config_intervals(config)
    return (("observatory" in iv and iv["observatory"] != p["observatory"])
            or ("front" in iv and iv["front"] != p["front_observatory"]))


def _alive(pid_path) -> bool:
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        from .chain_runtime import _proc_info
        return _proc_info(pid) is not None
    except Exception:                       # noqa: BLE001 - cannot tell: count it as running
        return True


def stale_chains(runtime_dir, preset: Optional[dict] = None) -> list[str]:
    """Ids of the chains whose RUNNING xray (<runtime_dir>/<cid>[.front|.<unit>]/config.json + a live pid) carries
    an observatory interval other than `preset` (default current()) - they take the preset at their next start
    (POST /api/settings/chains_speed/apply restarts them). Reads only the two observatory fields of the config (it
    holds keys - never returned / logged)."""
    import json
    from pathlib import Path
    root = Path(runtime_dir)
    out: set = set()
    try:
        dirs = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        return []
    p = preset or current()
    for d in dirs:
        cfg = d / "config.json"
        if not cfg.is_file() or not _alive(d / "pid"):
            continue
        try:
            config = json.loads(cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if config_stale(config, p):
            out.add(d.name.split(".", 1)[0])
    return sorted(out)
