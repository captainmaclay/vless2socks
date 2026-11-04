@echo off
chcp 65001 >nul
title WSL CLI Claude 6 (SystemProfile 6 - Socket 1306)

REM 1. Pre-launch IP check of the pinned SystemProxy with the floating toast (bottom right)
python "C:\MyFiles\vless2socks\new_claude\verify_and_notify.py" --port 1306 --app "Vendor C WSL CLI" --profile 6
if errorlevel 1 (
    echo [BLOCKED] IP verification failed. Launch aborted to prevent leak!
    timeout /t 3 >nul
    exit /b 1
)

REM 2. Claude Code CLI inside WSL, home /home/ubuntu/.claude-6, only via 127.0.0.1:1306
wsl.exe -d Ubuntu-24.04 -u ubuntu -- bash -l /usr/local/bin/claude-cli-6 %*
