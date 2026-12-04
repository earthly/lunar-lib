"""Property-based test for instruction-file.sh.

Hypothesis generates small repos with CLAUDE.md and CLAUDE.local.md files, their
names in any letter case, at the root, in subdirectories, in .claude/ (in any
letter case), in a .claude/ subfolder, and under node_modules/ and .git/. Each
is a regular file with content, an empty file, a symlink to a file, a dangling
symlink, a symlink loop or a symlink to a directory. The real collector runs
with a stub `lunar`, and what it reported is checked against these rules:

- every CLAUDE.md and CLAUDE.local.md outside node_modules/ and .git/ is
  reported, whatever the case of its name, with its path as it is on disk;
- each entry has its path, dir, filename, symlink status and target, and the
  line count and size of what it leads to (0 when that is empty, missing, a
  loop or a directory), and no other field;
- the marker counts each name; the main file is the root CLAUDE.md, else
  .claude/CLAUDE.md, else the first CLAUDE.md in path order (names compared
  ignoring case), never a CLAUDE.local.md.
"""

import json
import os
import posixpath
import subprocess
import tempfile
import unittest
from pathlib import Path

from hypothesis import example, given, settings
from hypothesis import strategies as st

HERE = Path(__file__).parent
SCRIPT = HERE.parent / "instruction-file.sh"

# Saves each `lunar collect -j <path> -` payload; array appends accumulate in all.jsonl.
STUB = """#!/usr/bin/env bash
if [ "$3" = ".ai.instructions.all[]" ]; then cat >> "$OUT/all.jsonl"; else cat > "$OUT/$3.json"; fi
"""

# ".agents" sorts before ".claude", so the main file's .claude/CLAUDE.md preference matters.
DIRS = [".", ".agents", "a", "a/b", "node_modules/x", ".git/x"]
SPOTS = ["CLAUDE.md", ".claude/CLAUDE.md", ".claude/rules/CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.local.md",
         ".claude/rules/CLAUDE.local.md"]
NAME_CASES = {"CLAUDE.md": ["CLAUDE.md", "CLAUDE.md", "claude.md", "Claude.md"],
              "CLAUDE.local.md": ["CLAUDE.local.md", "CLAUDE.local.md", "claude.local.md", "CLAUDE.LOCAL.MD"]}
DOT_CLAUDE_CASES = [".claude", ".claude", ".Claude"]
CONTENT = "# Rules\nUse pnpm.\n"
# kind -> (symlink target or None, line count and size the collector reports)
KINDS = {
    "file": (None, 2, len(CONTENT)),
    "empty": (None, 0, 0),
    "link": ("target.md", 2, len(CONTENT)),
    "dangling": ("missing.md", 0, 0),
    "loop": ("self", 0, 0),
    "dir": ("somedir", 0, 0),
}


ENTRY_FIELDS = ["bytes", "dir", "filename", "is_symlink", "lines", "path", "symlink_target"]
MAIN_FIELDS = ["bytes", "exists", "is_symlink", "lines", "path", "symlink_target"]


def join(directory, name):
    return name if directory == "." else posixpath.join(directory, name)


@st.composite
def repos(draw):
    """{path: kind}. Each directory's .claude/ has one spelling, and paths differ by more than
    case, so the layout is the same on a case-insensitive filesystem."""
    spots = [(d, s) for d in DIRS for s in SPOTS]
    chosen = draw(st.lists(st.sampled_from(spots), max_size=6, unique=True))
    dot_claude = {d: draw(st.sampled_from(DOT_CLAUDE_CASES)) for d in DIRS}
    layout = {}
    for d, spot in chosen:
        parts = spot.split("/")
        parts[-1] = draw(st.sampled_from(NAME_CASES[parts[-1]]))
        if parts[0] == ".claude":
            parts[0] = dot_claude[d]
        layout[join(d, "/".join(parts))] = draw(st.sampled_from(sorted(KINDS)))
    return layout


