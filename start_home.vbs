Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = baseDir
shell.Environment("PROCESS")("ADB_LIBUSB") = "1"
cmd = "pythonw.exe -B """ & baseDir & "\scrcpy_manager.py"" --profile home"
shell.Run cmd, 0, False
