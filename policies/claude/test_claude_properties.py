"""Property-based tests for claude-md.

Hypothesis generates small repo layouts of CLAUDE.md and CLAUDE.local.md files, with names
in any letter case, at a directory's root, in its .claude/ and in .claude/rules/, of every
kind (standalone, an @AGENTS.md import, a symlink, empty, dangling), mixed with other
collectors' entries. The Component JSON is built the way the claude collector writes it,
in the current shape or as older collector data without the marker, at any point of
collection. Claude Code reads every one of these files, so the check must fail exactly
when there is one, and otherwise pass, fail or pend as the collection state requires.
"""

import contextlib
import io
import posixpath
import sys
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from lunar_policy import CheckStatus, Node

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

from test_claude_policies import STEPS, load  # noqa: E402

PROPS = settings(derandomize=True, database=None, max_examples=1000, deadline=None)

DIRS = [".", "a", "ab", "a/c"]
SPOTS = ("CLAUDE.md", ".claude/CLAUDE.md", ".claude/rules/CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.local.md",
         ".claude/rules/CLAUDE.local.md")
NAME_CASES = {"CLAUDE.md": ["CLAUDE.md", "CLAUDE.md", "claude.md", "Claude.md"],
              "CLAUDE.local.md": ["CLAUDE.local.md", "CLAUDE.local.md", "claude.local.md", "CLAUDE.LOCAL.MD"]}
DOT_CLAUDE_CASES = [".claude", ".claude", ".Claude"]
KINDS = {
    "standalone": {"lines": 4, "bytes": 80, "is_symlink": False, "symlink_target": None},
    "import": {"lines": 1, "bytes": 11, "is_symlink": False, "symlink_target": None},
    "symlink": {"lines": 4, "bytes": 80, "is_symlink": True, "symlink_target": "AGENTS.md"},
    "empty": {"lines": 0, "bytes": 0, "is_symlink": False, "symlink_target": None},
    "dangling": {"lines": 0, "bytes": 0, "is_symlink": True, "symlink_target": "missing.md"},
}
OTHERS = [
    {"path": "AGENTS.md", "dir": ".", "filename": "AGENTS.md", "lines": 3, "bytes": 30},
    {"path": "a/AGENTS.md", "dir": "a", "filename": "AGENTS.md", "lines": 3, "bytes": 30},
    {"path": "GEMINI.md", "dir": ".", "filename": "GEMINI.md", "lines": 3, "bytes": 30},
]
# current: the current collector. no-marker: a collector that predates claude-md, which writes
# no marker, the main CLAUDE.md, and an entry for every file named exactly CLAUDE.md (no
# CLAUDE.local.md and no other letter case).
SHAPES = ["current", "no-marker"]


def join(directory, name):
    return name if directory == "." else f"{directory}/{name}"


def parent(path):
    return posixpath.dirname(path) or "."


def is_local(path):
    return posixpath.basename(path).lower() == "claude.local.md"


def fix_for(path):
    """The move the message suggests for the file."""
    for d in DIRS:
        for dot in DOT_CLAUDE_CASES:
            claude_dir = join(d, dot)
            if parent(path) == claude_dir:
                return f"{path} → {join(d, 'AGENTS.md')}"
            if parent(path) == f"{claude_dir}/rules":
                return (f"{path} → {join(d, 'AGENTS.md')}, or keep it as a Claude Code rule file under another "
                        f"name in {claude_dir}/rules/")
    return f"{path} → {join(parent(path), 'AGENTS.md')}"


def named(paths):
    """How the message lists paths: the first five, then how many more."""
    return ", ".join(paths[:5]) + (f", +{len(paths) - 5} more" if len(paths) > 5 else "")


@st.composite
def layouts(draw, max_size=8):
    """{path: kind}. Each directory's .claude/ has one spelling, and paths differ by more
    than case, as on a case-insensitive filesystem."""
    spots = [(d, s) for d in DIRS for s in SPOTS]
    chosen = draw(st.lists(st.sampled_from(spots), max_size=max_size, unique=True))
    dot_claude = {d: draw(st.sampled_from(DOT_CLAUDE_CASES)) for d in DIRS}
    layout = {}
    for d, spot in chosen:
        parts = spot.split("/")
        parts[-1] = draw(st.sampled_from(NAME_CASES[parts[-1]]))
        if parts[0] == ".claude":
            parts[0] = dot_claude[d]
        layout[join(d, "/".join(parts))] = draw(st.sampled_from(sorted(KINDS)))
    return layout


