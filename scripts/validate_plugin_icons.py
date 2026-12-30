#!/usr/bin/env python3
"""Validate the color icons of policies, collectors and catalogers.

ai-context/plugin-icons.md explains how to make one. An icon is either

- a logo: one color, with at least 3:1 contrast on the website's dark card, or
- a picture: a 48x48 drawing that uses only the palette below, where every two
  colors that meet can be told apart.

Plugins with the same name share one icon, such as the terraform policy and the
terraform collector: the two files have to be identical.

The rules about neighboring colors, size and position are measured on a rendered
image, which needs resvg-py: `pip install resvg-py`. Line thickness and how many
colors a picture uses aren't checked: look at the icon with plugin_icon_sheet.py.

Usage:
    python scripts/validate_plugin_icons.py [--self-test] [--no-render] [icon.svg ...]

--no-render checks only the source: elements, colors, viewBox and file size.
"""

import re
import struct
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

KINDS = ("policies", "collectors", "catalogers")
CARD = "#141a28"  # what the icon sits on; also the palette's ink

# name: (color, family). Shades of one family may touch; other neighbors need MIN_NEIGHBOR.
PALETTE = {
    "ink": (CARD, "ink"),
    "white": ("#f0f2f5", "white"),
    "paper": ("#ccd0da", "white"),
    "amber": ("#ffcc33", "amber"),
    "amber dark": ("#cc9900", "amber"),
    "blue": ("#0099bb", "blue"),
    "blue dark": ("#007390", "blue"),
    "green": ("#00aa77", "green"),
    "green dark": ("#007d58", "green"),
    "red": ("#ff6465", "red"),
    "red dark": ("#d1444c", "red"),
}
NAMES = {color: name for name, (color, _) in PALETTE.items()}

MIN_ON_CARD = 3.0
MIN_NEIGHBOR = 1.8
GAP = 1.0  # units of ink that keep two colors apart
MAX_TOUCH = 1.0  # units of border between two such colors that go unnoticed
MIN_SIDE, MAX_SIDE = 42, 48  # the longer side of what's drawn, in units
MAX_OFF_CENTER = 1.5
MIN_LOGO_SIDE = 40
MAX_BYTES = {"logo": 8000, "picture": 4000}

