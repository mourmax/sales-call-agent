"""Dossier d'un appel : appels/AAAA-MM-JJ_HHhMM_nom-prospect/."""
from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from .streaming import fmt_ts


def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s[:60] or "prospect"


def folder_name(started: datetime, prospect: str) -> str:
    return f"{started:%Y-%m-%d_%Hh%M}_{slugify(prospect)}"


def create_call_dir(root: Path, started: datetime, prospect: str) -> Path:
    base = root / folder_name(started, prospect)
    d, i = base, 2
    while d.exists():
        d = base.with_name(f"{base.name}-{i}")
        i += 1
    d.mkdir(parents=True)
    return d


def rename_call_dir(d: Path, started: datetime, prospect: str) -> Path:
    """Renomme si le nom du prospect a changé pendant l'appel (fichiers fermés)."""
    target = d.parent / folder_name(started, prospect)
    if target == d or target.exists():
        return d
    try:
        os.replace(d, target)
        return target
    except OSError:
        return d


class TranscriptLog:
    """transcript_brut.txt écrit ligne par ligne (survit à un plantage)."""

    def __init__(self, path: Path):
        self.path = path
        self.lines: list[tuple[float, str]] = []
        self._f = open(path, "a", encoding="utf-8")

    def add(self, start_s: float, text: str) -> str:
        line = f"[{fmt_ts(start_s)}] {text}"
        self.lines.append((start_s, text))
        self._f.write(line + "\n")
        self._f.flush()
        return line

    def text(self) -> str:
        return "\n".join(f"[{fmt_ts(t)}] {x}" for t, x in sorted(self.lines))

    def close(self) -> None:
        if not self._f.closed:
            self._f.close()


def unfinished_calls(root: Path) -> list[Path]:
    """Appels avec audio mais sans compte-rendu final (plantage, PC éteint…)."""
    out = []
    if not root.exists():
        return out
    for d in sorted(root.iterdir()):
        if d.is_dir() and (d / "audio.wav").exists() and not (d / "recap_final.md").exists():
            out.append(d)
    return out
