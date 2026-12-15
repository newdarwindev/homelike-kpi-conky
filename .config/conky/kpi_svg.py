"""Convert the Conky panel command stream into a dependency-free SVG."""

import argparse
import html
import time
from datetime import datetime, timezone
from pathlib import Path


WIDTH, HEIGHT = 1896, 270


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
    minutes = max(0, int((time.time() if now is None else now) - stamp) // 60)
    if minutes >= 12:
        return f"Stale · {minutes}m ago", "#ffc857"
    return f"{label} {minutes}m ago", ""


def render(panel, now=None):
    now = time.time() if now is None else now
    exported = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    items = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-labelledby="title desc">',
        '<title id="title">Engineering KPIs</title>',
        f'<desc id="desc">Conky engineering KPI snapshot exported {exported}.</desc>',
    ]
    for raw in panel.read_text().splitlines():
        if not raw.strip():
            continue
        fields = raw.split("\t", 6)
        if len(fields) == 5 and fields[0] == "dot":
            fields.append("")
        if len(fields) < 6:
            continue
        kind, color, x, y, a, b = fields[:6]
        label = fields[6] if len(fields) == 7 else ""
        x, y, a = float(x), float(y), float(a)
        fill, opacity = paint(color)
        if kind == "rect":
            items.append(
                f'<rect x="{x:g}" y="{y:g}" width="{a:g}" height="{float(b):g}" rx="{float(label or 0):g}" fill="{fill}" fill-opacity="{opacity}"/>'
            )
        elif kind == "dot":
            items.append(f'<circle cx="{x:g}" cy="{y:g}" r="{a:g}" fill="{fill}" fill-opacity="{opacity}"/>')
        elif kind == "line":
            items.append(
                f'<line x1="{x:g}" y1="{y:g}" x2="{a:g}" y2="{float(b):g}" stroke="{fill}" stroke-opacity="{opacity}" stroke-width="{float(label or 1.5):g}"/>'
            )
        elif kind in ("text", "age"):
            hint = ""
            if kind == "age":
                # An embedded SVG can stay cached for hours. Never freeze a
                # fresh-looking relative age in a static dashboard.
                relative, override = age_label(b, label, now)
                stamp = int(float(b))
                if stamp:
                    checked = datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                    label = f"{'Stale' if override else label} · {checked}"
                    if override:
                        hint = f"<title>{html.escape(relative)} at export</title>"
                else:
                    label = relative
                if override:
                    fill, opacity = override, "1"
            elif label == "GitHub   /   Every 5 min":
                label = "GitHub   /   Snapshot"
            parts = b.split(":")
            weight = "bold" if kind == "text" and parts[0] == "1" else "normal"
            anchor = {"center": "middle", "right": "end"}.get(parts[2] if len(parts) > 2 else "", "start")
            font = {
                "mono": "Liberation Mono,monospace",
                "narrow": "Liberation Sans Narrow,Arial,sans-serif",
            }.get(parts[3] if len(parts) > 3 else "", "Lato,Arial,sans-serif")
            items.append(
                f'<text x="{x:g}" y="{y:g}" fill="{fill}" fill-opacity="{opacity}" '
                f'font-family="{font}" font-size="{a:g}px" text-anchor="{anchor}" '
                f'font-weight="{weight}">{html.escape(label)}{hint}</text>'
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
