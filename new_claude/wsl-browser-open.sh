#!/bin/bash
# ==============================================================================
# wsl-browser-open
# Dynamic isolated Google Chrome wrapper for WSL2 (WSLg) routing through SOCKS5.
# Supports isolated profiles per proxy port and seamless SSO integration.
# ==============================================================================

set -e

# Target binary
CHROME_BIN="/usr/bin/google-chrome-stable.binary"
if [ ! -x "$CHROME_BIN" ]; then
    if [ -x "/opt/google/chrome/google-chrome" ]; then
        CHROME_BIN="/opt/google/chrome/google-chrome"
    elif [ -x "/opt/google/chrome/chrome" ]; then
        CHROME_BIN="/opt/google/chrome/chrome"
    fi
fi

# Pass-through for command line inspection tools
for arg in "$@"; do
    case "$arg" in
        --version|-v|--help|-h|--dump-dom|--print-to-pdf*)
            exec "$CHROME_BIN" "$@"
            ;;
    esac
done

# Deployed instance launchers are the registry of id <-> socket <-> home (claude-gui-<id>)
GUI_BIN_DIR="${CLAUDE_GUI_BIN_DIR:-/usr/local/bin}"
port_by_home() {
    local f
    for f in "$GUI_BIN_DIR"/claude-gui-*; do
        [[ "$f" =~ /claude-gui-[A-Za-z0-9_-]+$ ]] || continue
        if grep -qxF "export HOME=\"$1\"" "$f" 2>/dev/null; then
            grep -oE -- '--proxy-server="socks5://127\.0\.0\.1:[0-9]+"' "$f" | grep -oE '[0-9]+' | tail -1
            return 0
        fi
    done
    return 1
}

detect_socks_port() {
    local candidate=""
    local port=""

    # a) From $ALL_PROXY or $all_proxy (regexp [0-9]+$)
    candidate="${ALL_PROXY:-$all_proxy}"
    candidate="${candidate%/}"
    if [ -n "$candidate" ]; then
        port=$(echo "$candidate" | grep -oE '[0-9]+$' | head -1)
        if [ -n "$port" ] && [ "$port" -ge 1000 ] 2>/dev/null; then
            echo "$port"
            return 0
        fi
    fi

    # b) From $HTTP_PROXY or $http_proxy (if port >= 11000, subtract 10000)
    candidate="${HTTP_PROXY:-$http_proxy}"
    candidate="${candidate%/}"
    if [ -n "$candidate" ]; then
        local hport
        hport=$(echo "$candidate" | grep -oE '[0-9]+$' | head -1)
        if [ -n "$hport" ] && [ "$hport" -ge 11000 ] 2>/dev/null; then
            echo "$((hport - 10000))"
            return 0
        elif [ -n "$hport" ] && [ "$hport" -ge 1000 ] 2>/dev/null; then
            echo "$hport"
            return 0
        fi
    fi

    # c) From $HOME (/home/<user>/.claude-<id>): socket of the launcher that owns this home
    if [[ "$HOME" =~ \.claude-[A-Za-z0-9_-]+$ ]]; then
        port=$(port_by_home "$HOME")
        if [ -n "$port" ]; then
            echo "$port"
            return 0
        fi
    fi

    # d) Inspect /proc/$PPID/environ and process tree or ps -o args= -p $PPID
    local cur_pid="$PPID"
    local depth=0
    while [ -n "$cur_pid" ] && [ "$cur_pid" -gt 1 ] && [ "$depth" -lt 4 ]; do
        if [ -r "/proc/$cur_pid/environ" ]; then
            # Check ALL_PROXY in parent environ
            local p_all
            p_all=$(tr '\0' '\n' < "/proc/$cur_pid/environ" 2>/dev/null | grep -E '^(ALL_PROXY|all_proxy)=' | head -1 | cut -d= -f2- | tr -d '\r\n')
            p_all="${p_all%/}"
            if [ -n "$p_all" ]; then
                local p_port
                p_port=$(echo "$p_all" | grep -oE '[0-9]+$' | head -1)
                if [ -n "$p_port" ] && [ "$p_port" -ge 1000 ] 2>/dev/null; then
                    echo "$p_port"
                    return 0
                fi
            fi

            # Check HTTP_PROXY in parent environ
            local p_http
            p_http=$(tr '\0' '\n' < "/proc/$cur_pid/environ" 2>/dev/null | grep -E '^(HTTP_PROXY|http_proxy)=' | head -1 | cut -d= -f2- | tr -d '\r\n')
            p_http="${p_http%/}"
            if [ -n "$p_http" ]; then
                local p_hport
                p_hport=$(echo "$p_http" | grep -oE '[0-9]+$' | head -1)
                if [ -n "$p_hport" ] && [ "$p_hport" -ge 11000 ] 2>/dev/null; then
                    echo "$((p_hport - 10000))"
                    return 0
                elif [ -n "$p_hport" ] && [ "$p_hport" -ge 1000 ] 2>/dev/null; then
                    echo "$p_hport"
                    return 0
                fi
            fi

            # Check HOME in parent environ
            local p_home
            p_home=$(tr '\0' '\n' < "/proc/$cur_pid/environ" 2>/dev/null | grep -E '^HOME=' | head -1 | cut -d= -f2- | tr -d '\r\n')
            if [[ "$p_home" =~ \.claude-[A-Za-z0-9_-]+$ ]]; then
                local p_port
                p_port=$(port_by_home "$p_home")
                if [ -n "$p_port" ]; then
                    echo "$p_port"
                    return 0
                fi
            fi
        fi

        # Check commandline args of cur_pid
        local p_args
        p_args=$(ps -o args= -p "$cur_pid" 2>/dev/null)
        if [ -n "$p_args" ]; then
            local proxy_arg
            proxy_arg=$(echo "$p_args" | grep -oE -- '--proxy-server=[^ ]+' | head -1)
            if [ -n "$proxy_arg" ]; then
                local arg_port
                arg_port=$(echo "$proxy_arg" | grep -oE '[0-9]+$' | head -1)
                if [ -n "$arg_port" ] && [ "$arg_port" -ge 1000 ] 2>/dev/null; then
                    echo "$arg_port"
                    return 0
                fi
            fi
        fi

        cur_pid=$(awk '{print $4}' "/proc/$cur_pid/stat" 2>/dev/null)
        depth=$((depth + 1))
    done

    # e) Exactly one running claude-desktop: its socket (with several, guessing would mix instances)
    local cd_ports
    cd_ports=$(ps -eo args 2>/dev/null | grep -E 'claude-desktop.*--proxy-server=socks5://127.0.0.1:' | grep -v -- '--type=' | grep -v grep | grep -oE '127.0.0.1:[0-9]+' | cut -d: -f2 | sort -u)
    if [ -n "$cd_ports" ] && [ "$(echo "$cd_ports" | wc -l)" -eq 1 ]; then
        echo "$cd_ports"
        return 0
    fi

    # f) Base WSL socket from /etc/profile.d/herdr_claude_env.sh; no socket -> no browser (no direct traffic)
    grep -oE "ALL_PROXY='?socks5h?://127\.0\.0\.1:[0-9]+" /etc/profile.d/herdr_claude_env.sh 2>/dev/null | grep -oE '[0-9]+$' | head -1
}

