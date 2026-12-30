#!/usr/bin/env python3
"""Draw the plugin icons on the website's dark cards, to look at them before a PR.

Shows the icon of every policy, collector and cataloger at 40px, about the size it
has on the website, with the policies grouped by category. Name a plugin to see its
icon large, and below it only the icons of its own group. Writes an HTML page, and a PNG at twice the size next to it when
resvg-py is installed (`pip install resvg-py`).

Usage:
    python scripts/plugin_icon_sheet.py [plugin ...] [-o sheet.html]

A plugin is a name such as `terraform`, or `collectors/terraform` when a policy and
a collector share the name and you want only one.
"""

import argparse
import base64
import glob
import re
import sys
import tempfile
from html import escape
from pathlib import Path

KINDS = ("policies", "collectors", "catalogers")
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


def group(plugin):
    kind, name = plugin.split("/")
    if kind != "policies":
        return kind
    manifest = Path(plugin) / "lunar-policy.yml"
    text = manifest.read_text() if manifest.exists() else ""
    found = re.search(r'^\s+category:\s*"?([\w-]+)', text, re.M)
    return f"policies: {found[1] if found else 'no category yet'}"


def draw(asked):
    icons = {
        "/".join(Path(path).parts[-4:-2]): path
        for kind in KINDS
        for path in sorted(glob.glob(f"{kind}/*/assets/*.svg"))
    }
    shown, missing = [], []
    for name in asked:
        found = [plugin for plugin in icons if name.rstrip("/") in (plugin, plugin.split("/")[1])]
        shown += [plugin for plugin in found if plugin not in shown]
        missing += [] if found else [name]
    if missing or not icons:
        sys.exit(f"No icon in <{'|'.join(KINDS)}>/<name>/assets/ for: {', '.join(missing) or 'any plugin'}")

    parts, y = [], 20
    for name in shown:
        parts += [card(20, y, WIDTH - 40, 280), label(name, 36, y + 28, 14, "start")]
        for x, size in ((60, 40), (150, 64), (270, 128), (460, 240)):
            parts.append(icon(icons[name], x, y + 140 - size / 2, size))
        y += 300

    groups = {}
    for name in icons:
        groups.setdefault(group(name), []).append(name)
    for title, names in groups.items():
        if shown and not set(shown) & set(names):
            continue
        parts.append(label(title, 20, y + 16, 14, "start"))
        y += 28
        for i, name in enumerate(names):
            x, top = 20 + i % COLUMNS * CELL_W, y + i // COLUMNS * CELL_H
            parts += [
                card(x + 3, top + 3, CELL_W - 6, CELL_H - 6, name in shown),
                icon(icons[name], x + CELL_W / 2 - 20, top + 18, 40),
                label(name.split("/")[1], x + CELL_W / 2, top + 78, min(11, 230 / len(name))),
            ]
        y += -(-len(names) // COLUMNS) * CELL_H + 16
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{y}">'
        f'<rect width="{WIDTH}" height="{y}" fill="{PAGE}"/>{"".join(parts)}</svg>'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("plugin", nargs="*", help="show this plugin's icon large, with its own group")
    parser.add_argument("-o", "--output", type=Path, default=Path(tempfile.gettempdir()) / "plugin-icons.html")
    args = parser.parse_args()

    sheet = draw(args.plugin)
    args.output.write_text(
        f'<!doctype html><meta charset="utf-8"><title>Plugin icons</title>'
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
