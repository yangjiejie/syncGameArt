@echo off
cd /d "%~dp0"
if not exist "%~dp0mygit_client.exe" (
    echo Missing mygit_client.exe. Run build_exe.bat first.
    pause
    exit /b 1
)
start "" "%~dp0mygit_client.exe"
