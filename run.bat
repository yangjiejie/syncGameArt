@echo off
REM 未打包前以 Python 启动 GUI (用 pythonw 避免黑框; 窗口会自动关闭)
cd /d "%~dp0"
start "" pythonw "%~dp0client\mygit_client.py"
if errorlevel 1 (
    echo 启动失败: 请确认已安装 Python 3 (含 Tkinter, pythonw.exe 存在)。
    pause
)