SHAPES = {"svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}
LOGO_EXTRAS = {"defs", "mask", "clipPath", "use"}  # logos can come with these
SCALE = 6  # pixels per unit when measuring pictures


def luminance(color):
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def may_touch(a, b):
    """Whether two palette colors, given by name, can be neighbors."""
    (color_a, family_a), (color_b, family_b) = PALETTE[a], PALETTE[b]
    return family_a == family_b or contrast(color_a, color_b) >= MIN_NEIGHBOR


def tag(element):
    return element.tag.split("}")[-1]


def colors_in(element, inherited=None):
    """Yield the paint colors of an element and its children, except inside masks."""
    style = dict(
        part.split(":", 1) for part in re.sub(r"\s", "", element.get("style", "")).split(";") if ":" in part
    )
    inherited = dict(inherited or {"fill": "black", "stroke": "none"})
    for name in ("fill", "stroke"):
        inherited[name] = (style.get(name) or element.get(name) or inherited[name]).strip().lower()
    if tag(element) in ("mask", "clipPath"):
        return
    if tag(element) not in ("svg", "g", "defs", "use"):
        yield from inherited.values()
    for child in element:
        yield from colors_in(child, inherited)


def check_source(text):
    """Return (kind, colors, viewBox, errors) from the SVG source."""
    try:
        # Expat caps entity expansion, and ElementTree doesn't load external entities.
        # nosemgrep: python.lang.security.use-defused-xml-parse.use-defused-xml-parse
        root = ET.fromstring(text)
    except ET.ParseError as e:
        return None, set(), None, [f"invalid XML: {e}"]

    errors = []
    colors = {c for c in colors_in(root) if c != "none"}
    odd = sorted(c for c in colors if not re.fullmatch(r"#[0-9a-f]{6}", c))
    if odd:
        errors.append(
            f"paint every shape with a six-digit color or none, not {', '.join(odd)}"
            + (" (black is also what a shape without a fill gets)" if "black" in odd else "")
        )
    kind = "logo" if len(colors) == 1 and not colors & set(NAMES) else "picture"

    allowed = SHAPES | (LOGO_EXTRAS if kind == "logo" else set())
    extra = sorted({tag(e) for e in root.iter()} - allowed)
    if extra:
        errors.append(f"not allowed in a {kind}: <{'>, <'.join(extra)}>")

    try:
        view = [float(n) for n in root.get("viewBox", "").replace(",", " ").split()]
    except ValueError:
        view = []
    if len(view) != 4 or min(view[2:]) <= 0:
        errors.append("the <svg> needs a viewBox")
        view = None

    if kind == "picture":
        unknown = sorted(c for c in colors if c not in NAMES and c not in odd)
        if unknown:
            errors.append(f"not in the palette: {', '.join(unknown)}")
        if view and view != [0, 0, 48, 48]:
            errors.append('a picture needs viewBox="0 0 48 48"')
        if re.search(r"opacity", text):
            errors.append("no opacity in a picture: it mixes colors that aren't in the palette")
    else:
        for color in colors - set(odd):
            ratio = contrast(color, CARD)
            if ratio < MIN_ON_CARD:
                errors.append(f"{color} has {ratio:.1f}:1 contrast on the card; it needs {MIN_ON_CARD}:1")

    size = len(text.encode())
    if size > MAX_BYTES[kind]:
        errors.append(f"{size} bytes; a {kind} stays under {MAX_BYTES[kind]}")
    return kind, colors, view, errors


def read_png(data):
    """Decode an 8-bit RGBA PNG into (width, height, bytes)."""
    pos, idat, width, height = 8, b"", 0, 0
    while pos < len(data):
        length, name = struct.unpack(">I4s", data[pos : pos + 8])
        chunk = data[pos + 8 : pos + 8 + length]
        if name == b"IHDR":
            width, height, depth, mode = struct.unpack(">IIBB", chunk[:10])
            if (depth, mode) != (8, 6):
                raise ValueError(f"unexpected PNG format: depth {depth}, color type {mode}")
        elif name == b"IDAT":
            idat += chunk
        pos += 12 + length
    raw, stride, out = zlib.decompress(idat), width * 4, bytearray()
    above = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        method, row = raw[start], bytearray(raw[start + 1 : start + 1 + stride])
        for i in range(stride) if method else ():
            left = row[i - 4] if i >= 4 else 0
            up = above[i]
            corner = above[i - 4] if i >= 4 else 0
            if method == 1:
                guess = left
            elif method == 2:
                guess = up
            elif method == 3:
                guess = (left + up) // 2
            else:
                p = left + up - corner
                guess = min((left, up, corner), key=lambda v: abs(p - v))
            row[i] = (row[i] + guess) & 255
        out += row
        above = row
    return width, height, bytes(out)


def render(text, view, pad, scale):
    """Draw the icon with hard edges, `pad` units larger on every side."""
    import resvg_py

    x, y, w, h = view
    frame = f"{x - pad} {y - pad} {w + 2 * pad} {h + 2 * pad}"
    start = re.search(r"<svg\b[^>]*>", text)
    head = re.sub(r"""\s(width|height|viewBox|overflow|shape-rendering)=("[^"]*"|'[^']*')""", "", start[0])
    head = head[:-1] + (
        f' viewBox="{frame}" width="{round((w + 2 * pad) * scale)}" '
        f'height="{round((h + 2 * pad) * scale)}" shape-rendering="crispEdges">'
    )
    return read_png(resvg_py.svg_to_bytes(svg_string=text[: start.start()] + head + text[start.end() :]))


def check_render(text, kind, view):
    # Logos come in any size, so measure them on a scale of 48 units too.
    unit = max(view[2:]) / 48
    pad = 6
    width, height, pixels = render(text, view, pad * unit, SCALE / unit)
    ink = NAMES[CARD]
    exact = {tuple(bytes.fromhex(color[1:])): name for color, name in NAMES.items()}

    names, drawn = [], []
    for i in range(0, len(pixels), 4):
        if pixels[i + 3] < 128:
            names.append(ink)
            continue
        # Ink on the card can't be seen, so it doesn't count as drawn.
        names.append(exact.get(tuple(pixels[i : i + 3]), "?"))
        if names[-1] != ink:
            drawn.append(i // 4)
    if not drawn:
        return ["nothing is drawn"]

    errors = []
    x0, x1 = min(i % width for i in drawn), max(i % width for i in drawn) + 1
    y0, y1 = min(drawn) // width, max(drawn) // width + 1
    left, right = x0 / SCALE - pad, x1 / SCALE - pad
    top, bottom = y0 / SCALE - pad, y1 / SCALE - pad
    limit_x, limit_y = view[2] / unit, view[3] / unit
    slack = 1.01 / SCALE
    if left < -slack or top < -slack or right > limit_x + slack or bottom > limit_y + slack:
        errors.append(
            f"cut off by the viewBox: it's drawn from {left:.1f},{top:.1f} to {right:.1f},{bottom:.1f} "
            f"of {limit_x:.0f}x{limit_y:.0f}"
        )
    side = max(right - left, bottom - top)
    if kind == "logo":
        if side < MIN_LOGO_SIDE:
            errors.append(f"too small: it fills {side / 48:.0%} of the viewBox, tighten the viewBox around it")
        return errors

    if side < MIN_SIDE:
        errors.append(f"too small: the longer side is {side:.1f} units, make it {MIN_SIDE} to {MAX_SIDE}")
    off = max(abs((left + right) / 2 - 24), abs((top + bottom) / 2 - 24))
    if off > MAX_OFF_CENTER:
        errors.append(
            f"off center: it's drawn from {left:.1f},{top:.1f} to {right:.1f},{bottom:.1f}, "
            f"which should leave the same room on opposite sides"
        )

    # Colors that meet, or that only a hairline keeps apart.
    clash = {
        (a, b) for a in PALETTE for b in PALETTE if a != b and not may_touch(a, b)
    }
    reach = round(GAP * SCALE)
    touching = {}
    for direction in (1, width):
        for i, name in enumerate(names):
            if name == ink or i + direction * reach >= len(names) or names[i + direction] == name:
                continue
            for step in range(1, reach + 1):
                other = names[i + direction * step]
                if (name, other) in clash:
                    pair = tuple(sorted((name, other)))
                    touching.setdefault(pair, []).append(i)
                    break
    for (a, b), where in sorted(touching.items()):
        if len(where) / SCALE > MAX_TOUCH:
            at = where[len(where) // 2]
            errors.append(
                f"{a} meets {b} near {at % width / SCALE - pad:.0f},{at // width / SCALE - pad:.0f}: "
                f"{contrast(PALETTE[a][0], PALETTE[b][0]):.1f}:1 contrast, neighbors need {MIN_NEIGHBOR}:1. "
                f"Leave {GAP + 0.5:g} units of ink between them"
            )
    return errors


def check_icon(text, measure=True):
    kind, _, view, errors = check_source(text)
    if measure and kind and view and not errors:
        errors = check_render(text, kind, view)
    return kind, errors


def find_icons(plugin="*", root=Path()):
    return sorted(path for kind in KINDS for path in root.glob(f"{kind}/{plugin}/assets/*.svg"))


def check_twins(path, root=Path()):
    """A policy, a collector and a cataloger with the same name share one icon."""
    data = Path(path).read_bytes()
    twins = find_icons(Path(path).resolve().parts[-3], root)
    different = [str(twin) for twin in twins if twin.read_bytes() != data]
    if not different:
        return []
    return [f"not the same as {', '.join(different)}: plugins with the same name share one icon"]


def picture(body, view="0 0 48 48"):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}">{body}</svg>'


DISC = '<circle cx="24" cy="24" r="23" fill="#0099bb"/>'
SELF_TEST_GOOD = [
    ("a one-color logo", picture('<path fill="#4f86f0" d="M1 1h22v22H1z"/>', "0 0 24 24")),
    ("white on blue", picture(DISC + '<path fill="#f0f2f5" d="M14 14h20v20H14z"/>')),
    ("a darker shade of the same hue", picture(DISC + '<path fill="#007390" d="M14 14h20v20H14z"/>')),
    (
        "green on blue with ink between",
        picture(DISC + '<path fill="#00aa77" stroke="#141a28" stroke-width="3" d="M14 14h20v20H14z"/>'),
    ),
]
SELF_TEST_BAD = [
    ("gray on blue", picture(DISC + '<path fill="#79808f" d="M14 14h20v20H14z"/>'), "not in the palette: #79808f"),
    ("green on blue", picture(DISC + '<path fill="#00aa77" d="M14 14h20v20H14z"/>'), "blue meets green"),
    (
        "a hairline between green and blue",
        picture(DISC + '<path fill="#00aa77" stroke="#141a28" stroke-width=".6" d="M14 14h20v20H14z"/>'),
        "blue meets green",
    ),
    ("white on amber", picture('<circle cx="24" cy="24" r="23" fill="#ffcc33"/><path fill="#f0f2f5" d="M14 14h20v20H14z"/>'), "amber meets white"),
    ("a dark logo", picture('<path fill="#0f1689" d="M4 4h16v16H4z"/>', "0 0 24 24"), "contrast on the card"),
    ("a small logo", picture('<path fill="#4f86f0" d="M4 4h12v12H4z"/>', "0 0 24 24"), "tighten the viewBox"),
    ("a shape without a fill", picture('<path d="M4 4h16v16H4z"/>'), "black"),
    ("a gradient", picture('<linearGradient id="a"/>' + DISC + '<path fill="#f0f2f5" d="M9 9h9v9z"/>'), "<linearGradient>"),
    ("text", picture(DISC + '<text fill="#f0f2f5">A</text>'), "<text>"),
    ("opacity", picture(DISC + '<path fill="#f0f2f5" opacity=".5" d="M9 9h9v9z"/>'), "no opacity"),
    ("a picture that is cut off", picture('<circle cx="24" cy="24" r="27" fill="#0099bb"/><path fill="#f0f2f5" d="M14 14h20v20H14z"/>'), "cut off"),
    ("a small picture", picture('<circle cx="24" cy="24" r="12" fill="#0099bb"/><path fill="#f0f2f5" d="M20 20h8v8h-8z"/>'), "too small"),
    ("a picture off to one side", picture('<path fill="#0099bb" d="M0 0h20v46H0z"/><path fill="#f0f2f5" d="M5 5h9v9H5z"/>'), "off center"),
]


def self_test():
    failures = []
    for label, text in SELF_TEST_GOOD:
        _, errors = check_icon(text)
        if errors:
            failures.append(f"{label}: should pass, got {errors}")
        else:
            print(f"  OK  accepts: {label}")
    for label, text, expected in SELF_TEST_BAD:
        _, errors = check_icon(text)
        if expected not in "\n".join(errors):
            failures.append(f"{label}: expected '{expected}', got {errors or '(no errors)'}")
        else:
            print(f"  OK  rejects: {label}")

    with tempfile.TemporaryDirectory() as root:
        icons = {}
        for name, text in (("policies/a", "1"), ("collectors/a", "1"), ("catalogers/a", "2"), ("collectors/b", "2")):
            icons[name] = Path(root, name, "assets", "icon.svg")
            icons[name].parent.mkdir(parents=True)
            icons[name].write_text(text)
        for label, name, expected in (
            ("an icon that differs from its namesake", "policies/a", 1),
            ("an icon that differs from two namesakes", "catalogers/a", 2),
            ("an icon without a namesake", "collectors/b", 0),
        ):
            found = "\n".join(check_twins(icons[name], Path(root))).count(".svg")
            if found != expected:
                failures.append(f"{label}: expected {expected} differing file(s), got {found}")
            else:
                print(f"  OK  {'rejects' if expected else 'accepts'}: {label}")
    if failures:
        print("\nSelf-test FAILED:\n" + "\n".join(failures))
        return 1
    print(f"Self-test passed ({len(SELF_TEST_GOOD) + 1} accepted, {len(SELF_TEST_BAD) + 2} rejected).")
    return 0


def main():
    args = sys.argv[1:]
    measure = "--no-render" not in args
    if measure:
        try:
            import resvg_py  # noqa: F401
        except ImportError:
            print("Measuring icons needs resvg-py: pip install resvg-py (or use --no-render)")
            return 1
    if "--self-test" in args:
        return self_test()

    paths = [a for a in args if not a.startswith("--")]
    if not paths:
        empty = [kind for kind in KINDS if not list(Path().glob(f"{kind}/*/assets/*.svg"))]
        if empty:
            print(f"No icons in {', '.join(empty)}: COPY them into +lint in the Earthfile.")
            return 1
        paths = find_icons()

    failed, kinds = 0, {"logo": 0, "picture": 0}
    for path in paths:
        with open(path) as f:
            kind, errors = check_icon(f.read(), measure)
        errors = errors + check_twins(path)
        if errors:
            failed += 1
            print(f"FAIL: {path}")
            for error in errors:
                print(f"  {error}")
        else:
            kinds[kind] += 1
    if failed:
        print(f"\n{failed} icon(s) need fixing. See ai-context/plugin-icons.md.")
        return 1
    print(f"OK: {kinds['logo']} logo(s) and {kinds['picture']} picture(s) validated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
