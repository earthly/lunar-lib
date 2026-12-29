"""Property-based tests for the ai policy (Hypothesis), with a fixed seed."""

import itertools
import os
import posixpath
import re
import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import assume, given, settings, strategies as st
from lunar_policy import CheckStatus

sys.path.insert(0, str(Path(__file__).parent))

from helpers import byte_input  # noqa: E402
from instruction_chain_length import _largest_chain, tool_loads  # noqa: E402
from test_ai_policies import ai_data, env, load_policy, messages, run  # noqa: E402

SETTINGS = settings(derandomize=True, max_examples=200, deadline=None)
# The spec, written out: every accepted unit and what it multiplies by.
UNITS = {
    "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4, "PiB": 1024 ** 5, "EiB": 1024 ** 6,
    "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4, "Pi": 1024 ** 5, "Ei": 1024 ** 6,
    "kB": 1000, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4, "PB": 1000 ** 5, "EB": 1000 ** 6,
    "k": 1000, "M": 1000 ** 2, "G": 1000 ** 3, "T": 1000 ** 4, "P": 1000 ** 5, "E": 1000 ** 6,
}
MAX_BYTES = 9223372036854775807
DIGITS = "0123456789"
LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
TRIMMED = " \t\r\n"
OTHER_SPACE = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\u00a0", "\u2003", "\u2028", "\u3000"]
INVALID_SUFFIXES = ["b", "kb", "Kb", "kib", "Kib", "KiBb", "Mb", "mb", "Mib", "gb", "Gb", "Tb", "Pb", "Eb", "xb",
                    "K", "ki", "kI", "KIB", "kiB", "mi", "m", "mB", "B", "iB", "KiBB", "Z", "ZiB", "YB", ".5Ki",
                    ".0", "e3", "E3", "_000", ",024", " Ki", "\tKiB", "\nKiB", "\u0661", "\uff11Ki", "\u00b2",
                    "_1", "\u200bKiB", "x10", "\u212a", "\u212aiB", " Mb", "KI", "KIb"]
SEVERITY = {CheckStatus.SKIPPED: 0, CheckStatus.PASS: 0, CheckStatus.FAIL: 1}


def parse(raw):
    with env(LUNAR_VAR_max_bytes=raw):
        return byte_input("max_bytes", "32768")


def spec(raw):
    """What the spec says a byte input gives: ("value", bytes), or ("bits" | "ambiguous" | "too large" | "invalid", None)."""
    start, end = 0, len(raw)
    while start < end and raw[start] in TRIMMED:
        start += 1
    while end > start and raw[end - 1] in TRIMMED:
        end -= 1
    value = raw[start:end]
    split = 0
    while split < len(value) and value[split] in DIGITS:
        split += 1
    digits, unit = value[:split], value[split:]
    if digits and (unit == "" or unit in UNITS):
        significant = digits.lstrip("0") or "0"
        if len(significant) > len(str(MAX_BYTES)):
            return "too large", None
        total = int(significant) * UNITS.get(unit, 1)
        return ("value", total) if total <= MAX_BYTES else ("too large", None)
    if value.endswith("b"):
        return "bits", None
    if digits and unit == "K":
        return "ambiguous", None
    return "invalid", None


def bits_prefix(value):
    """The unit prefix a value ending in a lowercase b meant: the first of its trailing letters, else K."""
    start = len(value)
    while start > 0 and value[start - 1] in LETTERS:
        start -= 1
    prefix = value[start].upper() if start < len(value) else "K"
    return prefix if prefix in "KMGTPE" else "K"


ERROR_TEXT = {
    "too large": f"must be a whole number of bytes no larger than {MAX_BYTES}",
    "ambiguous": "K is ambiguous. Use Ki or KiB for 1024 bytes, or k or KB for 1000 bytes",
    "invalid": "must be a whole number of bytes, optionally with a unit",
}


