' mygit 客户端启动器 (无黑框)
' 双击此文件即可启动 GUI, 不弹出任何命令行窗口。
' 要求: 本机已安装 Python 3 (含 Tkinter, pythonw.exe 存在)。

Dim fso, shell, py
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

py = fso.BuildPath(fso.GetParentFolderName(WScript.ScriptFullName), "client\mygit_client.py")

' intWindowStyle=0 表示隐藏窗口; False=启动后不等待
shell.Run "pythonw """ & py & """", 0, False
