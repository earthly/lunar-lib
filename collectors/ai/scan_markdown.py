#!/usr/bin/env python3
"""Scan agent instruction files and agent docs for the ai collector.

Two modes, each printing the complete value of one Component JSON path:

    --mode instructions   reads instruction file paths (one per line) on stdin,
                          relative to the component root, and prints the
                          .ai.instructions object
    --mode agent-docs     scans the --docs-dirs directories for .md files and
                          prints the .ai.agent_docs object, or nothing when none
                          of the directories exist

Each file entry records size, the files it links to or @-imports (and whether
each target exists), any hidden Unicode and any HTML comments; instruction files
also record their headings and the files their @-imports pull in.

Markdown is read with CommonMark's block structure (block quotes, list items,
fenced and indented code, HTML blocks, paragraphs and headings). Code blocks,
inline code spans and HTML comment blocks are skipped, so `# comment` lines in a
shell snippet are not headings and an `@path` inside backticks is not an import.

Paths are relative to the component root, which may be a subdirectory of a
git repository: a file above it is ../shared/AGENTS.md. Only regular files
inside the repository (see repo_top; the component root when it isn't in one)
are read, and only their first MAX_PARSE_BYTES are parsed; a file whose content
was not read carries `read_error`.
"""

import argparse
import bisect
import json
import os
import re
import stat
import sys
import unicodedata
from urllib.parse import unquote

# Claude Code expands @imports at most four hops deep.
MAX_IMPORT_DEPTH = 4
MAX_HIDDEN_LINES = 5
MAX_PARSE_BYTES = 4 * 1024 * 1024
SOURCE = {"tool": "ai", "integration": "code"}

# A backtick fence's info string can't contain a backtick (CommonMark), so
# ```npm install``` at the start of a line is inline code, not a fence.
FENCE_OPEN = re.compile(r"^[ \t]*(?:(`{3,})[^`]*|(~{3,}).*)$")
FENCE_CLOSE = re.compile(r"^(`{3,}|~{3,})[ \t]*$")
LIST_MARKER = re.compile(r"([-*+]|([0-9]{1,9})[.)])(?=[ \t]|$)")
ATX_HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
HEADING = re.compile(r"^#{1,6}\s+(.*)$")
THEMATIC_BREAK = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
# CommonMark's HTML blocks: (start, end, can interrupt a paragraph). An end of
# None means the block ends at a blank line.
HTML_BLOCK_NAMES = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|"
    "dt|fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|"
    "li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|"
    "tfoot|th|thead|title|tr|track|ul"
)
# cmark's spacechar: tags and HTML block starts allow no other whitespace.
SPACE = r"[ \t\n\v\f\r]"
ATTRIBUTE = (r"(?:" + SPACE + r"+[a-zA-Z_:][a-zA-Z0-9:._-]*(?:" + SPACE + r"*=" + SPACE
             + r"*(?:[^ \t\n\v\f\r\"'=<>`\x00]+|'[^']*'|\"[^\"]*\"))?)")
OPEN_TAG = r"<[A-Za-z][A-Za-z0-9-]*" + ATTRIBUTE + r"*" + SPACE + r"*/?>"
CLOSE_TAG = r"</[A-Za-z][A-Za-z0-9-]*" + SPACE + r"*>"
HTML_BLOCKS = (
    (re.compile(r"<(?:script|pre|style|textarea)(?:[ \t\v\f>]|$)", re.I),
     re.compile(r"</(?:script|pre|style|textarea)>", re.I), True),
    (re.compile(r"<!--"), re.compile(r"-->"), True),
    (re.compile(r"<\?"), re.compile(r"\?>"), True),
    (re.compile(r"<![A-Za-z]"), re.compile(r">"), True),
    (re.compile(r"<!\[CDATA\[", re.I), re.compile(r"\]\]>"), True),
    (re.compile(r"</?(?:" + HTML_BLOCK_NAMES + r")(?:[ \t\v\f]|/?>|$)", re.I), None, True),
    (re.compile(r"(?:" + OPEN_TAG + "|" + CLOSE_TAG + r")[ \t\f]*$"), None, False),
)
# Inline raw HTML other than comments, which hides nothing: a tag, a processing
# instruction, a declaration or CDATA.
INLINE_TAG = re.compile(OPEN_TAG + "|" + CLOSE_TAG + r"|<![A-Za-z][^>]*>")
AUTOLINK = re.compile(r"<(?:[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\x00-\x20<>]*"
                      r"|[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)>")
# cmark ignores backtick runs longer than this.
MAX_BACKTICKS = 1000
BACKTICK_RUN = re.compile(r"`+")
ASCII_PUNCTUATION = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
# A link target is <...> or a run without spaces holding at most one level of
# balanced parentheses. Link text and titles are bounded so a crafted line
# can't make matching quadratic.
LINK_TARGET = r"(<[^>\n]*>|(?:[^()\s]|\([^()\s]*\))+)"
LINK_TITLE = r"(?:\s+(?:\"[^\"\n]{0,1000}\"|'[^'\n]{0,1000}'|\([^()\n]{0,1000}\)))?"
# Link text may hold one level of brackets, such as an image inside a link; an
# escaped "\[" does not open a link, but "\\[" (an escaped backslash) does.
LINK_TEXT = r"((?:[^\[\]\n]|\[[^\[\]\n]{0,1000}\]){0,1000})"
INLINE_LINK = re.compile(r"(?<!\\)(?:\\\\)*!?\[" + LINK_TEXT + r"\]\(\s*" + LINK_TARGET + LINK_TITLE + r"\s*\)")
# A reference definition is the whole line: label, destination, optional title.
# Footnote definitions ([^1]: text) and prose like "[Note]: text" are not.
REF_DEF = re.compile(r"^ {0,3}\[(?!\^)[^\]\n]{1,999}\]:[ \t]*(<[^>\n]*>|\S+)" + LINK_TITLE + r"[ \t]*$")
IMPORT = re.compile(r"(?:^|(?<=\s))@((?:\\ |[^\s@])+)")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
HAS_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}$")

# Emoji subdivision flags in the Unicode RGI set: black flag, tag letters, cancel tag.
RGI_SUBDIVISIONS = ("gbeng", "gbsct", "gbwls")
FLAG = re.compile(
    "\U0001F3F4(?:"
    + "|".join("".join(chr(0xE0000 + ord(c)) for c in tag) for tag in RGI_SUBDIVISIONS)
    + ")\U000E007F"
)
ZWSP = "\u200b"
ZWNJ = "\u200c"
ZWJ = "\u200d"
CGJ = "\u034f"
MVS = "\u180e"
TEXT_SELECTOR = "\ufe0e"
EMOJI_SELECTOR = "\ufe0f"
KEYCAP_BASES = frozenset("0123456789#*")
MALAYALAM_VIRAMA = "\u0d4d"
# Emoji bases outside the So and Sm categories: double exclamation, exclamation
# question, wavy dash, part alternation mark, information source.
EMOJI_PUNCTUATION = frozenset("\u203c\u2049\u3030\u303d\u2139")
EMOJI_MODIFIERS = (0x1F3FB, 0x1F3FF)
# Code points unassigned here but in these blocks are taken as emoji from a
# newer Unicode version than the running Python knows.
EMOJI_BLOCKS = (0x1F000, 0x1FAFF)
# Scripts whose letters and marks take a joiner: Arabic, Syriac, Thaana, N'Ko,
# the Indic and Brahmic blocks (Devanagari to Sinhala), Myanmar and Mongolian.
JOINING_SCRIPTS = (
    (0x0600, 0x07FF), (0x0860, 0x08FF), (0x0900, 0x0DFF), (0x1000, 0x109F), (0x1800, 0x18AF),
    (0xFB50, 0xFDFF), (0xFE70, 0xFEFE), (0x10EC0, 0x10EFF),
)
ARABIC_SCRIPT = (
    (0x0600, 0x06FF), (0x0750, 0x077F), (0x0870, 0x08FF), (0xFB50, 0xFDFF), (0xFE70, 0xFEFE), (0x10EC0, 0x10EFF),
)
# Scripts written without spaces that mark word breaks with a zero-width space:
# Thai, Lao, Myanmar and Khmer.
WORD_BREAK_SCRIPTS = (
    (0x0E00, 0x0EFF), (0x1000, 0x109F), (0x1780, 0x17FF), (0x19E0, 0x19FF), (0xA9E0, 0xA9FF), (0xAA60, 0xAA7F),
)
MONGOLIAN_LETTERS = (0x1820, 0x18AA)
# Characters that render as nothing: Unicode's Default_Ignorable_Code_Point
# set plus the invisible format characters outside it, the line and paragraph
# separators, the blank Braille pattern, the Khitan small script filler, the
# musical null notehead and the object replacement character. The prepended
# concatenation marks (U+0600-0605 and similar) render, so they are not here.
INVISIBLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F), (0x2028, 0x202E),
    (0x2060, 0x206F), (0x2800, 0x2800), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFFC), (0x13430, 0x1343F), (0x16FE4, 0x16FE4), (0x1BCA0, 0x1BCA3),
    (0x1D159, 0x1D159), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)