class TestByteInputProperties(unittest.TestCase):
    def assert_matches_spec(self, raw):
        outcome, expected = spec(raw)
        try:
            value = parse(raw)
        except ValueError as error:
            message = str(error)
            self.assertNotEqual(outcome, "value", raw)
            self.assertLess(len(message), 300, raw)
            self.assertTrue(message.startswith("max_bytes"), message[:80])
            if len(raw) <= 40:
                self.assertIn(f"(got {raw!r})", message)
            if outcome == "bits":
                prefix = bits_prefix(raw.strip(TRIMMED))
                self.assertIn("a lowercase b means bits", message, raw)
                self.assertIn(f"{prefix}iB (powers of 1024) or {prefix}B (powers of 1000)", message, raw)
            else:
                self.assertIn(ERROR_TEXT[outcome], message, raw)
            return
        self.assertEqual(outcome, "value", raw)
        self.assertEqual(value, expected, raw)

    @SETTINGS
    @given(st.integers(0, 10 ** 6), st.sampled_from(sorted(UNITS)), st.text(alphabet=TRIMMED, max_size=3),
           st.text(alphabet=TRIMMED, max_size=3))
    def test_quantities_multiply(self, number, suffix, before, after):
        # Up to the cap: 1EiB fits 7 times.
        number %= MAX_BYTES // UNITS[suffix] + 1
        self.assertEqual(parse(f"{before}{number}{suffix}{after}"), number * UNITS[suffix])

    def test_listed_inputs_match_the_spec(self):
        for suffix in [""] + sorted(UNITS) + INVALID_SUFFIXES:
            for number in ("", "0", "16", "007", "8", "9" * 25, "9" * 5000):
                for around in ["", " ", "\t", "\n", "\r\n", "-", "+", *OTHER_SPACE]:
                    for raw in (f"{around}{number}{suffix}", f"{number}{suffix}{around}"):
                        with self.subTest(raw=raw):
                            self.assert_matches_spec(raw)

    @SETTINGS
    @given(st.one_of(
        st.text(max_size=12),
        st.text(alphabet="0123456789_+-. \t\r\n\x0b\x1c\u3000\u0661\uff11\u00b2KkMmiBbE", max_size=10),
        st.tuples(st.sampled_from(["", " ", "\t", "\n", "-", "+", *OTHER_SPACE]),
                  st.one_of(st.integers(0, 10 ** 6), st.integers(2 ** 63 - 2, 2 ** 64), st.integers(0, 10 ** 30)),
                  st.sampled_from(sorted(UNITS) + INVALID_SUFFIXES + [""]),
                  st.sampled_from(["", " ", "\r\n", "\n\n", *OTHER_SPACE]))
        .map(lambda parts: f"{parts[0]}{parts[1]}{parts[2]}{parts[3]}"),
    ).filter(lambda raw: "\x00" not in raw))
    def test_every_input_matches_the_spec(self, raw):
        self.assert_matches_spec(raw)


DIRS = [".", "a", "b", "b/sub", "svc", "a/b"]
# Files other collectors list (a CLAUDE.md) that AGENTS.md symlinks resolve to.
SHARED = ["CLAUDE.md", "shared/CLAUDE.md"]
CONTENT = st.fixed_dictionaries({
    "lines": st.integers(0, 600),
    "bytes": st.integers(0, 60000),
    "import_bytes": st.integers(0, 20000),
    "broken": st.booleans(),
    "hidden": st.integers(0, 3),
    "comments": st.integers(0, 2),
})
# "resolved": whether the collector recorded resolved_path for a regular file (older ones did not).
FILE = st.fixed_dictionaries({"dir": st.sampled_from(DIRS), "content": CONTENT,
                              "link": st.one_of(st.none(), st.sampled_from(SHARED)), "resolved": st.booleans()})
SHARED_CONTENT = st.fixed_dictionaries({target: CONTENT for target in SHARED})
SHARED_LISTED = st.fixed_dictionaries({target: st.booleans() for target in SHARED})


