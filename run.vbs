Option Explicit
Dim fso, shell, exe
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = fso.GetParentFolderName(WScript.ScriptFullName)
exe = fso.BuildPath(shell.CurrentDirectory, "mygit_client.exe")
If fso.FileExists(exe) Then
    shell.Run """" & exe & """", 1, False
Else
    MsgBox "Missing mygit_client.exe. Run build_exe.bat first.", vbExclamation, "mygit"
End If
