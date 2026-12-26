@echo off
echo Installing the three Python packages Shelf Auditor needs...
py -m pip install --upgrade flask requests waitress || pip install --upgrade flask requests waitress
echo.
echo Done. Now double-click ShelfAuditor.pyw
pause
