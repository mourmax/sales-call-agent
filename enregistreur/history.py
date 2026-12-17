"""Onglet Historique : liste des appels enregistrés, compte-rendu et transcription."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QSplitter,
    QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from .audio import HEADER_SIZE, SAMPLE_RATE, SAMPWIDTH
from .mdrender import md_to_html
from .streaming import fmt_ts

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
_FOLDER_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{2})h(\d{2})_(.+?)(?:-\d+)?$")


@dataclass
class CallInfo:
    path: Path
    started: datetime
    prospect: str
    duration_s: float
    has_recap: bool
    diarized: bool
    search_text: str = ""

    def read(self, name: str) -> str:
        p = self.path / name
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            return ""

    @property
    def recap(self) -> str:
        return self.read("recap_final.md") or self.read("recap_live.md")

    @property
    def transcript(self) -> tuple[str, str]:
        """(texte, origine) : la meilleure transcription disponible."""
        t = self.read("transcript_diarise.md")
        if t.strip():
            return t, "haute qualité, voix séparées" if self.diarized else "haute qualité"
        return self.read("transcript_brut.txt"), "en direct"

    @property
    def status(self) -> str:
        if self.has_recap:
            return "✔"
        if (self.path / "recap_live.md").exists():
            return "récap partiel"
        return "—"


def scan_calls(root: Path) -> list[CallInfo]:
    calls = []
    if not root.exists():
        return calls
    for d in root.iterdir():
        if not d.is_dir() or not (d / "audio.wav").exists():
            continue
        meta = {}
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        m = _FOLDER_RE.match(d.name)
        started = None
        if meta.get("started"):
            try:
                started = datetime.fromisoformat(meta["started"])
            except ValueError:
                pass
        if started is None and m:
            started = datetime.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}", "%Y-%m-%d %H:%M")
        if started is None:
            started = datetime.fromtimestamp(d.stat().st_mtime)
        prospect = (meta.get("prospect") or "").strip()
        if not prospect and m:
            prospect = m.group(4).replace("-", " ").strip().capitalize()
        dur = meta.get("duration_s") or 0
        if not dur:
            try:
                dur = max(0, (d / "audio.wav").stat().st_size - HEADER_SIZE) / (SAMPLE_RATE * SAMPWIDTH)
            except OSError:
                dur = 0
        diarized = False
        try:
            diarized = bool(json.loads((d / "postcall.json").read_text(encoding="utf-8")).get("diarized"))
        except (OSError, ValueError):
            pass
        c = CallInfo(d, started, prospect or "Prospect", float(dur), (d / "recap_final.md").exists(), diarized)
        c.search_text = " ".join([c.prospect, c.recap, c.transcript[0]]).lower()
        calls.append(c)
    calls.sort(key=lambda c: c.started, reverse=True)
    return calls


class HistoryWidget(QWidget):
    COLS = ["Date", "Heure", "Prospect", "Durée", "Compte-rendu"]

    def __init__(self, root_getter: Callable[[], Path], font_pt_getter: Callable[[], int], parent=None,
                 debrief_requester: Optional[Callable[[Path], bool]] = None):
        super().__init__(parent)
        self.debrief_requester = debrief_requester
        self._debrief_busy: set[str] = set()
        self.root_getter = root_getter
        self.font_pt_getter = font_pt_getter
        self.calls: list[CallInfo] = []
        self.current: Optional[CallInfo] = None

        from .theme import card

        self.setAttribute(Qt.WA_StyledBackground, True)
        # --- gauche : recherche + liste
        left = card()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 14, 10, 12)
        ll.setSpacing(8)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍  Rechercher un prospect, un mot du compte-rendu…")
        self.search.textChanged.connect(self._fill)
        from .theme import set_icon

        refresh = QPushButton("")
        refresh.setObjectName("icon")
        refresh.setToolTip("Actualiser la liste")
        set_icon(refresh, "refresh", "accent", 16)
        refresh.clicked.connect(self.refresh)
        top.addWidget(self.search, 1)
        top.addWidget(refresh)
        ll.addLayout(top)
        self.count = QLabel("")
        self.count.setObjectName("secondary")
        ll.addWidget(self.count)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setHighlightSections(False)
        hh = self.table.horizontalHeader()
        for i in range(len(self.COLS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._on_select)
        ll.addWidget(self.table, 1)

        # --- droite : détail de l'appel
        right = card()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(18, 14, 12, 12)
        rl.setSpacing(10)
        self.title = QLabel("Sélectionne un appel")
        self.title.setObjectName("title")
        self.title.setWordWrap(True)
        rl.addWidget(self.title)
        btns = QHBoxLayout()
        self.copy_btn = QPushButton("Copier le compte-rendu")
        self.copy_btn.setObjectName("primary")
        set_icon(self.copy_btn, "copy", "white")
        self.copy_btn.clicked.connect(self._copy)
        self.copy_tr_btn = QPushButton("Copier la transcription")
        set_icon(self.copy_tr_btn, "text", "btn_text")
        self.copy_tr_btn.clicked.connect(self._copy_transcript)
        self.audio_btn = QPushButton("Écouter l'audio")
        set_icon(self.audio_btn, "play", "btn_text", 15)
        self.audio_btn.clicked.connect(lambda: self._open("audio.wav"))
        self.dir_btn = QPushButton("Dossier")
        self.dir_btn.setObjectName("tinted")
        set_icon(self.dir_btn, "folder")
        self.dir_btn.clicked.connect(lambda: self._open(""))
        self.debrief_btn = QPushButton("Générer le débrief")
        set_icon(self.debrief_btn, "refresh", "btn_text", 15)
        self.debrief_btn.setToolTip("Demande à Claude le débrief coaching de cet appel (texte seulement)")
        self.debrief_btn.clicked.connect(self._request_debrief)
        self.debrief_btn.setVisible(False)
        for b in (self.copy_btn, self.copy_tr_btn, self.audio_btn, self.dir_btn, self.debrief_btn):
            b.setEnabled(False)
            btns.addWidget(b)
        btns.addStretch(1)
        rl.addLayout(btns)
        self.tabs = QTabWidget()
        self.recap_view = QTextBrowser()
        self.transcript_view = QTextBrowser()
        self.tabs.addTab(self.recap_view, "Compte-rendu")
        self.tabs.addTab(self.transcript_view, "Transcription")
        self.debrief_view = QTextBrowser()
        self.tabs.addTab(self.debrief_view, "Débrief coaching")
        self.copilot_view = QTextBrowser()
        self.tabs.addTab(self.copilot_view, "Questions du copilote")
        rl.addWidget(self.tabs, 1)
        self.info = QLabel("")
        self.info.setObjectName("secondary")
        rl.addWidget(self.info)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(12)
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([480, 800])
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.addWidget(split)

    # ---------------------------------------------------------------
    def _dark(self) -> bool:
        from .theme import T

        return T["dark"]

    def refresh(self) -> None:
        keep = self.current.path if self.current else None
        self.calls = scan_calls(self.root_getter())
        self._fill()
        if keep:
            for row in range(self.table.rowCount()):
                if self.table.item(row, 0).data(Qt.UserRole) == str(keep):
                    self.table.selectRow(row)
                    break

    def _fill(self) -> None:
        q = self.search.text().strip().lower()
        shown = [c for c in self.calls if not q or all(w in c.search_text for w in q.split())]
        self.table.blockSignals(True)
        self.table.setRowCount(len(shown))
        for row, c in enumerate(shown):
            vals = [f"{c.started:%d/%m/%Y}", f"{c.started:%H:%M}", c.prospect, fmt_ts(c.duration_s), c.status]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, str(c.path))
                if col in (1, 3, 4):
                    it.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, it)
        self.table.blockSignals(False)
        total = sum(c.duration_s for c in self.calls)
        self.count.setText(f"{len(shown)} appel(s) affiché(s) sur {len(self.calls)} · durée totale {fmt_ts(total)}")
        if self.current and not any(c.path == self.current.path for c in shown):
            self._show(None)

    def _on_select(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        path = self.table.item(rows[0].row(), 0).data(Qt.UserRole)
        self._show(next((c for c in self.calls if str(c.path) == path), None))

    def _show(self, c: Optional[CallInfo]) -> None:
        self.current = c
        for b in (self.copy_btn, self.copy_tr_btn, self.audio_btn, self.dir_btn):
            b.setEnabled(c is not None)
        if c is None:
            self.debrief_btn.setVisible(False)
            self.title.setText("Sélectionne un appel")
            self.recap_view.clear()
            self.transcript_view.clear()
            self.debrief_view.clear()
            self.copilot_view.clear()
            self.info.setText("")
            return
        jour = JOURS[c.started.weekday()]
        self.title.setText(f"{c.prospect} — {jour} {c.started:%d/%m/%Y à %H:%M} · {fmt_ts(c.duration_s)}")
        pt = self.font_pt_getter()
        recap = c.recap
        self.copy_btn.setEnabled(bool(recap.strip()))
        self.recap_view.setHtml(md_to_html(recap or "_Pas encore de compte-rendu pour cet appel._", max(12, pt - 3),
                                           self._dark()))
        text, origin = c.transcript
        self.copy_tr_btn.setEnabled(bool(text.strip()))
        if text.strip():
            md = text if text.lstrip().startswith(("**", ">")) else "\n\n".join(text.splitlines())
            self.transcript_view.setHtml(md_to_html(md, 12, self._dark()))
        else:
            self.transcript_view.setHtml("<p><i>Pas de transcription.</i></p>")
        self.tabs.setTabText(1, f"Transcription ({origin})")
        self._show_debrief(c, bool(text.strip()))
        from .copilot import bilan_markdown

        bilan = bilan_markdown(c.read("copilote.json"))
        self.copilot_view.setHtml(md_to_html(bilan or "_Pas de suggestion du copilote enregistrée pour cet appel._",
                                             max(12, pt - 3), self._dark()))
        self.info.setText(str(c.path))

    def _show_debrief(self, c: CallInfo, has_transcript: bool) -> None:
        pt = self.font_pt_getter()
        deb = c.read("debrief.md")
        busy = str(c.path) in self._debrief_busy
        if busy:
            msg = "_Débrief en cours de génération… (une à deux minutes)_"
        elif deb:
            msg = deb
        else:
            err = c.read("debrief_erreur.txt").strip()
            msg = (f"_Le débrief a échoué ({err})._\n\nClique sur « Générer le débrief » pour réessayer." if err else
                   "_Pas de débrief pour cet appel._" + ("\n\nClique sur « Générer le débrief » pour le créer."
                                                         if has_transcript else ""))
        self.debrief_view.setHtml(md_to_html(msg, max(12, pt - 3), self._dark()))
        can = self.debrief_requester is not None and has_transcript
        self.debrief_btn.setVisible(can)
        self.debrief_btn.setEnabled(can and not busy)
        self.debrief_btn.setText("Débrief en cours…" if busy else ("Refaire le débrief" if deb else "Générer le débrief"))

    def _request_debrief(self) -> None:
        c = self.current
        if not c or not self.debrief_requester:
            return
        if (c.path / "debrief.md").exists():
            from PySide6.QtWidgets import QMessageBox

            if QMessageBox.question(self, "Refaire le débrief",
                                    "Ce débrief sera remplacé par un nouveau, calculé à partir de la transcription "
                                    "de l'appel. Continuer ?") != QMessageBox.Yes:
                return
        if self.debrief_requester(c.path):
            self._debrief_busy.add(str(c.path))
            self.tabs.setCurrentWidget(self.debrief_view)
            self._show_debrief(c, True)

    def on_debrief_done(self, d: str) -> None:
        self._debrief_busy.discard(d)
        if self.current and str(self.current.path) == d:
            self._show_debrief(self.current, True)

    def _copy(self) -> None:
        if self.current:
            QApplication.clipboard().setText(self.current.recap)
            self.info.setText("Compte-rendu copié dans le presse-papiers ✔")

    def _copy_transcript(self) -> None:
        if self.current:
            QApplication.clipboard().setText(self.current.transcript[0])
            self.info.setText("Transcription copiée dans le presse-papiers ✔")

    def _open(self, name: str) -> None:
        if self.current:
            p = self.current.path / name if name else self.current.path
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
