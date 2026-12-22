' Launches tracker/run-watch.mjs hidden via wscript.exe (GUI subsystem) so
' Windows Task Scheduler never flashes a console window or steals focus.
' Optional first argument: log file path (default: none; stdout is discarded).
Option Explicit

Dim fso, sh, here, scriptPath, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
scriptPath = fso.BuildPath(here, "run-watch.mjs")
sh.CurrentDirectory = here

If WScript.Arguments.Count >= 1 And Len(WScript.Arguments(0)) > 0 Then
  cmd = "cmd.exe /d /c node """ & scriptPath & """ >> """ & WScript.Arguments(0) & """ 2>&1"
Else
  cmd = "node """ & scriptPath & """"
End If

' 0 = SW_HIDE, True = wait for completion so Task Scheduler tracks status & MultipleInstances=IgnoreNew.
WScript.Quit sh.Run(cmd, 0, True)
