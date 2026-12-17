"""Thème visuel inspiré des Human Interface Guidelines d'Apple : surfaces en cartes arrondies sur fond gris
doux, couleurs système, police système, contrôles segmentés, hiérarchie typographique claire.
Clair et sombre suivent le réglage de Windows."""
from __future__ import annotations

from pathlib import Path

# Couleurs système (iOS / macOS), clair puis sombre
LIGHT = dict(
    bg="#f2f2f7", card="#ffffff", inset="#f2f2f7", fill="#e9e9ee", fill_hover="#dedee4", fill_pressed="#d1d1d6",
    sep="#e3e3e8", text="#1c1c1e", muted="#8e8e93", accent="#007aff", accent_hover="#1a88ff",
    accent_soft="rgba(0,122,255,0.10)", accent_soft2="rgba(0,122,255,0.17)", red="#ff3b30", green="#34c759", orange="#ff9500", gray="#aeaeb2",
    scroll="rgba(0,0,0,0.22)", heading="#1c4f8a", green_btn="#248a3d",
    # boutons secondaires blancs à contour fin, segments façon iOS
    btn="#ffffff", btn_hover="#f5f5f7", btn_pressed="#ebebf0", btn_border="#d8d8de", btn_text="#1c1c1e",
    btn_disabled_text="#b8b8bd", primary_disabled="#9cc9ff",
    seg_track="#e6e6eb", seg_sel="#ffffff", seg_sel_text="#1c1c1e", seg_text="#48484a",
)
DARK = dict(
    bg="#1c1c1e", card="#2c2c2e", inset="#232325", fill="#3a3a3c", fill_hover="#454548", fill_pressed="#505053",
    sep="#3a3a3c", text="#f2f2f7", muted="#98989f", accent="#0a84ff", accent_hover="#3395ff",
    accent_soft="rgba(10,132,255,0.18)", accent_soft2="rgba(10,132,255,0.28)", red="#ff453a", green="#30d158", orange="#ff9f0a", gray="#636366",
    scroll="rgba(255,255,255,0.25)", heading="#64a8ff", green_btn="#248a3d",
    btn="#3a3a3c", btn_hover="#454548", btn_pressed="#505053", btn_border="#3a3a3c", btn_text="#f2f2f7",
    btn_disabled_text="#6e6e73", primary_disabled="#1f4a7a",
    seg_track="#2f2f32", seg_sel="#5a5a5e", seg_sel_text="#ffffff", seg_text="#c7c7cc",
)

T: dict = dict(LIGHT)  # couleurs du thème actif, lues par les widgets
T["dark"] = False

FONT_STACK = '"Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Helvetica Neue", Arial, sans-serif'


def _check_icon() -> str:
    """Coche blanche (SVG) pour les cases rondes ; écrite dans le dossier de config."""
    from .config import config_dir

    p = config_dir() / "check.svg"
    if not p.exists():
        p.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 20 20">'
                     '<path d="M5.5 10.5l3 3 6-7" fill="none" stroke="white" stroke-width="2.2" '
                     'stroke-linecap="round" stroke-linejoin="round"/></svg>', encoding="utf-8")
    return Path(p).as_posix()


_ICONS = {
    "folder": '<path d="M3.5 7.5A1.5 1.5 0 0 1 5 6h4l2 2h8a1.5 1.5 0 0 1 1.5 1.5v8.5A1.5 1.5 0 0 1 19 19.5H5'
              'A1.5 1.5 0 0 1 3.5 18z"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7'
            'M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/><circle cx="12" cy="12" r="6.3"/>',
    "refresh": '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
    "copy": '<rect x="8.5" y="8.5" width="11" height="11" rx="2.2"/>'
            '<path d="M15.5 8.5V6.2A1.7 1.7 0 0 0 13.8 4.5H6.2A1.7 1.7 0 0 0 4.5 6.2v7.6a1.7 1.7 0 0 0 1.7 1.7h2.3"/>',
    "text": '<path d="M5 6.5h14M5 10.5h14M5 14.5h14M5 18.5h9"/>',
    "play": '<path d="M8 5.5v13l10.5-6.5z"/>',
}

_registered: list = []  # (bouton, icône, clé de couleur) à recolorer quand le thème change


def icon_path(name: str, color: str) -> str:
    from .config import config_dir

    p = config_dir() / f"ic_{name}_{color.strip('#')}.svg"
    if not p.exists():
        p.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" '
                     f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
                     f'{_ICONS[name]}</svg>', encoding="utf-8")
    return str(p)


