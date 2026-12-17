"""Rend les DLL CUDA (cuBLAS / cuDNN installées par pip) visibles sous Windows."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def add_cuda_dll_dirs() -> None:
    if os.name != "nt":
        return
    candidates = []
    for sp in sys.path:
        p = Path(sp)
        nv = p / "nvidia"
        if nv.is_dir():
            candidates += [d / "bin" for d in nv.iterdir() if (d / "bin").is_dir()]
        tl = p / "torch" / "lib"
        if tl.is_dir():
            candidates.append(tl)
    seen = set()
    for d in candidates:
        s = str(d.resolve())
        if s in seen:
            continue
        seen.add(s)
        try:
            os.add_dll_directory(s)
        except OSError:
            pass
        # ctranslate2 charge cuBLAS/cuDNN via LoadLibrary → le PATH compte aussi
        os.environ["PATH"] = s + os.pathsep + os.environ.get("PATH", "")