def component(layout, shape="current", collector=True, others=(), duplicates=False, order=None):
    """Component JSON for the layout, as a collector of the given shape writes it."""
    entries = list(others)
    data = {"ai": {"instructions": {"all": entries}}}
    if not collector:
        return data
    listed = [p for p in sorted(layout) if shape == "current" or old_collector_sees(p)]
    claude = [dict({"path": p, "dir": parent(p), "filename": posixpath.basename(p)}, **KINDS[layout[p]])
              for p in listed]
    entries += claude
    if duplicates:
        entries += [dict(e) for e in claude]
    if order is not None:
        order.shuffle(entries)
    mains = [e for e in claude if not is_local(e["path"])]
    native = {}
    if shape != "no-marker":
        native["instruction_files"] = {"file_count": len(mains), "local_file_count": len(claude) - len(mains),
                                       "source": {"tool": "find", "integration": "code"}}
    if mains:
        main = main_file(mains)
        native["instruction_file"] = dict({k: v for k, v in main.items() if k not in ("dir", "filename")}, exists=True)
    if native:
        data["ai"]["native"] = {"claude": native}
    return data


def main_file(entries):
    for want in ("claude.md", ".claude/claude.md"):
        for e in entries:
            if e["path"].lower() == want:
                return e
    return entries[0]


def status_and_text(main, data, finished=True):
    node = Node.from_component_json(data, bundle_info={"workflows_finished": finished})
    with contextlib.redirect_stdout(io.StringIO()):
        check = main(node)
    results = getattr(check, "_results", [])
    return check.status, " | ".join(r.failure_message or "" for r in results if r.result == CheckStatus.FAIL)


def old_collector_sees(path):
    """A claude collector that predates claude-md appends only files named exactly CLAUDE.md."""
    return posixpath.basename(path) == "CLAUDE.md"


def model(layout, shape="current", collector=True, finished=True):
    """(status, files to name). Any of these files fails the check; so does data that can't
    rule one out once collection has finished."""
    if not collector or shape == "no-marker":
        if not finished:
            return CheckStatus.PENDING, []
        return CheckStatus.FAIL, sorted(p for p in layout if collector and old_collector_sees(p))
    files = sorted(layout)
    return (CheckStatus.FAIL if files else CheckStatus.PASS), files


class TestClaudeMdProperties(unittest.TestCase):
    claude_md = staticmethod(load("claude_md"))

    @PROPS
    @given(layouts(), st.sampled_from(SHAPES), st.booleans(), st.booleans(), st.booleans(),
           st.randoms(use_true_random=False), st.lists(st.sampled_from(OTHERS), max_size=3))
    def test_matches_the_model(self, layout, shape, collector, finished, duplicates, rnd, others):
        data = component(layout, shape, collector, others, duplicates, rnd)
        got, text = status_and_text(self.claude_md, data, finished)
        expected, files = model(layout, shape, collector, finished)
        self.assertEqual(got, expected)
        if expected == CheckStatus.FAIL and not files:
            self.assertIn("Can't confirm there is no CLAUDE.md", text)
        upgrade = "The claude collector predates this check: upgrade it to also see CLAUDE.local.md files"
        if files and collector and shape == "no-marker":
            self.assertIn(upgrade, text)
        else:
            self.assertNotIn(upgrade, text)
        if files:
            kinds = [k for k, has in (("CLAUDE.md", not all(map(is_local, files))),
                                      ("CLAUDE.local.md", any(map(is_local, files)))) if has]
            self.assertIn(f"{' and '.join(kinds)} files are not allowed: {named(files)}. ", text)
            fixes = "; ".join(fix_for(p) for p in files[:5]) + (f"; +{len(files) - 5} more" if len(files) > 5 else "")
            self.assertIn(f"{STEPS}{fixes}.", text)
            odd = [p for p in files if posixpath.basename(p) not in ("CLAUDE.md", "CLAUDE.local.md")
                   or any(part != ".claude" and part.lower() == ".claude" for part in p.split("/"))]
            if odd:
                self.assertIn(f"Names are matched in any letter case ({named(odd)})", text)
            else:
                self.assertNotIn("Names are matched in any letter case", text)

    @PROPS
    @given(layouts())
    def test_fails_iff_there_is_one_of_the_files(self, layout):
        got, _ = status_and_text(self.claude_md, component(layout))
        self.assertEqual(got, CheckStatus.FAIL if layout else CheckStatus.PASS)


if __name__ == "__main__":
    unittest.main()
