"""Property-based tests for scan_markdown.py (Hypothesis).

Each property is checked on generated inputs with a fixed seed, so a CI run
explores the same examples every time.
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import HealthCheck, assume, given, settings, strategies as st
from markdown_it import MarkdownIt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import scan_markdown  # noqa: E402
from test_scan_markdown import assert_linear  # noqa: E402

SETTINGS = settings(derandomize=True, max_examples=300, deadline=None,
                    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])

# Invisible characters, written out here rather than taken from the scanner:
# Default_Ignorable_Code_Point (DerivedCoreProperties.txt, Unicode 16), then the
# invisible characters outside it: line and paragraph separators, the blank
# Braille pattern, interlinear annotation and object replacement characters,
# Egyptian hieroglyph format controls, the Khitan small script filler and the
# musical null notehead.
DEFAULT_IGNORABLE = [
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
    (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
]
OTHER_INVISIBLE = [(0x2028, 0x2029), (0x2800, 0x2800), (0xFFF9, 0xFFFC), (0x13430, 0x1343F), (0x16FE4, 0x16FE4),
                   (0x1D159, 0x1D159)]
INVISIBLE = DEFAULT_IGNORABLE + OTHER_INVISIBLE
# Each kind of invisible character is drawn equally often, so the large tag
# block doesn't crowd out selectors and joiners.
INVISIBLE_GROUPS = [
    *INVISIBLE,
    (0x200B, 0x200B), (0x200C, 0x200D), (0xFE0E, 0xFE0F), (0xFE00, 0xFE0D), (0xE0100, 0xE01EF),
    (0x180B, 0x180F), (0x034F, 0x034F), (0xE0020, 0xE007F),
]
INVISIBLE_CHAR = st.sampled_from(INVISIBLE_GROUPS).flatmap(lambda r: st.integers(r[0], r[1])).map(chr)
EMOJI_JOIN = "\ufe0f\u200d"

LATIN = "abcdefghijklmnopqrstuvwxyz ABCXYZ 0123456789 .,;:!?()-'\u00e9\u00e1\u00fc\u00f1\u00e7"
THAI = "".join(chr(c) for c in range(0x0E01, 0x0E2F)) + "\u0e32\u0e34\u0e48"
PERSIAN = "\u0628\u0627\u06cc\u0645\u062e\u0648\u0647\u0646"
CJK = "".join(chr(c) for c in range(0x4E00, 0x4E40))
EMOJI = ["\U0001F600", "\u2764", "\U0001F308", "\U0001F525", "\u263a", "\U0001F44D", "\u00a9"]
VISIBLE = st.one_of(st.sampled_from(LATIN), st.sampled_from(THAI), st.sampled_from(PERSIAN),
                    st.sampled_from(CJK), st.sampled_from(EMOJI))
VISIBLE_TEXT = st.lists(VISIBLE, min_size=1, max_size=40).map("".join)

ALLOWED_PIECES = [
    "\U0001F3F3\ufe0f\u200d\U0001F308",                 # rainbow flag
    "\U0001F441\ufe0f\u200d\U0001F5E8\ufe0f",          # eye in speech bubble
    "\U0001F468\U0001F3FD\u200d\U0001F4BB",            # technologist, skin tone
    "\U0001F9D1\u200d\U0001F91D\u200d\U0001F9D1",      # people holding hands
    "\u2764\ufe0f\u200d\U0001F525",                    # heart on fire
    "1\ufe0f\u20e3", "#\ufe0f\u20e3",                  # keycaps
    "\u2764\ufe0f", "\u263a\ufe0e", "\u2139\ufe0f",    # presentation selectors
    "\U0001F3F4\U000E0067\U000E0062\U000E0065\U000E006E\U000E0067\U000E007F",  # England
    "\U0001F3F4\U000E0067\U000E0062\U000E0073\U000E0063\U000E0074\U000E007F",  # Scotland
    "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # Persian, ZWNJ
    "\u0647\u0627\u200c.",                              # Persian, ZWNJ before punctuation
    "\u0915\u094d\u200d\u0937",                         # Devanagari, ZWJ after virama
    "\u0d28\u0d4d\u200d",                               # Malayalam chillu
    "\u0e20\u0e32\u0e29\u0e32\u200b\u0e44\u0e17\u0e22",  # Thai, word break
    "\u1820\u180b\u1821",                               # Mongolian selector
    "\u1837\u180e\u1820",                               # Mongolian vowel separator
    "API\u200c\u0647\u0627",                            # Persian suffix after a Latin word
    "\u06f1\u06f0\u200c\u0647\u0627",                   # Persian suffix after digits
    "\u0e20\u0e32\u0e29\u0e32\u200bPython",              # Thai word break before Latin
    "\u1797\u17b6\u179f\u17b6\u200b\u17d4",              # Khmer word break before khan
    "\u0d28\u0d4d\u200d1",                               # Malayalam chillu before a digit
    "\u2194\ufe0f", "\u203c\ufe0f", "\u00ae\ufe0e",       # emoji bases outside So
    "\U0001F642\u200d\u2194\ufe0f",                      # head shaking horizontally
    "\u05d0\u05b8\u034f\u05b7",                          # Hebrew, CGJ between points
    "#\ufe0e\u20e3", "*\ufe0f\u20e3",                       # keycaps with either selector
    "\u0e44\u0e17\u0e22\u200b",                           # Thai word break before a space or line end
]
SEPARATORS = st.sampled_from([" ", "\n", ", ", ". ", " - "])


# The characters allowed in some positions, drawn often after the first of a run.
TAIL_CHAR = st.sampled_from([chr(c) for c in (0xFE0E, 0xFE0F, 0x200D, 0x200C, 0x200B, 0x034F, 0x180B)])
SOMETIMES_ALLOWED = frozenset((0xFE0E, 0xFE0F, 0x200B, 0x200C, 0x200D, 0x034F, *range(0x180B, 0x1810), 0xFEFF))
# Invisible characters allowed nowhere after a visible character (a tag only in an emoji flag).
NEVER_ALLOWED = (st.sampled_from([*INVISIBLE, (0xFE00, 0xFE0D), (0xE0100, 0xE01EF)])
                 .flatmap(lambda r: st.integers(r[0], r[1])).filter(lambda c: c not in SOMETIMES_ALLOWED).map(chr))
LATIN_BEFORE = st.sampled_from([chr(c) for c in range(0x21, 0x7F)]
                               + list("\u00e9\u00e1\u00fc\u00f1\u00e7\u00df\u00f8\u00c6\u0101\u0142"))
# Letters of scripts that don't use joiners: Greek, Cyrillic, CJK, Hangul.
NON_JOINING = st.sampled_from(list("\u03b1\u03b2\u03a9\u0434\u0416\u044f\u4e2d\u6587\uac00\ud55c"))
MARKS = st.sampled_from(["\u0301", "\u0308", "\u0327"])
SELECTORS = st.one_of(st.integers(0xFE00, 0xFE0D), st.integers(0xE0100, 0xE01EF)).map(chr)
ARABIC_LETTERS = frozenset(PERSIAN)


def runs():
    """A run of two or more invisible characters that does not open with an emoji's selector-then-joiner."""
    return (st.tuples(INVISIBLE_CHAR, st.lists(st.one_of(TAIL_CHAR, INVISIBLE_CHAR), min_size=1, max_size=5))
            .map(lambda pair: pair[0] + "".join(pair[1])).filter(lambda run: not run.startswith(EMOJI_JOIN)))


