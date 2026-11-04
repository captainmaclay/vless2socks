"""Claude Code session markers must not leak into the CLI instances vless2socks starts.

A process started from inside a Claude Code session (its terminal, a tool call, a launcher restarted by it)
inherits CLAUDECODE, CLAUDE_CODE_CHILD_SESSION, CLAUDE_CODE_SESSION_ID ... A `claude` started with them
thinks it is a child session: "Transcript saving is off - inherited CLAUDE_CODE_CHILD_SESSION marker",
its history is not saved and is missing from /resume and claude --continue.

The GUI and the Profiles console drop the markers at start (every child - .lnk, .bat, Chrome - then gets
a clean environment); the CLI bats drop them once more right before claude.exe
(new_claude/fresh_claude_session.bat), for a bat run straight from a Claude terminal.

CLAUDE_CONFIG_DIR / CLAUDE_SECURESTORAGE_CONFIG_DIR stay: each CLI bat sets its own, and the cleanup
scripts use the inherited one to protect the profile the calling session runs in.
"""

from __future__ import annotations

import os
from typing import MutableMapping, Optional

__all__ = ["SESSION_MARKERS", "SESSION_PREFIXES", "TOOL_SHELL_VARS", "is_session_marker", "scrub_session_env"]

SESSION_MARKERS = frozenset({
    "CLAUDECODE",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SSE_PORT",
    "CLAUDE_PID",
})
#: whole families: CLAUDE_CODE_SESSION_ID / _ATTENDED, CLAUDE_CODE_MESSAGING_SOCKET / _TOKEN, ...
SESSION_PREFIXES = ("CLAUDE_CODE_SESSION_", "CLAUDE_CODE_MESSAGING_", "CLAUDE_CODE_PARENT_")


#: What Claude Code's tool shell adds for its non-interactive commands (04.11.2026). Dropped only together
#: with the markers - proof the environment is inherited from that shell, so a NO_COLOR the user set
#: in Windows stays. Inherited, they made a new CLI colourless (white logo) and git non-interactive.
TOOL_SHELL_VARS = frozenset({
    "NO_COLOR", "AI_AGENT", "GIT_EDITOR", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS", "GCM_INTERACTIVE",
    "COREPACK_ENABLE_AUTO_PIN", "NODEFAULTCURRENTDIRECTORYINEXEPATH",
})


def is_session_marker(name: str) -> bool:
    n = name.upper()                                   # Windows env names are case-insensitive
    return n in SESSION_MARKERS or n.startswith(SESSION_PREFIXES)


def scrub_session_env(env: Optional[MutableMapping[str, str]] = None) -> list[str]:
    """Remove the markers from `env` (os.environ by default) and, when there were any, the tool-shell
    variables of that session too; returns the removed names."""
    env = os.environ if env is None else env
    removed = [k for k in list(env) if is_session_marker(k)]
    if removed:
        removed += [k for k in list(env) if k.upper() in TOOL_SHELL_VARS]
    for k in removed:
        env.pop(k, None)
    return removed
