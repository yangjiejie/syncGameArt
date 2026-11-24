@echo off
REM ============================================================
REM  mygit 增量同步客户端 - 一键打包成 exe
REM  运行环境: 已安装 Python 3 且能联网(用于 pip 安装 pyinstaller)
REM  产物: D:\studycode\mygit\mygit_client.exe (带 GUI, 单文件)
REM ============================================================
cd /d "%~dp0client"

echo [1/2] 安装 pyinstaller ...
pip install pyinstaller
if errorlevel 1 (
    echo 安装 pyinstaller 失败, 请检查网络或手动: pip install pyinstaller
    pause
    exit /b 1
)

echo [2/2] 打包 exe (窗口模式, 单文件) ...
echo 关闭可能占用的旧 mygit_client.exe (避免文件被锁导致 BUILD FAILED) ...
taskkill /f /im mygit_client.exe >nul 2>&1
pyinstaller --onefile --windowed --name mygit_client --distpath "%~dp0" --workpath "%~dp0build_tmp" mygit_client.py

if exist "%~dp0mygit_client.exe" (
    echo.
    echo BUILD OK : %~dp0mygit_client.exe
) else (
    echo.
    echo BUILD FAILED
)

REM 清理中间产物
if exist "%~dp0build_tmp" rmdir /s /q "%~dp0build_tmp"
if exist "%~dp0mygit_client.spec" del /q "%~dp0mygit_client.spec"
pause
