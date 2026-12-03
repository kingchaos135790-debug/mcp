' Launch the memory sampler without a visible console and propagate its exit code.
Option Explicit
Dim shell, fs, ps, sampler, command
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
ps = shell.ExpandEnvironmentStrings("%SystemRoot%") & "\System32\WindowsPowerShell\v1.0\powershell.exe"
sampler = fs.BuildPath(fs.GetParentFolderName(WScript.ScriptFullName), "sample_gateway_memory.ps1")
command = Chr(34) & ps & Chr(34) & " -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File " & Chr(34) & sampler & Chr(34)
WScript.Quit shell.Run(command, 0, True)