INVISIBLE_STARTS = [low for low, _ in INVISIBLE_RANGES]
FILLERS = frozenset((0x115F, 0x1160, 0x2800, 0x3164, 0xFFA0, 0x16FE4, 0x1D159))
BIDI = frozenset((0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)))
ZERO_WIDTH = frozenset((0x180E, 0x200B, 0x200C, 0x200D, 0xFEFF, *range(0x2060, 0x2065)))
SELECTORS = frozenset((0x180B, 0x180C, 0x180D, 0x180F, *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)))


class _Line:
    """A line whose runs of spaces and tabs are each scanned once, however many containers read them."""

    def __init__(self, text):
        self.text = text
        # The last scan: from text[start:] to the first character that isn't a space or tab, and its column.
        self.start = self.first = -1
        self.column = 0

    def indent(self, pos, pad, column):
        """(columns, end) of the spaces and tabs that start `pad` spaces followed by text[pos:], which start
        at `column`: `end` is the index of the first character after them."""
        if not self.start <= pos <= self.first:
            text, end, at = self.text, pos, column + pad
            while end < len(text):
                char = text[end]
                if char == " ":
                    at += 1
                elif char == "\t":
                    at += 4 - at % 4
                else:
                    break
                end += 1
            self.start, self.first, self.column = pos, end, at
        return self.column - column, self.first


def _dedent(line, pos, pad, column, columns):
    """(pos, pad, column) after removing up to `columns` columns of leading spaces and tabs
    from `pad` spaces followed by line[pos:], which start at `column`.

    A tab that is only partly removed leaves the rest of its width as `pad` spaces.
    """
    taken = min(pad, columns)
    if taken < pad:
        return pos, pad - taken, column + taken
    while pos < len(line) and taken < columns:
        char = line[pos]
        if char == " ":
            taken += 1
        elif char == "\t":
            width = 4 - (column + taken) % 4
            if taken + width > columns:
                return pos + 1, taken + width - columns, column + columns
            taken += width
        else:
            break
        pos += 1
    return pos, 0, column + taken


def _html_start(content, in_paragraph):
    """The end pattern of the HTML block `content` starts (None for one that ends at a blank line), or False."""
    for start, end, interrupts in HTML_BLOCKS:
        if start.match(content) and (interrupts or not in_paragraph):
            return end
    return False


class _Item:
    """An open list item: the columns its content is indented by, whether it has any yet,
    and whether the last line that reached its list was blank."""

    def __init__(self, width, empty):
        self.width = width
        self.empty = empty
        self.after_blank = False


QUOTE = "quote"


class _ThematicBreaks:
    """Which suffixes of a line, each starting at a non-blank character, are thematic breaks, in O(1) each."""

    def __init__(self, line):
        # cut: the last non-blank character unlike the line's last one; third: the third-last of those.
        last, self.cut, self.third, seen = None, -1, -1, 0
        for index in range(len(line) - 1, -1, -1):
            char = line[index]
            if char in " \t":
                continue
            if last is None:
                last = char
            if char != last:
                self.cut = index
                break
            seen += 1
            if seen == 3:
                self.third = index
        if last not in ("-", "*", "_"):
            self.third = -1

    def at(self, start):
        """Whether the line from `start` (a non-blank character) is a thematic break."""
        return self.cut < start <= self.third


def _fill(items):
    """Mark the items as having content, and forget them."""
    for item in items:
        item.empty = False
    items.clear()


def _lines(text):
    """Yield (line_number, line) for each line as CommonMark splits them: at "\n", "\r\n" or a lone "\r".

    Line numbers count "\n" only, as the "lines" count does, so the lines a lone
    "\r" splits one into share its number. A leading byte order mark is dropped.
    """
    for number, line in enumerate(text.removeprefix("\ufeff").split("\n"), start=1):
        for piece in line.removesuffix("\r").split("\r"):
            yield number, piece


