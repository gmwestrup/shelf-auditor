#!/usr/bin/env python3
"""Build ShelfAuditor-vX.Y.Z.exe: one file, no Python needed on the PC that runs it.

    pip install flask requests waitress pyinstaller
    python windows/build_exe.py

The result is in dist/. Run it on Windows; the Release workflow does this for you.
"""
import pathlib
import re
import subprocess
import sys

here = pathlib.Path(__file__).resolve().parent
root = here.parent
version = re.search(r'^__version__ = "([^"]+)"', (here / "shelf_auditor.py").read_text(encoding="utf-8"), re.M).group(1)
name = f"ShelfAuditor-v{version}"
build = root / "build"
build.mkdir(exist_ok=True)

# What Windows shows under Properties > Details
numbers = ", ".join(version.split(".") + ["0"])
info = build / "version_info.txt"
info.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({numbers}), prodvers=({numbers})),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('ProductName', 'Shelf Auditor'),
    StringStruct('FileDescription', 'Shelf Auditor'),
    StringStruct('FileVersion', '{version}'),
    StringStruct('ProductVersion', '{version}'),
    StringStruct('OriginalFilename', '{name}.exe'),
    StringStruct('LegalCopyright', 'George Westrup, MIT License')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])])
""", encoding="utf-8")

cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
       "--name", name, "--paths", str(here), "--hidden-import", "waitress",
       "--add-data", f"{here / 'ShelfAuditor.ico'}{';' if sys.platform == 'win32' else ':'}.",
       "--distpath", str(root / "dist"), "--workpath", str(build), "--specpath", str(build)]
if sys.platform == "win32":
    cmd += ["--icon", str(here / "ShelfAuditor.ico"), "--version-file", str(info)]
subprocess.run(cmd + [str(here / "ShelfAuditor.pyw")], check=True)
print("built", root / "dist" / name)