def scanned(entry, content, import_path):
    """Add the fields only the ai collector writes."""
    entry.update({
        "import_bytes": content["import_bytes"],
        "imports": [{"path": import_path, "bytes": content["import_bytes"]}] if content["import_bytes"] else [],
        "references": [{"kind": "link", "target": "x.md", "path": "x.md", "exists": not content["broken"]}] + (
            [{"kind": "import", "target": import_path, "path": import_path, "exists": True}]
            if content["import_bytes"] else []),
        "html_comments": {"count": content["comments"], "line_numbers": [1] if content["comments"] else []},
        "hidden_unicode": {"count": content["hidden"], "kinds": {"zero_width": content["hidden"]} if content["hidden"] else {},
                           "line_numbers": [1] if content["hidden"] else []},
    })
    return entry


def entries(files, shared=None, listed=None):
    """ai collector entries for AGENTS.md files, some symlinked to a shared CLAUDE.md.

    A shared CLAUDE.md that `listed` marks appears as another collector would
    list it: its size only, without the scanned fields.
    """
    shared = shared or {}
    seen = set()
    out = []
    for f in files:
        path = "AGENTS.md" if f["dir"] == "." else f"{f['dir']}/AGENTS.md"
        if path in seen or (f["link"] and f["link"] not in shared):
            continue
        seen.add(path)
        content = shared[f["link"]] if f["link"] else f["content"]
        entry = {"path": path, "dir": f["dir"], "lines": content["lines"], "bytes": content["bytes"]}
        if f["link"]:
            target = posixpath.relpath(f["link"], f["dir"])
            entry.update({"is_symlink": True, "symlink_target": target, "resolved_path": f["link"]})
        elif f["resolved"]:
            entry.update({"is_symlink": False, "resolved_path": path})
        out.append(scanned(entry, content, f"{f['link'] or path}.imported.md"))
    for target, is_listed in (listed or {}).items():
        if is_listed and target in shared:
            content = shared[target]
            out.append({"path": target, "dir": posixpath.dirname(target) or ".", "filename": "CLAUDE.md",
                        "lines": content["lines"], "bytes": content["bytes"], "is_symlink": False})
    return out


LIMITS = {"instruction_file_length": ("max_bytes", "max_lines", "max_total_bytes"),
          "instruction_chain_length": ("max_chain_bytes",),
          "agent_docs_length": ("max_doc_bytes", "max_doc_lines")}
OFF = {"LUNAR_VAR_min_lines": "0", "LUNAR_VAR_max_bytes": "0", "LUNAR_VAR_max_lines": "0",
       "LUNAR_VAR_max_total_bytes": "0", "LUNAR_VAR_max_doc_bytes": "0", "LUNAR_VAR_max_doc_lines": "0"}


OPT_IN = {"LUNAR_VAR_forbid_imports": "true", "LUNAR_VAR_forbid_html_comments": "true"}
# module -> (field it reads, whether an entry with that field fails it)
FLAGGED = {
    "references_resolve": ("references", lambda f: any(not ref["exists"] for ref in f["references"])),
    "no_hidden_unicode": ("hidden_unicode", lambda f: f["hidden_unicode"]["count"] > 0),
    "no_imports": ("imports", lambda f: any(ref["kind"] == "import" for ref in f["references"])),
    "no_html_comments": ("html_comments", lambda f: f["html_comments"]["count"] > 0),
}


def data_for(module, files):
    files = [dict(f) for f in files]
    if module == "agent_docs_length":
        return ai_data([], docs=files)
    return ai_data(files)


