"""Panneau « Copilote » : trame en pastilles, la phrase à dire maintenant en grand,
puis les autres suggestions en trois colonnes de priorité (maintenant, avant la fin, si le temps le permet)."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .copilot import KINDS, Item
from .theme import T

READY_AT = 80  # % de découverte à partir duquel on conseille de passer à la proposition

GROUPS = [  # priorité, titre, clé de couleur du thème
    (1, "Maintenant", "red"),
    (2, "Avant la fin", "orange"),
    (3, "Si le temps le permet", "gray"),
]

# couleur du type de suggestion (lisible en clair comme en sombre)
KIND_COLORS = {
    "question": ("#0062cc", "#64a8ff"),
    "relance": ("#c93400", "#ff8a5c"),
    "objection": ("#b25000", "#ffb340"),
    "precision": ("#1e7a34", "#4cd471"),
    "synthese": ("#6e3fc9", "#bf9bff"),
    "closing": ("#1e7a34", "#4cd471"),
    "trame": ("#6e6e73", "#a1a1a8"),
}


def kind_color(kind: str) -> str:
    light, dark = KIND_COLORS.get(kind, KIND_COLORS["question"])
    return dark if T["dark"] else light


class FlowLayout(QLayout):
    """Disposition en lignes qui passent à la ligne (pastilles de la trame)."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._sp = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):  # noqa: N802 (API Qt)
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(0)

    def hasHeightForWidth(self):  # noqa: N802
        return True

    def heightForWidth(self, w):  # noqa: N802
        return self._place(QRect(0, 0, w, 0), dry=True)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._place(rect, dry=False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _place(self, rect, dry: bool) -> int:
        x, y, line_h = rect.x(), rect.y(), 0
        for it in self._items:
            hint = it.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_h > 0:
                x, y, line_h = rect.x(), y + line_h + self._sp, 0
            if not dry:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._sp
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


def _small_btn(text: str, tip: str, color: str, border: bool) -> QPushButton:
    b = QPushButton(text)
    b.setFixedSize(30, 30)
    b.setCursor(Qt.PointingHandCursor)
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    edge = f"1.5px solid {T['btn_border']}" if border else "none"
    bg = T["card"] if border else "transparent"
    hover = "rgba(52,199,89,0.16)" if border else "rgba(255,59,48,0.14)"
    b.setStyleSheet(f"QPushButton {{ background: {bg}; border: {edge}; border-radius: 8px; color: {color};"
                    f" font-size: 11pt; padding: 0; min-height: 0; }}"
                    f" QPushButton:hover {{ background: {hover}; }}")
    return b


class _Card(QFrame):
    """Une suggestion : type · sujet, la phrase à dire, ✓ abordé et ✕ écarter."""
    toggled = Signal(str, bool)
    dismissed = Signal(str)

    def __init__(self, item: Item, font_pt: int):
        super().__init__()
        self.item_id = item.id
        self.setObjectName("sugg")
        self.setStyleSheet(f"#sugg {{ background: {T['card']}; border: 1px solid {T['sep']}; border-radius: 12px; }}")
        v = QVBoxLayout(self)
        v.setContentsMargins(11, 9, 8, 10)
        v.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(4)
        small = max(8, font_pt - 4)
        topic = f"<span style='color:{T['muted']}; font-weight:600'> · {escape(item.text)}</span>" if item.say else ""
        head = QLabel(f"<span style='color:{kind_color(item.kind)}; font-weight:700'>"
                      f"{escape(KINDS.get(item.kind, item.kind).upper())}</span>{topic}")
        head.setTextFormat(Qt.RichText)
        head.setWordWrap(True)
        head.setStyleSheet(f"font-size: {small}pt;")
        top.addWidget(head, 1)
        ok = _small_btn("✓", "Marquer comme abordé", T["green_btn"], True)
        ok.clicked.connect(lambda: self.toggled.emit(self.item_id, True))
        no = _small_btn("✕", "Écarter (ne plus proposer)", T["muted"], False)
        no.clicked.connect(lambda: self.dismissed.emit(self.item_id))
        top.addWidget(ok, 0, Qt.AlignTop)
        top.addWidget(no, 0, Qt.AlignTop)
        v.addLayout(top)
        body = QLabel(f"« {escape(item.say)} »" if item.say else escape(item.text))
        body.setWordWrap(True)
        body.setTextFormat(Qt.RichText)
        body.setStyleSheet(f"font-size: {max(9, font_pt - 1)}pt; font-weight: 500; color: {T['text']};")
        if item.why:
            self.setToolTip(item.why)
        v.addWidget(body)


class CopilotPanel(QWidget):
    toggled = Signal(str, bool)  # id, coché
    dismissed = Signal(str)  # id écarté par la croix
    refresh_requested = Signal()
    phase_changed = Signal(str)  # "decouverte" | "proposition"
    intro_done = Signal()  # introduction terminée : place à la découverte

    def __init__(self, font_pt: int = 13, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.font_pt = font_pt
        self._items: list[Item] = []
        self._show_done = False
        self._hero_id = ""
        self._intro: list[tuple[str, str]] = []
        self._intro_active = False
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 14, 14, 12)
        v.setSpacing(10)

        # en-tête : titre, offre pressentie, jauge, actualiser
        top = QHBoxLayout()
        top.setSpacing(12)
        t = QLabel("Copilote")
        t.setObjectName("title")
        top.addWidget(t)
        self.offer = QLabel()
        self.offer.setTextFormat(Qt.RichText)
        top.addWidget(self.offer)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(20)
        self.progress.setMinimumWidth(140)
        self.progress.setFormat("Découverte : %p %")
        self.progress.setToolTip("Contexte 15 · douleur 20 · coût de la douleur 15 · outil actuel 15 · "
                                 "décideur 15 · calendrier 10 · budget 10")
        top.addWidget(self.progress, 1)
        from .theme import set_icon

        self.refresh_btn = QPushButton("")
        self.refresh_btn.setObjectName("icon")
        set_icon(self.refresh_btn, "refresh", "accent", 16)
        self.refresh_btn.setToolTip("Demander de nouvelles suggestions maintenant")
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        top.addWidget(self.refresh_btn)
        v.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.missing = QLabel("")
        self.missing.setWordWrap(True)
        self.missing.setObjectName("secondary")
        self.status = QLabel("Questions, relances et réponses suggérées pendant l'appel.")
        self.status.setWordWrap(True)
        self.status.setObjectName("secondary")
        col.addWidget(self.missing)
        col.addWidget(self.status)
        row.addLayout(col, 1)
        self.phase_btn = QPushButton()
        self.phase_btn.setCheckable(True)
        self.phase_btn.setMinimumHeight(36)
        self.phase_btn.setCursor(Qt.PointingHandCursor)
        self.phase_btn.toggled.connect(self._on_phase)
        row.addWidget(self.phase_btn, 0, Qt.AlignTop)
        v.addLayout(row)
        self._ready = False
        self._pct = 0

        # trame : une pastille par étape (clic = cocher / décocher)
        self.trame_cap = QLabel("TRAME")
        self.trame_cap.setObjectName("caption")
        v.addWidget(self.trame_cap)
        self.trame_box = QWidget()
        self.trame_flow = FlowLayout(self.trame_box)
        v.addWidget(self.trame_box)

        # l'introduction de l'appel, avant la découverte
        self.intro_box = QFrame()
        self.intro_box.setObjectName("intro")
        il = QVBoxLayout(self.intro_box)
        il.setContentsMargins(18, 14, 14, 14)
        il.setSpacing(8)
        self.intro_cap = QLabel()
        self.intro_cap.setTextFormat(Qt.RichText)
        il.addWidget(self.intro_cap)
        self.intro_steps_box = QWidget()
        self.intro_steps_box.setObjectName("introsteps")
        self.intro_steps_lay = QVBoxLayout(self.intro_steps_box)
        self.intro_steps_lay.setContentsMargins(0, 0, 6, 0)
        self.intro_steps_lay.setSpacing(10)
        self.intro_steps_lay.addStretch(1)
        # défile si l'intro est plus haute que la fenêtre : aucune phrase n'est coupée
        self.intro_scroll = QScrollArea()
        self.intro_scroll.setWidgetResizable(True)
        self.intro_scroll.setFrameShape(QFrame.NoFrame)
        self.intro_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.intro_scroll.setWidget(self.intro_steps_box)
        il.addWidget(self.intro_scroll, 1)
        self.intro_btn = QPushButton("✓ Intro faite → passer à la découverte")
        self.intro_btn.setCursor(Qt.PointingHandCursor)
        self.intro_btn.clicked.connect(self._finish_intro)
        il.addWidget(self.intro_btn, 0, Qt.AlignRight)
        v.addWidget(self.intro_box, 3)
        self.intro_box.setVisible(False)

        # la phrase à dire maintenant
        self.hero = QFrame()
        self.hero.setObjectName("hero")
        hl = QHBoxLayout(self.hero)
        hl.setContentsMargins(18, 14, 14, 14)
        hl.setSpacing(14)
        htext = QVBoxLayout()
        htext.setSpacing(6)
        self.hero_cap = QLabel()
        self.hero_say = QLabel()
        self.hero_say.setWordWrap(True)
        self.hero_why = QLabel()
        self.hero_why.setWordWrap(True)
        for w in (self.hero_cap, self.hero_say, self.hero_why):
            w.setTextFormat(Qt.RichText)
            htext.addWidget(w)
        hl.addLayout(htext, 1)
        self.hero_ok = QPushButton("✓ Fait")
        self.hero_ok.setCursor(Qt.PointingHandCursor)
        self.hero_ok.setToolTip("Marquer comme abordé")
        self.hero_ok.clicked.connect(lambda: self._hero_id and self.toggled.emit(self._hero_id, True))
        self.hero_no = QPushButton("✕")
        self.hero_no.setCursor(Qt.PointingHandCursor)
        self.hero_no.setToolTip("Écarter (ne plus proposer)")
        self.hero_no.setAccessibleName("Écarter")
        self.hero_no.clicked.connect(lambda: self._hero_id and self.dismissed.emit(self._hero_id))
        hl.addWidget(self.hero_ok, 0, Qt.AlignTop)
        hl.addWidget(self.hero_no, 0, Qt.AlignTop)
        v.addWidget(self.hero)

        # les autres suggestions, en trois colonnes
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        v.addWidget(self.scroll, 1)

        # bas : ce qui a été abordé / écarté
        foot = QHBoxLayout()
        self.done_label = QLabel("")
        self.done_label.setTextFormat(Qt.RichText)
        self.done_label.setObjectName("secondary")
        self.done_label.setWordWrap(True)
        foot.addWidget(self.done_label, 1)
        self.done_btn = QPushButton("Afficher")
        self.done_btn.setObjectName("link")
        self.done_btn.setCursor(Qt.PointingHandCursor)
        self.done_btn.clicked.connect(self._toggle_done)
        foot.addWidget(self.done_btn, 0, Qt.AlignTop)
        self.intro_link = QPushButton("Revoir l'intro")
        self.intro_link.setObjectName("link")
        self.intro_link.setCursor(Qt.PointingHandCursor)
        self.intro_link.setToolTip("Réafficher le texte d'introduction (présentation, accord pour l'enregistrement…)")
        self.intro_link.clicked.connect(lambda: self.show_intro(True))
        self.intro_link.setVisible(False)
        foot.addWidget(self.intro_link, 0, Qt.AlignTop)
        v.addLayout(foot)
        self.done_box = QWidget()
        self.done_flow = FlowLayout(self.done_box)
        self.done_box.setVisible(False)
        v.addWidget(self.done_box)

        self.set_items([])
        self.set_offer({})
        self.set_phase("decouverte")
        self.reset_progress()

    # ---- phases : d'abord collecter, ensuite proposer
    @property
    def phase(self) -> str:
        return "proposition" if self.phase_btn.isChecked() else "decouverte"

    def set_phase(self, phase: str) -> None:
        self.phase_btn.blockSignals(True)
        self.phase_btn.setChecked(phase == "proposition")
        self.phase_btn.blockSignals(False)
        self._style_phase()

    def reset_progress(self) -> None:
        self._pct = 0
        self.set_progress(0, "")

    def set_progress(self, pct: int, missing: str) -> None:
        """Jauge de découverte (ne redescend pas pendant un appel)."""
        try:
            pct = int(pct)
        except (TypeError, ValueError):
            pct = 0
        self._pct = max(self._pct, min(100, max(0, pct)))
        self.progress.setValue(self._pct)
        color = T["green"] if self._pct >= READY_AT else T["orange"] if self._pct >= 50 else T["red"]
        self.progress.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; border-radius: 4px; }}")
        missing = (missing or "").strip()
        self.missing.setText(f"À découvrir encore : {escape(missing)}" if missing and self._pct < 100 else "")
        self.missing.setVisible(bool(self.missing.text()))
        self._ready = self._pct >= READY_AT
        self._style_phase()

    def _on_phase(self, _checked: bool) -> None:
        self._style_phase()
        self.phase_changed.emit(self.phase)

    def _style_phase(self) -> None:
        if self.phase == "proposition":
            self.phase_btn.setText("Phase 2 · Proposition  ·  ← revenir à la découverte")
            self.phase_btn.setStyleSheet(f"QPushButton {{ background: {T['accent']}; color: white; font-weight: 600;"
                                         f" padding: 0 14px; }}")
            self.phase_btn.setToolTip("Le copilote propose la synthèse puis une phrase par problème.")
        elif self._ready:
            self.phase_btn.setText(f"✓ Découverte à {self._pct} % : passer à la proposition →")
            self.phase_btn.setStyleSheet(f"QPushButton {{ background: {T['green_btn']}; color: white; font-weight: 600;"
                                         f" padding: 0 14px; }}")
            self.phase_btn.setToolTip("Clique quand tu as fini de poser tes questions.")
        else:
            self.phase_btn.setText("Passer à la proposition →")
            self.phase_btn.setStyleSheet(f"QPushButton {{ background: {T['accent_soft']}; color: {T['accent']};"
                                         f" border: none; font-weight: 600; padding: 0 14px; }}"
                                         f" QPushButton:hover {{ background: {T['accent_soft2']}; }}")
            self.phase_btn.setToolTip("Phase 1 · Découverte : le copilote ne propose que des questions et des relances.")

    def set_offer(self, offer: dict) -> None:
        nom = (offer or {}).get("nom", "").strip()
        if not nom:
            self.offer.setVisible(False)
            return
        self.offer.setText(f"<span style='color:{T['accent']}; font-weight:600'>Offre pressentie : {escape(nom)}</span>")
        self.offer.setToolTip(offer.get("raison", "").strip())
        self.offer.setStyleSheet(f"background: {T['accent_soft']}; border-radius: 11px; padding: 4px 11px;"
                                 f" font-size: {max(9, self.font_pt - 3)}pt;")
        self.offer.setVisible(True)

    def _dark(self) -> bool:
        return T["dark"]

    # ---- contenu
    @staticmethod
    def _pick_hero(open_items: list[Item]) -> Item | None:
        """La suggestion à mettre en grand : priorité 1 hors trame, sinon la première ouverte qui a une phrase."""
        for cond in (lambda i: i.priority == 1 and i.kind != "trame",
                     lambda i: i.priority == 1,
                     lambda i: i.kind != "trame" and i.say,
                     lambda i: bool(i.say)):
            for i in open_items:
                if cond(i):
                    return i
        return None

    # ---- introduction : se présenter, demander l'accord pour enregistrer, annoncer le déroulé
    @property
    def intro_active(self) -> bool:
        return self._intro_active

    def set_intro(self, steps: list[tuple[str, str]]) -> None:
        """Nouvel appel : affiche l'introduction (vide = pas d'intro)."""
        self._intro = list(steps)
        self.show_intro(bool(steps))

    def show_intro(self, on: bool) -> None:
        self._intro_active = on and bool(self._intro)
        self.set_items(self._items)

    def _finish_intro(self) -> None:
        self.show_intro(False)
        self.intro_done.emit()

    def _fill_intro(self) -> None:
        self.intro_box.setVisible(self._intro_active)
        self.intro_link.setVisible(bool(self._intro) and not self._intro_active)
        self._clear(self.intro_steps_lay)
        if not self._intro_active:
            return
        accent = T["accent"]
        self.intro_box.setStyleSheet(f"#intro {{ background: {accent}; border-radius: 16px; }}"
                                     f" #intro QLabel {{ color: white; background: transparent; }}"
                                     f" #intro QScrollArea, #introsteps {{ background: transparent; }}")
        small = max(8, self.font_pt - 4)
        self.intro_cap.setText(f"<span style='font-size:{small}pt; font-weight:700; letter-spacing:1px'>"
                               f"INTRODUCTION · AVANT LA DÉCOUVERTE</span>")
        for n, (title, say) in enumerate(self._intro, 1):
            lab = QLabel()
            lab.setTextFormat(Qt.RichText)
            lab.setWordWrap(True)
            head = f"{n}. {escape(title.upper())}" if title else f"{n}."
            lab.setText(f"<div style='font-size:{small}pt; font-weight:700; letter-spacing:1px; opacity:0.85'>{head}</div>"
                        f"<div style='font-size:{self.font_pt + 1}pt; font-weight:600'>« {escape(say)} »</div>")
            self.intro_steps_lay.addWidget(lab)
        self.intro_steps_lay.addStretch(1)
        self.intro_btn.setStyleSheet(f"QPushButton {{ background: white; color: {accent}; border: none; border-radius: 10px;"
                                     f" font-weight: 600; padding: 0 16px; min-height: 38px; }}")

    def set_items(self, items: list[Item]) -> None:
        self._items = list(items)
        self._fill_intro()
        visible = [i for i in items if not i.dismissed]
        open_items = [i for i in visible if not i.checked]
        done = [i for i in visible if i.checked]
        self._fill_trame(sorted((i for i in visible if i.kind == "trame"), key=lambda i: i.order))
        hero = None if self._intro_active else self._pick_hero(open_items)
        self._fill_hero(hero)
        # une étape de trame sans phrase proposée est déjà visible dans les pastilles
        rest = [i for i in open_items if (hero is None or i.id != hero.id) and (i.kind != "trame" or i.say)]
        self._fill_columns(rest, empty=not items)
        n_dismissed = sum(1 for i in items if i.dismissed)
        txt = f"<b style='color:{T['green_btn'] if not T['dark'] else T['green']}'>Abordé ({len(done)})</b>"
        if done:
            txt += " · " + " · ".join(escape(i.text) for i in done[:6]) + (" …" if len(done) > 6 else "")
        if n_dismissed:
            txt += f"  ·  Écarté ({n_dismissed})"
        self.done_label.setText(txt)
        self.done_btn.setVisible(bool(done))
        self._fill_done(done)

    def _clear(self, layout) -> None:
        while layout.count():
            it = layout.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _chip(self, text: str, bg: str, fg: str, tip: str, on_click) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tip)
        b.setStyleSheet(f"QPushButton {{ background: {bg}; color: {fg}; border: none; border-radius: 10px;"
                        f" padding: 4px 11px; font-size: {max(9, self.font_pt - 3)}pt; font-weight: 500;"
                        f" min-height: 0; }}")
        b.clicked.connect(on_click)
        return b

    def _fill_trame(self, steps: list[Item]) -> None:
        self._clear(self.trame_flow)
        n_done = sum(1 for s in steps if s.checked)
        self.trame_cap.setText(f"TRAME · {len(steps)} ÉTAPES · APRÈS L'INTRO" if self._intro_active
                               else f"TRAME · {n_done} SUR {len(steps)}")
        self.trame_cap.setVisible(bool(steps))
        self.trame_box.setVisible(bool(steps) and not self._intro_active)
        green_bg = "rgba(52,199,89,0.16)"
        green_fg = T["green"] if T["dark"] else "#1e7a34"
        current = next((s for s in steps if not s.checked), None)
        for s in steps:
            if s.checked:
                bg, fg, label = green_bg, green_fg, f"✓ {s.text}"
            elif current is not None and s.id == current.id:
                bg, fg, label = T["text"], T["card"], s.text
            else:
                bg, fg, label = T["fill"], T["text"], s.text
            tip = "Cliquer pour " + ("décocher" if s.checked else "cocher") + (f"\n« {s.say} »" if s.say else "")
            self.trame_flow.addWidget(self._chip(label, bg, fg, tip,
                                                 lambda _=False, i=s.id, c=s.checked: self.toggled.emit(i, not c)))

    def _fill_hero(self, item: Item | None) -> None:
        self._hero_id = item.id if item else ""
        self.hero.setVisible(item is not None)
        if item is None:
            return
        accent = T["accent"]
        self.hero.setStyleSheet(f"#hero {{ background: {accent}; border-radius: 16px; }}"
                                f" #hero QLabel {{ color: white; background: transparent; }}")
        small = max(8, self.font_pt - 4)
        self.hero_cap.setText(f"<span style='font-size:{small}pt; font-weight:700; letter-spacing:1px'>À DIRE MAINTENANT"
                              f" · {escape(KINDS.get(item.kind, item.kind).upper())} · {escape(item.text.upper())}</span>")
        said = f"« {escape(item.say)} »" if item.say else escape(item.text)
        self.hero_say.setText(f"<span style='font-size:{self.font_pt + 4}pt; font-weight:600'>{said}</span>")
        self.hero_why.setText(f"<span style='font-size:{max(9, self.font_pt - 2)}pt'>{escape(item.why)}</span>")
        self.hero_why.setVisible(bool(item.why))
        self.hero_ok.setStyleSheet(f"QPushButton {{ background: white; color: {accent}; border: none; border-radius: 10px;"
                                   f" font-weight: 600; padding: 0 14px; min-height: 38px; }}")
        self.hero_no.setStyleSheet("QPushButton { background: rgba(255,255,255,0.22); color: white; border: none;"
                                   " border-radius: 10px; min-height: 38px; min-width: 38px; padding: 0; font-size: 12pt; }"
                                   " QPushButton:hover { background: rgba(255,255,255,0.32); }")

    def _fill_columns(self, rest: list[Item], empty: bool) -> None:
        pos = self.scroll.verticalScrollBar().value()
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 4, 0)
        row.setSpacing(10)
        if empty:
            e = QLabel("La trame et les suggestions apparaîtront ici dès le début de l'appel.")
            e.setWordWrap(True)
            e.setObjectName("secondary")
            e.setAlignment(Qt.AlignTop)
            row.addWidget(e)
        else:
            for prio, title, color in GROUPS:
                group = [i for i in rest if i.priority == prio]
                col = QFrame()
                col.setObjectName("prio")
                col.setStyleSheet(f"#prio {{ background: {T['inset']}; border-radius: 14px; }}")
                col.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
                cl = QVBoxLayout(col)
                cl.setContentsMargins(8, 10, 8, 8)
                cl.setSpacing(8)
                cl.addWidget(self._header(title, len(group), T[color]))
                for i in group:
                    c = _Card(i, self.font_pt)
                    c.toggled.connect(self.toggled.emit)
                    c.dismissed.connect(self.dismissed.emit)
                    cl.addWidget(c)
                cl.addStretch(1)
                row.addWidget(col, 1)
        self.scroll.setWidget(box)
        self.scroll.verticalScrollBar().setValue(pos)

    def _fill_done(self, done: list[Item]) -> None:
        self._clear(self.done_flow)
        for i in done:
            self.done_flow.addWidget(self._chip(f"✓ {i.text}", "rgba(52,199,89,0.16)",
                                                T["green"] if T["dark"] else "#1e7a34",
                                                "Cliquer pour remettre dans les suggestions",
                                                lambda _=False, iid=i.id: self.toggled.emit(iid, False)))
        self.done_box.setVisible(self._show_done and bool(done))
        self.done_btn.setText("Masquer" if self._show_done else "Afficher")

    def _toggle_done(self) -> None:
        self._show_done = not self._show_done
        self.set_items(self._items)

    def _header(self, text: str, n: int, color: str) -> QLabel:
        h = QLabel(f"<span style='color:{color}'>●</span>&nbsp; <span style='color:{T['text']}'>{escape(text)}</span>"
                   f"&nbsp; <span style='color:{T['muted']}'>{n}</span>")
        h.setTextFormat(Qt.RichText)
        h.setStyleSheet(f"font-weight: 600; font-size: {max(10, self.font_pt - 2)}pt; padding-left: 4px;")
        return h
