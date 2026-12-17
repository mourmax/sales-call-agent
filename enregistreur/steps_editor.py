"""Éditeur d'étapes : un champ par étape, ajout, suppression, réordonnancement.

Sert pour les trames (une étape = un intitulé) et pour l'introduction (une étape = un titre + la phrase à dire).
Le stockage reste du texte, une étape par ligne (« Titre | phrase » pour l'introduction) : rien ne change
dans la config, seul l'affichage est plus clair.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)


class _GrowingText(QTextEdit):
    """Zone de texte qui grandit avec son contenu (pas de barre de défilement interne)."""

    def __init__(self, placeholder: str = ""):
        super().__init__()
        self.setObjectName("stepfield")
        self.setAcceptRichText(False)
        self.setPlaceholderText(placeholder)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(1)
        self.document().contentsChanged.connect(self._fit)
        self._fit()

    def _fit(self):
        m = self.contentsMargins()
        h = int(self.document().size().height()) + m.top() + m.bottom() + 4
        self.setFixedHeight(max(36, h))

    def resizeEvent(self, e):  # noqa: N802 (API Qt)
        super().resizeEvent(e)
        self.document().setTextWidth(self.viewport().width())
        self._fit()

    def keyPressEvent(self, e):  # noqa: N802
        # Entrée valide la phrase (une phrase = une ligne) ; Maj+Entrée reste interdit pour garder le format
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            e.ignore()
            row = self._row()
            if row is not None:
                row.enter_pressed.emit()
            return
        super().keyPressEvent(e)

    def _row(self):
        w = self.parentWidget()
        while w is not None and not isinstance(w, _Row):
            w = w.parentWidget()
        return w


def _tool(text: str, tip: str) -> QPushButton:
    b = QPushButton(text)
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setCursor(Qt.PointingHandCursor)
    b.setFixedSize(30, 30)
    b.setStyleSheet("QPushButton { padding: 0; min-height: 0; border-radius: 8px; font-size: 11pt; }")
    return b


class _Row(QFrame):
    enter_pressed = Signal()

    def __init__(self, with_title: bool, title_ph: str, text_ph: str):
        super().__init__()
        self.setObjectName("steprow")
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.num = QLabel()
        self.num.setFixedWidth(24)
        self.num.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.num.setObjectName("secondary")
        h.addWidget(self.num, 0, Qt.AlignTop if with_title else Qt.AlignVCenter)
        self.title = None
        if with_title:
            self.title = QLineEdit()
            self.title.setPlaceholderText(title_ph)
            self.title.setFixedWidth(250)
            self.title.returnPressed.connect(self.enter_pressed.emit)
            h.addWidget(self.title, 0, Qt.AlignTop)
            self.text = _GrowingText(text_ph)
        else:
            self.text = QLineEdit()
            self.text.setPlaceholderText(text_ph)
            self.text.returnPressed.connect(self.enter_pressed.emit)
        h.addWidget(self.text, 1)
        self.up = _tool("↑", "Monter l'étape")
        self.down = _tool("↓", "Descendre l'étape")
        self.rm = _tool("✕", "Supprimer l'étape")
        for b in (self.up, self.down, self.rm):
            h.addWidget(b, 0, Qt.AlignTop if with_title else Qt.AlignVCenter)

    def value(self) -> tuple[str, str]:
        t = self.title.text().strip().replace("|", "/") if self.title else ""
        x = self.text.toPlainText() if isinstance(self.text, QTextEdit) else self.text.text()
        return t, " ".join(x.split())

    def set_value(self, title: str, text: str) -> None:
        if self.title:
            self.title.setText(title)
            self.title.setCursorPosition(0)
        if isinstance(self.text, QTextEdit):
            self.text.setPlainText(text)
        else:
            self.text.setText(text)

    def focus_text(self) -> None:
        (self.title if self.title and not self.title.text() else self.text).setFocus()


class StepsEditor(QWidget):
    """Liste d'étapes éditables. with_title=True : titre + phrase (format « Titre | phrase »)."""

    changed = Signal()

    def __init__(self, with_title: bool = False, add_label: str = "+ Ajouter une étape",
                 title_ph: str = "Titre", text_ph: str = "Intitulé de l'étape", parent=None):
        super().__init__(parent)
        self.with_title = with_title
        self.title_ph, self.text_ph = title_ph, text_ph
        self.rows: list[_Row] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        box = QWidget()
        self.lay = QVBoxLayout(box)
        self.lay.setContentsMargins(0, 0, 8, 0)
        self.lay.setSpacing(6)
        self.lay.addStretch(1)
        self.scroll.setWidget(box)
        v.addWidget(self.scroll, 1)
        bar = QHBoxLayout()
        self.add_btn = QPushButton(add_label)
        self.add_btn.setObjectName("link")
        self.add_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn.clicked.connect(lambda: self.add_step(focus=True))
        bar.addWidget(self.add_btn)
        bar.addStretch(1)
        self.count_label = QLabel()
        self.count_label.setObjectName("secondary")
        bar.addWidget(self.count_label)
        v.addLayout(bar)

    # ---- valeurs
    def steps(self) -> list[tuple[str, str]]:
        return [r.value() for r in self.rows if r.value()[1]]

    def set_steps(self, steps: list[tuple[str, str]]) -> None:
        for r in self.rows:
            r.hide()
            r.setParent(None)
            r.deleteLater()
        self.rows = []
        for t, x in steps:
            self.add_step(t, x)
        self._renumber()

    def toPlainText(self) -> str:  # noqa: N802 (même API qu'un champ texte)
        if self.with_title:
            return "\n".join(f"{t} | {x}" if t else x for t, x in self.steps())
        return "\n".join(x for _, x in self.steps())

    def setPlainText(self, text: str) -> None:  # noqa: N802
        steps = []
        for line in (text or "").splitlines():
            line = line.strip(" -•\t")
            if not line:
                continue
            if self.with_title:
                t, sep, x = line.partition("|")
                steps.append((t.strip(), x.strip()) if sep else ("", t.strip()))
            else:
                steps.append(("", line))
        self.set_steps(steps)

    # ---- édition
    def add_step(self, title: str = "", text: str = "", after: _Row | None = None, focus: bool = False) -> _Row:
        r = _Row(self.with_title, self.title_ph, self.text_ph)
        r.set_value(title, text)
        i = self.rows.index(after) + 1 if after in self.rows else len(self.rows)
        self.rows.insert(i, r)
        self.lay.insertWidget(i, r)
        r.up.clicked.connect(lambda: self._move(r, -1))
        r.down.clicked.connect(lambda: self._move(r, 1))
        r.rm.clicked.connect(lambda: self._remove(r))
        # Entrée sur une étape : nouvelle étape juste en dessous, comme dans une liste
        r.enter_pressed.connect(lambda: self.add_step(after=r, focus=True))
        if isinstance(r.text, QLineEdit):
            r.text.textChanged.connect(self.changed.emit)
        else:
            r.text.textChanged.connect(self.changed.emit)
        if r.title:
            r.title.textChanged.connect(self.changed.emit)
        self._renumber()
        if focus:
            r.focus_text()
            self.scroll.ensureWidgetVisible(r)
        self.changed.emit()
        return r

    def _move(self, r: _Row, d: int) -> None:
        i = self.rows.index(r)
        j = i + d
        if not 0 <= j < len(self.rows):
            return
        a, b = r.value(), self.rows[j].value()
        r.set_value(*b)
        self.rows[j].set_value(*a)
        self.rows[j].focus_text()
        self.changed.emit()

    def _remove(self, r: _Row) -> None:
        i = self.rows.index(r)
        self.rows.pop(i)
        r.hide()
        r.setParent(None)
        r.deleteLater()
        self._renumber()
        if self.rows:
            self.rows[min(i, len(self.rows) - 1)].focus_text()
        self.changed.emit()

    def _renumber(self) -> None:
        n = len(self.rows)
        for k, r in enumerate(self.rows):
            r.num.setText(f"{k + 1}.")
            r.up.setEnabled(k > 0)
            r.down.setEnabled(k < n - 1)
        self.count_label.setText(f"{n} étape{'s' if n > 1 else ''}")
