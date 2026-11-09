@echo off
chcp 65001 >nul
REM Silent launcher for Claude Desktop GUI Instance 5 (Port 1313)
start "" wscript.exe "C:\MyFiles\herdrCenter\run_claude_gui_5.vbs"