def leaf_blocks(text, strip=False):
    """Yield (kind, lines) for each block outside code, in order.

    `kind` is "paragraph", "atx" (an ATX heading), "setext" (a setext heading's
    text lines), "html" or "comment" (an HTML block that opens with "<!--");
    `lines` is [(line_number, line)] with block quote markers and list item
    indentation removed. Follows CommonMark's block structure: block quotes and
    list items nest, a paragraph continues lazily past them, HTML blocks of
    types 1-5 run to their end marker (across blank lines) and types 6 and 7 to
    a blank line. Lines are split as _lines splits them. With `strip`, a
    paragraph's lines lose their leading whitespace unless lazy, and the link
    reference definitions above a setext underline are dropped, as in cmark's
    paragraph content; with only definitions there, the paragraph goes on.
    """
    containers = []  # QUOTE or _Item, outermost first
    maybe_empty = []  # items opened without content that may still have none
    leaf = None  # [kind, lines, extra]: extra is (char, length) for a fence, the end pattern for HTML
    for number, line in _lines(text):
        # The rest of the line is `pad` spaces followed by line[pos:], starting at `column`.
        pos, pad, column = 0, 0, 0
        cursor = _Line(line)
        matched = 0
        skip = False
        for container in containers:
            width, end = cursor.indent(pos, pad, column)
            if container is not QUOTE and end == len(line):
                # cmark skips a blank line that reaches a list right after another one, unless indented.
                if container.after_blank and width == 0:
                    skip = True
                    break
                container.after_blank = True
            elif container is not QUOTE:
                container.after_blank = False
            if container is QUOTE:
                if width >= 4 or line[end:end + 1] != ">":
                    break
                # The marker and one optional column of space after it.
                pos, pad, column = _dedent(line, end + 1, 0, column + width + 1, 1)
            elif end == len(line):
                # A blank line keeps an item that has no content yet only when indented as far as its content.
                if container.empty and width < container.width:
                    break
                pos, pad, column = _dedent(line, pos, pad, column, container.width)
            elif width >= container.width:
                pos, pad, column = _dedent(line, pos, pad, column, container.width)
            else:
                break
            matched += 1
        if skip:
            continue
        all_matched = matched == len(containers)
        blank = cursor.indent(pos, pad, column)[1] == len(line)

        if leaf and leaf[0] == "fence":
            if all_matched:
                width, end = cursor.indent(pos, pad, column)
                closing = FENCE_CLOSE.match(line[end:])
                if width < 4 and closing and closing.group(1)[0] == leaf[2][0] and len(closing.group(1)) >= leaf[2][1]:
                    leaf = None
                continue
            leaf = None
        elif leaf and leaf[0] in ("html", "comment"):
            if all_matched:
                if leaf[2] is None and blank:
                    yield leaf[0], leaf[1]
                    leaf = None
                    continue
                rest = " " * pad + line[pos:]
                leaf[1].append((number, rest))
                if leaf[2] is not None and leaf[2].search(rest):
                    yield leaf[0], leaf[1]
                    leaf = None
                continue
            yield leaf[0], leaf[1]
            leaf = None
        elif leaf and leaf[0] == "code":
            if all_matched and (blank or cursor.indent(pos, pad, column)[0] >= 4):
                continue
            leaf = None

        in_paragraph = leaf is not None and leaf[0] == "paragraph"
        breaks = None
        # Open new block quotes and list items.
        while True:
            width, start = cursor.indent(pos, pad, column)
            if start == len(line) or width >= 4:
                break
            if line[start] == ">":
                opened = QUOTE
                pos, pad, column = _dedent(line, start + 1, 0, column + width + 1, 1)
            else:
                marker = LIST_MARKER.match(line, start)
                if marker and breaks is None:
                    breaks = _ThematicBreaks(line)
                if not marker or breaks.at(start) or (
                        in_paragraph and all_matched and SETEXT_UNDERLINE.match(line[start:])):
                    break
                length = marker.end() - start
                spaces, after_end = cursor.indent(marker.end(), 0, column + width + length)
                empty = after_end == len(line)
                # Only a paragraph continued in its own containers limits what may interrupt it.
                if in_paragraph and all_matched and (
                        empty or (marker.group(2) is not None and int(marker.group(2)) != 1)):
                    break
                if empty or spaces >= 5:
                    spaces = 1
                opened = _Item(width + length + spaces, empty)
                pos, pad, column = _dedent(line, marker.end(), 0, column + width + length, spaces)
            if in_paragraph:
                yield leaf[0], leaf[1]
                leaf, in_paragraph = None, False
            del containers[matched:]
            _fill(maybe_empty)
            containers.append(opened)
            if opened is not QUOTE and opened.empty:
                maybe_empty.append(opened)
            matched = len(containers)
            all_matched = True
        rest = " " * pad + line[pos:]
        width, start = cursor.indent(pos, pad, column)
        blank = start == len(line)
        content = line[start:]

        if in_paragraph:
            if blank:
                yield leaf[0], leaf[1]
                leaf = None
                del containers[matched:]
                continue
            if all_matched and SETEXT_UNDERLINE.match(content) and width < 4:
                heading = _without_definitions(leaf[1]) if strip else leaf[1]
                if heading:
                    yield "setext", heading
                    leaf = None
                else:
                    # As in cmark: with only definitions above it, the underline continues the paragraph.
                    leaf[1] = [(number, content)]
                continue
            if width >= 4 or not (ATX_HEADING.match(content) or FENCE_OPEN.match(content)
                                  or THEMATIC_BREAK.match(content)
                                  or _html_start(content, True) is not False):
                leaf[1].append((number, rest.lstrip(" \t") if strip and all_matched else rest))
                _fill(maybe_empty)
                continue
            yield leaf[0], leaf[1]
            leaf = None
        if leaf is not None and leaf[0] == "paragraph":
            yield leaf[0], leaf[1]
            leaf = None
        del containers[matched:]
        if blank:
            continue
        _fill(maybe_empty)
        if width >= 4:
            leaf = ["code", [], None]
            continue
        fence = FENCE_OPEN.match(content)
        end = _html_start(content, False)
        if ATX_HEADING.match(content):
            yield "atx", [(number, content)]
        elif fence:
            run = fence.group(1) or fence.group(2)
            leaf = ["fence", [], (run[0], len(run))]
        elif end is not False:
            kind = "comment" if content.startswith("<!--") else "html"
            if end is not None and end.search(content):
                yield kind, [(number, rest)]
            else:
                leaf = [kind, [(number, rest)], end]
        elif not THEMATIC_BREAK.match(content):
            leaf = ["paragraph", [(number, rest.lstrip(" \t") if strip else rest)], None]
    if leaf is not None and leaf[0] not in ("fence", "code"):
        yield leaf[0], leaf[1]


def prose_lines(text):
    """Yield (line_number, line) for the lines of paragraphs, headings and HTML blocks other than comments."""
    for kind, lines in leaf_blocks(text):
        if kind != "comment":
            yield from lines


def _block_comments(block):
    """Offsets of the comments in raw HTML: each "<!--", up to its "-->" (or the end)."""
    offsets = []
    start = block.find("<!--")
    while start != -1:
        offsets.append(start)
        end = block.find("-->", start + 2)
        if end == -1:
            break
        start = block.find("<!--", end + 3)
    return offsets


def _skip_escaped(text, index):
    """The index past a backslash escape at `index`, or None when there is none."""
    if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in ASCII_PUNCTUATION:
        return index + 2
    return None


def _destination_end(text, index):
    """The index past a link destination starting at `index`, or None.

    Either <...> with no unescaped < or > or line break, or a nonempty run
    without whitespace whose unescaped parentheses balance, nested at most 32 deep.
    """
    size = len(text)
    if index < size and text[index] == "<":
        index += 1
        while index < size and text[index] != ">":
            if text[index] in "<\n":
                return None
            # As in cmark, a backslash takes whatever follows it here, a line break included.
            index += 2 if text[index] == "\\" else 1
        return index + 1 if index < size else None
    start, depth = index, 0
    while index < size and text[index] not in " \t\n\v\f\r":
        escaped = _skip_escaped(text, index)
        if escaped:
            index = escaped
            continue
        if text[index] == "(":
            depth += 1
            if depth > 32:
                return None
        elif text[index] == ")":
            if depth == 0:
                break
            depth -= 1
        index += 1
    return index if index > start and depth == 0 else None


def _title_end(text, index):
    """The index past a link title ("...", '...' or (...)) starting at `index`, or None.

    As cmark's longest match reads it: a closer or "(" right after a backslash
    may be part of the title, so the title runs to the last closer before the
    first closer or "(" with no backslash before it.
    """
    close = {"\"": "\"", "'": "'", "(": ")"}.get(text[index:index + 1])
    if close is None:
        return None
    delimiters = (close, "(") if close == ")" else (close,)
    last = None
    for index in range(index + 1, len(text)):
        if text[index] in delimiters:
            if text[index] == close:
                last = index
            if text[index - 1] != "\\":
                break
    return None if last is None else last + 1


def _link_tail_end(text, index):
    """The index past an inline link's "(destination title)" starting at `index`, or None."""
    if text[index:index + 1] != "(":
        return None
    index = _skip_spaces(text, index + 1, SPACECHARS)
    if text[index:index + 1] == ")":
        return index + 1
    end = _destination_end(text, index)
    if end is None:
        return None
    index = _skip_spaces(text, end, SPACECHARS)
    if index > end:
        index = _skip_spaces(text, _title_end(text, index) or index, SPACECHARS)
    return index + 1 if text[index:index + 1] == ")" else None


# The whitespace cmark skips around an inline link's destination and title.
SPACECHARS = " \t\n\v\f\r"


def _skip_spaces(text, index, chars=" \t\n"):
    while index < len(text) and text[index] in chars:
        index += 1
    return index


