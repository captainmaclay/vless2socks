#!/bin/bash
# ==============================================================================
# /usr/local/bin/claude-desktop
# Smart wrapper for Claude Desktop protocol handler (claude://) and CLI invocations.
# Forwards URLs to the currently active isolated instance (or matches Chrome proxy port)
# so Electron's SingleInstanceLock passes the 'second-instance' event with SSO token.
# ==============================================================================

set -e

REAL_CLAUDE="/usr/lib/claude-desktop/claude-desktop"
LOG_FILE="/tmp/claude-desktop-handler.log"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [PID $$] $*" >> "$LOG_FILE" 2>/dev/null || true
}

log "claude-desktop wrapper invoked with args: $*"
log "  PPID=$PPID, caller: $(ps -p "$PPID" -o args= 2>/dev/null || true)"

# 0. If already invoked with full instance arguments (e.g. from claude-gui launcher),
# pass directly through without duplicating --user-data-dir or --proxy-server
for arg in "$@"; do
    if [[ "$arg" == --user-data-dir=* ]]; then
        log "  Direct pass-through to $REAL_CLAUDE (already configured with --user-data-dir)"
        exec "$REAL_CLAUDE" "$@"
    fi
done

# 1. Normalize claude:// URL arguments
ARGS=()
for arg in "$@"; do
    if [[ "$arg" =~ ^claude:// ]]; then
        normalized="$arg"
        # Fix /sso-callback/desktop-app -> /sso-callback (app.asar requires exact /sso-callback pathname)
        normalized="${normalized//\/sso-callback\/desktop-app/\/sso-callback}"
        # Ensure host is claude.ai if it was just claude://sso-callback
        if [[ "$normalized" =~ ^claude://sso-callback ]]; then
            normalized="claude://claude.ai/${normalized#claude://}"
        fi
        log "  Normalized URL: $arg -> $normalized"
        ARGS+=("$normalized")
    else
        ARGS+=("$arg")
    fi
done

# Deployed instance launchers are the registry of id <-> socket <-> home (claude-gui-<id>)
GUI_BIN_DIR="${CLAUDE_GUI_BIN_DIR:-/usr/local/bin}"
launcher_by_port() {
    local f
    for f in "$GUI_BIN_DIR"/claude-gui-*; do
        [[ "$f" =~ /claude-gui-[A-Za-z0-9_-]+$ ]] || continue
        grep -qF -- "--proxy-server=\"socks5://127.0.0.1:$1\"" "$f" 2>/dev/null && { echo "$f"; return 0; }
    done
    return 1
}

# 2. Find target instance
TARGET_DATA_DIR=""
TARGET_PROXY=""

# Method A: Trace caller process tree (e.g. Chrome with --user-data-dir=...google-chrome-proxy-<port>)
CUR_PID="$PPID"
DEPTH=0
CALLER_PORT=""
while [ -n "$CUR_PID" ] && [ "$CUR_PID" -gt 1 ] && [ "$DEPTH" -lt 6 ]; do
    CMD_LINE=$(ps -p "$CUR_PID" -o args= 2>/dev/null || true)
    if echo "$CMD_LINE" | grep -q 'google-chrome-proxy-'; then
        CALLER_PORT=$(echo "$CMD_LINE" | grep -oE 'google-chrome-proxy-[0-9]+' | grep -oE '[0-9]+' | head -1)
        [ -n "$CALLER_PORT" ] && break
    elif echo "$CMD_LINE" | grep -q 'socks5://127.0.0.1:'; then
        CALLER_PORT=$(echo "$CMD_LINE" | grep -oE '127.0.0.1:[0-9]+' | cut -d: -f2 | head -1)
        [ -n "$CALLER_PORT" ] && break
    fi
    CUR_PID=$(awk '{print $4}' "/proc/$CUR_PID/stat" 2>/dev/null || true)
    DEPTH=$((DEPTH + 1))
done

# Method A2: Chrome hands claude:// to xdg-open -> systemd --user, so the tree above usually
# ends at systemd. Match the login hop_nonce recorded by wsl-browser-open, then the last SSO launch.
SSO_ROUTES_DIR="/tmp/claude-sso-routes"
if [ -z "$CALLER_PORT" ]; then
    NONCE=$(printf '%s\n' "${ARGS[@]}" | grep -oE 'hop_nonce=[A-Za-z0-9_-]+' | head -1 | cut -d= -f2 || true)
    if [ -n "$NONCE" ] && [ -f "$SSO_ROUTES_DIR/nonce-$NONCE" ]; then
        CALLER_PORT=$(head -1 "$SSO_ROUTES_DIR/nonce-$NONCE" | tr -dc '0-9')
        [ -n "$CALLER_PORT" ] && log "  SSO route by hop_nonce: port $CALLER_PORT"
    fi
fi
if [ -z "$CALLER_PORT" ] && [ -f "$SSO_ROUTES_DIR/last" ]; then
    read -r LAST_PORT LAST_TS < "$SSO_ROUTES_DIR/last" || true
    if [ -n "$LAST_TS" ] && [ $(( $(date +%s) - LAST_TS )) -le 900 ] 2>/dev/null; then
        CALLER_PORT=$(echo "$LAST_PORT" | tr -dc '0-9')
        [ -n "$CALLER_PORT" ] && log "  SSO route by last browser launch ($(( $(date +%s) - LAST_TS ))s ago): port $CALLER_PORT"
    fi
fi

if [ -n "$CALLER_PORT" ]; then
    log "  Caller associated with SOCKS5 port: $CALLER_PORT"
    # Find running claude-desktop matching this port
    PORT_LINE=$(ps -eo args 2>/dev/null | grep -E "claude-desktop.*--proxy-server=socks5://127.0.0.1:${CALLER_PORT}( |$)" | grep -v -- '--type=' | grep -v 'grep' | head -1 || true)
    if [ -n "$PORT_LINE" ]; then
        TARGET_DATA_DIR=$(echo "$PORT_LINE" | grep -oE -- '--user-data-dir=[^ ]+' | head -n 1 | cut -d= -f2-)
        TARGET_PROXY=$(echo "$PORT_LINE" | grep -oE -- '--proxy-server=[^ ]+' | head -n 1 | cut -d= -f2-)
        log "  Found running Claude for port $CALLER_PORT: data-dir=$TARGET_DATA_DIR"
    else
        # Not running: start it through its own launcher (keyring, runtime dir, window control),
        # found by the socket in the deployed launchers, so any id <-> port pairing works.
        LAUNCHER=$(launcher_by_port "$CALLER_PORT" || true)
        if [ -n "$LAUNCHER" ]; then
            log "  Claude for port $CALLER_PORT is not running, starting $LAUNCHER"
            exec "$LAUNCHER" "${ARGS[@]}"
        fi
        log "  No launcher for port $CALLER_PORT in $GUI_BIN_DIR"
    fi
fi

# Method B: exactly one running instance - it is the only one that can own this callback
if [ -z "$TARGET_DATA_DIR" ]; then
    RUNNING_LINES=$(ps -eo args 2>/dev/null | grep -E 'claude-desktop.*--user-data-dir=' | grep -v -- '--type=' | grep -v 'grep' || true)
    if [ -n "$RUNNING_LINES" ] && [ "$(echo "$RUNNING_LINES" | wc -l)" -eq 1 ]; then
        TARGET_DATA_DIR=$(echo "$RUNNING_LINES" | grep -oE -- '--user-data-dir=[^ ]+' | head -n 1 | cut -d= -f2-)
        TARGET_PROXY=$(echo "$RUNNING_LINES" | grep -oE -- '--proxy-server=[^ ]+' | head -n 1 | cut -d= -f2-)
        log "  Fallback to the only running Claude: data-dir=$TARGET_DATA_DIR, proxy=$TARGET_PROXY"
    fi
fi

# Method C: base WSL socket (/etc/profile.d/herdr_claude_env.sh) and its launcher
if [ -z "$TARGET_DATA_DIR" ]; then
    BASE_PORT=$(grep -oE "ALL_PROXY='?socks5h?://127\.0\.0\.1:[0-9]+" /etc/profile.d/herdr_claude_env.sh 2>/dev/null | grep -oE '[0-9]+$' | head -1 || true)
    LAUNCHER=$( [ -n "$BASE_PORT" ] && launcher_by_port "$BASE_PORT" || true)
    if [ -n "$LAUNCHER" ]; then
        log "  Cannot tell the instance, using the base socket $BASE_PORT: $LAUNCHER"
        exec "$LAUNCHER" "${ARGS[@]}"
    fi
    log "  error: cannot determine target instance (no route, several or no instances running, no base launcher)"
    exit 1
fi

# Sanitize variables to ensure single-line values without accidental newlines
TARGET_DATA_DIR=$(echo "$TARGET_DATA_DIR" | head -n 1 | tr -d '\r\n')
TARGET_PROXY=$(echo "$TARGET_PROXY" | head -n 1 | tr -d '\r\n')

# 3. Setup environment and forward to real binary
export DISPLAY="${DISPLAY:-:0}"
if [ -z "$WAYLAND_DISPLAY" ]; then
    if [ -S /mnt/wslg/runtime-dir/wayland-0 ] || [ -S "/run/user/$(id -u 2>/dev/null || echo 1000)/wayland-0" ]; then
        export WAYLAND_DISPLAY="wayland-0"
    fi
fi
export PULSE_SERVER="${PULSE_SERVER:-/mnt/wslg/PulseServer}"

# Set HOME to isolated instance home
if [ -n "$TARGET_DATA_DIR" ]; then
    INST_HOME=$(dirname "$(dirname "$TARGET_DATA_DIR")")
    if [ -d "$INST_HOME" ]; then
        export HOME="$INST_HOME"
        export XDG_CONFIG_HOME="$INST_HOME/.config"
    fi
fi

log "  Executing: $REAL_CLAUDE --user-data-dir=$TARGET_DATA_DIR ${TARGET_PROXY:+--proxy-server=$TARGET_PROXY} ${ARGS[*]}"

exec "$REAL_CLAUDE" \
    --no-sandbox \
    --user-data-dir="$TARGET_DATA_DIR" \
    ${TARGET_PROXY:+--proxy-server="$TARGET_PROXY"} \
    "${ARGS[@]}"
