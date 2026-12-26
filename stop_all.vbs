Set shell = CreateObject("WScript.Shell")
psCmd = "powershell.exe -NoProfile -WindowStyle Hidden -Command """ & _
        "Get-CimInstance Win32_Process | Where-Object { " & _
        "($_.Name -match 'pythonw?\.exe' -and $_.CommandLine -match 'scrcpy_(manager|guard)\.py') -or " & _
        "$_.Name -eq 'scrcpy.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"""
shell.Run psCmd, 0, False