def _raw_html_end(text, start):
    """The index past the inline comment, processing instruction or CDATA section opening at `start`, or None.

    As cmark 0.31.2 reads them: <!--> and <!---> are whole comments. A "?"
    followed by anything but ">" is part of a processing instruction, and so is
    that next character. A comment or CDATA section ends at the first "-->" or
    "]]>" that ends a run of "-" or "]" 2, 5, 8, ... long, counted from the end
    of "<!--" or "<![CDATA[".
    """
    for empty in ("<!-->", "<!--->"):
        if text.startswith(empty, start):
            return start + len(empty)
    if text.startswith("<?", start):
        index = text.find("?", start + 2)
        while index != -1 and index + 1 < len(text):
            if text[index + 1] == ">":
                return index + 2
            index = text.find("?", index + 2)
        return None
    content, closer = (start + 4, "-->") if text.startswith("<!--", start) else (start + 9, "]]>")
    end = text.find(closer, content)
    while end != -1:
        run = end
        while run > content and text[run - 1] == closer[0]:
            run -= 1
        if (end - run) % 3 == 0:
            return end + 3
        end = text.find(closer, end + 1)
    return None


def _without_definitions(lines):
    """`lines` without the link reference definitions that open them, as cmark strips them from a paragraph."""
    source, offset = "\n".join(line for _, line in lines) + "\n", 0
    while (end := _definition_end(source, offset)) is not None:
        offset = end
    return lines[source.count("\n", 0, offset):] if offset else lines


def _definition_end(text, start):
    """The offset past the link reference definition at `start` in a paragraph's text, or None.

    As cmark reads one, with `text` ending in a line break and its lines
    stripped of leading whitespace as cmark strips them: a label of at most
    1000 UTF-8 bytes with something other than whitespace in it and no unescaped
    bracket, ":", a destination, then optionally, after whitespace, a title,
    and only spaces and tabs to the end of the line. The label and title may
    span lines, and the destination and the title may each start on the next
    line. When text follows the title, the definition ends before the title if
    that leaves the rest of its line empty. Footnote labels ([^1]) are prose.
    """
    if text[start:start + 1] != "[" or text[start + 1:start + 2] == "^":
        return None
    label = index = start + 1
    while index < len(text) and text[index] not in "[]":
        index = _skip_escaped(text, index) or index + 1
        if index - label > 1000:
            return None
    if (text[index:index + 2] != "]:" or not text[label:index].strip(" \t\n\v\f\r")
            or len(text[label:index].encode("utf-8", "surrogatepass")) > 1000):
        return None
    end = _destination_end(text, _skip_line_break(text, index + 2))
    if end is None:
        return None
    index = _skip_line_break(text, end)
    title = _title_end(text, index) if index > end else None
    for index in (title, end) if title else (end,):
        index = _skip_spaces(text, index, " \t")
        if text[index:index + 1] == "\n":
            return index + 1
    return None


def _skip_line_break(text, index):
    """The index past spaces and tabs, at most one line break, and the spaces and tabs after it."""
    index = _skip_spaces(text, index, " \t")
    if text[index:index + 1] == "\n":
        index = _skip_spaces(text, index + 1, " \t")
    return index


def _inline_comments(paragraph):
    """Offsets of the HTML comments in a paragraph's inline content.

    Reads left to right as CommonMark does: a backslash escapes the next ASCII
    punctuation character, a backtick run opens a code span closed by the next
    run of the same length (the comment syntax inside it is code), raw HTML (a
    tag, processing instruction, declaration or CDATA section) is skipped whole,
    and "<!--" opens a comment, or is plain text when nothing closes it
    (_raw_html_end has where these end). An autolink is skipped whole, and so
    is an inline link's "(destination title)", in which nothing opens. A "]"
    closes the last open "[" or "![", and closes a "[" as a link only when no
    link has ended since a "[" was last opened, as cmark's no_link_openers flag
    has it. Like cmark and cmark-gfm, once a search for a closing run has
    reached the end, an opener closes only if the last run of its length
    that a search passed lies after it.
    """
    runs = [(m.start(), m.end()) for m in BACKTICK_RUN.finditer(paragraph)]
    starts = [start for start, _ in runs]
    by_length = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(index)
    # The start of the last run of each length a closer search passed, and whether one reached the end.
    passed, exhausted = {}, False
    # Whether each open "[" or "![" is an image's; a link deactivates "[" openers until another is pushed.
    brackets, no_link_openers = [], True
    offsets = []
    # Whether to try another comment, processing instruction or CDATA section: as in cmark, not after one is unclosed.
    closable = True
    closers = {"?>": True, "]]>": True}
    pos = 0
    size = len(paragraph)
    while pos < size:
        char = paragraph[pos]
        if char == "\\" and pos + 1 < size and paragraph[pos + 1] in ASCII_PUNCTUATION:
            pos += 2
        elif char == "`":
            # The run from here: after an escaped backtick it starts inside a longer one.
            index = bisect.bisect_right(starts, pos) - 1
            length, opener_end = runs[index][1] - pos, runs[index][1]
            same = by_length.get(length, [])
            following = bisect.bisect_right(same, index)
            if length > MAX_BACKTICKS or (exhausted and passed.get(length, -1) <= opener_end):
                closer = None
            else:
                closer = same[following] if following < len(same) else None
                for start, end in runs[index + 1:(len(runs) if closer is None else closer + 1)]:
                    passed[end - start] = start
                exhausted = exhausted or closer is None
            pos = opener_end if closer is None else runs[closer][1]
        elif char == "[" or (char == "!" and paragraph.startswith("[", pos + 1)):
            image = char == "!"
            brackets.append(image)
            no_link_openers = no_link_openers and image
            pos += 2 if image else 1
        elif char == "]":
            if brackets:
                image = brackets.pop()
                end = _link_tail_end(paragraph, pos + 1) if image or not no_link_openers else None
                if end:
                    no_link_openers = no_link_openers or not image
                    pos = end
                    continue
            pos += 1
        elif char != "<":
            pos += 1
        elif autolink := AUTOLINK.match(paragraph, pos, min(size, pos + 4096)):
            pos = autolink.end()
        elif paragraph.startswith("<!--", pos):
            end = _raw_html_end(paragraph, pos) if closable else None
            if end is None:
                # As in cmark, no later "<!--" is tried either.
                closable = False
                pos += 4
            else:
                offsets.append(pos)
                pos = end
        else:
            opener, closer = ("<?", "?>") if paragraph.startswith("<?", pos) else ("<![CDATA[", "]]>")
            # cmark matches "<![CDATA[" in any letter case.
            opens = paragraph[pos:pos + len(opener)].upper() == opener
            tag = INLINE_TAG.match(paragraph, pos, min(size, pos + 4096))
            if tag:
                pos = tag.end()
            elif opens and closers[closer]:
                end = _raw_html_end(paragraph, pos)
                if end is None:
                    closers[closer] = False
                    pos += 1
                else:
                    pos = end
            else:
                pos += 1
    return offsets


def comment_lines(text):
    """The line each HTML comment outside code starts on: in HTML blocks, and inline in paragraphs and headings.

    Reference definitions that open a paragraph are not inline content, so they are skipped.
    """
    starts = []
    # As in cmark, which reads NUL as U+FFFD.
    text = text.replace("\x00", "\ufffd")
    for kind, lines in leaf_blocks(text, strip=True):
        if kind == "paragraph":
            lines = _without_definitions(lines)
            if not lines:
                continue
        joined = "\n".join(line for _, line in lines)
        if "<!--" not in joined:
            continue
        found = _block_comments(joined) if kind in ("html", "comment") else _inline_comments(joined)
        line_starts = [0]
        for _, line in lines[:-1]:
            line_starts.append(line_starts[-1] + len(line) + 1)
        for offset in found:
            starts.append(lines[bisect.bisect_right(line_starts, offset) - 1][0])
    return starts


def html_comments(text):
    starts = comment_lines(text)
    line_numbers = []
    for number in starts:
        if number not in line_numbers and len(line_numbers) < MAX_HIDDEN_LINES:
            line_numbers.append(number)
    return {"count": len(starts), "line_numbers": line_numbers}


