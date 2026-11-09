@echo off
chcp 65001 >nul
title Vendor C Code (Instance 5 - Socket 1313)

REM 1. Pre-launch IP Verification with Mac UI floating notification (Research Sandbox)
python "C:\MyFiles\vless2socks\new_claude\verify_and_notify.py" --port 1313 --app "Vendor C CLI" --profile 5
if errorlevel 1 (
    echo [BLOCKED] IP verification failed. Launch aborted to prevent leak!
    timeout /t 3 >nul
    exit /b 1
)

REM 2. Vendor C Code CLI strictly via socket 127.0.0.1:1313
set HTTP_PROXY=http://127.0.0.1:1313
set HTTPS_PROXY=http://127.0.0.1:1313
set ALL_PROXY=http://127.0.0.1:1313
set http_proxy=http://127.0.0.1:1313
set https_proxy=http://127.0.0.1:1313
set all_proxy=http://127.0.0.1:1313
set NO_PROXY=

REM Isolated configuration directory for profile 5
set CLAUDE_CONFIG_DIR=C:\Users\Admin\.claude-5
set CLAUDE_SECURESTORAGE_CONFIG_DIR=C:\Users\Admin\.claude-5
if not exist "%CLAUDE_CONFIG_DIR%" mkdir "%CLAUDE_CONFIG_DIR%"

REM 3. Synchronize Vendor C profile metadata with vless2socks
python "C:\MyFiles\vless2socks\vendor_c_sync.py" --port 1313 --quiet

cd /d "C:\Vendor-C-Profiles\Cli-Profile-5"
call "C:\MyFiles\vless2socks\new_claude\ensure_claude_cli.bat" || exit /b 1
call "C:\MyFiles\vless2socks\new_claude\fresh_claude_session.bat"
"C:\Users\Admin\AppData\Roaming\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe" --dangerously-skip-permissions %*

REM 4. Update status on exit in case session state changed
python "C:\MyFiles\vless2socks\vendor_c_sync.py" --port 1313 --quiet
