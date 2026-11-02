#!/bin/bash
# ==============================================================================
# Isolated Claude Code CLI Launcher for WSL2 - "WSL CLI Claude {INSTANCE_ID}"
# SystemProfile {INSTANCE_ID}: same home, same pinned SystemProxy as WSL GUI Claude {INSTANCE_ID}
# Network: HTTP 127.0.0.1:{HTTP_PORT} | SOCKS5 127.0.0.1:{SOCKS_PORT} (vless2socks node, mirrored WSL network)
# Home: /home/{WSL_USER}/.claude-{INSTANCE_ID}  (Claude Code config: $HOME/.claude)
# Binary: native Claude Code installed into this home ($HOME/.local/bin/claude)
# SYSTEM_PROFILE_SPEC.md 18, new_claude/howToCreate.md 2.6
# ==============================================================================

# 1. Proxy strictly through the pinned SystemProxy of this SystemProfile (I1): no other route
export HTTPS_PROXY='http://127.0.0.1:{HTTP_PORT}'
export HTTP_PROXY='http://127.0.0.1:{HTTP_PORT}'
export ALL_PROXY='socks5h://127.0.0.1:{SOCKS_PORT}'
export https_proxy="$HTTPS_PROXY"
export http_proxy="$HTTP_PROXY"
export all_proxy="$ALL_PROXY"
export NO_PROXY='localhost,127.0.0.1,::1'
export no_proxy="$NO_PROXY"

# 2. Isolated home: the same one as WSL GUI Claude {INSTANCE_ID} (login in Chrome profile {INSTANCE_ID})
export HOME="/home/{WSL_USER}/.claude-{INSTANCE_ID}"
export XDG_CONFIG_HOME="$HOME/.config"
export BROWSER="/usr/local/bin/wsl-browser-open"
export PATH="$HOME/.local/bin:$PATH"
WORKDIR="/home/{WSL_USER}/WslCli-Profile-{INSTANCE_ID}"
mkdir -m 700 -p "$HOME" "$XDG_CONFIG_HOME" "$WORKDIR" 2>/dev/null

echo "WSL CLI Claude {INSTANCE_ID} - SystemProfile {INSTANCE_ID} via 127.0.0.1:{SOCKS_PORT}"

# 3. Guard: the pinned node must carry traffic (WSL has no direct egress; without the node nothing starts)
EXIT_IP=$(curl -s --max-time 12 -x "http://127.0.0.1:{HTTP_PORT}" https://api.ipify.org 2>/dev/null)
if ! echo "$EXIT_IP" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$'; then
    echo "[BLOCKED] no exit through 127.0.0.1:{HTTP_PORT} (SystemProxy of SystemProfile {INSTANCE_ID} is down) - not starting."
    read -r -p "Press Enter to close..." _
    exit 1
fi
echo "Exit IP: $EXIT_IP"

# 4. Claude Code (native build in this home; installed by add_vendor_c_wslcli_instance.py through this node)
if ! command -v claude >/dev/null 2>&1; then
    echo "[!] Claude Code is not installed in $HOME."
    echo "    Install: python C:\\MyFiles\\vless2socks\\new_claude\\add_vendor_c_wslcli_instance.py --profile {INSTANCE_ID}"
    read -r -p "Press Enter to close..." _
    exit 1
fi

cd "$WORKDIR" || exit 1
exec claude --dangerously-skip-permissions "$@"