def strip_code_spans(line):
    """Remove inline code spans: a backtick run up to the next run of the same length."""
    if "`" not in line:
        return line
    runs = [(m.start(), m.end()) for m in BACKTICK_RUN.finditer(line)]
    by_length = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(index)
    out = []
    pos = 0
    index = 0
    while index < len(runs):
        start, end = runs[index]
        same = by_length[end - start]
        following = bisect.bisect_right(same, index)
        if following < len(same):
            close = same[following]
            out.append(line[pos:start])
            pos = runs[close][1]
            index = close + 1
        else:
            index += 1
    out.append(line[pos:])
    return "".join(out)


def headings(text):
    """The text of each ATX heading."""
    found = []
    for kind, lines in leaf_blocks(text):
        match = HEADING.match(lines[0][1]) if kind == "atx" else None
        if match:
            # Drop a trailing "[...]" (inline anchors, links) and surrounding whitespace.
            found.append(match.group(1).split("[", 1)[0].strip())
    return found


def clean_target(raw):
    target = raw.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    return target


def is_local_link(target):
    if not target or target.startswith("#") or target.startswith("//"):
        return False
    if SCHEME.match(target) or "{{" in target:
        return False
    return True


def import_candidate(raw):
    """Return (path, explicit) for an @token, or None when it cannot be a file.

    An explicit import (starts like a path, or has a directory and an extension)
    is reported even when the file is missing. Any other token (`@README`,
    `@pytest.fixture`, `@someone`) is an import only if the file exists. A
    quoted path (`@"docs/a.md"`) is not an import.
    """
    if raw.startswith(("\"", "'")):
        return None
    token = raw.replace("\\ ", " ").rstrip(",;:)]}>\"'")
    if token.endswith(".") and not token.endswith(".."):
        token = token[:-1]
    if not token or "://" in token:
        return None
    if token.startswith(("./", "../", "~/", "/")):
        return token, True
    if "/" in token and HAS_EXTENSION.search(token):
        return token, True
    return token, False


def raw_references(text):
    """Yield (kind, target, explicit) for every link and @import candidate in the prose."""
    for _, line in prose_lines(text):
        line = strip_code_spans(line)
        for match in INLINE_LINK.finditer(line):
            for inner in INLINE_LINK.finditer(match.group(1)):
                yield "link", clean_target(inner.group(2)), True
            yield "link", clean_target(match.group(2)), True
        ref = REF_DEF.match(line)
        if ref:
            yield "link", clean_target(ref.group(1)), True
        for match in IMPORT.finditer(line):
            candidate = import_candidate(match.group(1))
            if candidate:
                yield ("import",) + candidate


def repo_top(root):
    """The nearest directory at or above `root` with a .git entry, or `root` when there is none.

    A .git directory or file (a worktree's or submodule's) marks the top of the work tree. Repository content
    can't plant one, since git won't check out a path named .git, and neither git's configuration nor its
    environment is consulted. The search goes up through `root`'s `..` entries, so above the top it looks only
    for .git entries. It needs `root`'s absolute path: when that can't be resolved (on musl when it reaches
    PATH_MAX, on glibc when it reaches PATH_MAX and a directory above `root` can't be listed, on macOS when a
    directory above it can't be searched), or the top is so far up that the `..` chain reaches PATH_MAX (about a
    third of PATH_MAX levels), `root` is its own top.
    """
    try:
        current, up = os.path.realpath(root), root
    except OSError:
        return root
    while True:
        if os.path.lexists(os.path.join(up, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return root
        current, up = parent, os.path.join(up, os.pardir)


MAX_SYMLINK_HOPS = 40


class SymlinkLoop(Exception):
    """More than MAX_SYMLINK_HOPS symlinks, all of them inside the boundary."""


class Unfollowable(Exception):
    """A path inside the boundary the walk can't follow, such as one longer than PATH_MAX from the boundary."""


# Opens a directory for lookups only, so it needs search but not read permission.
_SEARCH = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))

# Stands for the component's absolute path when it can't be resolved; no real path or link target contains NUL.
_UNRESOLVED = os.sep + "\0component"


def _under(top, path):
    """Whether `path` is `top` or below it; both absolute and normalized."""
    return path == top or path.startswith(top if top.endswith(os.sep) else top + os.sep)