class TestHiddenUnicodeProperties(unittest.TestCase):
    @SETTINGS
    @given(VISIBLE_TEXT, runs(), st.data())
    def test_invisible_runs_are_flagged(self, text, run, data):
        position = data.draw(st.integers(0, len(text)))
        result = scan_markdown.hidden_unicode(text[:position] + run + text[position:])
        # Every character after the first in a run follows an invisible one, and a joiner, a
        # zero-width space, CGJ or a vowel separator is never allowed before one.
        opens_alone = run[0] in "\u200b\u200c\u200d\u034f\u180e"
        self.assertGreaterEqual(result["count"], len(run) - (0 if opens_alone else 1), ascii(run))

    @SETTINGS
    @given(VISIBLE_TEXT, st.binary(min_size=1, max_size=24),
           st.lists(INVISIBLE_CHAR, min_size=16, max_size=16, unique=True), st.data())
    def test_payloads_are_mostly_flagged(self, text, payload, alphabet, data):
        pieces = []
        inserted = 0
        for byte in payload:
            # Each byte becomes two invisible characters, one per nibble, after a visible character.
            run = alphabet[byte >> 4] + alphabet[byte & 15]
            assume(EMOJI_JOIN not in run)
            pieces.append(data.draw(VISIBLE) + run)
            inserted += len(run)
        result = scan_markdown.hidden_unicode(text + "".join(pieces))
        self.assertGreaterEqual(result["count"], inserted / 2)

    @SETTINGS
    @given(VISIBLE_TEXT, INVISIBLE_CHAR, st.sampled_from("abcXYZ.;"))
    def test_one_invisible_character_after_ascii_is_flagged(self, text, char, letter):
        # After visible ASCII, only a keycap's emoji selector belongs, and "x" is no keycap.
        self.assertEqual(scan_markdown.hidden_unicode(text + " " + letter + char + "x")["count"], 1, ascii(char))

    @SETTINGS
    @given(VISIBLE_TEXT, st.one_of(LATIN_BEFORE, NON_JOINING, st.tuples(LATIN_BEFORE, MARKS).map("".join)),
           st.one_of(TAIL_CHAR, INVISIBLE_CHAR),
           st.one_of(VISIBLE, MARKS), VISIBLE_TEXT)
    def test_one_invisible_character_after_latin_is_flagged(self, prefix, before, char, after, suffix):
        # Also after Greek, Cyrillic, CJK and Hangul letters, and before or after a combining mark.
        # A Persian suffix may follow a Latin word after a non-joiner.
        assume(not (char == "\u200c" and after in ARABIC_LETTERS))
        # A presentation selector after #, * or a digit is a keycap when U+20E3 follows.
        assume(not (before[-1] in "#*0123456789" and char in "\ufe0e\ufe0f" and after == "\u20e3"))
        text = prefix + " " + before + char + after + suffix
        self.assertEqual(scan_markdown.hidden_unicode(text)["count"], 1, ascii(text))

    @SETTINGS
    @given(st.sampled_from(EMOJI + list(CJK[:8]) + ["\u2264", "\u2192", "\u845b"]), SELECTORS, VISIBLE)
    def test_standardized_and_ideographic_selectors_are_flagged(self, before, char, after):
        self.assertEqual(scan_markdown.hidden_unicode(before + char + after)["count"], 1, ascii(before + char))

    @SETTINGS
    @given(st.one_of(VISIBLE, st.sampled_from(["\u0d28\u0d4d", "\u1837", "\u0915\u094d", "\U0001F600"])),
           st.sampled_from(list("\u200b\u200c\u200d\u034f\u180e")), INVISIBLE_CHAR, VISIBLE)
    def test_joiners_and_breaks_before_an_invisible_character_are_flagged(self, before, opener, char, after):
        text = before + opener + char + after
        self.assertEqual(scan_markdown.hidden_unicode(text)["count"], 2, ascii(text))

    @SETTINGS
    @given(VISIBLE_TEXT, VISIBLE, NEVER_ALLOWED, VISIBLE, VISIBLE_TEXT)
    def test_never_allowed_characters_are_flagged_after_anything(self, prefix, before, char, after, suffix):
        text = prefix + before + char + after + suffix
        self.assertEqual(scan_markdown.hidden_unicode(text)["count"], 1, ascii(text))

    @SETTINGS
    @given(st.lists(st.one_of(st.sampled_from(ALLOWED_PIECES), VISIBLE_TEXT), min_size=1, max_size=12),
           st.data())
    def test_allowed_sequences_are_not_flagged(self, pieces, data):
        text = "".join(piece + data.draw(SEPARATORS) for piece in pieces)
        self.assertEqual(scan_markdown.hidden_unicode(text)["count"], 0, ascii(text))


