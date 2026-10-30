@echo off
REM 未打包前直接以 Python 启动 GUI (需 Python 3 + Tkinter)
cd /d "%~dp0"
python "%~dp0client\mygit_client.py"
if errorlevel 1 (
    echo 启动失败: 请确认已安装 Python 3 (含 Tkinter)。
    pause
)