class Tree:
    """The boundary directory, looked at through a descriptor opened from the component.

    Every lookup, check and open of a path inside the boundary is relative to the descriptor, so it doesn't go
    through the directories above the boundary. `top` and `start` are the realpaths of the boundary and of the
    component, used only to place paths against each other. For a relative component path, the component's comes
    from getcwd plus that path, and the boundary's is taken as given when it is a normalized prefix of it, as
    repo_top returns, so neither stats the directories above the boundary. When the component's can't be
    resolved, the component is the boundary, and a link to an absolute path leaves it.
    """

    def __init__(self, boundary, root=None):
        self.root = boundary if root is None else root
        try:
            self.start = os.path.realpath(self.root)
            given = os.path.isabs(boundary) and os.path.normpath(boundary) == boundary
            self.top = boundary if given and _under(boundary, self.start) else os.path.realpath(boundary)
        except OSError:
            self.top = self.start = _UNRESOLVED
        self._fd = None
        self._opened = False
        self._states = {}

    def __del__(self):
        if getattr(self, "_fd", None) is not None:
            os.close(self._fd)

    def fd(self):
        """A descriptor for the boundary, or None when it can't be opened."""
        if not self._opened:
            self._opened = True
            try:
                start = os.open(self.root, _SEARCH | os.O_DIRECTORY)
                try:
                    self._fd = os.open(os.path.relpath(self.top, self.start), _SEARCH | os.O_DIRECTORY,
                                       dir_fd=start)
                finally:
                    os.close(start)
            except (OSError, ValueError):
                self._fd = None
        return self._fd

    def below(self, path):
        """`path`, absolute and under the boundary, relative to it."""
        return path[len(self.top):].lstrip(os.sep) or "."

    def lstat(self, path):
        """os.lstat of `path`, absolute and under the boundary, through the descriptor."""
        fd = self.fd()
        if fd is None:
            raise Unfollowable(path)
        return os.lstat(self.below(path), dir_fd=fd)

    def searchable(self, path):
        """Whether `path`, absolute and under the boundary, is a directory that can be searched."""
        try:
            return stat.S_ISDIR(self.lstat(path).st_mode) and os.access(self.below(path), os.X_OK, dir_fd=self.fd())
        except (OSError, ValueError):
            return False

    def is_link(self, path):
        """Whether `path`, absolute and under the boundary, is a symlink; False when it can't be looked at."""
        try:
            return stat.S_ISLNK(self.lstat(path).st_mode)
        except (OSError, ValueError, Unfollowable):
            return False

    def contained(self, path):
        """Where `path`, relative to the component or absolute, resolves, or None when it leaves the boundary.

        The path is followed one part at a time, as the kernel follows it: a symlink is replaced by its target,
        and `..` goes to the parent of the directory reached so far. Only entries under the boundary are looked
        at; the walk stops as soon as it reaches a path that is neither under the boundary nor one of its
        ancestors, so the result doesn't depend on anything outside. A part that doesn't exist, or can't be looked
        at for lack of permission, is taken as written: the kernel can't follow it either.
        Raises SymlinkLoop after MAX_SYMLINK_HOPS symlinks, which the kernel refuses to follow (ELOOP), and
        Unfollowable when an entry inside can't be looked at for another reason.
        """
        return self._walk(path)[0]

    def _walk(self, path):
        """(contained(path), blocked): blocked when the walk took `.` or `..` from an entry inside the boundary that
        the kernel can't go through (one that doesn't exist, isn't a directory, or is a directory it can't search).
        Any other part after such an entry is looked up, and found missing, as the kernel finds it."""
        top = self.top
        current = os.sep if os.path.isabs(path) else self.start
        pending = path.split(os.sep)[::-1]
        hops = 0
        blocked = False
        while True:
            if _under(top, current):
                if not pending:
                    return current, blocked
            elif not pending or not _under(current, top):
                return None, blocked
            part = pending.pop()
            if part in ("", ".", "..") and _under(top, current) and not blocked:
                # The kernel looks these up in `current` too, so it must be a directory it can search.
                blocked = not self.searchable(current)
            if part in ("", "."):
                continue
            if part == "..":
                current = os.path.dirname(current)
                continue
            current = os.path.join(current, part)
            if not _under(top, current):
                continue
            try:
                mode = self.lstat(current).st_mode
            except (FileNotFoundError, NotADirectoryError, PermissionError):
                mode = None
            except (OSError, ValueError) as error:
                raise Unfollowable(path) from error
            link = mode is not None and stat.S_ISLNK(mode)
            if link:
                hops += 1
                if hops > MAX_SYMLINK_HOPS:
                    raise SymlinkLoop(path)
                try:
                    target = os.readlink(self.below(current), dir_fd=self.fd())
                except (OSError, ValueError) as error:
                    raise Unfollowable(path) from error
                current = os.sep if os.path.isabs(target) else os.path.dirname(current)
                pending.extend(target.split(os.sep)[::-1])

    def _resolve(self, path):
        """(state, real): the walk's verdict on `path` and, when it is "inside", where it resolves. A path inside
        that goes on past an entry the kernel can't go through is "missing"."""
        if path not in self._states:
            try:
                real, blocked = self._walk(path)
                self._states[path] = (("outside", None) if real is None else ("missing", None) if blocked
                                      else ("inside", real))
            except SymlinkLoop:
                self._states[path] = ("loop", None)
            except Unfollowable:
                self._states[path] = ("unfollowable", None)
        return self._states[path]

    def state(self, path):
        """Where the walk takes `path` (see contained): "inside", "missing", "outside", "loop" or "unfollowable"."""
        return self._resolve(path)[0]

    def parent(self, real):
        """A descriptor for the directory holding `real`, absolute and under the boundary with its symlinks resolved,
        and the name in it (`.` for the boundary itself). Each directory on the way is opened from the boundary's
        descriptor without following a symlink, so nothing outside is reached even if a part has changed since
        it was resolved. The caller closes the descriptor."""
        top = self.fd()
        if top is None:
            raise Unfollowable(real)
        *directories, name = self.below(real).split(os.sep)
        current = top
        try:
            for part in directories:
                inner = os.open(part, _SEARCH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                if current != top:
                    os.close(current)
                current = inner
            return (os.dup(top) if current == top else current), name
        except BaseException:
            if current != top:
                os.close(current)
            raise

    def kind(self, path):
        """What `path`, relative to the component or absolute, is: "outside", "unfollowable", "loop", "missing",
        "file", "directory" or "other". Only entries inside the boundary are looked at, through its descriptor."""
        state, real = self._resolve(path)
        if state != "inside":
            return state
        try:
            directory, name = self.parent(real)
        except (OSError, ValueError, Unfollowable):
            return "missing"
        try:
            mode = os.lstat(name, dir_fd=directory).st_mode
        except (OSError, ValueError):
            return "missing"
        finally:
            os.close(directory)
        return "file" if stat.S_ISREG(mode) else "directory" if stat.S_ISDIR(mode) else "other"

    def open(self, path, directory=False):
        """A descriptor for the regular file (or, with `directory`, the directory) `path` resolves to inside the
        boundary, opened without following a symlink. Raises OSError when there is none."""
        state, real = self._resolve(path)
        if state != "inside":
            raise FileNotFoundError(path)
        return self.open_real(real, directory)

    def open_real(self, real, directory=False):
        """Tree.open for `real`, absolute and under the boundary with its symlinks resolved."""
        try:
            parent, name = self.parent(real)
        except Unfollowable as error:
            raise FileNotFoundError(real) from error
        flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else os.O_NONBLOCK)
        try:
            fd = os.open(name, flags, dir_fd=parent)
        finally:
            os.close(parent)
        if not directory and not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise IsADirectoryError(real)
        return fd

    def inside(self, path):
        """Whether `path` doesn't leave the boundary as far as the walk follows it: a symlink loop inside, or a path
        the walk can't follow past a point inside, is inside."""
        return self.state(path) != "outside"


def resolve(kind, target, file_dir, root, boundary=None, tree=None):
    """Resolve a reference to a component-relative path, or None if it leaves the repo or can't name a file.

    The repo is `boundary` (default `root`), which holds `root`. Links are percent-decoded; @imports are taken
    literally. `tree` is Tree(boundary, root), when there is one already.
    """
    tree = Tree(root if boundary is None else boundary, root) if tree is None else tree
    prefix = os.path.relpath(tree.start, tree.top)
    path = target.split("#", 1)[0].split("?", 1)[0]
    if kind == "link":
        path = unquote(path)
    if not path or "\x00" in path:
        return None
    if kind == "import" and (path.startswith("~") or os.path.isabs(path)):
        # Claude resolves absolute and ~ imports on the developer's machine.
        return None
    if kind == "link" and path.startswith("/"):
        # Markdown renderers treat /path as relative to the repository root.
        joined = os.path.relpath(os.path.join(tree.top, path.lstrip("/")), tree.start)
    else:
        joined = os.path.join(file_dir, path)
    normalized = os.path.normpath(joined)
    from_top = os.path.normpath(os.path.join(prefix, normalized))
    if from_top == ".." or from_top.startswith("../") or os.path.isabs(normalized):
        return None
    if not tree.inside(normalized):
        return None
    return normalized


def references(text, file_path, root, real_path=None, boundary=None, tree=None):
    """Local links, resolved from the file's directory, and @imports, resolved from `real_path`'s when given."""
    file_dir = os.path.dirname(file_path) or "."
    import_dir = (os.path.dirname(real_path) or ".") if real_path is not None else file_dir
    tree = Tree(root if boundary is None else boundary, root) if tree is None else tree
    seen = set()
    out = []
    for kind, target, explicit in raw_references(text):
        if kind == "link" and not is_local_link(target):
            continue
        key = (kind, target)
        if key in seen:
            continue
        seen.add(key)
        path = resolve(kind, target, import_dir if kind == "import" else file_dir, root, boundary, tree)
        found = tree.kind(path) if path is not None else None
        if not explicit and found != "file":
            continue
        entry = {"target": target, "kind": kind, "path": path}
        if path is not None:
            entry["exists"] = found in ("file", "directory", "other")
        out.append(entry)
    return out


def invisible(char):
    code = ord(char)
    index = bisect.bisect_right(INVISIBLE_STARTS, code) - 1
    return index >= 0 and code <= INVISIBLE_RANGES[index][1]


def in_ranges(char, ranges):
    code = ord(char)
    return any(low <= code <= high for low, high in ranges)


def category(char):
    """The general category, with unassigned code points in the emoji blocks taken as symbols (So)."""
    value = unicodedata.category(char)
    if value == "Cn" and EMOJI_BLOCKS[0] <= ord(char) <= EMOJI_BLOCKS[1]:
        return "So"
    return value


def visible(char, categories):
    """A visible non-ASCII character whose general category starts with one of `categories`."""
    return not char.isascii() and not invisible(char) and category(char)[0] in categories


def shown(char):
    """Any visible character, ASCII included: not invisible, not whitespace, not a control character."""
    return not invisible(char) and not char.isspace() and category(char) != "Cc"


