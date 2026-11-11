@echo off
chcp 65001 >nul
:: Google Chrome of the chain chain-11 (its port is read at launch) - IP check + toast first
start "" pythonw "C:\MyFiles\vless2socks\chrome_launch.py" --chain chain-11 -- %*
