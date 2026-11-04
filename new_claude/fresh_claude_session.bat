@echo off
REM Drops the Claude Code session markers inherited from a parent Claude session, so this CLI instance
REM is a session of its own: without it Claude Code says "Transcript saving is off - inherited
REM CLAUDE_CODE_CHILD_SESSION marker" and the history is missing from /resume and claude --continue.
REM No setlocal on purpose: the variables are cleared in the calling bat, right before claude.exe.
REM The same lists as vless2socks/session_env.py. CLAUDE_CONFIG_DIR is set by the calling bat itself.
set "V2S_INHERITED="
if defined CLAUDECODE set "V2S_INHERITED=1"
if defined CLAUDE_CODE_CHILD_SESSION set "V2S_INHERITED=1"
if defined CLAUDE_CODE_SESSION_ID set "V2S_INHERITED=1"
set "CLAUDECODE="
set "CLAUDE_CODE_CHILD_SESSION="
set "CLAUDE_CODE_ENTRYPOINT="
set "CLAUDE_CODE_SSE_PORT="
set "CLAUDE_PID="
for %%P in (CLAUDE_CODE_SESSION_ CLAUDE_CODE_MESSAGING_ CLAUDE_CODE_PARENT_) do (
    for /f "delims==" %%V in ('set %%P 2^>nul') do set "%%V="
)
REM Tool-shell variables of that session (colourless output, non-interactive git) - only when inherited,
REM so a NO_COLOR set in Windows by the user stays.
if not defined V2S_INHERITED goto :done
for %%V in (NO_COLOR AI_AGENT GIT_EDITOR GIT_TERMINAL_PROMPT GIT_ASKPASS GCM_INTERACTIVE COREPACK_ENABLE_AUTO_PIN NoDefaultCurrentDirectoryInExePath) do set "%%V="
:done
set "V2S_INHERITED="
exit /b 0