class TestRobustness(unittest.TestCase):
    def scan_all(self, text):
        scan_markdown.headings(text)
        list(scan_markdown.raw_references(text))
        scan_markdown.hidden_unicode(text)
        scan_markdown.html_comments(text)

    @SETTINGS
    @given(st.text(max_size=3000))
    def test_arbitrary_text_never_raises(self, text):
        self.scan_all(text)
        assert_linear(self, self.scan_all, lambda n: text * n, 1)

    @SETTINGS
    @given(st.text(min_size=1, max_size=12), st.integers(1000, 20000))
    def test_long_repetitive_lines_are_linear(self, unit, times):
        assert_linear(self, self.scan_all, lambda n: unit * n, times // 8)

    @settings(derandomize=True, max_examples=100, deadline=None)
    @given(st.lists(st.sampled_from(["[", "]", "(", ")", "!", "\\", "`", "@", "#", " ", "<", ">", "a", "/", ".md",
                                     "\"", "'", "-", "*", "~", "\t", "\n", "    "]),
                    min_size=1, max_size=200))
    def test_markdown_punctuation_soup(self, parts):
        assert_linear(self, self.scan_all, lambda n: "".join(parts) * n, 6)


WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=8)
TARGET = st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=6),
                  min_size=1, max_size=3).map(lambda parts: "/".join(parts) + ".md")
