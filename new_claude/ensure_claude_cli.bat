@echo off
REM Makes sure the Claude Code CLI from npm is the real native binary, not the install stub.
REM The npm package ships bin\claude.exe as a ~500-byte text placeholder; its postinstall (install.cjs)
REM hardlinks/copies the native win32 binary over it. When npm skips install scripts, the optional
REM native package is not downloaded, or an npm update fails (EBUSY: a running claude.exe from another
REM profile locks the hardlinked binary), the stub stays and Windows reports "Unsupported 16-Bit Application".
REM Called from the Vendor_C_Socket_*.bat / Claude_Socket_*.bat launchers before the CLI starts.
REM Repair order: 1) copy the native exe that is already on disk (no npm, works while other profiles run)
REM               2) install.cjs  3) npm install -g - only when no claude.exe from the package is running.
REM Parallel profile launches are serialized with a lock dir so only one of them repairs.
setlocal
set "PKG=%APPDATA%\npm\node_modules\@anthropic-ai\claude-code"
set "EXE=%PKG%\bin\claude.exe"
set "NATIVE=%PKG%\node_modules\@anthropic-ai\claude-code-win32-x64\claude.exe"
set "LOCK=%TEMP%\vless2socks_claude_cli_repair.lock"

call :is_native "%EXE%" && exit /b 0

REM --- lock: wait while another launcher is repairing (max ~3 min), then take over a stale lock
set /a WAITED=0
:lock_wait
mkdir "%LOCK%" 2>nul && goto :locked
call :is_native "%EXE%" && exit /b 0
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
call :is_native "%EXE%" && goto :ok_quiet

echo [!] Claude Code CLI: native binary missing ^(npm left the install stub^) - repairing...

REM 1) native binary already on disk - copy it over the stub (no npm, no lock conflicts)
call :is_native "%NATIVE%" && (
    copy /y "%NATIVE%" "%EXE%" >nul 2>&1
    call :is_native "%EXE%" && goto :ok
)

REM 2) the package's own postinstall
if exist "%PKG%\install.cjs" node "%PKG%\install.cjs"
call :is_native "%EXE%" && goto :ok

REM 3) full npm reinstall - impossible while any claude.exe from the package runs (EBUSY + leaves a stub)
call :claude_running && (
    echo [X] Claude Code CLI repair needs "npm install -g", but claude.exe is running in other profiles
    echo     and locks the files. Close all Claude Code CLI windows and start the profile again,
    echo     or run manually after closing them:
    echo     npm install -g @anthropic-ai/claude-code --include=optional --allow-scripts=@anthropic-ai/claude-code
    goto :fail
)
call npm install -g @anthropic-ai/claude-code --include=optional --allow-scripts=@anthropic-ai/claude-code
call :is_native "%EXE%" && goto :ok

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

:is_native
if not exist "%~1" exit /b 1
for %%A in ("%~1") do if %%~zA LSS 1000000 exit /b 1
exit /b 0

:claude_running
powershell -NoProfile -Command "if (Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($env:PKG, [StringComparison]::OrdinalIgnoreCase) }) { exit 0 } else { exit 1 }"
exit /b %ERRORLEVEL%
