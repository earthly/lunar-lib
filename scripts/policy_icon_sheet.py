#!/usr/bin/env python3
"""Draw the policy icons on the website's dark cards, to look at them before a PR.

Shows every policy icon at 40px, the size it has on the website, grouped by
category. Name a policy to see its icon large, and below it only the icons of its
own category. Writes an HTML page, and a PNG at twice the size next to it when
resvg-py is installed (`pip install resvg-py`).

Usage:
    python scripts/policy_icon_sheet.py [policy ...] [-o sheet.html]
"""

import argparse
import base64
import glob
import re
import sys
import tempfile
from html import escape
from pathlib import Path

PAGE, CARD, TEXT = "#04070f", "#141a28", "#a3adbd"
WIDTH, COLUMNS = 1120, 8
CELL_W, CELL_H = (WIDTH - 40) // COLUMNS, 96


def icon(path, x, y, size):
    data = base64.b64encode(Path(path).read_bytes()).decode()
    return f'<image x="{x}" y="{y}" width="{size}" height="{size}" href="data:image/svg+xml;base64,{data}"/>'


def label(text, x, y, size=11, anchor="middle"):
    return (
        f'<text x="{x}" y="{y}" fill="{TEXT}" font-family="Arial, sans-serif" font-size="{size}" '
        f'text-anchor="{anchor}">{escape(text)}</text>'
    )


def card(x, y, w, h, marked=False):
    edge = ' stroke="#f0f2f5"' if marked else ""
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{CARD}"{edge}/>'


def category(path):
    manifest = Path(path).parent.parent / "lunar-policy.yml"
    text = manifest.read_text() if manifest.exists() else ""
    found = re.search(r'^\s+category:\s*"?([\w-]+)', text, re.M)
    return found[1] if found else "no category yet"


def draw(shown):
    icons = {Path(p).parts[-3]: p for p in sorted(glob.glob("policies/*/assets/*.svg"))}
    missing = [name for name in shown if name not in icons]
    if missing or not icons:
        sys.exit(f"No icon in policies/<name>/assets/ for: {', '.join(missing) or 'any policy'}")

    parts, y = [], 20
    for name in shown:
        parts += [card(20, y, WIDTH - 40, 280), label(name, 36, y + 28, 14, "start")]
        for x, size in ((60, 40), (150, 64), (270, 128), (460, 240)):
            parts.append(icon(icons[name], x, y + 140 - size / 2, size))
        y += 300

    groups = {}
    for name, path in icons.items():
        groups.setdefault(category(path), []).append(name)
    for title, names in sorted(groups.items()):
        if shown and not set(shown) & set(names):
            continue
        parts.append(label(title, 20, y + 16, 14, "start"))
        y += 28
        for i, name in enumerate(names):
            x, top = 20 + i % COLUMNS * CELL_W, y + i // COLUMNS * CELL_H
            parts += [
                card(x + 3, top + 3, CELL_W - 6, CELL_H - 6, name in shown),
                icon(icons[name], x + CELL_W / 2 - 20, top + 18, 40),
                label(name, x + CELL_W / 2, top + 78),
            ]
        y += -(-len(names) // COLUMNS) * CELL_H + 16
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{y}">'
        f'<rect width="{WIDTH}" height="{y}" fill="{PAGE}"/>{"".join(parts)}</svg>'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("policy", nargs="*", help="show this policy's icon large, with its own category")
    parser.add_argument("-o", "--output", type=Path, default=Path(tempfile.gettempdir()) / "policy-icons.html")
    args = parser.parse_args()

    sheet = draw(args.policy)
    args.output.write_text(
        f'<!doctype html><meta charset="utf-8"><title>Policy icons</title>'
        f'<body style="margin:0;background:{PAGE}">{sheet}'
    )
    print(args.output)
    try:
        import resvg_py
    except ImportError:
        print("No PNG: pip install resvg-py to get one.")
        return
    png = args.output.with_suffix(".png")
    png.write_bytes(resvg_py.svg_to_bytes(svg_string=sheet, zoom=2))
    print(png)


if __name__ == "__main__":
    main()