def emoji_symbol(char):
    return not char.isascii() and not invisible(char) and category(char) in ("So", "Sm")


def mongolian_letter(char):
    return MONGOLIAN_LETTERS[0] <= ord(char) <= MONGOLIAN_LETTERS[1] and category(char)[0] == "L"


def kind_of(code):
    if code in SELECTORS:
        return "variation_selector"
    if 0xE0000 <= code <= 0xE0FFF:
        return "tag"
    if code in BIDI:
        return "bidi"
    if code in ZERO_WIDTH:
        return "zero_width"
    if code in FILLERS:
        return "filler"
    return "format"


def presentation_allowed(text, index):
    """A text or emoji presentation selector right after an emoji base, or in a keycap (#, * or a digit, then U+20E3)."""
    before = text[index - 1] if index > 0 else "\n"
    if before in KEYCAP_BASES:
        return text[index + 1:index + 2] == "\u20e3"
    return emoji_symbol(before) or before in EMOJI_PUNCTUATION


def emoji_joiner(text, index):
    """A zero-width joiner between two emoji: after an emoji, a skin tone, or an emoji's presentation selector."""
    before = text[index - 1] if index > 0 else "\n"
    after = text[index + 1] if index + 1 < len(text) else "\n"
    if not emoji_symbol(after):
        return False
    if before == EMOJI_SELECTOR:
        return presentation_allowed(text, index - 1)
    return category(before) == "So" and not before.isascii() or \
        EMOJI_MODIFIERS[0] <= ord(before) <= EMOJI_MODIFIERS[1]


def allowed(text, index, allowed_tags):
    """Whether the invisible character at `index` belongs where it is.

    Each is allowed only where a script or an emoji sequence needs it, right
    after a visible character, except a byte order mark at the start of the
    text. The only invisible characters allowed after another are the joiner
    in an emoji sequence (an emoji, its presentation selector, then a joiner
    before the next emoji) and the tags of the three subdivision flags in
    `allowed_tags`.
    """
    char = text[index]
    code = ord(char)
    before = text[index - 1] if index > 0 else "\n"
    after = text[index + 1] if index + 1 < len(text) else "\n"
    if 0xE0000 <= code <= 0xE0FFF and not 0xE0100 <= code <= 0xE01EF:
        return index in allowed_tags
    if char in (TEXT_SELECTOR, EMOJI_SELECTOR):
        return presentation_allowed(text, index)
    if code in (0x180B, 0x180C, 0x180D, 0x180F):
        return mongolian_letter(before)
    if char == MVS:
        return mongolian_letter(before) and mongolian_letter(after)
    if char == CGJ:
        # Between two combining marks, to keep them from being reordered.
        return visible(before, "M") and visible(after, "M")
    if char == ZWSP:
        # Before a space or at a line end, as text editors leave it in Thai.
        return shown(before) and in_ranges(before, WORD_BREAK_SCRIPTS) and (shown(after) or after in " \t\r\n")
    if char in (ZWNJ, ZWJ):
        if invisible(after):
            return False
        if char == ZWJ and (before == MALAYALAM_VIRAMA or emoji_joiner(text, index)):
            # A Malayalam chillu (consonant, virama, joiner) ends a word before anything.
            return True
        if char == ZWNJ and shown(before) and visible(after, "L") and in_ranges(after, ARABIC_SCRIPT):
            # Persian puts a non-joiner before a suffix, even after a Latin word or a digit.
            return True
        if after.isascii() and after.isalnum():
            return False
        return visible(before, "LM") and in_ranges(before, JOINING_SCRIPTS)
    if code == 0xFEFF:
        return index == 0
    return False


def hidden_unicode(text):
    allowed_tags = set()
    for match in FLAG.finditer(text):
        allowed_tags.update(range(match.start() + 1, match.end()))
    kinds = {}
    line_numbers = []
    line_number = 1
    for index, char in enumerate(text):
        if char == "\n":
            line_number += 1
            continue
        if ord(char) < 0xAD or not invisible(char) or allowed(text, index, allowed_tags):
            continue
        kind = kind_of(ord(char))
        kinds[kind] = kinds.get(kind, 0) + 1
        if line_number not in line_numbers and len(line_numbers) < MAX_HIDDEN_LINES:
            line_numbers.append(line_number)
    return {"count": sum(kinds.values()), "kinds": kinds, "line_numbers": line_numbers}