class TestPolicyProperties(unittest.TestCase):
    @SETTINGS
    @given(st.lists(FILE, min_size=1, max_size=4), SHARED_CONTENT, SHARED_LISTED, st.sampled_from(sorted(LIMITS)),
           st.data())
    def test_raising_a_limit_never_turns_pass_into_fail(self, files, shared, listed, module, data):
        limit = data.draw(st.sampled_from(LIMITS[module]))
        top = 800 if limit.endswith("lines") else 40000
        low = data.draw(st.integers(1, top))
        high = data.draw(st.integers(low, 2 * top))
        all_files = entries(files, shared, listed)
        statuses = []
        for value in (low, high):
            # Only the limit under test is on.
            with env(**{**OFF, f"LUNAR_VAR_{limit}": str(value)}):
                statuses.append(run(load_policy(module), data_for(module, all_files), True))
        self.assertGreaterEqual(SEVERITY[statuses[0]], SEVERITY[statuses[1]], statuses)

    @SETTINGS
    @given(st.lists(FILE, min_size=1, max_size=6), SHARED_CONTENT, SHARED_LISTED,
           st.sampled_from(["instruction_file_length", "instruction_chain_length", "references_resolve",
                            "no_hidden_unicode", "agent_docs_length", "no_imports", "no_html_comments"]),
           st.randoms(use_true_random=False))
    def test_order_of_files_never_changes_the_result(self, files, shared, listed, module, rng):
        all_files = entries(files, shared, listed)
        shuffled = list(all_files)
        rng.shuffle(shuffled)
        with env(**OPT_IN):
            before = messages(load_policy(module), data_for(module, all_files))
            after = messages(load_policy(module), data_for(module, shuffled))
        self.assertEqual(before[0], after[0])
        if module != "agent_docs_length":
            # Agent docs name one path per file, whichever comes first among its aliases.
            self.assertEqual(before[1], after[1])

    @SETTINGS
    @given(st.lists(FILE, min_size=1, max_size=6), SHARED_CONTENT, SHARED_LISTED,
           st.sampled_from(sorted(FLAGGED)))
    def test_a_flagged_file_always_fails(self, files, shared, listed, module):
        all_files = entries(files, shared, listed)
        field, flags = FLAGGED[module]
        flagged = any(flags(f) for f in all_files if field in f)
        with env(**OPT_IN):
            status = run(load_policy(module), data_for(module, all_files), True)
        self.assertEqual(status, CheckStatus.FAIL if flagged else CheckStatus.PASS)

    @SETTINGS
    @given(st.lists(FILE, min_size=1, max_size=6), SHARED_CONTENT, SHARED_LISTED, st.integers(1, 60000))
    def test_a_file_over_the_chain_budget_fails(self, files, shared, listed, limit):
        all_files = entries(files, shared, listed)
        over = any(f["bytes"] + f.get("import_bytes", 0) > limit for f in all_files)
        with env(LUNAR_VAR_max_chain_bytes=str(limit)):
            status = run(load_policy("instruction_chain_length"), data_for("instruction_chain_length", all_files), True)
        if over:
            self.assertEqual(status, CheckStatus.FAIL)

    @SETTINGS
    @given(st.lists(FILE, min_size=1, max_size=6), SHARED_CONTENT, SHARED_LISTED, st.data())
    def test_aliases_never_change_the_result(self, files, shared, listed, data):
        """Another path to a file adds no finding: a symlink of any number of hops, or a symlinked directory.

        Not for instruction-chain-length: Codex reads a symlinked AGENTS.md again.
        """
        all_files = entries(files, shared, listed)
        original = data.draw(st.sampled_from(all_files))
        key = original.get("resolved_path") or original["path"]
        alias_dir = data.draw(st.sampled_from(["deep/er", f"{posixpath.dirname(original['path']) or '.'}/x"]))
        alias_dir = posixpath.normpath(alias_dir)
        alias = {**original, "path": f"{alias_dir}/AGENTS.md", "dir": alias_dir, "filename": "AGENTS.md",
                 "resolved_path": key}
        if data.draw(st.booleans()):
            alias.update({"is_symlink": True, "symlink_target": "hop.md"})
        else:
            alias.update({"is_symlink": False, "symlink_target": None})
        assume(alias["path"] not in {f["path"] for f in all_files})
        for module in ("references_resolve", "no_hidden_unicode", "agent_docs_length",
                       "no_imports", "no_html_comments"):
            with env(**OPT_IN):
                before = run(load_policy(module), data_for(module, all_files), True)
                after = run(load_policy(module), data_for(module, all_files + [alias]), True)
            self.assertEqual(before, after, module)



