@echo off
chcp 65001 >nul
:: Google Chrome via SOCKS5 socket 127.0.0.1:1199 - IP check + toast first (chrome_launch.py)
start "" pythonw "C:\MyFiles\vless2socks\chrome_launch.py" --port 1199 -- %*