def set_icon(button, name: str, color_key: str = "accent", size: int = 17) -> None:
    """Pictogramme SVG sur un bouton, recoloré automatiquement au changement de thème."""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QIcon

    color = "#ffffff" if color_key == "white" else T[color_key]
    button.setIcon(QIcon(icon_path(name, color)))
    button.setIconSize(QSize(size, size))
    if not any(b is button for b, _, _ in _registered):
        _registered.append((button, name, color_key))
    else:
        for k, (b, _, _) in enumerate(_registered):
            if b is button:
                _registered[k] = (button, name, color_key)


def _refresh_icons() -> None:
    alive = []
    for b, name, key in _registered:
        try:
            set_icon_raw(b, name, key)
            alive.append((b, name, key))
        except RuntimeError:  # widget détruit
            pass
    _registered[:] = alive


def set_icon_raw(button, name: str, key: str) -> None:
    from PySide6.QtGui import QIcon

    color = "#ffffff" if key == "white" else T[key]
    button.setIcon(QIcon(icon_path(name, color)))


def _chevron(direction: str, color: str) -> str:
    """Chevron SVG (listes déroulantes, champs numériques), à la couleur du thème."""
    from .config import config_dir

    p = config_dir() / f"chevron_{direction}_{color.strip('#')}.svg"
    if not p.exists():
        d = "M4 6.5l4 4 4-4" if direction == "down" else "M4 10l4-4 4 4"
        p.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">'
                     f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" '
                     f'stroke-linejoin="round"/></svg>', encoding="utf-8")
    return Path(p).as_posix()


def stylesheet(c: dict) -> str:
    check = _check_icon()
    down, up = _chevron("down", c["muted"]), _chevron("up", c["muted"])
    return f"""
* {{ font-family: {FONT_STACK}; }}
QMainWindow, QDialog, QWidget#page {{ background: {c['bg']}; }}
QToolTip {{ background: {c['card']}; color: {c['text']}; border: 1px solid {c['sep']}; border-radius: 6px; padding: 6px; }}

QFrame#card, QWidget#card {{ background: {c['card']}; border: 1px solid {c['sep']}; border-radius: 14px; }}
QFrame#card QLabel, QWidget#card QLabel {{ background: transparent; border: none; }}
QLabel#title {{ font-size: 13pt; font-weight: 600; color: {c['text']}; }}
QLabel#caption {{ font-size: 8.5pt; font-weight: 600; color: {c['muted']}; letter-spacing: 0.4px; }}
QLabel#secondary {{ font-size: 9pt; color: {c['muted']}; }}
QLabel#status {{ font-size: 9.5pt; color: {c['text']}; }}
QLabel#timer {{ font-size: 38pt; font-weight: 300; color: {c['text']}; }}

QPushButton {{ background: {c['btn']}; color: {c['btn_text']}; border: 1px solid {c['btn_border']};
              border-radius: 9px; padding: 8px 14px; font-size: 10pt; font-weight: 500; }}
QPushButton:hover {{ background: {c['btn_hover']}; }}
QPushButton:pressed {{ background: {c['btn_pressed']}; }}
QPushButton:disabled {{ color: {c['btn_disabled_text']}; background: {c['btn']}; border-color: {c['sep']}; }}
QPushButton#primary {{ background: {c['accent']}; color: white; font-weight: 600; border: none; }}
QPushButton#primary:hover {{ background: {c['accent_hover']}; }}
QPushButton#primary:disabled {{ background: {c['primary_disabled']}; color: white; }}
QPushButton#icon {{ padding: 4px; min-width: 32px; max-width: 32px; min-height: 28px; border-radius: 9px; }}
QPushButton#tinted {{ background: {c['accent_soft']}; color: {c['accent']}; border: none; font-weight: 600;
              padding: 8px 12px; }}
QPushButton#tinted:hover {{ background: {c['accent_soft2']}; }}
QPushButton#link {{ background: transparent; color: {c['accent']}; padding: 4px 6px; border: none; }}
QPushButton#link:hover {{ background: {c['accent_soft']}; }}

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit#field, QTextEdit#stepfield {{ background: {c['card']}; color: {c['text']};
    border: 1px solid {c['sep']}; border-radius: 9px; padding: 6px 10px; selection-background-color: {c['accent']}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit#field:focus, QTextEdit#stepfield:focus {{ border: 1px solid {c['accent']}; }}
QLineEdit#big {{ font-size: 14pt; padding: 8px 12px; }}
QComboBox::drop-down {{ border: none; width: 26px; subcontrol-origin: padding; subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url({down}); width: 14px; height: 14px; }}
QSpinBox {{ padding-right: 24px; }}
QSpinBox::up-button, QSpinBox::down-button {{ border: none; background: transparent; width: 22px;
    subcontrol-origin: border; }}
QSpinBox::up-button {{ subcontrol-position: top right; margin: 3px 4px 0 0; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; margin: 0 4px 3px 0; }}
QSpinBox::up-arrow {{ image: url({up}); width: 12px; height: 12px; }}
QSpinBox::down-arrow {{ image: url({down}); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {c['card']}; border: 1px solid {c['sep']}; border-radius: 8px;
    selection-background-color: {c['accent']}; selection-color: white; }}

QTextBrowser, QPlainTextEdit {{ background: transparent; border: none; color: {c['text']};
    selection-background-color: {c['accent']}; }}

/* onglets façon contrôle segmenté */
QTabWidget::pane {{ border: none; top: -1px; }}
QTabWidget::tab-bar {{ alignment: left; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: {c['seg_track']}; color: {c['seg_text']}; padding: 5px 16px; margin: 0;
    border: 3px solid {c['seg_track']}; font-weight: 600; font-size: 9.5pt; min-width: 70px; }}
QTabBar::tab:first {{ border-top-left-radius: 10px; border-bottom-left-radius: 10px; }}
QTabBar::tab:last {{ border-top-right-radius: 10px; border-bottom-right-radius: 10px; }}
QTabBar::tab:only-one {{ border-radius: 10px; }}
QTabBar::tab:selected {{ background: {c['seg_sel']}; color: {c['seg_sel_text']}; border-radius: 9px; }}
QTabBar::tab:hover:!selected {{ color: {c['text']}; }}
QTabWidget#main::tab-bar {{ alignment: center; }}
QTabWidget#main > QTabBar::tab {{ padding: 7px 28px; font-size: 10pt; }}
QTabWidget#side > QTabBar::tab {{ padding: 5px 10px; font-size: 9pt; }}
QTabWidget#main::pane {{ border: none; top: 8px; }}

QProgressBar {{ background: {c['fill']}; border: none; border-radius: 4px; color: {c['text']};
    text-align: center; font-weight: 600; font-size: 9pt; }}
QProgressBar::chunk {{ background: {c['green']}; border-radius: 4px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c['scroll']}; border-radius: 3px; min-height: 30px; margin: 0 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {c['scroll']}; border-radius: 3px; min-width: 30px; margin: 2px 0; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

QCheckBox {{ spacing: 8px; color: {c['text']}; }}
QCheckBox::indicator {{ width: 20px; height: 20px; border-radius: 10px; border: 1.5px solid {c['gray']};
    background: {c['card']}; }}
QCheckBox::indicator:hover {{ border-color: {c['accent']}; }}
QCheckBox::indicator:checked {{ background: {c['green']}; border-color: {c['green']}; image: url({check}); }}

QTableWidget, QTableView {{ background: {c['card']}; border: none; gridline-color: transparent; color: {c['text']};
    selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; outline: 0; }}
QTableView::item {{ padding: 6px; border-bottom: 1px solid {c['sep']}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {c['card']}; border: none; border-bottom: 1px solid {c['sep']};
    color: {c['muted']}; font-weight: 600; font-size: 9pt; padding: 6px; }}
QFormLayout QLabel, QDialog QLabel {{ color: {c['text']}; }}
"""