WORDS = st.lists(WORD, min_size=1, max_size=5).map(" ".join)
LINK = st.tuples(WORDS, TARGET).map(lambda pair: f"[{pair[0]}]({pair[1]})")
ESCAPED = st.sampled_from(["\\[", "\\\\", "\\]"])
COMMENT = WORDS.map(lambda words: f"<!-- {words} -->")
CODE_SPAN = st.one_of(WORD, COMMENT).map(lambda inner: f"`{inner}`")
PIECE = st.one_of(WORD, LINK, ESCAPED, CODE_SPAN)
INLINE = st.tuples(st.lists(PIECE, min_size=1, max_size=6),
                   st.sampled_from([" ", ""])).map(lambda pair: pair[1].join(pair[0]))
# Inline content that may hold comments, closed or not, and runs over two lines.
COMMENTED_INLINE = st.tuples(
    st.lists(st.one_of(PIECE, COMMENT, WORD.map(lambda w: f"<!-- {w}")), min_size=1, max_size=6),
    st.sampled_from([" ", "", "\n"])).map(lambda pair: pair[1].join(pair[0]).lstrip("\n"))
BLOCK_COMMENT = st.lists(WORDS, min_size=1, max_size=3).map(lambda lines: "<!-- " + "\n".join(lines) + " -->")
HEADING_LINE = st.tuples(st.integers(1, 6), WORDS).map(lambda pair: "#" * pair[0] + " " + pair[1])
CODE_LINE = st.one_of(INLINE, HEADING_LINE, WORDS)
FENCE = st.lists(CODE_LINE, max_size=4).map(lambda lines: "```\n" + "".join(line + "\n" for line in lines) + "```")
INDENTED = st.lists(CODE_LINE, min_size=1, max_size=3).map(lambda lines: "\n".join("    " + line for line in lines))
BREAK = st.sampled_from(["---", "***", "___", "- - -", "* * *", "_ _ _", " -  -  - ", "***   "])
UNDERLINE = st.sampled_from(["---", "===", "-", "=", "  ---  "])
# A paragraph, then a thematic break or setext underline, then indented code on the next line.
CLOSED = st.one_of(
    st.tuples(INLINE, st.one_of(BREAK, UNDERLINE), INDENTED).map("\n".join),
    st.tuples(BREAK, INDENTED).map("\n".join),
)
BLOCK = st.one_of(HEADING_LINE, INLINE, FENCE, BREAK, INDENTED, CLOSED)
DOCUMENT = st.lists(BLOCK, min_size=1, max_size=8).map("\n\n".join)
# A comment block with blank lines inside, closed or not.
SPREAD_COMMENT = st.tuples(st.lists(WORDS, min_size=1, max_size=3), st.booleans()).map(
    lambda pair: "<!--\n\n" + "\n\n".join(pair[0]) + ("\n\n-->" if pair[1] else ""))
UNCLOSED_COMMENT = WORDS.map(lambda words: f"<!-- {words}")
# HTML blocks: type 1 (<pre>, to its end tag), 6 (a block tag) and 7 (any lone tag), each to a blank line.
RAW_LINE = st.one_of(COMMENT, WORDS, CODE_SPAN, st.sampled_from(["```", "~~~", "`", "    indented", "# h", "- item"]))
HTML_BLOCK = st.one_of(
    st.tuples(st.sampled_from(["<div>", "<table>", '<section class="x">', "</div>", "<custom-tag>", "<x-y a='1'>"]),
              st.lists(RAW_LINE, max_size=3)).map(lambda pair: "\n".join([pair[0], *pair[1]])),
    st.lists(RAW_LINE, max_size=3).map(lambda lines: "\n".join(["<pre>", *lines, "</pre>"])),
    st.tuples(st.sampled_from(["<div>", "<p>"]), RAW_LINE).map("".join),
)
LEAF = st.one_of(HEADING_LINE, INLINE, FENCE, BREAK, INDENTED, COMMENTED_INLINE, BLOCK_COMMENT, SPREAD_COMMENT,
                 UNCLOSED_COMMENT, HTML_BLOCK, HEADING_LINE.map(lambda h: h + " <!-- note -->"))