TREE_DIRS = [".", "a", "a/b", "a/b/c", "d"]
TREE_NAMES = ["AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"]
TREE_SHARED = ["shared/s1.md", "shared/s2.md", "shared/s3.md", "shared/s4.md", "shared/s5.md"]
# What a file may @import: shared files, and AGENTS.md files that may or may not exist.
TREE_IMPORTS = TREE_SHARED + ["a/AGENTS.md", "a/b/AGENTS.md"]
MAX_HOPS = 4
# Each instruction file: absent, a file (size, possibly 0, and what it @imports), or a symlink to an earlier file.
TREE_FILE = st.one_of(st.none(), st.tuples(st.just("file"), st.one_of(st.just(0), st.integers(1, 500)),
                                           st.sets(st.sampled_from(TREE_IMPORTS))),
                      st.tuples(st.just("link"), st.integers(0, 50)))
TREE = st.fixed_dictionaries({
    "files": st.fixed_dictionaries({(d, n): TREE_FILE for d in TREE_DIRS for n in TREE_NAMES}),
    "shared": st.fixed_dictionaries({p: st.tuples(st.integers(1, 500), st.sets(st.sampled_from(TREE_SHARED)))
                                     for p in TREE_SHARED}),
})


def tree_path(directory, filename):
    return filename if directory == "." else f"{directory}/{filename}"


def build_tree(root, tree):
    """Write the tree: shared files, instruction files, then symlinks to files already written."""
    written = []

    def write(path, size, imports):
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        body = "".join(f"@{posixpath.relpath(t, posixpath.dirname(path) or '.')}\n" for t in sorted(imports))
        with open(full, "w", encoding="utf-8") as handle:
            handle.write(body + "x" * max(0, size - len(body)))
        written.append(path)

    for path, (size, imports) in tree["shared"].items():
        write(path, size, imports)
    links = []
    for (d, n), spec in tree["files"].items():
        if spec and spec[0] == "file":
            write(tree_path(d, n), spec[1], spec[2])
        elif spec:
            links.append((tree_path(d, n), spec[1]))
    for path, index in links:
        target = written[index % len(written)]
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        os.symlink(posixpath.relpath(target, posixpath.dirname(path) or "."), full)
        written.append(path)


def real(root, path):
    return os.path.relpath(os.path.realpath(os.path.join(root, path)), os.path.realpath(root))


def imported(root, path):
    """The files `path` pulls in by @import, nested up to four hops, read from where each file really is."""
    found, frontier, seen = [], [real(root, path)], {real(root, path)}
    for _ in range(MAX_HOPS):
        following = []
        for current in frontier:
            with open(os.path.join(root, current), encoding="utf-8") as handle:
                for line in handle.read().split("\n"):
                    if line.startswith("@"):
                        target = real(root, posixpath.normpath(posixpath.join(posixpath.dirname(current), line[1:])))
                        if target not in seen and os.path.isfile(os.path.join(root, target)):
                            seen.add(target)
                            found.append(target)
                            following.append(target)
        frontier = following
    return found


def tree_entries(root, tree):
    """all[] as the collectors write it: AGENTS.md from the ai collector, with imports; Claude files by size only."""
    out = []
    for (d, n), spec in tree["files"].items():
        if not spec:
            continue
        path = tree_path(d, n)
        full = os.path.join(root, path)
        entry = {"path": path, "dir": posixpath.dirname(path) or ".", "filename": posixpath.basename(path),
                 "bytes": os.path.getsize(full), "lines": 1, "is_symlink": os.path.islink(full),
                 "symlink_target": os.readlink(full) if os.path.islink(full) else None}
        if n == "AGENTS.md":
            imports = [{"path": t, "resolved_path": t, "bytes": os.path.getsize(os.path.join(root, t))}
                       for t in imported(root, path)]
            entry.update({"resolved_path": real(root, path), "imports": imports, "references": []})
        out.append(entry)
    return out