def list_directory(top_fd, directory):
    """The names in `directory`, relative to the directory open as `top_fd`; its last component isn't followed
    when it is a symlink."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=top_fd)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def _same_entry(top_fd, a, b):
    """Whether `a` and `b`, relative to the directory open as `top_fd`, are the same entry."""
    try:
        first, second = os.lstat(a, dir_fd=top_fd), os.lstat(b, dir_fd=top_fd)
    except (OSError, ValueError):
        return False
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


class Scanner:
    """Reads and parses the files of one component, each at most once.

    Files are read anywhere inside `boundary`, by default the nearest directory with a `.git` entry (see repo_top).
    """

    def __init__(self, root, boundary=None):
        self.root = root
        self.boundary = repo_top(root) if boundary is None else boundary
        self.tree = Tree(self.boundary, root)
        self._boundary_real = self.tree.top
        self._files = {}
        self._refs = {}
        self._resolved = {}
        self._listings = {}
        # Spelled as on disk, so a root given in another letter case still yields paths relative to it.
        root_real = self.tree.start
        self._root_real = root_real
        if _under(self._boundary_real, root_real):
            self._root_real = os.path.normpath(os.path.join(
                self._boundary_real, self._on_disk(self.tree.below(root_real))))

    def read(self, path):
        """Return (info, text): info has bytes, lines and, when the content was not read, read_error."""
        if path in self._files:
            return self._files[path]
        problem = {"outside": "outside-repo", "unfollowable": "unreadable", "loop": "missing", "missing": "missing",
                   "directory": "not-a-file", "other": "not-a-file"}.get(self.tree.kind(path))
        if problem:
            result = ({"bytes": 0, "lines": 0, "read_error": problem}, "")
        else:
            try:
                fd = self.tree.open(path)
                size = os.fstat(fd).st_size
                lines = 0
                head = bytearray()
                with os.fdopen(fd, "rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        lines += chunk.count(b"\n")
                        if len(head) < MAX_PARSE_BYTES:
                            head += chunk[:MAX_PARSE_BYTES - len(head)]
                result = ({"bytes": size, "lines": lines}, bytes(head).decode("utf-8", errors="replace"))
            except OSError:
                result = ({"bytes": 0, "lines": 0, "read_error": "unreadable"}, "")
        self._files[path] = result
        return result

    def references(self, path):
        """The path's links and @imports, each with the resolved_path its target finally points at (null when none).

        A symlinked file's @imports resolve from the file it points at, as Claude Code resolves them.
        """
        if path not in self._refs:
            refs = references(self.read(path)[1], path, self.root, self.resolved(path), self.boundary, self.tree)
            for ref in refs:
                ref["resolved_path"] = self.resolved(ref["path"]) if ref.get("exists") else None
            self._refs[path] = refs
        return self._refs[path]

    def imports(self, path):
        """The files the path's @imports pull in, nested up to four hops, each once.

        Each records its resolved_path; an import of a file already counted
        (the importing file itself, or one reached through another symlink)
        is skipped. Every file's @imports resolve from where it really is.
        """
        found = []
        visited = {os.path.normpath(path)}
        counted = {self.resolved(path)}
        frontier = [path]
        for _ in range(MAX_IMPORT_DEPTH):
            next_frontier = []
            for current in frontier:
                for ref in self.references(current):
                    target = ref["path"]
                    if ref["kind"] != "import" or target is None or target in visited or not ref.get("exists"):
                        continue
                    visited.add(target)
                    resolved = self.resolved(target)
                    if resolved is None or resolved in counted:
                        continue
                    counted.add(resolved)
                    info, _ = self.read(target)
                    if "read_error" in info:
                        continue
                    found.append({"path": target, "resolved_path": resolved, "bytes": info["bytes"]})
                    next_frontier.append(resolved)
            frontier = next_frontier
        return found

    def resolved(self, path):
        """The component-relative path of the file itself, with symlinks resolved, or None outside the repo.

        Each part is spelled as on disk: on a case-insensitive filesystem realpath keeps a link's letter case.
        """
        if path not in self._resolved:
            try:
                real = self.tree.contained(path)
                if real is not None:
                    spelled = self._on_disk(self.tree.below(real))
                    self._resolved[path] = os.path.relpath(os.path.join(self._boundary_real, spelled), self._root_real)
                else:
                    self._resolved[path] = None
            except (ValueError, OSError, SymlinkLoop, Unfollowable):
                self._resolved[path] = None
        return self._resolved[path]

    def _on_disk(self, rel):
        """`rel`, a path under the boundary, with each part in the letter case its directory lists.

        A path that doesn't exist comes back as given, and so does each part whose directory can't be listed.
        """
        fd = self.tree.fd()
        if fd is None:
            return rel
        try:
            os.lstat(rel, dir_fd=fd)
        except (OSError, ValueError):
            return rel
        parts, base = [], ""
        for part in rel.split(os.sep):
            listing = self._listing(base or ".")
            if listing is not None and part not in listing[0]:
                here = os.path.join(base, part)
                part = next((n for n in listing[1].get(part.lower(), ())
                             if _same_entry(fd, os.path.join(base, n), here)), part)
            parts.append(part)
            base = os.path.join(base, part)
        return os.path.join(*parts)

    def _listing(self, directory):
        """(set of names, {lowercase name: sorted names}) for `directory`, relative to the boundary, or None when
        it can't be listed."""
        if directory not in self._listings:
            try:
                names = list_directory(self.tree.fd(), directory)
            except OSError:
                self._listings[directory] = None
            else:
                by_lower = {}
                for n in sorted(names):
                    by_lower.setdefault(n.lower(), []).append(n)
                self._listings[directory] = (set(names), by_lower)
        return self._listings[directory]

    def describe(self, path, instruction):
        info, text = self.read(path)
        entry = {
            "path": path,
            "dir": os.path.dirname(path) or ".",
            "filename": os.path.basename(path),
            "lines": info["lines"],
            "bytes": info["bytes"],
        }
        if instruction:
            entry["sections"] = headings(text)
        # The entry itself is looked at only when its directory resolves inside the repository.
        try:
            parent = self.tree.contained(os.path.dirname(path) or ".")
        except (SymlinkLoop, Unfollowable):
            parent = None
        own = os.path.join(parent, os.path.basename(path)) if parent is not None else None
        is_symlink = own is not None and self.tree.is_link(own)
        target = None
        if is_symlink:
            try:
                target = os.readlink(self.tree.below(own), dir_fd=self.tree.fd())
            except (OSError, ValueError):
                is_symlink = False
        entry["is_symlink"] = is_symlink
        entry["symlink_target"] = target
        entry["resolved_path"] = self.resolved(path)
        entry["references"] = self.references(path)
        if instruction:
            imports = self.imports(path)
            entry["imports"] = imports
            entry["import_bytes"] = sum(i["bytes"] for i in imports)
        entry["hidden_unicode"] = hidden_unicode(text)
        entry["html_comments"] = html_comments(text)
        if "read_error" in info:
            entry["read_error"] = info["read_error"]
        return entry


def total_bytes(files):
    """Bytes of the distinct files read, each counted once at its resolved path."""
    sizes = {f["resolved_path"]: f["bytes"] for f in files if f["resolved_path"] is not None and "read_error" not in f}
    return sum(sizes.values())


def normalize(path):
    path = path.strip()
    return os.path.normpath(path) if path else ""


def docs_dirs(value):
    """Component-relative docs directories from a comma-separated input; absolute or escaping ones are dropped."""
    out = []
    for raw in value.split(","):
        raw = raw.strip()
        if not raw:
            continue
        path = normalize(raw)
        if os.path.isabs(raw) or path == ".." or path.startswith("../"):
            print(f"scan_markdown: ignoring agent docs dir outside the component: {raw}", file=sys.stderr)
            continue
        out.append(path)
    return out


def markdown_entries(tree, docs_dir):
    """Component-relative paths of the .md entries under `docs_dir`, symlinks included whatever they point at.

    `docs_dir` itself may be a symlink inside `tree`; under it, only real directories are walked into, and a
    symlink's target is never looked at. Each directory is opened through the tree's descriptor. A directory that
    can't be listed is skipped.
    """
    state, real = tree._resolve(docs_dir)
    if state != "inside":
        return []
    found = []
    pending = [(os.path.normpath(docs_dir), real)]
    while pending:
        directory, real = pending.pop()
        try:
            fd = tree.open_real(real, directory=True)
        except OSError:
            continue
        try:
            with os.scandir(fd) as listing:
                for entry in listing:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((os.path.join(directory, entry.name), os.path.join(real, entry.name)))
                    elif entry.name.lower().endswith(".md"):
                        found.append(os.path.join(directory, entry.name))
        except OSError:
            pass
        finally:
            os.close(fd)
    return found


def agent_docs_object(scanner, dirs):
    root = scanner.root
    tree = Tree(root)
    existing = [d for d in dirs if tree.kind(d) == "directory"]
    if not existing:
        return None
    paths = set()
    for docs_dir in existing:
        paths.update(markdown_entries(tree, docs_dir))
    files = [scanner.describe(path, instruction=False) for path in sorted(paths)]
    return {
        "dirs": existing,
        "files": files,
        "count": len(files),
        "total_bytes": total_bytes(files),
        "source": SOURCE,
    }


def instructions_object(files):
    if not files:
        return {"root": {"exists": False}, "all": [], "count": 0, "total_bytes": 0,
                "directories": [], "source": SOURCE}
    root_files = [f for f in files if f["dir"] == "."]
    if root_files:
        chosen = next((f for f in root_files if not f["is_symlink"]), root_files[0])
        root = {"exists": True, "filename": chosen["filename"], "lines": chosen["lines"],
                "bytes": chosen["bytes"], "sections": chosen["sections"]}
    else:
        root = {"exists": False}
    directories = []
    for directory in sorted({f["dir"] for f in files}):
        entries = []
        for f in files:
            if f["dir"] != directory:
                continue
            item = {"filename": f["filename"], "is_symlink": f["is_symlink"]}
            if f["is_symlink"]:
                item["symlink_target"] = f["symlink_target"]
            entries.append(item)
        directories.append({"dir": directory, "files": entries})
    return {
        "root": root,
        "all": files,
        "count": len(files),
        "total_bytes": total_bytes(files),
        "directories": directories,
        "source": SOURCE,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("instructions", "agent-docs"), required=True)
    parser.add_argument("--docs-dirs", default="", help="Comma-separated agent docs directories (agent-docs mode)")
    parser.add_argument("--root", default=".", help="Component root (paths are relative to it)")
    args = parser.parse_args()

    scanner = Scanner(args.root)
    if args.mode == "agent-docs":
        docs = agent_docs_object(scanner, docs_dirs(args.docs_dirs))
        if docs is not None:
            json.dump(docs, sys.stdout)
        return

    paths = sorted({normalize(line) for line in sys.stdin.read().splitlines()} - {""})
    files = [scanner.describe(p, instruction=True) for p in paths]
    json.dump(instructions_object(files), sys.stdout)


if __name__ == "__main__":
    main()