def list_of(blocks, marker):
    """Blocks as one list item: the first line after the marker, the rest indented to its content."""
    pad = " " * (len(marker) + 1)
    lines = "\n\n".join(blocks).split("\n")
    return "\n".join([f"{marker} {lines[0]}"] + [pad + line if line else "" for line in lines[1:]])


def quote_of(blocks):
    return "\n".join(f"> {line}" if line else ">" for line in "\n\n".join(blocks).split("\n"))


MARKER = st.sampled_from(["-", "*", "+", "1.", "2)", "10."])
INNER = st.one_of(
    LEAF,
    st.tuples(st.lists(LEAF, min_size=1, max_size=3), MARKER).map(lambda pair: list_of(*pair)),
    st.lists(LEAF, min_size=1, max_size=3).map(quote_of),
)
CONTAINER = st.one_of(
    st.tuples(st.lists(st.lists(INNER, min_size=1, max_size=3), min_size=1, max_size=3), MARKER)
    .map(lambda pair: "\n".join(list_of(item, pair[1]) for item in pair[0])),
    st.lists(INNER, min_size=1, max_size=3).map(quote_of),
)
COMMENTED_DOCUMENT = st.lists(st.one_of(BLOCK, COMMENTED_INLINE, BLOCK_COMMENT, SPREAD_COMMENT,
                                        HEADING_LINE.map(lambda h: h + " <!-- note -->")),
                              min_size=1, max_size=8).map("\n\n".join)
NESTED_DOCUMENT = st.lists(st.one_of(LEAF, CONTAINER), min_size=1, max_size=6).map("\n\n".join)


def markdown_it_view(text):
    """Link targets and ATX heading texts as a CommonMark parser sees them (setext headings are not read)."""
    tokens = MarkdownIt("commonmark").parse(text)
    links, heads = [], []
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.markup.startswith("#"):
            heads.append(tokens[index + 1].content)
        for child in token.children or []:
            if child.type == "link_open":
                links.append(child.attrs["href"])
    return links, heads


# A comment in raw HTML, as an HTML tokenizer reads one: <!--> and <!---> end at
# once, any other runs to the first "-->", or to the end of the HTML.
RAW_COMMENT = re.compile(r"<!-->|<!--->|<!--.*?(?:-->|\Z)", re.S)


def markdown_it_comments(text):
    """The line each HTML comment starts on, as a CommonMark parser sees them."""
    lines = []
    for token in MarkdownIt("commonmark").parse(text):
        if token.type == "html_block":
            for match in RAW_COMMENT.finditer(token.content):
                lines.append(token.map[0] + 1 + token.content.count("\n", 0, match.start()))
        if token.type == "inline":
            line = token.map[0] + 1
            for child in token.children:
                if child.type in ("softbreak", "hardbreak"):
                    line += 1
                elif child.type == "html_inline" and child.content.startswith("<!--"):
                    lines.append(line)
    return sorted(lines)