def tool_oracle(root):
    """What each tool loads at most, read off the file system.

    Codex: the AGENTS.md of each directory from the root down, no imports,
    each read in full. Claude Code, started in S and working in D at or below
    S: at launch the Claude files at or above S, or the AGENTS.md files there
    if there are none; below S, each directory's Claude files, and its
    AGENTS.md unless the session found Claude files or the directory has its
    own; every file and import once, by real path, and every chosen file's
    imports, even when it was first reached as an import. Empty Claude files
    don't count. With claude-md-and-agents-md, both kinds everywhere.
    """
    def exists(directory, filename):
        return os.path.isfile(os.path.join(root, tree_path(directory, filename)))

    def above(directory):
        return [d for d in TREE_DIRS if d == "." or d == directory or directory.startswith(d + "/")]

    claude_names = TREE_NAMES[1:]

    def claude_files(d):
        # An empty or dangling Claude file loads nothing.
        return [tree_path(d, n) for n in claude_names
                if exists(d, n) and os.path.getsize(os.path.join(root, tree_path(d, n))) > 0]

    def agents(d):
        return [tree_path(d, "AGENTS.md")] if exists(d, "AGENTS.md") else []

    def load(paths, with_agents_imports_only):
        counted, expanded = {}, set()
        for path in paths:
            key = real(root, path)
            if key in expanded:
                continue
            expanded.add(key)
            counted.setdefault(key, os.path.getsize(os.path.join(root, path)))
            # The collectors record @imports for AGENTS.md files only.
            if posixpath.basename(path) == "AGENTS.md" or (with_agents_imports_only and any(
                    real(root, tree_path(d, "AGENTS.md")) == key for d in TREE_DIRS if exists(d, "AGENTS.md"))):
                for target in imported(root, path):
                    counted.setdefault(target, os.path.getsize(os.path.join(root, target)))
        return sum(counted.values())

    best = {"codex": 0, "claude": 0, "both": 0}
    for leaf in TREE_DIRS:
        best["codex"] = max(best["codex"], sum(os.path.getsize(os.path.join(root, p))
                                               for d in above(leaf) for p in agents(d)))
        best["both"] = max(best["both"], load([p for d in above(leaf) for p in claude_files(d) + agents(d)], True))
        for start in above(leaf):
            launch = above(start)
            found = any(claude_files(d) for d in launch)
            paths = []
            for d in above(leaf):
                if d in launch:
                    paths += claude_files(d) if found else agents(d)
                else:
                    paths += claude_files(d) + ([] if found or claude_files(d) else agents(d))
            best["claude"] = max(best["claude"], load(paths, True))
    return best


class TestChainToolProperties(unittest.TestCase):
    @settings(derandomize=True, max_examples=300, deadline=None)
    @given(TREE)
    def test_each_tool_load_matches_a_simulation_on_a_real_tree(self, tree):
        with tempfile.TemporaryDirectory() as root:
            build_tree(root, tree)
            files = tree_entries(root, tree)
            assume(files)
            expected = tool_oracle(root)
            loads = tool_loads(files)
            got = {"codex": loads["Codex"][2], "claude": loads["Claude Code"][2],
                   "both": loads["Claude Code with instructionFiles claude-md-and-agents-md"][2]}
            self.assertEqual(got, expected)
            self.assertEqual(_largest_chain(files)[3], max(expected.values()))


ROOTS = ["AGENTS.md", "svc/AGENTS.md", "web/api/AGENTS.md"]


@st.composite
def link_graph(draw):
    """Docs 0..n-1, AGENTS.md files, and who links to which doc, as plain integers."""
    count = draw(st.integers(1, 9))
    docs = st.sampled_from(range(count))
    roots = draw(st.lists(st.sampled_from(ROOTS), max_size=3, unique=True))
    return {
        "count": count,
        "roots": {root: draw(st.sets(docs, max_size=2)) for root in roots},
        "links": {i: draw(st.sets(docs, max_size=3)) for i in range(count)},
        "aliased": draw(st.sets(docs, max_size=2)),
        "nested": draw(st.sets(docs, max_size=3)),
        "symlinked_dir": draw(st.booleans()),
        "forms": draw(st.lists(st.integers(0, 2), min_size=40, max_size=40)),
    }


