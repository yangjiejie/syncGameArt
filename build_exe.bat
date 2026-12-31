@echo off
setlocal
cd /d "%~dp0"
set "ps=powershell.exe"
where pwsh.exe >nul 2>&1 && set "ps=pwsh.exe"
"%ps%" -NoProfile -File "%~dp0build.ps1" -Install %*
if errorlevel 1 (
    echo Build failed. Check the messages above.
    pause
    exit /b 1
)
pause
