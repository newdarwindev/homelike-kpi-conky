"""Small, inert drawing stream shared by Conky/Cairo and the offline SVG."""

import math

BG = "0e1725"
SURFACE = "131f30"
ALT = "111c2b"
TRACK = "26384b"
INK = "f1f6fc"
BODY = "d5e0ed"
MUTED = "a1b4ca"
DIM = "8196ae"
GREEN = "61e2bd"
BLUE = "75c9ff"
GOLD = "ffca79"
RED = "ff899b"
LILAC = "b7adff"
TONES = {"info": BLUE, "good": GREEN, "error": RED, "warning": GOLD, "accent": LILAC, "muted": MUTED}


class Panel:
    def __init__(self):
        self.commands = []

    def add(self, *items):
        # Remote names and subjects are data, never Conky markup or Lua.
        self.commands.append(
            "\t".join(" ".join(str(i).splitlines()).replace("\t", " ").replace("\0", "") for i in items)
        )

    def stream(self):
        return "\n".join(self.commands) + "\n"

    def text(self, x, y, caption, size=14, color=MUTED, bold=False, width=0, align="left", font="sans"):
        self.add("text", color, x, y, size, f"{int(bold)}:{width}:{align}:{font}", caption)

    def rect(self, x, y, w, h, color, radius=0):
        if w > 0 and h > 0:
            self.add("rect", color, x, y, w, h, radius)

    def dot(self, x, y, r, color):
        self.add("dot", color, x, y, r)

    def line(self, x, y, end_x, end_y, color, thickness=1.5):
        self.add("line", color, x, y, end_x, end_y, thickness)

    def bar(self, x, y, width, values, total=None, height=4):
        self.rect(x, y, width, height, TRACK)
        total = total or sum(v for v, _ in values)
        if not total:
            return
        for value, color in values:
            length = value * width / total
            if length > 0:
                self.rect(x, y, length, height, color)
            x += length

    def graph(self, x, y, width, values, color=BLUE, bound=None, connected=True, height=17):
        finite = [v for v in values if isinstance(v, (float, int)) and math.isfinite(v)]
        self.rect(x, y + height, width, 1, TRACK)
        if not finite:
            return
        low, high = bound or (min(0, min(finite)), max(finite))
        span = high - low or 1
        last = None
        for i, v in enumerate(values):
            if v is None or not math.isfinite(v):
                last = None
                continue
            px = x + 2 + i * (width - 4) / max(len(values) - 1, 1)
            py = y + height - 1 - min(1, max(0, (v - low) / span)) * (height - 2)
            if last and connected:
                self.line(*last, px, py, color)
            self.dot(px, py, 2.3 if i == len(values) - 1 else 1.55, color)
            last = (px, py)