class TestMarkdownProperties(unittest.TestCase):
    @SETTINGS
    @given(DOCUMENT)
    def test_matches_a_commonmark_parser(self, text):
        links, heads = markdown_it_view(text)
        ours = [target for kind, target, _ in scan_markdown.raw_references(text) if kind == "link"]
        self.assertEqual(ours, links, text)
        self.assertEqual(scan_markdown.headings(text), heads, text)

    @SETTINGS
    @given(COMMENTED_DOCUMENT)
    def test_comments_match_a_commonmark_parser(self, text):
        self.assertEqual(sorted(scan_markdown.comment_lines(text)), markdown_it_comments(text), text)

    @SETTINGS
    @given(NESTED_DOCUMENT)
    def test_comments_in_lists_quotes_and_html_blocks_match_a_commonmark_parser(self, text):
        self.assertEqual(sorted(scan_markdown.comment_lines(text)), markdown_it_comments(text), text)

    @SETTINGS
    @given(NESTED_DOCUMENT)
    def test_headings_in_lists_quotes_and_html_blocks_match_a_commonmark_parser(self, text):
        self.assertEqual(scan_markdown.headings(text), markdown_it_view(text)[1], text)

    @SETTINGS
    @given(st.lists(st.one_of(HEADING_LINE, INLINE, BLOCK_COMMENT), max_size=5),
           st.lists(st.one_of(COMMENT, BLOCK_COMMENT, CODE_LINE), min_size=1, max_size=4), st.data())
    def test_comments_in_code_are_never_reported(self, blocks, code_lines, data):
        prose = "\n\n".join(blocks)
        code = data.draw(st.sampled_from([
            "```\n" + "\n".join(code_lines) + "\n```",
            "\n".join("    " + line for line in "\n".join(code_lines).split("\n")),
            " ".join(f"`{line}`" for line in code_lines if "`" not in line and "\n" not in line) or "`x`",
        ]))
        at = data.draw(st.integers(0, len(blocks)))
        text = "\n\n".join(blocks[:at] + [code] + blocks[at:])
        self.assertEqual(len(scan_markdown.comment_lines(text)), len(scan_markdown.comment_lines(prose)), text)

    @SETTINGS
    @given(st.lists(st.one_of(HEADING_LINE, INLINE, FENCE, INDENTED, BREAK, BLOCK_COMMENT), min_size=1, max_size=6),
           st.data())
    def test_a_comment_in_prose_is_always_reported(self, blocks, data):
        before = len(scan_markdown.comment_lines("\n\n".join(blocks)))
        at = data.draw(st.integers(0, len(blocks) - 1))
        prose = [i for i, block in enumerate(blocks) if block.startswith("#") or not block.startswith((" ", "`", "-", "*", "_", "<"))]
        if prose and data.draw(st.booleans()):
            # At the end of a heading or paragraph line.
            at = data.draw(st.sampled_from(prose))
            blocks = blocks[:at] + [blocks[at] + " <!-- hidden -->"] + blocks[at + 1:]
        else:
            # As a block of its own, or inside a paragraph.
            blocks = blocks[:at] + [data.draw(st.sampled_from(["<!-- hidden -->", "Note <!-- hidden --> this."]))] + blocks[at:]
        self.assertEqual(len(scan_markdown.comment_lines("\n\n".join(blocks))), before + 1, blocks)

    @SETTINGS
    @given(st.lists(st.one_of(HEADING_LINE, INLINE), max_size=4).map("\n\n".join),
           st.lists(CODE_LINE, min_size=1, max_size=6))
    def test_fenced_code_is_never_read(self, prose, code_lines):
        fenced = prose + "\n\n```\n" + "\n".join(code_lines) + "\n```\n"
        self.assertEqual(scan_markdown.headings(fenced), scan_markdown.headings(prose))
        self.assertEqual(list(scan_markdown.raw_references(fenced)), list(scan_markdown.raw_references(prose)))


class TestResolveProperties(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.outside = os.path.join(cls.tmp.name, "outside")
        cls.root = os.path.join(cls.tmp.name, "repo")
        os.makedirs(os.path.join(cls.root, "a", "b"))
        os.makedirs(cls.outside)
        os.symlink(cls.outside, os.path.join(cls.root, "a", "out"))
        os.symlink("../..", os.path.join(cls.root, "a", "b", "up"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @SETTINGS
    @given(st.sampled_from(["link", "import"]), st.sampled_from([".", "a", "a/b"]),
           st.lists(st.sampled_from(["..", ".", "a", "b", "out", "up", "%2e%2e", "%2F", "~", "", "x.md",
                                     "%00", "\\"]), min_size=1, max_size=8),
           st.booleans())
    def test_never_resolves_outside_the_repo(self, kind, file_dir, parts, absolute):
        target = ("/" if absolute else "") + "/".join(parts)
        path = scan_markdown.resolve(kind, target, file_dir, self.root)
        if path is None:
            return
        self.assertFalse(path.startswith("..") or os.path.isabs(path), path)
        real = os.path.realpath(os.path.join(self.root, path))
        root = os.path.realpath(self.root)
        self.assertEqual(os.path.commonpath([root, real]), root, (target, path))


if __name__ == "__main__":
    unittest.main()
