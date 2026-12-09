' Start the Intel Bureau workbench with zero console window on Windows 11 26H2.
' ASCII only on purpose: parsed cleanly by Windows Script Host under any code page.
' Priority 1: Direct Win32 GUI chain (wscript.exe -> .venv\Scripts\pythonw.exe -> launch-gui.py),
'             eliminating powershell.exe / conhost.exe / WindowsTerminal.exe completely.
' Priority 2: Fallback to scripts\start.ps1 -Gui when .venv is not installed yet.
Option Explicit

Dim sh, fso, here, rootDir, pywPath, guiScript, args, i, a, cmd
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
rootDir = fso.GetParentFolderName(here)
sh.CurrentDirectory = rootDir

args = ""
For i = 0 To WScript.Arguments.Count - 1
  a = WScript.Arguments(i)
  If InStr(a, " ") > 0 Then
    args = args & " """ & Replace(a, """", """""") & """"
  Else
    args = args & " " & a
  End If
Next

pywPath = rootDir & "\.venv\Scripts\pythonw.exe"
guiScript = here & "\launch-gui.py"
If fso.FileExists(pywPath) And fso.FileExists(guiScript) Then
  cmd = """" & pywPath & """ -X utf8 """ & guiScript & """" & args
  sh.Run cmd, 0, False
  WScript.Quit 0
End If

cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & here & "\start.ps1"" -Gui" & args
sh.Run cmd, 0, False
WScript.Quit 0