def reachable_docs(graph):
    """Warshall's transitive closure over the doc graph, then every doc a root links to or reaches."""
    count = graph["count"]
    reach = [[j in graph["links"][i] for j in range(count)] for i in range(count)]
    for k in range(count):
        for i in range(count):
            if reach[i][k]:
                for j in range(count):
                    reach[i][j] = reach[i][j] or reach[k][j]
    direct = set().union(*graph["roots"].values())
    return {j for j in range(count) if j in direct or any(reach[i][j] for i in direct)}


def graph_data(graph):
    """The graph as ai collector data: docs under .agents/docs, maybe through a symlinked directory."""
    def found(i):
        return f".agents/docs/{'sub/' if i in graph['nested'] else ''}d{i}.md"

    def resolved(i):
        return found(i).replace(".agents/docs/", "docs/agents/") if graph["symlinked_dir"] else found(i)

    forms = iter(graph["forms"] * 10)

    def link(source_dir, i):
        """A link to doc i, written relative to its source: plain, with an anchor, or through the doc's alias."""
        form = next(forms)
        path = found(i).replace(f"d{i}.md", f"alias{i}.md") if form == 2 and i in graph["aliased"] else found(i)
        target = posixpath.relpath(path, source_dir) + ("#section" if form == 1 else "")
        return {"target": target, "kind": "link", "path": path, "exists": True, "resolved_path": resolved(i)}

    docs = []
    for i in range(graph["count"]):
        refs = [link(posixpath.dirname(found(i)), j) for j in sorted(graph["links"][i])]
        docs.append({"path": found(i), "bytes": 10, "lines": 1, "is_symlink": False, "symlink_target": None,
                     "resolved_path": resolved(i), "references": refs})
        if i in graph["aliased"]:
            docs.append({"path": found(i).replace(f"d{i}.md", f"alias{i}.md"), "bytes": 10, "lines": 1,
                         "is_symlink": True, "symlink_target": f"d{i}.md", "resolved_path": resolved(i),
                         "references": refs})
    files = [{"path": root, "bytes": 10, "lines": 1, "is_symlink": False, "symlink_target": None,
              "resolved_path": root, "imports": [],
              "references": [link(posixpath.dirname(root) or ".", j) for j in sorted(targets)]}
             for root, targets in graph["roots"].items()]
    return ai_data(files, docs=docs), found


class TestAgentDocsLinkedProperties(unittest.TestCase):
    @SETTINGS
    @given(link_graph())
    def test_a_doc_passes_exactly_when_a_link_path_reaches_it(self, graph):
        data, found = graph_data(graph)
        orphans = sorted(found(i) for i in range(graph["count"]) if i not in reachable_docs(graph))
        status, text = messages(load_policy("agent_docs_linked"), data)
        if not graph["roots"]:
            self.assertEqual(status, CheckStatus.SKIPPED)
            self.assertIn("no AGENTS.md", text)
            return
        if not orphans:
            self.assertEqual(status, CheckStatus.PASS, text)
            return
        self.assertEqual(status, CheckStatus.FAIL)
        shown = ", ".join(orphans[:5]) + (f", +{len(orphans) - 5} more" if len(orphans) > 5 else "")
        self.assertIn(f"{len(orphans)} agent {'doc' if len(orphans) == 1 else 'docs'} no AGENTS.md links to, "
                      f"directly or through other docs: {shown}. ", text)

    @SETTINGS
    @given(link_graph(), st.randoms(use_true_random=False))
    def test_order_of_files_and_links_never_changes_the_result(self, graph, rng):
        data, _ = graph_data(graph)
        before = messages(load_policy("agent_docs_linked"), data)
        for entry in data["ai"]["instructions"]["all"] + data["ai"]["agent_docs"]["files"]:
            rng.shuffle(entry["references"])
        rng.shuffle(data["ai"]["instructions"]["all"])
        rng.shuffle(data["ai"]["agent_docs"]["files"])
        self.assertEqual(messages(load_policy("agent_docs_linked"), data), before)


if __name__ == "__main__":
    unittest.main()
