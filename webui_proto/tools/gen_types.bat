@echo off
rem usage: tools\gen_types.bat [--check]
setlocal
set "HERE=%~dp0"
"%HERE%..\.venv\Scripts\python.exe" "%HERE%gen_types.py" %*
exit /b %ERRORLEVEL%