def resolve_dark(choice: str) -> bool | None:
    """Réglage « Apparence » → True (sombre), False (clair) ou None (suivre Windows)."""
    return {"sombre": True, "clair": False}.get((choice or "").lower())


def apply_theme(app, dark: bool | None = None) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QPalette

    if dark is None:
        try:
            dark = app.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except AttributeError:
            dark = app.palette().window().color().lightness() < 128
    c = DARK if dark else LIGHT
    T.clear()
    T.update(c)
    T["dark"] = dark

    app.setStyle("Fusion")
    p = QPalette()
    for role, key in [(QPalette.Window, "bg"), (QPalette.Base, "card"), (QPalette.AlternateBase, "inset"),
                      (QPalette.Button, "fill"), (QPalette.Text, "text"), (QPalette.WindowText, "text"),
                      (QPalette.ButtonText, "text"), (QPalette.ToolTipBase, "card"), (QPalette.ToolTipText, "text"),
                      (QPalette.Highlight, "accent"), (QPalette.PlaceholderText, "muted"), (QPalette.Mid, "sep")]:
        p.setColor(role, QColor(c[key]))
    p.setColor(QPalette.HighlightedText, QColor("white"))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(c["gray"]))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c["gray"]))
    app.setPalette(p)
    f = QFont("Segoe UI Variable Text")
    if not f.exactMatch():
        f = QFont("Segoe UI")
    f.setPointSizeF(10)
    app.setFont(f)
    app.setStyleSheet(stylesheet(c))
    _refresh_icons()


def card(widget_cls=None):
    """Crée une carte (surface blanche arrondie)."""
    from PySide6.QtWidgets import QFrame

    f = QFrame()
    f.setObjectName("card")
    return f
