"""Shared icon and color semantics for the desktop dashboard."""

import sys


STYLED = "--styled" in sys.argv[1:]
COLORS = {
    "info": "color1",
    "warning": "color2",
    "muted": "color3",
    "good": "color4",
    "error": "color5",
    "accent": "color6",
    "track": "color7",
}
ICONS = {
    "info": "▶",
    "warning": "▲",
    "muted": "○",
    "good": "✓",
    "error": "✕",
    "accent": "◆",
}


def literal(value):
    if not STYLED:
        return value
    # Conky treats dollar signs and hashes in texecpi output as markup and comments.
    clean = "".join(char for char in value if char.isprintable())
    return clean.translate(str.maketrans({"$": "＄", "#": "♯"}))


def tint(value, tone):
    if not STYLED:
        return value
    return "${" + COLORS[tone] + "}" + literal(value) + "${color}"


def badge(value, tone, icon=None):
    return tint(f"{icon or ICONS[tone]} {value}", tone) if STYLED else value
