"""Geo IP & Country Detection module for vlesstosocks5.

Provides:
- URL / Hash tag parser to extract server country, flag, and remark offline.
- Live SOCKS5 exit IP & Country resolution (via ip-api.com / ipwho.is).
- Country code to flag emoji conversion.
- Non-blocking background worker with thread-safe callbacks and memory cache.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Optional

from vless2socks.socks_client import http_get_via_socks5

# Cache: key -> (timestamp, data)
_GEO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL = 300.0  # 5 minutes cache

# 19.11.2026 (CPU / TIME_WAIT): every fetch_geo_via_socks made up to two event loops of its own (asyncio.new_event_loop
# -> an IOCP port + a loopback socketpair, a TCP pair left in TIME_WAIT, plus a default executor whose threads were
# made and ended per call), and fetch_geo_async a thread per call. Now one long-lived loop in a daemon thread runs the
# same coroutines (run_coroutine_threadsafe, the pattern of chain_runtime._shared_probe_loop), with one small executor
# for its name lookups; fetch_geo_async runs on a bounded pool whose threads are reused. Same APIs, URLs and timeouts.
GEO_IO_THREADS = 8          # name lookups of the shared loop (getaddrinfo of the SOCKS host) at once
GEO_ASYNC_WORKERS = 8       # fetch_geo_async lookups at once; more wait in the pool's queue
_geo_loop_lock = threading.Lock()
_geo_loop_box: dict[str, Any] = {"loop": None, "thread": None}
_geo_pool_lock = threading.Lock()
_geo_pool_box: dict[str, Any] = {"pool": None}


def _shared_geo_loop() -> asyncio.AbstractEventLoop:
    """The one long-lived event loop of the geo lookups (started on first use, restarted if its thread died)."""
    with _geo_loop_lock:
        loop, thread = _geo_loop_box["loop"], _geo_loop_box["thread"]
        if loop is not None and thread is not None and thread.is_alive() and not loop.is_closed():
            return loop
        from concurrent.futures import ThreadPoolExecutor
        loop = asyncio.new_event_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=GEO_IO_THREADS, thread_name_prefix="geo-io"))
        thread = threading.Thread(target=loop.run_forever, daemon=True, name="geo-ip-loop")
        thread.start()
        _geo_loop_box.update(loop=loop, thread=thread)
        return loop


def _run_on_geo_loop(make: Callable[[], Any], guard: float) -> Any:
    """make() -> a coroutine, run to its end on the shared loop; its result returned, its exception raised here.
    `guard` - seconds after which a coroutine that never ended (its own timeouts bound it far below) is cancelled and
    TimeoutError raised: a stuck loop costs a failed lookup, never a hung caller."""
    if threading.current_thread() is _geo_loop_box["thread"]:
        loop = asyncio.new_event_loop()                 # re-entered from the loop itself: a private loop as before
        try:
            return loop.run_until_complete(make())
        finally:
            loop.close()
    fut = asyncio.run_coroutine_threadsafe(make(), _shared_geo_loop())
    try:
        return fut.result(guard)
    except BaseException:
        fut.cancel()
        raise


def _geo_pool():
    """The bounded pool of fetch_geo_async (daemon threads, reused - see tunnel_probe.DaemonPool)."""
    with _geo_pool_lock:
        pool = _geo_pool_box["pool"]
        if pool is None:
            from vless2socks.tunnel_probe import DaemonPool
            pool = DaemonPool(GEO_ASYNC_WORKERS, "geo-async")
            _geo_pool_box["pool"] = pool
        return pool


def invalidate_cache(socks_host: str = "127.0.0.1", socks_port: int = 1081) -> None:
    """Очищает кэшированные данные геолокации для указанного хоста и порта."""
    _GEO_CACHE.pop(f"{socks_host}:{socks_port}", None)

# Flag emoji map for common country codes or fallback conversion
def code_to_flag(code: str) -> str:
    """Convert ISO 3166-1 alpha-2 country code to emoji flag."""
    if not code or len(code) != 2:
        return "🌐"
    code = code.upper()
    try:
        return chr(127397 + ord(code[0])) + chr(127397 + ord(code[1]))
    except Exception:
        return "🌐"


# Common country names from server host prefixes
DOMAIN_COUNTRY_MAP = {
    "fi": ("Finland", "🇫🇮"),
    "fin": ("Finland", "🇫🇮"),
    "de": ("Germany", "🇩🇪"),
    "ger": ("Germany", "🇩🇪"),
    "nl": ("Netherlands", "🇳🇱"),
    "us": ("United States", "🇺🇸"),
    "usa": ("United States", "🇺🇸"),
    "uk": ("United Kingdom", "🇬🇧"),
    "gb": ("United Kingdom", "🇬🇧"),
    "fr": ("France", "🇫🇷"),
    "se": ("Sweden", "🇸🇪"),
    "ch": ("Switzerland", "🇨🇭"),
    "pl": ("Poland", "🇵🇱"),
    "at": ("Austria", "🇦🇹"),
    "it": ("Italy", "🇮🇹"),
    "es": ("Spain", "🇪🇸"),
    "tr": ("Turkey", "🇹🇷"),
    "kz": ("Kazakhstan", "🇰🇿"),
    "ru": ("Russia", "🇷🇺"),
    "ua": ("Ukraine", "🇺🇦"),
    "sg": ("Singapore", "🇸🇬"),
    "jp": ("Japan", "🇯🇵"),
    "lv": ("Latvia", "🇱🇻"),
    "latvia": ("Latvia", "🇱🇻"),
}

FLAG_RE = re.compile(r"([\U0001F1E6-\U0001F1FF]{2})")


def extract_country_hint(url: str) -> dict[str, str]:
    """Extract country, flag, and remark offline from VLESS URL hash or host."""
    res = {
        "country": "Unknown",
        "flag": "🌐",
        "remark": "",
        "host": "",
    }
    if not url:
        return res

    # 1. Parse remark / hash fragment (e.g., #🇫🇮 FINLAND 3 VLESS TCP)
    fragment = ""
    if "#" in url:
        raw_frag = url.split("#", 1)[1]
        try:
            fragment = urllib.parse.unquote(raw_frag).strip()
            res["remark"] = fragment
        except Exception:
            fragment = raw_frag

    # Look for emoji flag in fragment
    flag_match = FLAG_RE.search(fragment)
    if flag_match:
        res["flag"] = flag_match.group(1)

    # Look for country words in fragment
    upper_frag = fragment.upper()
    for short, (c_name, flag) in DOMAIN_COUNTRY_MAP.items():
        if c_name.upper() in upper_frag:
            res["country"] = c_name
            if res["flag"] == "🌐":
                res["flag"] = flag
            break

    # 2. Parse host domain if country still unknown
    try:
        clean_url = url.split("://", 1)[1] if "://" in url else url
        after_at = clean_url.split("@", 1)[1] if "@" in clean_url else clean_url
        hostport = after_at.split("?", 1)[0].split("#", 1)[0]
        host = hostport.split(":")[0].strip().lower()
        res["host"] = host

        if res["country"] == "Unknown":
            for prefix, (c_name, flag) in DOMAIN_COUNTRY_MAP.items():
                if host.startswith(prefix) or f".{prefix}." in host or host.endswith(f".{prefix}"):
                    res["country"] = c_name
                    if res["flag"] == "🌐":
                        res["flag"] = flag
                    break
    except Exception:
        pass

    return res


def fetch_geo_via_socks(
    socks_host: str = "127.0.0.1",
    socks_port: int = 1081,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Query external IP and Geo location through local SOCKS5 proxy synchronously."""
    cache_key = f"{socks_host}:{socks_port}"
    now = time.time()
    if cache_key in _GEO_CACHE:
        ts, data = _GEO_CACHE[cache_key]
        if now - ts < _CACHE_TTL and data.get("verified"):
            return dict(data)

    result = {
        "ip": "",
        "country": "",
        "country_code": "",
        "city": "",
        "flag": "🌐",
        "verified": False,
        "error": "",
    }

    err_msg = ""
    # the GET bounds itself by `timeout` per step (connect, SOCKS5, each read); the guard only catches a stuck loop
    guard = timeout * 4 + 5.0

    # Primary API: http://ip-api.com/json (Port 80)
    try:
        status, body = _run_on_geo_loop(
            lambda: http_get_via_socks5(
                socks_host, socks_port,
                host="ip-api.com", port=80, path="/json?fields=status,country,countryCode,city,query",
                timeout=timeout,
            ),
            guard,
        )
        data = json.loads(body)
        if data.get("status") == "success":
            result["ip"] = data.get("query", "")
            result["country"] = data.get("country", "")
            result["country_code"] = data.get("countryCode", "")
            result["city"] = data.get("city", "")
            result["flag"] = code_to_flag(result["country_code"])
            result["verified"] = True
            _GEO_CACHE[cache_key] = (now, result)
            return result
    except Exception as e:
        err_msg = str(e)

    # Fallback API: http://ipwho.is/ (Port 80)
    try:
        status, body = _run_on_geo_loop(
            lambda: http_get_via_socks5(
                socks_host, socks_port,
                host="ipwho.is", port=80, path="/",
                timeout=timeout,
            ),
            guard,
        )
        data = json.loads(body)
        if data.get("success") is True or "country" in data:
            result["ip"] = data.get("ip", "")
            result["country"] = data.get("country", "")
            result["country_code"] = data.get("country_code", "")
            result["city"] = data.get("city", "")
            result["flag"] = code_to_flag(result["country_code"])
            result["verified"] = True
            _GEO_CACHE[cache_key] = (now, result)
            return result
    except Exception as e:
        err_msg = str(e)

    result["error"] = err_msg or "Failed to connect to geo API via SOCKS5"
    return result


def fetch_geo_async(
    socks_host: str,
    socks_port: int,
    callback: Callable[[dict[str, Any]], None],
    fallback_url: str = "",
) -> None:
    """Run geo lookup on the shared background pool and call callback(result) from its thread."""
    def _worker():
        data = fetch_geo_via_socks(socks_host, socks_port)
        if not data.get("verified") and fallback_url:
            hint = extract_country_hint(fallback_url)
            if hint["country"] != "Unknown":
                data["country"] = hint["country"]
                data["flag"] = hint["flag"]
        try:
            callback(data)
        except Exception:
            pass

    _geo_pool().submit(_worker)