PORT=$(detect_socks_port || true)
if [ -z "$PORT" ]; then
    echo "wsl-browser-open: cannot determine the SOCKS5 socket of the caller, not opening a browser" >&2
    exit 1
fi

# SSO route registry: the claude:// callback is launched by systemd --user (not by Chrome),
# so the protocol handler cannot see which instance opened the browser. Remember the port
# by the login hop_nonce (it comes back in the callback URL) plus the last SSO launch.
SSO_ROUTES_DIR="/tmp/claude-sso-routes"
for arg in "$@"; do
    case "$arg" in
        http*://*claude.*hop_nonce=*|http*://*anthropic.*hop_nonce=*)
            NONCE=$(echo "$arg" | grep -oE 'hop_nonce=[A-Za-z0-9_-]+' | head -1 | cut -d= -f2)
            if [ -n "$NONCE" ]; then
                mkdir -p -m 700 "$SSO_ROUTES_DIR" 2>/dev/null || true
                echo "$PORT" > "$SSO_ROUTES_DIR/nonce-$NONCE" 2>/dev/null || true
                echo "$PORT $(date +%s)" > "$SSO_ROUTES_DIR/last" 2>/dev/null || true
                find "$SSO_ROUTES_DIR" -name 'nonce-*' -mmin +60 -delete 2>/dev/null || true
            fi
            ;;
    esac
done

# Chrome profile of the SystemProfile (SYSTEM_PROFILE_SPEC.md 6.1): HOME /home/<user>/.claude-N -> google-chrome-profile-N,
# so the Google sign-in survives a change of the pinned SystemProxy (only --proxy-server follows the port).
# Until the transition renames it, an existing per-port google-chrome-proxy-<port> keeps being used (its sign-in is there).
# Outside an instance home: per port, as before.
if [[ "$HOME" =~ /\.claude-([0-9]+)$ ]]; then
    CHROME_DATA_DIR="${HOME}/.config/google-chrome-profile-${BASH_REMATCH[1]}"
    LEGACY_DATA_DIR="${HOME}/.config/google-chrome-proxy-${PORT}"
    if [ ! -d "$CHROME_DATA_DIR" ] && [ -d "$LEGACY_DATA_DIR" ]; then
        CHROME_DATA_DIR="$LEGACY_DATA_DIR"
    fi
else
    CHROME_DATA_DIR="${HOME}/.config/google-chrome-proxy-${PORT}"
fi
mkdir -p "$CHROME_DATA_DIR"

# GUI Environment Configuration
export DISPLAY="${DISPLAY:-:0}"
if [ -z "$WAYLAND_DISPLAY" ]; then
    if [ -S /mnt/wslg/runtime-dir/wayland-0 ] || [ -S "/run/user/$(id -u 2>/dev/null || echo 1000)/wayland-0" ]; then
        export WAYLAND_DISPLAY="wayland-0"
    fi
fi
export PULSE_SERVER="${PULSE_SERVER:-/mnt/wslg/PulseServer}"

# Support foreground/exec mode if explicitly requested
if [ "${WSL_BROWSER_FOREGROUND:-0}" = "1" ]; then
    exec "$CHROME_BIN" \
        --proxy-server="socks5://127.0.0.1:${PORT}" \
        --user-data-dir="${CHROME_DATA_DIR}" \
        --no-first-run \
        --no-default-browser-check \
        --enable-features=WaylandWindowDecorations \
        "$@"
fi

# Otherwise launch in background and return immediately so xdg-open doesn't hang
nohup "$CHROME_BIN" \
    --proxy-server="socks5://127.0.0.1:${PORT}" \
    --user-data-dir="${CHROME_DATA_DIR}" \
    --no-first-run \
    --no-default-browser-check \
    --enable-features=WaylandWindowDecorations \
    "$@" >/dev/null 2>&1 &

disown $! 2>/dev/null || true
exit 0