def reported(path):
    parts = path.split("/")
    return "node_modules" not in parts and ".git" not in parts


def read_jsonl(path):
    text = path.read_text() if path.exists() else ""
    entries, decoder, pos = [], json.JSONDecoder(), 0
    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            break
        obj, pos = decoder.raw_decode(text, pos)
        entries.append(obj)
    return entries


def run_collector(layout):
    """Build the repo, run the collector, and return (all[] entries, main file or None, marker)."""
    with tempfile.TemporaryDirectory() as repo, tempfile.TemporaryDirectory() as out, \
            tempfile.TemporaryDirectory() as stubs:
        stub = Path(stubs) / "lunar"
        stub.write_text(STUB)
        stub.chmod(0o755)
        for path, kind in layout.items():
            full = Path(repo) / path
            full.parent.mkdir(parents=True, exist_ok=True)
            (full.parent / "target.md").write_text(CONTENT)
            (full.parent / "somedir").mkdir(exist_ok=True)
            target = KINDS[kind][0]
            if target is None:
                full.write_text(CONTENT if kind == "file" else "")
            else:
                full.symlink_to(full.name if target == "self" else target)
        env = dict(os.environ, OUT=out, PATH=f"{stubs}:{os.environ['PATH']}")
        result = subprocess.run(["bash", str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(f"collector exited {result.returncode}: {result.stderr}")
        main_file = Path(out) / ".ai.native.claude.instruction_file.json"
        main = json.loads(main_file.read_text()) if main_file.exists() else None
        marker = json.loads((Path(out) / ".ai.native.claude.instruction_files.json").read_text())
        return read_jsonl(Path(out) / "all.jsonl"), main, marker


class TestDiscoveryProperty(unittest.TestCase):
    @settings(derandomize=True, database=None, max_examples=60, deadline=None)
    @given(repos())
    @example({".agents/CLAUDE.md": "file", ".claude/CLAUDE.md": "file"})
    @example({"a/CLAUDE.md": "file", "claude.md": "file", ".Claude/CLAUDE.md": "file"})
    @example({".agents/claude.md": "file", ".Claude/Claude.md": "empty"})
    @example({"b/CLAUDE.md": "file", ".claude/CLAUDE.local.md": "file", ".claude/rules/CLAUDE.local.md": "file",
              "a/CLAUDE.md": "file"})
    def test_collector_reports_every_file_claude_code_reads(self, layout):
        entries, main, marker = run_collector(layout)
        expected = {p: k for p, k in layout.items() if reported(p)}
        got = {e["path"]: e for e in entries}
        self.assertEqual(sorted(got), sorted(expected))
        self.assertEqual(len(entries), len(got))
        for path, kind in expected.items():
            entry, (target, lines, size) = got[path], KINDS[kind]
            self.assertEqual(entry["filename"], posixpath.basename(path), path)
            self.assertEqual(entry["dir"], posixpath.dirname(path) or ".", path)
            self.assertEqual(entry["is_symlink"], target is not None, path)
            self.assertEqual(entry["symlink_target"],
                             None if target is None else posixpath.basename(path) if target == "self" else target, path)
            self.assertEqual(entry["bytes"], size, f"{path} ({kind})")
            self.assertEqual(entry["lines"], lines, f"{path} ({kind})")
            self.assertEqual(sorted(entry), ENTRY_FIELDS, path)
        named = sorted((p for p in expected if posixpath.basename(p).lower() == "claude.md"),
                       key=lambda p: p.encode())
        self.assertEqual(marker["file_count"], len(named))
        self.assertEqual(marker["local_file_count"], len(expected) - len(named))
        preferred = [p for want in ("claude.md", ".claude/claude.md") for p in named if p.lower() == want]
        want_main = preferred[0] if preferred else named[0] if named else None
        self.assertEqual(main and main["path"], want_main)
        if main:
            self.assertEqual(sorted(main), MAIN_FIELDS)


if __name__ == "__main__":
    unittest.main()
