"""Rendu Markdown → HTML compact pour l'affichage du récap (Qt rich text)."""
from __future__ import annotations

import html
import re


def _inline(t: str) -> str:
    t = html.escape(t, quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w*])[*_](?!\s)(.+?)(?<!\s)[*_](?![\w*])", r"<i>\1</i>", t)
    t = re.sub(r"`(.+?)`", r"\1", t)
    return t


def md_to_html(md: str, base_pt: int = 17, dark: bool = False) -> str:
    from .theme import DARK, LIGHT

    c = DARK if dark else LIGHT
    accent, muted = c["heading"], c["muted"]
    h_style = (f"font-size:{base_pt + 1}pt; font-weight:600; color:{accent};"
               " margin-top:14px; margin-bottom:3px;")
    h1_style = f"font-size:{base_pt + 4}pt; font-weight:700; color:{accent}; margin-bottom:4px;"
    out, in_list = [], False

    def close_list():
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in md.splitlines():
        line = raw.rstrip()
        s = line.strip()
        if not s:
            close_list()
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            close_list()
            style = h1_style if len(m.group(1)) == 1 else h_style
            out.append(f'<p style="{style}">{_inline(m.group(2))}</p>')
            continue
        m = re.match(r"^[-*•]\s+(.*)$", s) or re.match(r"^\d+[.)]\s+(.*)$", s)
        if m:
            if not in_list:
                out.append('<ul style="margin-top:0px; margin-bottom:0px; margin-left:-14px;">')
                in_list = True
            out.append(f'<li style="margin-bottom:3px;">{_inline(m.group(1))}</li>')
            continue
        close_list()
        if s.startswith(">"):
            out.append(f'<p style="color:{muted}; margin:2px 0;">{_inline(s.lstrip("> "))}</p>')
        else:
            out.append(f'<p style="margin:2px 0;">{_inline(s)}</p>')
    close_list()
    return f'<div style="font-size:{base_pt}pt;">' + "".join(out) + "</div>"
