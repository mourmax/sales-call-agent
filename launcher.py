"""Lanceur minuscule compilé en « Appels Prospects.exe » par install.ps1.
Il démarre l'app avec le Python de l'environnement .venv, sans console."""
import os
import subprocess
import sys
from pathlib import Path

root = Path(sys.executable).resolve().parent
pyw = root / ".venv" / "Scripts" / "pythonw.exe"
if not pyw.exists():
    import ctypes

    ctypes.windll.user32.MessageBoxW(0, f"Environnement introuvable :\n{pyw}\n\nRelance install.ps1.",
                                     "Appels prospects", 0x10)
    sys.exit(1)
subprocess.Popen([str(pyw), "-m", "enregistreur"], cwd=str(root),
                 creationflags=0x00000008 | 0x08000000)  # DETACHED_PROCESS | CREATE_NO_WINDOW
