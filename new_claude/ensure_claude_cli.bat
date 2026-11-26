@echo off
REM Makes sure the Claude Code CLI from npm is a working native binary, not an install stub or corrupted exe.
REM The npm package ships bin\claude.exe as a ~500-byte text placeholder; its postinstall (install.cjs)
REM hardlinks/copies the native win32 binary over it. When npm skips install scripts, the optional
REM native package is not downloaded, or a background npm auto-update fails/races on Windows (EBUSY:
REM a running claude.exe from another profile locks the binary), bin\claude.exe can remain a stub
REM ("Unsupported 16-Bit Application") or become corrupted (full-sized file whose Bun trailer mismatches
REM -> "panic(main thread): Segmentation fault").
REM Called from the Vendor_C_Socket_*.bat / Claude_Socket_*.bat launchers before the CLI starts.
REM Repair order: 1) repair_claude_cli.py (matching on-disk native / npm _cacache / retired .claude-code-*,
REM                  atomic temp swap - works while other profiles run)
REM               2) pure-batch safe copy from NATIVE (if Python is unavailable)
REM               3) install.cjs  4) npm install -g - only when no claude.exe from @anthropic-ai runs.
REM Parallel profile launches are serialized with a lock dir so only one of them repairs.
setlocal
set "SCRIPT_DIR=%~dp0"
if defined V2S_CLAUDE_PKG (
    set "PKG=%V2S_CLAUDE_PKG%"
) else (
    set "PKG=%APPDATA%\npm\node_modules\@anthropic-ai\claude-code"
)
for %%I in ("%PKG%\..") do set "SCOPE=%%~fI"
set "EXE=%PKG%\bin\claude.exe"
set "NATIVE=%PKG%\node_modules\@anthropic-ai\claude-code-win32-x64\claude.exe"
if defined V2S_CLAUDE_LOCK (
    set "LOCK=%V2S_CLAUDE_LOCK%"
) else (
    set "LOCK=%TEMP%\vless2socks_claude_cli_repair.lock"
)

call :is_healthy "%EXE%" && exit /b 0

REM --- lock: wait while another launcher is repairing (max ~3 min), then take over a stale lock
set /a WAITED=0
:lock_wait
mkdir "%LOCK%" 2>nul && goto :locked
call :is_healthy "%EXE%" && exit /b 0
if %WAITED% EQU 0 echo [..] Claude Code CLI is being repaired by another launcher - waiting...
if %WAITED% GEQ 90 (
    rmdir "%LOCK%" 2>nul
    set /a WAITED=0
    goto :lock_wait
)
set /a WAITED+=1
timeout /t 2 /nobreak >nul
goto :lock_wait

:locked
call :is_healthy "%EXE%" && goto :ok_quiet

echo [!] Claude Code CLI: binary missing or corrupted - repairing...

REM 1) Python repair helper: on-disk native / npm _cacache / retired .claude-code-* with atomic swap
set "PY=python"
if exist "C:\proj\vless2socks\.venv\Scripts\python.exe" set "PY=C:\proj\vless2socks\.venv\Scripts\python.exe"
if exist "%SCRIPT_DIR%repair_claude_cli.py" (
    "%PY%" "%SCRIPT_DIR%repair_claude_cli.py" --pkg "%PKG%"
    call :is_healthy "%EXE%" && goto :ok_quiet
)

REM 2) Pure-batch fallback: stage copy of NATIVE, verify, atomic move (works without Python)
call :is_healthy "%NATIVE%" && (
    copy /y "%NATIVE%" "%EXE%.repair.tmp" >nul 2>&1
    call :is_healthy "%EXE%.repair.tmp" && (
        if exist "%EXE%" (
            del /f /q "%EXE%" >nul 2>&1
            if exist "%EXE%" move /y "%EXE%" "%EXE%.broken.%RANDOM%" >nul 2>&1
        )
        move /y "%EXE%.repair.tmp" "%EXE%" >nul 2>&1
    )
    if exist "%EXE%.repair.tmp" del /f /q "%EXE%.repair.tmp" >nul 2>&1
    call :is_healthy "%EXE%" && goto :ok
)

REM 3) the package's own postinstall
if exist "%PKG%\install.cjs" node "%PKG%\install.cjs"
call :is_healthy "%EXE%" && goto :ok

REM 4) full npm reinstall - impossible while any claude.exe from @anthropic-ai runs (EBUSY + corrupts/stubs)
call :claude_running && (
    echo [X] Claude Code CLI repair needs "npm install -g", but claude.exe is running in other profiles
    echo     and locks the files. Close all Claude Code CLI windows and start the profile again,
    echo     or run manually after closing them:
    echo     npm install -g @anthropic-ai/claude-code --include=optional --allow-scripts=@anthropic-ai/claude-code
    goto :fail
)
call npm install -g @anthropic-ai/claude-code --include=optional --allow-scripts=@anthropic-ai/claude-code
call :is_healthy "%EXE%" && goto :ok

echo [X] Claude Code CLI repair failed. Close all Claude Code CLI windows and run manually:
echo     npm install -g @anthropic-ai/claude-code --include=optional --allow-scripts=@anthropic-ai/claude-code
:fail
rmdir "%LOCK%" 2>nul
pause
exit /b 1

:ok
echo [+] Claude Code CLI repaired.
:ok_quiet
rmdir "%LOCK%" 2>nul
exit /b 0

:is_healthy
if not exist "%~1" exit /b 1
for %%A in ("%~1") do if %%~zA LSS 1000000 exit /b 1
"%~1" --version >nul 2>&1
exit /b %ERRORLEVEL%

:claude_running
powershell -NoProfile -Command "if (Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($env:SCOPE, [StringComparison]::OrdinalIgnoreCase) }) { exit 0 } else { exit 1 }"
exit /b %ERRORLEVEL%
