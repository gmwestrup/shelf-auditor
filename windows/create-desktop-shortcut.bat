@echo off
rem Creates a "Shelf Auditor" shortcut on your Desktop with the app icon.
set "HERE=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Shelf Auditor.lnk'); $s.TargetPath='%HERE%ShelfAuditor.pyw'; $s.WorkingDirectory='%HERE%'; $s.IconLocation='%HERE%ShelfAuditor.ico'; $s.Description='Shelf Auditor'; $s.Save()"
echo.
echo Done - look for "Shelf Auditor" on your Desktop.
pause
