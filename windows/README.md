# Windows edition

Runs the same application as the Docker edition, on your PC.
`ShelfAuditor.pyw` starts it on `127.0.0.1:8710` (nothing is exposed to your
network) and opens it in your browser.

## Setup

1. Install Python 3.9+ from [python.org](https://www.python.org/downloads/).
   Tick **"Add Python to PATH"** during install.
2. Double-click `install-requirements.bat` (installs `flask`, `requests` and
   `waitress`, the only three packages needed).
3. Double-click `ShelfAuditor.pyw`.

*(Optional)* double-click `create-desktop-shortcut.bat` to get a Desktop icon.

A small status window appears and your browser opens. Close the status window
to stop.

## Files in this folder

| File | Purpose |
|---|---|
| `ShelfAuditor.pyw` | double-click to run |
| `install-requirements.bat` | one-time package install |
| `create-desktop-shortcut.bat` | optional: puts an icon on your Desktop |
| `ShelfAuditor.ico` | the app icon |
| `shelf_auditor.py` | the application (identical to the Docker edition's file) |
