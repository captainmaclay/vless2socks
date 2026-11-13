@echo off
setlocal
set "HERE=%~dp0"
rem usage: run_proto.bat [--mode live^|sandbox] [--server-only] [--port N] [--keep-sandbox]   (default: live, 8765)
"%HERE%.venv\Scripts\python.exe" "%HERE%backend\app_window.py" %*
