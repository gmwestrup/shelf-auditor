# Windows edition

Runs the same application as the Docker edition, on your PC.
`ShelfAuditor.pyw` starts it on `127.0.0.1:8710` (nothing is exposed to your
network) and opens it in your browser.

## The easy way: the exe

Download `ShelfAuditor-vX.Y.Z.exe` from
[Releases](https://github.com/gmwestrup/shelf-auditor/releases) and
double-click it. Nothing to install. The exe isn't signed, so Windows may say
"Windows protected your PC" the first time: choose **More info > Run anyway**.

Your connection, online sources and undo history are kept in
`%APPDATA%\ShelfAuditor`, so a newer exe picks them up.

## With Python instead

1. Install Python 3.10+ from [python.org](https://www.python.org/downloads/).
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
| `build_exe.py` | builds the exe (the Release workflow does this for you) |
| `ShelfAuditor.ico` | the app icon |
| `shelf_auditor.py` | the application (identical to the Docker edition's file) |
