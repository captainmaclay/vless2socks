@echo off
REM Makes sure the Claude Code CLI from npm is the real native binary, not the install stub.
REM The npm package ships bin\claude.exe as a ~500-byte text placeholder; its postinstall (install.cjs)
REM copies the native win32 binary over it. When npm skips install scripts (npm allow-scripts, --ignore-scripts)
REM or the optional native package is not downloaded, the stub stays and Windows reports
REM "Unsupported 16-Bit Application". Called from the Vendor_C_Socket_*.bat launchers before the CLI starts.
setlocal
set "PKG=%APPDATA%\npm\node_modules\@anthropic-ai\claude-code"
set "EXE=%PKG%\bin\claude.exe"

call :is_native && exit /b 0

echo [!] Claude Code CLI: native binary missing ^(npm left the install stub^) - repairing...
if exist "%PKG%\install.cjs" node "%PKG%\install.cjs"
call :is_native && goto :ok

call npm install -g @anthropic-ai/claude-code --include=optional --allow-scripts=@anthropic-ai/claude-code
call :is_native && goto :ok

echo [X] Claude Code CLI repair failed. Run manually:
echo     npm install -g @anthropic-ai/claude-code --allow-scripts=@anthropic-ai/claude-code
pause
exit /b 1

:ok
echo [+] Claude Code CLI repaired.
exit /b 0

:is_native
if not exist "%EXE%" exit /b 1
for %%A in ("%EXE%") do if %%~zA LSS 1000000 exit /b 1
exit /b 0
