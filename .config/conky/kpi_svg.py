"""Convert the Conky panel command stream into a dependency-free SVG."""
import argparse
import html
import time
from pathlib import Path


WIDTH, HEIGHT = 1920, 270


def paint(value):
    value = value.strip().lower()
    if len(value) == 6:
        return f"#{value}", "1"
    if len(value) == 8:
        return f"#{value[:6]}", str(int(value[6:], 16) / 255)
    raise ValueError(f"invalid panel color: {value!r}")


def age_label(stamp, label, now=None):
    stamp = int(float(stamp))
    if stamp == 0:
        return "Waiting for GitHub", ""
    minutes = max(0, int((now or time.time()) - stamp) // 60)
    if minutes >= 12:
        return f"Stale · {minutes}m ago", "#ffc857"
    return f"{label} {minutes}m ago", ""


def render(panel, now=None):
    items = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="270" '
        'viewBox="0 0 1920 270" role="img" aria-labelledby="title desc">',
        '<title id="title">Engineering KPIs</title>',
        '<desc id="desc">Generated from the Conky engineering KPI panel.</desc>',
    ]
    for raw in panel.read_text().splitlines():
        if not raw.strip():
            continue
        fields = raw.split("\t", 6)
        if len(fields) < 6:
            continue
        kind, color, x, y, a, b = fields[:6]
        label = fields[6] if len(fields) == 7 else ""
        x, y, a = float(x), float(y), float(a)
        fill, opacity = paint(color)
        if kind == "rect":
            items.append(f'<rect x="{x:g}" y="{y:g}" width="{a:g}" height="{float(b):g}" fill="{fill}" fill-opacity="{opacity}"/>')
        elif kind == "dot":
            items.append(f'<circle cx="{x:g}" cy="{y:g}" r="{a:g}" fill="{fill}" fill-opacity="{opacity}"/>')
        elif kind == "line":
            items.append(f'<line x1="{x:g}" y1="{y:g}" x2="{a:g}" y2="{float(b):g}" stroke="{fill}" stroke-opacity="{opacity}" stroke-width="1.5"/>')
        elif kind in ("text", "age"):
            if kind == "age":
                label, override = age_label(b, label, now)
                if override:
                    fill, opacity = override, "1"
            style = "italic" if y <= 18 else "normal"
            weight = "bold" if kind == "text" and b == "1" else "normal"
            items.append(
                f'<text x="{x:g}" y="{y:g}" fill="{fill}" fill-opacity="{opacity}" '
                f'font-family="Liberation Sans Narrow,Arial,sans-serif" font-size="{a:g}px" '
                f'font-style="{style}" font-weight="{weight}">{html.escape(label)}</text>'
            )
    items.append("</svg>")
    return "\n".join(items) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(render(options.panel), encoding="utf-8")


if __name__ == "__main__":
    main()
