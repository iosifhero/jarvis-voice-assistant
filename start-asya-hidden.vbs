Option Explicit
Dim fso, shell, base
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FolderExists(base & "\logs") Then fso.CreateFolder(base & "\logs")
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = base
shell.Run "cmd /c chcp 65001 >nul & python asya.py >> ""logs\console.log"" 2>&1", 0, False
