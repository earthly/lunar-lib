"""Unit tests for the AI policy checks.

The central regression these guard (ENG-1114): a collector-backed check must
stay PENDING while its collector data has not landed yet (the collection
"interim", bundle ``workflows_finished=False``), and only resolve to FAIL once
collection has finished and the data is genuinely absent
(``workflows_finished=True``). Reading the presence gate with
``get_value_or_default(".", None)`` swallowed the SDK's NoDataError and made
these checks render a spurious ❌ mid-collection; the fix uses ``.exists()``,
which lets NoDataError propagate → PENDING during the interim.

Note: ``Check.status`` collapses SKIPPED to PASS, so ``status()`` reads a skip
from the check's result set instead.
"""

import importlib.util
import io
import json
import contextlib
import math
import os
import posixpath
import re
import signal
import sys
import time
import unittest
from pathlib import Path

from lunar_policy import Node, CheckStatus


def load_policy(filename):
    """Load a policy module from a (possibly hyphenated) filename."""
    policy_dir = Path(__file__).parent
    modname = filename.replace("-", "_")
    spec = importlib.util.spec_from_file_location(modname, policy_dir / f"{filename}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.main


class _OverBudget(BaseException):
    """Raised in a timed run that uses up its CPU time budget."""


def _cpu_seconds(run, value, budget=None, repeat=1):
    """The CPU time `repeat` runs of run(value) take, or infinity when they are stopped after `budget`
    seconds of CPU time."""
    def stop(signum, frame):
        raise _OverBudget

    previous = signal.signal(signal.SIGPROF, stop) if budget else None
    started = time.process_time()
    try:
        try:
            if budget:
                signal.setitimer(signal.ITIMER_PROF, budget)
            for _ in range(repeat):
                run(value)
        finally:
            if budget:
                signal.setitimer(signal.ITIMER_PROF, 0)
    except _OverBudget:
        return math.inf
    finally:
        if budget:
            signal.signal(signal.SIGPROF, previous)
    return time.process_time() - started


def assert_scales(test, run, small, large, growth):
    """Assert that run(large) takes under twice as long as `growth` runs of run(small), plus 10 ms,
    where `large` is `growth` times the size of `small`.

    The smaller input is timed over `growth` runs, so both readings cover about the same work when
    the step scales as expected. Timed once, a short run can read as almost no CPU time on a shared
    CI machine, and the larger run is then held to the 10 ms alone.

    Times are CPU time, the fastest of interleaved runs, so a slow or busy machine slows both sizes
    alike; a quadratic step makes the larger input take about `growth` times too long. A larger run
    that takes twice as long as allowed, plus a second, is stopped and fails at once.
    """
    small_time = large_time = math.inf
    for _ in range(3):
        small_time = min(small_time, _cpu_seconds(run, small, repeat=growth))
        budget = 4 * small_time + 1
        large_time = min(large_time, _cpu_seconds(run, large, budget))
        if large_time == math.inf:
            test.fail(f"{small_time:.4f}s for {growth} runs, and over {budget:.1f}s for one run of "
                      f"{growth} times the input")
    if large_time >= 2 * small_time + 0.01:
        test.fail(f"{small_time:.4f}s for {growth} runs, then {large_time:.4f}s for one run of "
                  f"{growth} times the input")


@contextlib.contextmanager
def env(**values):
    """Set policy inputs (LUNAR_VAR_*) for the duration of a block."""
    saved = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def status(check):
    """The check's status, with SKIPPED read from the result set (Check.status reports it as PASS)."""
    for result in getattr(check, "_results", []):
        if result.result == CheckStatus.SKIPPED:
            return CheckStatus.SKIPPED
    return check.status


def run(main, data, workflows_finished):
    """Run a policy against component data at a given collection state.

    workflows_finished=False models the collection interim; True models a
    completed collection cycle. The check prints its result JSON to stdout —
    suppress it so test output stays readable.
    """
    node = Node.from_component_json(data, bundle_info={"workflows_finished": workflows_finished})
    with contextlib.redirect_stdout(io.StringIO()):
        return status(main(node))


def messages(main, data):
    """Run a policy on finished collection data; return (status, joined failure and skip messages)."""
    node = Node.from_component_json(data, bundle_info={"workflows_finished": True})
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        check = main(node)
    result = json.loads(buf.getvalue())
    text = " | ".join(a.get("failure_message", "") for a in result.get("assertions", [])
                      if a.get("result") in ("fail", "skipped"))
    return status(check), text


def ai_data(all_files=(), docs=None, root=None, total_bytes=2000):
    """ai collector data: entries whose path ends in AGENTS.md are listed in directories, like the ai collector does."""
    groups = {}
    for f in all_files:
        path = f.get("path", "")
        if path.rsplit("/", 1)[-1] == "AGENTS.md":
            f.setdefault("dir", path.rsplit("/", 1)[0] if "/" in path else ".")
            f.setdefault("filename", "AGENTS.md")
            groups.setdefault(f["dir"], []).append({"filename": f["filename"], "is_symlink": f.get("is_symlink", False)})
    instructions = {
        "root": root or {"exists": True, "filename": "AGENTS.md", "lines": 50, "bytes": 1000},
        "all": list(all_files),
        "total_bytes": total_bytes,
        "directories": [{"dir": d, "files": files} for d, files in sorted(groups.items())],
    }
    data = {"ai": {"instructions": instructions}}
    if docs is not None:
        data["ai"]["agent_docs"] = {"files": docs}
    return data


# check name -> (module filename, minimal "data present + compliant" blob)
AI_CHECKS = {
    "instruction-file-exists": (
        "instruction_file_exists",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [{"filename": "AGENTS.md"}]}}},
    ),
    "instruction-file-sections": (
        "instruction_file_sections",
        {"ai": {"instructions": {"root": {"exists": True, "sections": ["Project Overview", "Build Commands"]}}}},
    ),
    "instruction-file-length": (
        "instruction_file_length",
        {"ai": {"instructions": {"root": {"exists": True, "lines": 50}, "total_bytes": 2000}}},
    ),
    "canonical-naming": (
        "canonical_naming",
        {"ai": {"instructions": {"root": {"exists": True, "filename": "AGENTS.md"}}}},
    ),
    "code-reviewer": (
        "code_reviewer",
        {"ai": {"code_reviewers": [{"detected": True}]}},
    ),
    "ai-authorship-annotated": (
        "ai_authorship_annotated",
        {"ai": {"authorship": {"total_commits": 0}}},
    ),
    "plans-dir-exists": (
        "plans_dir_exists",
        {"ai": {"plans_dir": {"exists": True}}},
    ),
    "agent-docs-length": (
        "agent_docs_length",
        {"ai": {"instructions": {"root": {"exists": True}},
                "agent_docs": {"files": [{"path": ".agents/docs/a.md", "bytes": 100, "lines": 5}]}}},
    ),
    "agent-docs-linked": (
        "agent_docs_linked",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [
            {"path": "AGENTS.md", "references": [{"target": ".agents/docs/a.md", "kind": "link",
                                                  "path": ".agents/docs/a.md", "exists": True,
                                                  "resolved_path": ".agents/docs/a.md"}]}]},
                "agent_docs": {"files": [{"path": ".agents/docs/a.md", "resolved_path": ".agents/docs/a.md",
                                          "references": []}]}}},
    ),
    "references-resolve": (
        "references_resolve",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [
            {"path": "AGENTS.md", "references": [{"target": "a.md", "path": "a.md", "exists": True}]}]}}},
    ),
    "no-hidden-unicode": (
        "no_hidden_unicode",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [
            {"path": "AGENTS.md", "hidden_unicode": {"count": 0, "kinds": {}, "line_numbers": []}}]}}},
    ),
    "instruction-chain-length": (
        "instruction_chain_length",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [
            {"path": "AGENTS.md", "dir": ".", "bytes": 100, "imports": [], "import_bytes": 0}]}}},
    ),
    "no-imports": (
        "no_imports",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [
            {"path": "AGENTS.md", "imports": [], "references": []}]}}},
    ),
    "no-html-comments": (
        "no_html_comments",
        {"ai": {"instructions": {"root": {"exists": True}, "all": [
            {"path": "AGENTS.md", "html_comments": {"count": 0, "line_numbers": []}}]}}},
    ),
}

# Inputs the "present" data needs to run rather than skip.
AI_CHECK_INPUTS = {"no-imports": {"LUNAR_VAR_forbid_imports": "true"},
                   "no-html-comments": {"LUNAR_VAR_forbid_html_comments": "true"}}
OPT_IN = {"LUNAR_VAR_forbid_imports": "true", "LUNAR_VAR_forbid_html_comments": "true"}


class TestInterimPendingRegression(unittest.TestCase):
    """ENG-1114: collector data absent during the interim must be PENDING, not FAIL."""

    def test_absent_data_pends_during_interim(self):
        for check_name, (module, _present) in AI_CHECKS.items():
            with self.subTest(check=check_name):
                main = load_policy(module)
                with env(**AI_CHECK_INPUTS.get(check_name, {})):
                    result = run(main, {}, workflows_finished=False)
                self.assertEqual(
                    result, CheckStatus.PENDING,
                    f"{check_name}: absent data during collection interim must be PENDING, got {result}",
                )

    def test_absent_data_fails_after_collection(self):
        for check_name, (module, _present) in AI_CHECKS.items():
            with self.subTest(check=check_name):
                main = load_policy(module)
                with env(**AI_CHECK_INPUTS.get(check_name, {})):
                    result = run(main, {}, workflows_finished=True)
                self.assertEqual(
                    result, CheckStatus.FAIL,
                    f"{check_name}: absent data after collection finished must be FAIL, got {result}",
                )

    def test_new_checks_gate_on_the_root_the_ai_collector_writes(self):
        """A CLAUDE.md the claude collector appended doesn't stand in for the ai collector."""
        data = {"ai": {"instructions": {"all": [{"path": "CLAUDE.md", "dir": ".", "bytes": 10}]}}}
        for module in ("agent_docs_length", "agent_docs_linked", "references_resolve", "no_hidden_unicode",
                       "instruction_chain_length",
                       "no_imports", "no_html_comments"):
            with self.subTest(check=module), env(**OPT_IN):
                self.assertEqual(run(load_policy(module), data, False), CheckStatus.PENDING)
                self.assertEqual(run(load_policy(module), data, True), CheckStatus.FAIL)

    def test_present_compliant_data_passes(self):
        for check_name, (module, present) in AI_CHECKS.items():
            with self.subTest(check=check_name):
                main = load_policy(module)
                with env(**AI_CHECK_INPUTS.get(check_name, {})):
                    result = run(main, present, workflows_finished=True)
                self.assertEqual(
                    result, CheckStatus.PASS,
                    f"{check_name}: present compliant data must PASS, got {result}",
                )


class TestInstructionFileExists(unittest.TestCase):
    def test_root_instruction_file_passes(self):
        data = {"ai": {"instructions": {"root": {"exists": True}, "all": [{"filename": "CLAUDE.md"}]}}}
        self.assertEqual(run(load_policy("instruction_file_exists"), data, True), CheckStatus.PASS)

    def test_collector_ran_but_no_file_fails(self):
        # ai collector reported (data present) but no instruction file anywhere.
        data = {"ai": {"instructions": {"root": {"exists": False}, "all": []}}}
        self.assertEqual(run(load_policy("instruction_file_exists"), data, True), CheckStatus.FAIL)
        _, text = messages(load_policy("instruction_file_exists"), data)
        self.assertEqual(text, "No agent instruction file found at repository root. Create an AGENTS.md there")

    @staticmethod
    def _claude_entry(path):
        """An all[] entry as the claude collector writes it."""
        directory, _, filename = path.rpartition("/")
        return {"path": path, "dir": directory or ".", "filename": filename, "lines": 3, "bytes": 40,
                "is_symlink": False, "symlink_target": None, "is_import_only": False}

    def test_a_claude_local_md_alone_does_not_count(self):
        main = load_policy("instruction_file_exists")
        for paths in (["CLAUDE.local.md"], ["CLAUDE.local.md", "svc/CLAUDE.local.md"]):
            data = {"ai": {"instructions": {"root": {"exists": False},
                                            "all": [self._claude_entry(p) for p in paths]}}}
            with self.subTest(paths=paths):
                status, text = messages(main, data)
                self.assertEqual(status, CheckStatus.FAIL)
                self.assertEqual(text, "No agent instruction file found at repository root (a CLAUDE.local.md is "
                                       "personal and doesn't count). Create an AGENTS.md there")
        # Without a CLAUDE.local.md, the message doesn't mention one.
        status, text = messages(main, {"ai": {"instructions": {"root": {"exists": False}, "all": []}}})
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertNotIn("CLAUDE.local.md", text)

    def test_a_claude_local_md_in_any_letter_case_does_not_count(self):
        main = load_policy("instruction_file_exists")
        for path in ("claude.local.md", "Claude.Local.MD", "svc/.Claude/CLAUDE.LOCAL.md"):
            data = {"ai": {"instructions": {"root": {"exists": False}, "all": [self._claude_entry(path)]}}}
            with self.subTest(path=path):
                status, text = messages(main, data)
                self.assertEqual(status, CheckStatus.FAIL)
                self.assertIn("a CLAUDE.local.md is personal and doesn't count", text)
        # A CLAUDE.md in another letter case is shared and counts.
        data = {"ai": {"instructions": {"root": {"exists": False}, "all": [self._claude_entry("claude.md")]}}}
        self.assertEqual(run(main, data, True), CheckStatus.PASS)

    def test_entries_that_are_not_objects_do_not_count(self):
        data = {"ai": {"instructions": {"root": {"exists": False}, "all": ["AGENTS.md", None, 3]}}}
        self.assertEqual(run(load_policy("instruction_file_exists"), data, True), CheckStatus.FAIL)

    def test_a_shared_file_beside_a_claude_local_md_passes(self):
        main = load_policy("instruction_file_exists")
        for paths in (["CLAUDE.md", "CLAUDE.local.md"], ["svc/CLAUDE.md", "CLAUDE.local.md"],
                      ["CLAUDE.local.md/CLAUDE.md"]):
            data = {"ai": {"instructions": {"root": {"exists": False},
                                            "all": [self._claude_entry(p) for p in paths]}}}
            with self.subTest(paths=paths):
                self.assertEqual(run(main, data, True), CheckStatus.PASS)
        data = {"ai": {"instructions": {"root": {"exists": True, "filename": "AGENTS.md"},
                                        "all": [self._claude_entry("CLAUDE.local.md")]}}}
        self.assertEqual(run(main, data, True), CheckStatus.PASS)

    def test_length_caps_still_apply_to_a_claude_local_md(self):
        entry = dict(self._claude_entry("CLAUDE.local.md"), lines=500, bytes=50000)
        data = _instructions([{"path": "AGENTS.md", "filename": "AGENTS.md", "dir": ".", "lines": 50,
                               "bytes": 2000}, entry])
        status, text = messages(load_policy("instruction_file_length"), data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("CLAUDE.local.md (500 lines)", text)
        self.assertIn("CLAUDE.local.md (50000 bytes)", text)


class TestInstructionFileSections(unittest.TestCase):
    def test_missing_required_section_fails(self):
        data = {"ai": {"instructions": {"root": {"exists": True, "sections": ["Project Overview"]}}}}
        self.assertEqual(run(load_policy("instruction_file_sections"), data, True), CheckStatus.FAIL)


class TestCanonicalNaming(unittest.TestCase):
    def test_non_canonical_root_fails(self):
        data = {"ai": {"instructions": {"root": {"exists": True, "filename": "CLAUDE.md"}}}}
        self.assertEqual(run(load_policy("canonical_naming"), data, True), CheckStatus.FAIL)

    def test_claude_md_message_does_not_claim_agents_md_is_unsupported(self):
        data = {"ai": {"instructions": {"root": {"exists": True, "filename": "CLAUDE.md"}}}}
        node = Node.from_component_json(data, bundle_info={"workflows_finished": True})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            load_policy("canonical_naming")(node)
        self.assertNotIn("natively", buf.getvalue())
        self.assertIn("rename it to AGENTS.md", buf.getvalue())


class TestCodeReviewer(unittest.TestCase):
    def test_no_reviewer_detected_fails(self):
        data = {"ai": {"code_reviewers": [{"detected": False}]}}
        self.assertEqual(run(load_policy("code_reviewer"), data, True), CheckStatus.FAIL)


def _instructions(all_files, root_lines=50, total_bytes=2000, root_filename="AGENTS.md"):
    return {"ai": {"instructions": {
        "root": {"exists": True, "filename": root_filename, "lines": root_lines, "bytes": 1000},
        "all": all_files,
        "total_bytes": total_bytes,
    }}}


class TestInstructionFileLength(unittest.TestCase):
    """The caps apply to every file in all[], not just the root one."""

    def setUp(self):
        self.main = load_policy("instruction_file_length")

    def test_all_files_within_caps_passes(self):
        data = _instructions([
            {"path": "AGENTS.md", "lines": 50, "bytes": 1000},
            {"path": "pkg/api/AGENTS.md", "lines": 120, "bytes": 4000},
        ])
        self.assertEqual(run(self.main, data, True), CheckStatus.PASS)

    def test_root_over_line_cap_fails(self):
        data = _instructions([{"path": "AGENTS.md", "lines": 900, "bytes": 1000}], root_lines=900)
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_root_under_min_lines_fails(self):
        data = _instructions([{"path": "AGENTS.md", "lines": 3, "bytes": 100}], root_lines=3)
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_non_root_file_over_line_cap_fails(self):
        """Root is tidy; a nested AGENTS.md busts the cap. Passed before this check looked at all[]."""
        data = _instructions([
            {"path": "AGENTS.md", "lines": 50, "bytes": 1000},
            {"path": "services/api/AGENTS.md", "lines": 1200, "bytes": 24000},
        ])
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_tool_file_over_byte_cap_fails(self):
        """total_bytes only sums AGENTS.md, so a huge CLAUDE.md used to sail through."""
        data = _instructions([
            {"path": "AGENTS.md", "lines": 50, "bytes": 1000},
            {"path": "CLAUDE.md", "lines": 40, "bytes": 200000},
        ], total_bytes=1000)
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_symlinked_alias_over_cap_is_ignored(self):
        """CLAUDE.md -> AGENTS.md is the same file; don't report it twice."""
        data = _instructions([
            {"path": "AGENTS.md", "lines": 50, "bytes": 1000},
            {"path": "CLAUDE.md", "lines": 5000, "bytes": 900000, "is_symlink": True},
        ])
        self.assertEqual(run(self.main, data, True), CheckStatus.PASS)

    def test_no_all_array_falls_back_to_root(self):
        """Older collector data with no all[] still gets the root file capped."""
        data = {"ai": {"instructions": {"root": {"exists": True, "lines": 900, "bytes": 1000}, "total_bytes": 1000}}}
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_offending_file_is_named_in_the_message(self):
        data = _instructions([
            {"path": "AGENTS.md", "lines": 50, "bytes": 1000},
            {"path": "services/api/AGENTS.md", "lines": 1200, "bytes": 24000},
        ])
        node = Node.from_component_json(data, bundle_info={"workflows_finished": True})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.main(node)
        self.assertIn("services/api/AGENTS.md", buf.getvalue())


TOOL_NAMES = {"claude": "Claude Code", "codex": "Codex",
              "both": "Claude Code with instructionFiles claude-md-and-agents-md"}


class TestLengthAdvice(unittest.TestCase):
    """Full failure messages: AGENTS.md sheds detail into the agent docs folder; a Claude file folds into AGENTS.md."""

    DOCS = ("move reference material into {} and link each doc from {}, saying when to read it. "
            "Rules for one part of the repo can go in an AGENTS.md in that part's directory.")
    LINES = "Instruction files over the 300-line cap: "
    LONG = "Too long wastes context window budget. "

    def setUp(self):
        self.main = load_policy("instruction_file_length")

    def message(self, entries, docs_dirs=None, **inputs):
        data = _instructions(entries)
        if docs_dirs is not None:
            data["ai"]["agent_docs"] = {"dirs": docs_dirs, "files": []}
        with env(**{f"LUNAR_VAR_{k}": v for k, v in inputs.items()}):
            status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        return text

    def docs(self, folder=".agents/docs/", file="AGENTS.md"):
        text = self.DOCS.format(folder, file)
        return text[0].upper() + text[1:]

    @staticmethod
    def entry(path, lines=400, size=1000):
        return {"path": path, "filename": posixpath.basename(path), "lines": lines, "bytes": size}

    def test_an_agents_md_over_the_line_cap_names_the_default_folder(self):
        text = self.message([self.entry("AGENTS.md")])
        self.assertEqual(text, f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}")

    def test_the_configured_folder_is_named(self):
        entries = [self.entry("AGENTS.md", 50, 40000)]
        over_cap = "Instruction files over the 16384-byte cap: AGENTS.md (40000 bytes). "
        self.assertEqual(self.message(entries, ["docs/agents", "more"]), over_cap + self.docs("docs/agents/"))
        self.assertEqual(self.message(entries, []), over_cap + self.docs())
        self.assertEqual(self.message(entries, ["."]), over_cap + self.docs("./"))

    def test_agent_docs_without_dirs_names_the_default_folder(self):
        data = _instructions([self.entry("AGENTS.md")])
        data["ai"]["agent_docs"] = {"files": []}
        self.assertEqual(messages(self.main, data),
                         (CheckStatus.FAIL, f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}"))

    FOLD = "as the claude policy's claude-md check describes"

    def test_a_claude_md_over_the_cap_is_folded_as_claude_md_describes(self):
        text = self.message([self.entry("CLAUDE.md")], ["docs/agents"])
        self.assertEqual(text, f"{self.LINES}CLAUDE.md (400 lines). {self.LONG}Fold CLAUDE.md into AGENTS.md "
                               f"{self.FOLD}; if AGENTS.md grows too big, "
                               + self.DOCS.format("docs/agents/", "AGENTS.md"))
        text = self.message([self.entry("svc/CLAUDE.local.md")])
        self.assertEqual(text, f"{self.LINES}svc/CLAUDE.local.md (400 lines). {self.LONG}Fold svc/CLAUDE.local.md "
                               f"into svc/AGENTS.md {self.FOLD}; if svc/AGENTS.md grows too big, "
                               + self.DOCS.format(".agents/docs/", "svc/AGENTS.md"))

    def test_a_claude_md_under_dot_claude_folds_into_the_agents_md_above(self):
        for path, target in ((".claude/CLAUDE.md", "AGENTS.md"), ("svc/.claude/CLAUDE.md", "svc/AGENTS.md"),
                             ("svc/.Claude/rules/CLAUDE.md", "svc/AGENTS.md")):
            self.assertEqual(self.message([self.entry(path)]),
                             f"{self.LINES}{path} (400 lines). {self.LONG}Fold {path} into {target} {self.FOLD}; "
                             f"if {target} grows too big, " + self.DOCS.format(".agents/docs/", target))

    def test_several_claude_files(self):
        expected = (f"{self.LONG}Fold each Claude file into its AGENTS.md {self.FOLD}; if an AGENTS.md grows too "
                    "big, " + self.DOCS.format(".agents/docs/", "that file"))
        text = self.message([self.entry("svc/.claude/CLAUDE.md", 500), self.entry("CLAUDE.local.md")])
        self.assertEqual(text, f"{self.LINES}svc/.claude/CLAUDE.md (500 lines), CLAUDE.local.md (400 lines). "
                               + expected)
        # Names match in any letter case.
        text = self.message([self.entry("svc/claude.md", 500), self.entry("Claude.local.md")])
        self.assertEqual(text, f"{self.LINES}svc/claude.md (500 lines), Claude.local.md (400 lines). " + expected)

    def test_other_tool_files_link_docs_from_themselves(self):
        self.assertEqual(self.message([self.entry("GEMINI.md")]),
                         f"{self.LINES}GEMINI.md (400 lines). {self.LONG}Move reference material into .agents/docs/ "
                         "and link each doc from GEMINI.md, saying when to read it.")

    def test_a_single_nested_file_is_named_by_its_path(self):
        self.assertEqual(self.message([self.entry("svc/AGENTS.md")]),
                         f"{self.LINES}svc/AGENTS.md (400 lines). {self.LONG}{self.docs(file='svc/AGENTS.md')}")
        self.assertEqual(self.message([self.entry("sub/GEMINI.md")]),
                         f"{self.LINES}sub/GEMINI.md (400 lines). {self.LONG}Move reference material into "
                         ".agents/docs/ and link each doc from sub/GEMINI.md, saying when to read it.")
        self.assertEqual(self.message([self.entry("svc/AGENTS.md", 500), self.entry("AGENTS.md")]),
                         f"{self.LINES}svc/AGENTS.md (500 lines), AGENTS.md (400 lines). {self.LONG}For each AGENTS.md "
                         "file over the cap, " + self.DOCS.format(".agents/docs/", "that file"))
        self.assertEqual(self.message([self.entry("GEMINI.md", 500), self.entry("sub/GEMINI.md")]),
                         f"{self.LINES}GEMINI.md (500 lines), sub/GEMINI.md (400 lines). {self.LONG}For each "
                         "GEMINI.md file over the cap, move reference material into .agents/docs/ and link each doc "
                         "from that file, saying when to read it.")

    def test_a_single_agents_md_beside_a_claude_file_is_named(self):
        tail = self.DOCS.format(".agents/docs/", "svc/AGENTS.md")
        for claude in ("svc/CLAUDE.md", "svc/.claude/CLAUDE.md"):
            text = self.message([self.entry("svc/AGENTS.md", 500), self.entry(claude)])
            self.assertEqual(text, f"{self.LINES}svc/AGENTS.md (500 lines), {claude} (400 lines). {self.LONG}"
                                   f"Fold {claude} into svc/AGENTS.md {self.FOLD}; then {tail}")
        text = self.message([self.entry("svc/AGENTS.md", 500), self.entry("CLAUDE.md")])
        self.assertEqual(text, f"{self.LINES}svc/AGENTS.md (500 lines), CLAUDE.md (400 lines). {self.LONG}"
                               f"Fold CLAUDE.md into AGENTS.md {self.FOLD}. For each of svc/AGENTS.md and AGENTS.md "
                               "(if it then grows too big), " + self.DOCS.format(".agents/docs/", "that file"))

    def test_letter_case_is_folded_only_for_claude_files(self):
        """On a case-sensitive filesystem agents.md is its own file: sub/AGENTS.md -> ../agents.md is measured."""
        link = {"path": "sub/AGENTS.md", "filename": "AGENTS.md", "dir": "sub", "lines": 400, "bytes": 1000,
                "is_symlink": True, "symlink_target": "../agents.md", "resolved_path": "agents.md"}
        self.assertEqual(self.message([self.entry("AGENTS.md", 2), link]),
                         f"{self.LINES}sub/AGENTS.md (400 lines). {self.LONG}{self.docs(file='sub/AGENTS.md')}")

    def test_several_agents_md_files_and_another_file(self):
        text = self.message([self.entry("AGENTS.md", 500), self.entry("svc/AGENTS.md", 450), self.entry("GEMINI.md")])
        self.assertEqual(text, f"{self.LINES}AGENTS.md (500 lines), svc/AGENTS.md (450 lines), GEMINI.md (400 lines). "
                               f"{self.LONG}For each AGENTS.md file over the cap, "
                               + self.DOCS.format(".agents/docs/", "that file")
                               + " Move reference material into .agents/docs/ and link each doc from GEMINI.md, "
                               "saying when to read it.")

    def test_each_agents_md_is_named_once_beside_claude_files(self):
        tail = self.DOCS.format(".agents/docs/", "that file")
        files = [self.entry("svc/AGENTS.md", 500), self.entry("CLAUDE.md"), self.entry("x/CLAUDE.local.md")]
        self.assertEqual(self.message(files),
                         f"{self.LINES}svc/AGENTS.md (500 lines), CLAUDE.md (400 lines), x/CLAUDE.local.md "
                         f"(400 lines). {self.LONG}Fold each Claude file into its AGENTS.md {self.FOLD}. For each "
                         "of svc/AGENTS.md and any AGENTS.md that then grows too big, " + tail)
        files = [self.entry("AGENTS.md", 500), self.entry("svc/AGENTS.md", 450), self.entry("x/CLAUDE.md")]
        self.assertEqual(self.message(files),
                         f"{self.LINES}AGENTS.md (500 lines), svc/AGENTS.md (450 lines), x/CLAUDE.md (400 lines). "
                         f"{self.LONG}Fold x/CLAUDE.md into x/AGENTS.md {self.FOLD}. For each AGENTS.md file "
                         "over the cap and x/AGENTS.md (if it then grows too big), " + tail)
        # Several Claude files with one fold target name it.
        files = [self.entry("svc/AGENTS.md", 500), self.entry("x/CLAUDE.md"), self.entry("x/.claude/CLAUDE.md")]
        self.assertEqual(self.message(files),
                         f"{self.LINES}svc/AGENTS.md (500 lines), x/CLAUDE.md (400 lines), x/.claude/CLAUDE.md "
                         f"(400 lines). {self.LONG}Fold each Claude file into its AGENTS.md {self.FOLD}. For each "
                         "of svc/AGENTS.md and x/AGENTS.md (if it then grows too big), " + tail)
        files = [self.entry("x/CLAUDE.md"), self.entry("x/CLAUDE.local.md")]
        self.assertEqual(self.message(files),
                         f"{self.LINES}x/CLAUDE.md (400 lines), x/CLAUDE.local.md (400 lines). {self.LONG}Fold each "
                         f"Claude file into its AGENTS.md {self.FOLD}; if x/AGENTS.md grows too big, "
                         + self.DOCS.format(".agents/docs/", "x/AGENTS.md"))

    def test_claude_files_whose_targets_are_all_listed_use_the_plain_form(self):
        files = [self.entry("AGENTS.md", 500), self.entry("svc/AGENTS.md", 450), self.entry("CLAUDE.md"),
                 self.entry("svc/CLAUDE.local.md")]
        self.assertEqual(self.message(files),
                         f"{self.LINES}AGENTS.md (500 lines), svc/AGENTS.md (450 lines), CLAUDE.md (400 lines), "
                         f"svc/CLAUDE.local.md (400 lines). {self.LONG}Fold each Claude file into its AGENTS.md "
                         f"{self.FOLD}. For each AGENTS.md file over the cap, "
                         + self.DOCS.format(".agents/docs/", "that file"))
        files = [self.entry("svc/AGENTS.md", 500), self.entry("svc/CLAUDE.md"), self.entry("svc/.claude/CLAUDE.md")]
        self.assertEqual(self.message(files),
                         f"{self.LINES}svc/AGENTS.md (500 lines), svc/CLAUDE.md (400 lines), svc/.claude/CLAUDE.md "
                         f"(400 lines). {self.LONG}Fold each Claude file into its AGENTS.md {self.FOLD}; then "
                         + self.DOCS.format(".agents/docs/", "svc/AGENTS.md"))

    def test_a_claude_target_already_listed_is_not_named_twice(self):
        text = self.message([self.entry("AGENTS.md", 500), self.entry("svc/AGENTS.md", 450), self.entry("CLAUDE.md")])
        self.assertEqual(text, f"{self.LINES}AGENTS.md (500 lines), svc/AGENTS.md (450 lines), CLAUDE.md (400 lines). "
                               f"{self.LONG}Fold CLAUDE.md into AGENTS.md {self.FOLD}. For each AGENTS.md file over "
                               "the cap, " + self.DOCS.format(".agents/docs/", "that file"))

    def test_a_mix_of_kinds_says_what_to_do_with_each(self):
        text = self.message([self.entry("AGENTS.md", 700), self.entry("a/AGENTS.md", 600),
                             self.entry("x/CLAUDE.md", 500), self.entry("y/CLAUDE.local.md", 450),
                             self.entry("GEMINI.md"), self.entry("CODEX.md", 350)])
        self.assertEqual(text, f"{self.LINES}AGENTS.md (700 lines), a/AGENTS.md (600 lines), x/CLAUDE.md (500 lines), "
                               "y/CLAUDE.local.md (450 lines), GEMINI.md (400 lines), +1 more. "
                               f"{self.LONG}Fold each Claude file into its AGENTS.md {self.FOLD}. For each AGENTS.md "
                               "file over the cap and any AGENTS.md that then grows too big, "
                               + self.DOCS.format(".agents/docs/", "that file")
                               + " For each CODEX.md or GEMINI.md file over the cap, move reference material into "
                               ".agents/docs/ and link each doc from that file, saying when to read it.")
        text = self.message([self.entry("AGENTS.md", 500), self.entry("CLAUDE.md", 450), self.entry("GEMINI.md")])
        self.assertEqual(text, f"{self.LINES}AGENTS.md (500 lines), CLAUDE.md (450 lines), GEMINI.md (400 lines). "
                               f"{self.LONG}Fold CLAUDE.md into AGENTS.md {self.FOLD}; then "
                               + self.DOCS.format(".agents/docs/", "AGENTS.md") + " Move reference material into "
                               ".agents/docs/ and link each doc from GEMINI.md, saying when to read it.")
        text = self.message([self.entry("AGENTS.md", 500), self.entry("GEMINI.md")])
        self.assertEqual(text, f"{self.LINES}AGENTS.md (500 lines), GEMINI.md (400 lines). {self.LONG}"
                               + self.docs() + " Move reference material into .agents/docs/ and link each doc from "
                               "GEMINI.md, saying when to read it.")

    def test_symlinks_are_measured_once(self):
        """A symlink counts only when no regular file in the list holds its content."""
        def link(path, target, resolved):
            return {"path": path, "filename": posixpath.basename(path), "dir": posixpath.dirname(path) or ".",
                    "lines": 400, "bytes": 1000, "is_symlink": True, "symlink_target": target,
                    "resolved_path": resolved}
        claude = self.entry("CLAUDE.md")
        one = f"{self.LINES}CLAUDE.md (400 lines). {self.LONG}Fold CLAUDE.md into AGENTS.md {self.FOLD}; if " \
              "AGENTS.md grows too big, " + self.DOCS.format(".agents/docs/", "AGENTS.md")
        # AGENTS.md -> CLAUDE.md, with and without resolved_path; and sub/AGENTS.md -> ../CLAUDE.md as well.
        self.assertEqual(self.message([link("AGENTS.md", "CLAUDE.md", "CLAUDE.md"), claude]), one)
        self.assertEqual(self.message([link("AGENTS.md", "CLAUDE.md", None), claude]), one)
        self.assertEqual(self.message([link("AGENTS.md", "CLAUDE.md", "CLAUDE.md"), claude,
                                       link("sub/AGENTS.md", "../CLAUDE.md", "CLAUDE.md")]), one)
        # The ai collector spells resolved_path as on disk: on a case-insensitive filesystem AGENTS.md -> CLAUDE.md
        # resolves to claude.md.
        self.assertEqual(self.message([link("AGENTS.md", "CLAUDE.md", "claude.md"), self.entry("claude.md")]),
                         f"{self.LINES}claude.md (400 lines). {self.LONG}Fold claude.md into AGENTS.md {self.FOLD}; "
                         "if AGENTS.md grows too big, " + self.DOCS.format(".agents/docs/", "AGENTS.md"))
        # sub/AGENTS.md -> ../AGENTS.md is the listed AGENTS.md.
        self.assertEqual(self.message([self.entry("AGENTS.md"), link("sub/AGENTS.md", "../AGENTS.md", "AGENTS.md")]),
                         f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}")
        # CLAUDE.md -> link.md -> AGENTS.md: CLAUDE.md has no resolved_path (the claude collector records only
        # the first hop), so it is skipped.
        agents = self.entry("AGENTS.md")
        self.assertEqual(self.message([agents, link("CLAUDE.md", "link.md", None)]),
                         f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}")
        # AGENTS.md -> CLAUDE.md -> real.md: real.md is not listed, so AGENTS.md, which the ai collector resolved,
        # stands for it.
        claude_link = {**link("CLAUDE.md", "real.md", None), "dir": "."}
        del claude_link["resolved_path"]
        self.assertEqual(self.message([link("AGENTS.md", "CLAUDE.md", "real.md"), claude_link]),
                         f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}")
        self.assertEqual(self.message([link("sub/AGENTS.md", "../real.md", "real.md"),
                                       link("AGENTS.md", "real.md", "real.md")]),
                         f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}")

    def test_combined_agents_md_bytes(self):
        data = _instructions([self.entry("AGENTS.md", 50)], total_bytes=40000)
        data["ai"]["agent_docs"] = {"dirs": ["kb"], "files": []}
        with env(LUNAR_VAR_max_total_bytes="32768"):
            status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertEqual(text, "Combined AGENTS.md files are 40000 bytes (max 32768). Move reference material into "
                               "kb/ and link each doc from AGENTS.md, saying when to read it.")

    def test_pending_until_collection_finishes_when_agent_docs_are_missing(self):
        """A broken cap waits for agent-docs data; a passing check never reads it."""
        broken = _instructions([self.entry("AGENTS.md")])
        self.assertEqual(run(self.main, broken, False), CheckStatus.PENDING)
        self.assertEqual(messages(self.main, broken),
                         (CheckStatus.FAIL, f"{self.LINES}AGENTS.md (400 lines). {self.LONG}{self.docs()}"))
        passing = _instructions([self.entry("AGENTS.md", 50)])
        self.assertEqual(run(self.main, passing, False), CheckStatus.PASS)
        self.assertEqual(run(self.main, passing, True), CheckStatus.PASS)


class TestInstructionChainLength(unittest.TestCase):
    """max_chain_bytes caps what Codex or Claude Code loads in a session in one directory."""

    ADVICE = ("Move reference material into {} and link each doc from AGENTS.md{}, saying when to read it. Rules "
              "for one part of the repo can go in an AGENTS.md in that part's directory.")
    INSTEAD = " instead of @-importing it"

    def advice(self, folder=".agents/docs/", imports=False):
        return self.ADVICE.format(folder, self.INSTEAD if imports else "")

    def setUp(self):
        self.main = load_policy("instruction_chain_length")
        self.files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 10000, "import_bytes": 4000,
             "imports": [{"path": "docs/a.md", "bytes": 4000}]},
            {"path": "svc/AGENTS.md", "dir": "svc", "bytes": 9000, "imports": []},
            {"path": "svc/api/AGENTS.md", "dir": "svc/api", "bytes": 8000, "imports": []},
            {"path": "svc/api/CLAUDE.md", "dir": "svc/api", "filename": "CLAUDE.md", "bytes": 8000,
             "is_symlink": True, "symlink_target": "AGENTS.md"},
            {"path": "web/AGENTS.md", "dir": "web", "bytes": 15000, "imports": []},
            {"path": "svc-old/AGENTS.md", "dir": "svc-old", "bytes": 1000, "imports": []},
        ]

    def _run(self, limit, files=None):
        with env(LUNAR_VAR_max_chain_bytes=limit):
            return messages(self.main, ai_data(self.files if files is None else files, total_bytes=0))

    def test_skips_when_max_chain_bytes_is_0(self):
        status, text = self._run("0")
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("max_chain_bytes is 0", text)

    def test_largest_chain_counts_ancestors_and_imports(self):
        # . (10000 + 4000 imported) + svc (9000) + svc/api (8000) = 31000; the symlink isn't counted
        # and svc-old/ is not under svc/.
        self.assertEqual(self._run("31000")[0], CheckStatus.PASS)
        status, text = self._run("30999")
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("svc/api/ loads 31000 bytes", text)

    def test_shared_imports_are_counted_once(self):
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 1000, "import_bytes": 5000,
             "imports": [{"path": ".agents/docs/style.md", "bytes": 5000}]},
            {"path": "svc/AGENTS.md", "dir": "svc", "bytes": 1000, "import_bytes": 7000,
             "imports": [{"path": ".agents/docs/style.md", "bytes": 5000}, {"path": "svc/api.md", "bytes": 2000}]},
        ]
        self.assertEqual(self._run("9000", files)[0], CheckStatus.PASS)
        status, text = self._run("8999", files)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertEqual(text, "Claude Code working in svc/ loads 9000 bytes of instructions (max 8999) from "
                               ".agents/docs/style.md (5000 bytes, @imported), svc/api.md (2000 bytes, @imported), "
                               "AGENTS.md (1000 bytes), svc/AGENTS.md (1000 bytes). " + self.advice(imports=True))

    def test_root_only_message(self):
        status, text = self._run("100", [{"path": "AGENTS.md", "dir": ".", "bytes": 5000, "imports": []}])
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertEqual(text, "Claude Code working at the component root loads 5000 bytes of instructions "
                               "(max 100) from AGENTS.md (5000 bytes). " + self.advice())

    def test_the_chain_message_names_the_configured_folder(self):
        data = ai_data([{"path": "AGENTS.md", "dir": ".", "bytes": 5000, "imports": []}], total_bytes=0)
        data["ai"]["agent_docs"] = {"dirs": ["docs/agents"], "files": []}
        with env(LUNAR_VAR_max_chain_bytes="100"):
            status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertTrue(text.endswith(" from AGENTS.md (5000 bytes). " + self.advice("docs/agents/")), text)

    def test_pending_until_collection_finishes_when_agent_docs_are_missing(self):
        """A broken cap waits for agent-docs data; a passing check never reads it."""
        data = ai_data([{"path": "AGENTS.md", "dir": ".", "bytes": 5000, "imports": []}], total_bytes=0)
        with env(LUNAR_VAR_max_chain_bytes="100"):
            self.assertEqual(run(self.main, data, False), CheckStatus.PENDING)
            status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertTrue(text.endswith(" from AGENTS.md (5000 bytes). " + self.advice()), text)
        with env(LUNAR_VAR_max_chain_bytes="5000"):
            self.assertEqual(run(self.main, data, False), CheckStatus.PASS)
            self.assertEqual(run(self.main, data, True), CheckStatus.PASS)

    def loads(self, files):
        sys.path.insert(0, str(Path(__file__).parent))
        from instruction_chain_length import tool_loads
        return {tool: (start, leaf, size, ", ".join(names))
                for tool, (start, leaf, size, names, _) in tool_loads([dict(f) for f in files]).items()}

    def assert_loads(self, files, expected):
        """`expected`: {tool: (session start, working directory, bytes, files read)}."""
        loads = self.loads(files)
        for tool, value in expected.items():
            self.assertEqual(loads[TOOL_NAMES[tool]], value, tool)

    def test_agents_md_symlinked_to_claude_md_keeps_its_imports(self):
        """AGENTS.md -> CLAUDE.md: the ai collector's imports stand for CLAUDE.md's too."""
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 1000, "is_symlink": True, "symlink_target": "CLAUDE.md",
             "import_bytes": 5000, "imports": [{"path": "docs/big.md", "bytes": 5000}]},
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 1000, "is_symlink": False},
        ]
        self.assert_loads(files, {"claude": (".", ".", 6000, "CLAUDE.md"), "codex": (".", ".", 1000, "AGENTS.md"),
                                  "both": (".", ".", 6000, "CLAUDE.md")})
        status, text = self._run("5999", files)
        self.assertEqual(text, "Claude Code working at the component root loads 6000 bytes of instructions "
                               "(max 5999) from docs/big.md (5000 bytes, @imported), CLAUDE.md (1000 bytes). "
                               "Fold CLAUDE.md into AGENTS.md as the claude policy's claude-md check describes. "
                               + self.advice(imports=True))

    def test_a_file_shared_by_two_chains_counts_in_both(self):
        shared = {"bytes": 20000, "is_symlink": True, "resolved_path": "shared/x.md", "imports": []}
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 10, "imports": []},
            {"path": "a/AGENTS.md", "dir": "a", "symlink_target": "../shared/x.md", **shared},
            {"path": "b/AGENTS.md", "dir": "b", "bytes": 20000, "imports": []},
            {"path": "b/sub/AGENTS.md", "dir": "b/sub", "symlink_target": "../../shared/x.md", **shared},
        ]
        for order in (files, files[::-1]):
            status, text = self._run("32768", [dict(f) for f in order])
            self.assertEqual(status, CheckStatus.FAIL)
            self.assertIn("Claude Code working in b/sub/ loads 40010 bytes", text)

    def test_codex_reads_an_alias_again_and_claude_code_once(self):
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 20000, "imports": []},
            {"path": "svc/AGENTS.md", "dir": "svc", "bytes": 20000, "is_symlink": True,
             "symlink_target": "../AGENTS.md", "resolved_path": "AGENTS.md", "imports": []},
        ]
        self.assert_loads(files, {"claude": (".", ".", 20000, "AGENTS.md"),
                                  "codex": ("svc", "svc", 40000, "AGENTS.md, svc/AGENTS.md")})
        status, text = self._run("39999", files)
        self.assertIn("Codex working in svc/ loads 40000 bytes of instructions (max 39999) from AGENTS.md "
                      "(20000 bytes), svc/AGENTS.md (20000 bytes).", text)
        self.assertEqual(self._run("40000", files)[0], CheckStatus.PASS)

    def test_a_file_first_reached_as_an_import_still_has_its_imports_expanded(self):
        # Checked against Claude Code 2.1.335 with claude-md-and-agents-md: AGENTS.md imports sub/AGENTS.md, whose
        # chain y1 -> y4 is one hop too deep to count from the root; sub/CLAUDE.md -> AGENTS.md brings y4 in.
        ys = [{"path": f"sub/y{i}.md", "resolved_path": f"sub/y{i}.md", "bytes": 14 if i < 4 else 15}
              for i in range(1, 5)]
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 15025, "resolved_path": "AGENTS.md",
             "imports": [{"path": "sub/AGENTS.md", "resolved_path": "sub/AGENTS.md", "bytes": 15008}] + ys[:3]},
            {"path": "sub/AGENTS.md", "dir": "sub", "bytes": 15008, "resolved_path": "sub/AGENTS.md", "imports": ys},
            {"path": "sub/CLAUDE.md", "dir": "sub", "filename": "CLAUDE.md", "bytes": 15008, "is_symlink": True,
             "symlink_target": "AGENTS.md"},
        ]
        self.assert_loads(files, {"both": ("sub", "sub", 30090, "AGENTS.md, sub/CLAUDE.md"),
                                  "claude": (".", "sub", 30090, "AGENTS.md, sub/CLAUDE.md")})

    def test_an_empty_or_dangling_claude_md_does_not_stop_agents_md(self):
        for claude in ({"bytes": 0}, {"bytes": 0, "is_symlink": True, "symlink_target": "gone.md"}):
            files = [
                {"path": "AGENTS.md", "dir": ".", "bytes": 100, "resolved_path": "AGENTS.md", "imports": []},
                {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", **claude},
            ]
            self.assert_loads(files, {"claude": (".", ".", 100, "AGENTS.md"), "both": (".", ".", 100, "AGENTS.md")})
            status, text = self._run("99", files)
            self.assertIn("Claude Code working at the component root loads 100 bytes of instructions (max 99) "
                          "from AGENTS.md (100 bytes).", text)

    def test_wide_and_deep_trees_scale(self):
        def wide(count):
            files = [{"path": f"s{i}/AGENTS.md", "dir": f"s{i}", "bytes": 10, "imports": []} for i in range(count)]
            return files + [{"path": f"s{i}/CLAUDE.md", "dir": f"s{i}", "filename": "CLAUDE.md", "bytes": 5}
                            for i in range(0, count, 2)]

        def deep(depth):
            files, directory = [], "."
            for level in range(depth):
                directory = f"d{level}" if directory == "." else f"{directory}/d{level}"
                files.append({"path": f"{directory}/AGENTS.md", "dir": directory, "bytes": 1, "imports": []})
            return files

        self.assertEqual(self.loads(wide(5000))["Codex"][2], 10)
        self.assertEqual(self.loads(deep(200))["Claude Code"][2], 200)
        assert_scales(self, self.loads, wide(625), wide(5000), 8)
        # Twice as deep is four times the input: the paths are twice as long.
        assert_scales(self, self.loads, deep(50), deep(100), 4)

    def test_codex_reads_no_imports(self):
        files = [{"path": "AGENTS.md", "dir": ".", "bytes": 100, "imports": [{"path": "big.md", "bytes": 900}]}]
        self.assert_loads(files, {"claude": (".", ".", 1000, "AGENTS.md"), "codex": (".", ".", 100, "AGENTS.md")})

    def test_a_claude_file_at_or_above_the_session_stops_agents_md(self):
        # Default mode: started in sub/, the root CLAUDE.md is found and no AGENTS.md is read.
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 50, "imports": [{"path": "shared.md", "bytes": 50}]},
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 90},
            {"path": "sub/AGENTS.md", "dir": "sub", "bytes": 10, "imports": [{"path": "shared.md", "bytes": 50}]},
        ]
        self.assert_loads(files, {"claude": (".", ".", 90, "CLAUDE.md"),
                                  "codex": ("sub", "sub", 60, "AGENTS.md, sub/AGENTS.md"),
                                  "both": ("sub", "sub", 200, "CLAUDE.md, AGENTS.md, sub/AGENTS.md")})
        status, text = self._run("199", files)
        self.assertIn("Claude Code with instructionFiles claude-md-and-agents-md working in sub/ loads 200 bytes of "
                      "instructions (max 199) from CLAUDE.md (90 bytes), AGENTS.md (50 bytes), shared.md (50 bytes, "
                      "@imported), sub/AGENTS.md (10 bytes). Fold CLAUDE.md into AGENTS.md as the claude policy's "
                      "claude-md check describes. " + self.advice(imports=True), text)

    def test_a_directory_with_a_claude_file_drops_its_own_agents_md_on_demand(self):
        # Started at the root (no Claude file there), working in svc/: svc/CLAUDE.md loads, svc/AGENTS.md doesn't.
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 200, "imports": []},
            {"path": "svc/AGENTS.md", "dir": "svc", "bytes": 1000, "imports": []},
            {"path": "svc/CLAUDE.md", "dir": "svc", "filename": "CLAUDE.md", "bytes": 300},
            {"path": "svc/api/AGENTS.md", "dir": "svc/api", "bytes": 40, "imports": []},
        ]
        self.assert_loads(files, {"claude": (".", "svc/api", 540, "AGENTS.md, svc/CLAUDE.md, svc/api/AGENTS.md")})
        sys.path.insert(0, str(Path(__file__).parent))
        from instruction_chain_length import _Files, _claude_files
        tree = _Files([dict(f) for f in files])
        # Started in svc/, the session finds svc/CLAUDE.md, so no AGENTS.md loads, even below.
        self.assertEqual([f["path"] for f in _claude_files(tree, "svc", "svc/api", False)], ["svc/CLAUDE.md"])
        self.assertEqual([f["path"] for f in _claude_files(tree, ".", "svc/api", False)],
                         ["AGENTS.md", "svc/CLAUDE.md", "svc/api/AGENTS.md"])

    def test_claude_files_load_together_instead_of_agents_md(self):
        def claude(path, size):
            directory, _, filename = path.rpartition("/")
            return {"path": path, "dir": directory or ".", "filename": filename, "bytes": size, "lines": 1,
                    "is_symlink": False, "symlink_target": None, "is_import_only": False}
        agents = {"path": "AGENTS.md", "dir": ".", "bytes": 100, "imports": []}
        cases = [
            # The three reproducers: a CLAUDE.local.md stops AGENTS.md in the default mode.
            ([agents, claude("CLAUDE.local.md", 30)],
             {"claude": (".", ".", 30, "CLAUDE.local.md"), "codex": (".", ".", 100, "AGENTS.md"),
              "both": (".", ".", 130, "CLAUDE.local.md, AGENTS.md")}),
            ([agents, claude("CLAUDE.md", 80), claude("CLAUDE.local.md", 30)],
             {"claude": (".", ".", 110, "CLAUDE.md, CLAUDE.local.md"), "codex": (".", ".", 100, "AGENTS.md"),
              "both": (".", ".", 210, "CLAUDE.md, CLAUDE.local.md, AGENTS.md")}),
            # .claude/CLAUDE.md belongs to the directory above .claude.
            ([agents, claude(".claude/CLAUDE.md", 80), claude("CLAUDE.local.md", 30)],
             {"claude": (".", ".", 110, ".claude/CLAUDE.md, CLAUDE.local.md"),
              "both": (".", ".", 210, ".claude/CLAUDE.md, CLAUDE.local.md, AGENTS.md")}),
            ([claude("CLAUDE.md", 80), claude(".claude/CLAUDE.md", 70)],
             {"claude": (".", ".", 150, "CLAUDE.md, .claude/CLAUDE.md"), "codex": (".", ".", 0, "")}),
            ([claude("CLAUDE.local.md", 30), {"path": "svc/AGENTS.md", "dir": "svc", "bytes": 100, "imports": []}],
             {"claude": (".", ".", 30, "CLAUDE.local.md"), "codex": ("svc", "svc", 100, "svc/AGENTS.md"),
              "both": ("svc", "svc", 130, "CLAUDE.local.md, svc/AGENTS.md")}),
            ([agents, claude("svc/.claude/CLAUDE.md", 20)],
             {"claude": (".", "svc", 120, "AGENTS.md, svc/.claude/CLAUDE.md")}),
            # Names and .claude match in any letter case, as the claude collector reports them.
            ([agents, claude("claude.local.md", 30)],
             {"claude": (".", ".", 30, "claude.local.md"), "codex": (".", ".", 100, "AGENTS.md"),
              "both": (".", ".", 130, "claude.local.md, AGENTS.md")}),
            ([agents, claude(".Claude/Claude.md", 80), claude("CLAUDE.LOCAL.MD", 30)],
             {"claude": (".", ".", 110, ".Claude/Claude.md, CLAUDE.LOCAL.MD"),
              "both": (".", ".", 210, ".Claude/Claude.md, CLAUDE.LOCAL.MD, AGENTS.md")}),
            ([agents, claude("svc/.CLAUDE/claude.md", 20)],
             {"claude": (".", "svc", 120, "AGENTS.md, svc/.CLAUDE/claude.md")}),
        ]
        for files, expected in cases:
            with self.subTest(files=[f["path"] for f in files]):
                self.assert_loads(files, expected)
        status, text = self._run("109", [agents, claude(".claude/CLAUDE.md", 80), claude("CLAUDE.local.md", 30)])
        self.assertIn("working at the component root loads 210 bytes", text)
        self.assertNotIn(".claude/ loads", text)

    def test_the_message_names_the_session_start_when_it_differs(self):
        files = [{"path": "AGENTS.md", "dir": ".", "bytes": 200, "imports": []},
                 {"path": "svc/CLAUDE.md", "dir": "svc", "filename": "CLAUDE.md", "bytes": 300}]
        # Claude Code and both modes load 500 bytes; Claude Code's default mode is named.
        status, text = self._run("499", files)
        self.assertIn("Claude Code started at the component root and working in svc/ loads 500 bytes of "
                      "instructions (max 499) from svc/CLAUDE.md (300 bytes), AGENTS.md (200 bytes).", text)

    def test_imports_are_keyed_by_the_file_they_resolve_to(self):
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 100, "imports": [
                {"path": "link/x.md", "resolved_path": "real/x.md", "bytes": 40}]},
            {"path": "sub/AGENTS.md", "dir": "sub", "bytes": 10, "imports": [
                {"path": "real/x.md", "resolved_path": "real/x.md", "bytes": 40},
                {"path": "me.md", "resolved_path": "sub/AGENTS.md", "bytes": 10}]},
        ]
        self.assertEqual(self._run("150", files)[0], CheckStatus.PASS)
        self.assertEqual(self._run("149", files)[0], CheckStatus.FAIL)

    def test_a_sibling_with_a_shared_prefix_is_not_an_ancestor(self):
        files = [{"path": "src/AGENTS.md", "dir": "src", "bytes": 100, "imports": []},
                 {"path": "src2/AGENTS.md", "dir": "src2", "bytes": 100, "imports": []}]
        self.assertEqual(self._run("100", files)[0], CheckStatus.PASS)

    def test_symlink_chains_are_followed_across_entries(self):
        # svc/CLAUDE.md -> CLAUDE.md -> AGENTS.md, recorded by the claude collector without resolved_path.
        files = [
            {"path": "AGENTS.md", "dir": ".", "bytes": 100, "resolved_path": "AGENTS.md", "imports": []},
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 100, "is_symlink": True,
             "symlink_target": "AGENTS.md"},
            {"path": "svc/CLAUDE.md", "dir": "svc", "filename": "CLAUDE.md", "bytes": 100, "is_symlink": True,
             "symlink_target": "../CLAUDE.md"},
            # A loop ends at the path where it closes.
            {"path": "x/CLAUDE.md", "dir": "x", "filename": "CLAUDE.md", "bytes": 7, "is_symlink": True,
             "symlink_target": "../y/CLAUDE.md"},
            {"path": "y/CLAUDE.md", "dir": "y", "filename": "CLAUDE.md", "bytes": 7, "is_symlink": True,
             "symlink_target": "../x/CLAUDE.md"},
        ]
        self.assert_loads(files[:3], {"claude": (".", ".", 100, "CLAUDE.md"), "both": (".", ".", 100, "CLAUDE.md")})
        sys.path.insert(0, str(Path(__file__).parent))
        from instruction_chain_length import _Files, _claude_files, _loaded
        tree = _Files([dict(f) for f in files[:3]])
        self.assertEqual(_loaded(tree, _claude_files(tree, "svc", "svc", True))[:2],
                         (100, [tree.entries["CLAUDE.md"]]))
        from helpers import by_path, content_key, unique_content
        entries = by_path(files)
        self.assertEqual(content_key(files[2], entries), "AGENTS.md")
        self.assertEqual(content_key(files[2]), "CLAUDE.md")
        self.assertIn(content_key(files[3], entries), ("x/CLAUDE.md", "y/CLAUDE.md"))
        self.assertEqual(len(unique_content(files, "imports")), 3)

    def test_equal_loads_name_claude_code_first(self):
        status, text = self._run("99", [{"path": "AGENTS.md", "dir": ".", "bytes": 100, "imports": []}])
        self.assertIn("Claude Code working at the component root loads 100 bytes", text)

    def test_deep_trees_scale(self):
        def tree(depth):
            files, directory = [], "."
            for level in range(depth):
                for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "AGENTS.override.md"):
                    files.append({"path": f"{directory}/{name}" if directory != "." else name,
                                  "dir": directory, "filename": name, "bytes": 100 + level, "imports": []})
                directory = f"d{level}" if directory == "." else f"{directory}/d{level}"
            return files

        # Twice as deep is four times the input: the paths are twice as long.
        assert_scales(self, lambda files: self._run("100", files), tree(20), tree(40), 4)
        status, text = self._run("100", tree(40))
        self.assertEqual(status, CheckStatus.FAIL)
        # claude-md-and-agents-md reads AGENTS.md and CLAUDE.md in every directory; the message names the
        # five largest of those 80 files.
        leaf = "/".join(f"d{d}" for d in range(39))
        parent = leaf.rsplit("/", 1)[0]
        grandparent = parent.rsplit("/", 1)[0]
        self.assertEqual(text, "Claude Code with instructionFiles claude-md-and-agents-md working in "
                               f"{leaf}/ loads {2 * sum(100 + d for d in range(40))} bytes of instructions "
                               f"(max 100) from {leaf}/CLAUDE.md (139 bytes), {leaf}/AGENTS.md (139 bytes), "
                               f"{parent}/CLAUDE.md (138 bytes), {parent}/AGENTS.md (138 bytes), "
                               f"{grandparent}/CLAUDE.md (137 bytes), +75 more. Fold each Claude file into its "
                               "AGENTS.md as the claude policy's claude-md check describes. " + self.advice())

    def test_the_file_list_names_the_five_largest(self):
        chain, directory = [{"path": "AGENTS.md", "dir": ".", "bytes": 10, "imports": []}], "."
        for size in (30, 50, 20, 40):
            directory = "s" if directory == "." else f"{directory}/s"
            chain.append({"path": f"{directory}/AGENTS.md", "dir": directory, "bytes": size, "imports": []})
        status, text = self._run("100", chain)
        self.assertEqual(text, "Claude Code working in s/s/s/s/ loads 150 bytes of instructions (max 100) from "
                               "s/s/AGENTS.md (50 bytes), s/s/s/s/AGENTS.md (40 bytes), s/AGENTS.md (30 bytes), "
                               "s/s/s/AGENTS.md (20 bytes), AGENTS.md (10 bytes). " + self.advice())
        chain.append({"path": "s/s/s/s/s/AGENTS.md", "dir": "s/s/s/s/s", "bytes": 5,
                      "imports": [{"path": "big.md", "bytes": 60}]})
        status, text = self._run("100", chain)
        self.assertEqual(text, "Claude Code working in s/s/s/s/s/ loads 215 bytes of instructions (max 100) from "
                               "big.md (60 bytes, @imported), s/s/AGENTS.md (50 bytes), s/s/s/s/AGENTS.md (40 bytes), "
                               "s/AGENTS.md (30 bytes), s/s/s/AGENTS.md (20 bytes), +2 more. "
                               + self.advice(imports=True))

    def test_a_claude_file_in_the_chain_is_folded_first(self):
        data = ai_data([{"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 5000}], total_bytes=0)
        with env(LUNAR_VAR_max_chain_bytes="100"):
            status, text = messages(self.main, data)
        self.assertEqual(text, "Claude Code working at the component root loads 5000 bytes of instructions (max 100) "
                               "from CLAUDE.md (5000 bytes). Fold CLAUDE.md into AGENTS.md as the claude policy's "
                               "claude-md check describes. " + self.advice())
        # svc/api/CLAUDE.md is a symlink to the AGENTS.md beside it; claude-md says what to do with it.
        status, text = self._run("30999")
        self.assertEqual(text, "Claude Code started at the component root and working in svc/api/ loads 31000 bytes "
                               "of instructions (max 30999) from AGENTS.md (10000 bytes), svc/AGENTS.md (9000 bytes), "
                               "svc/api/CLAUDE.md (8000 bytes), docs/a.md (4000 bytes, @imported). Handle "
                               "svc/api/CLAUDE.md (a symlink to svc/api/AGENTS.md) as the claude policy's claude-md "
                               "check describes. " + self.advice(imports=True))
        # CLAUDE.md -> x/AGENTS.md -> ../AGENTS.md: followed through the listed link.
        big = [{"path": "big.md", "resolved_path": "big.md", "bytes": 1000}]
        files = [{"path": "AGENTS.md", "dir": ".", "bytes": 300, "resolved_path": "AGENTS.md", "imports": big},
                 {"path": "x/AGENTS.md", "dir": "x", "bytes": 300, "is_symlink": True, "symlink_target": "../AGENTS.md",
                  "resolved_path": "AGENTS.md", "imports": big},
                 {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 300, "is_symlink": True,
                  "symlink_target": "x/AGENTS.md"}]
        status, text = self._run("100", files)
        self.assertEqual(text, "Claude Code working at the component root loads 1300 bytes of instructions (max 100) "
                               "from big.md (1000 bytes, @imported), CLAUDE.md (300 bytes). Handle CLAUDE.md (the "
                               "same file as AGENTS.md) as the claude policy's claude-md check describes. "
                               + self.advice(imports=True))
        # Several Claude files, some of them symlinks to the AGENTS.md beside them.
        files = [{"path": "AGENTS.md", "dir": ".", "bytes": 300, "resolved_path": "AGENTS.md", "imports": []},
                 {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 300, "is_symlink": True,
                  "symlink_target": "AGENTS.md"},
                 {"path": "CLAUDE.local.md", "dir": ".", "filename": "CLAUDE.local.md", "bytes": 200}]
        status, text = self._run("100", files)
        self.assertEqual(text, "Claude Code working at the component root loads 500 bytes of instructions (max 100) "
                               "from CLAUDE.md (300 bytes), CLAUDE.local.md (200 bytes). Fold each Claude file into "
                               "its AGENTS.md as the claude policy's claude-md check describes (CLAUDE.md is the same "
                               "file as its AGENTS.md). " + self.advice())
        files += [{"path": "svc/AGENTS.md", "dir": "svc", "bytes": 10, "resolved_path": "svc/AGENTS.md", "imports": []},
                  {"path": "svc/.claude/CLAUDE.md", "dir": "svc/.claude", "filename": "CLAUDE.md", "bytes": 10,
                   "is_symlink": True, "symlink_target": "../AGENTS.md"}]
        status, text = self._run("100", files)
        self.assertEqual(text, "Claude Code working in svc/ loads 510 bytes of instructions (max 100) from CLAUDE.md "
                               "(300 bytes), CLAUDE.local.md (200 bytes), svc/.claude/CLAUDE.md (10 bytes). Fold each "
                               "Claude file into its AGENTS.md as the claude policy's claude-md check describes "
                               "(CLAUDE.md and svc/.claude/CLAUDE.md are the same files as their AGENTS.md). " + self.advice())
        # Every Claude file listed is a symlink to its AGENTS.md.
        files = [f for f in files if f["path"] != "CLAUDE.local.md"]
        status, text = self._run("100", files)
        self.assertEqual(text, "Claude Code working in svc/ loads 310 bytes of instructions (max 100) from CLAUDE.md "
                               "(300 bytes), svc/.claude/CLAUDE.md (10 bytes). Handle each Claude file, the same "
                               "file as its AGENTS.md, as the claude policy's claude-md check describes. "
                               + self.advice())
        files = [{"path": ".claude/CLAUDE.md", "dir": ".claude", "filename": "CLAUDE.md", "bytes": 300},
                 {"path": "CLAUDE.local.md", "dir": ".", "filename": "CLAUDE.local.md", "bytes": 200}]
        status, text = self._run("100", files)
        self.assertEqual(text, "Claude Code working at the component root loads 500 bytes of instructions (max 100) "
                               "from .claude/CLAUDE.md (300 bytes), CLAUDE.local.md (200 bytes). Fold each Claude file "
                               "into its AGENTS.md as the claude policy's claude-md check describes. " + self.advice())

    def test_a_claude_file_whose_agents_md_is_a_symlink(self):
        """AGENTS.md -> docs/main.md: a Claude file linked to AGENTS.md is still the same file as it."""
        big = [{"path": "big.md", "resolved_path": "big.md", "bytes": 1000}]
        agents = {"path": "AGENTS.md", "dir": ".", "bytes": 10, "is_symlink": True, "symlink_target": "docs/main.md",
                  "resolved_path": "docs/main.md", "imports": big}
        for path, target in (("CLAUDE.md", "AGENTS.md"), (".claude/CLAUDE.md", "../AGENTS.md")):
            claude = {"path": path, "dir": posixpath.dirname(path) or ".", "filename": "CLAUDE.md", "bytes": 10,
                      "is_symlink": True, "symlink_target": target}
            status, text = self._run("100", [dict(agents), claude])
            self.assertEqual(text, "Claude Code working at the component root loads 1010 bytes of instructions "
                                   f"(max 100) from big.md (1000 bytes, @imported), {path} (10 bytes). Handle {path} "
                                   "(a symlink to AGENTS.md) as the claude policy's claude-md check describes. "
                                   + self.advice(imports=True))

    def test_many_claude_files_that_are_symlinks_are_counted(self):
        files = [{"path": "AGENTS.md", "dir": ".", "bytes": 10, "resolved_path": "AGENTS.md", "imports": []},
                 {"path": "CLAUDE.local.md", "dir": ".", "filename": "CLAUDE.local.md", "bytes": 500}]
        for part in ("a", "b", "c", "d", "e", "f"):
            files.append({"path": f".claude/{part}/CLAUDE.md", "dir": f".claude/{part}", "filename": "CLAUDE.md",
                          "bytes": 1, "is_symlink": True, "symlink_target": "../../AGENTS.md"})
        files.append({"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 1, "is_symlink": True,
                      "symlink_target": "AGENTS.md"})
        sys.path.insert(0, str(Path(__file__).parent))
        from helpers import by_path, fold_claude
        claude = [f for f in files if f["path"] != "AGENTS.md"]
        self.assertEqual(fold_claude(claude, by_path(files)),
                         "fold each Claude file into its AGENTS.md as the claude policy's claude-md check describes "
                         "(7 of them are the same files as their AGENTS.md)")
        six = [f for f in claude if f["path"] != "CLAUDE.md"]
        self.assertEqual(fold_claude(six, by_path(files)),
                         "fold each Claude file into its AGENTS.md as the claude policy's claude-md check describes "
                         "(6 of them are the same files as their AGENTS.md)")
        # Up to five are named.
        five = [f for f in six if f["path"] != ".claude/f/CLAUDE.md"]
        self.assertEqual(fold_claude(five, by_path(files)),
                         "fold each Claude file into its AGENTS.md as the claude policy's claude-md check describes "
                         "(.claude/a/CLAUDE.md, .claude/b/CLAUDE.md, .claude/c/CLAUDE.md, .claude/d/CLAUDE.md and "
                         ".claude/e/CLAUDE.md are the same files as their AGENTS.md)")

    def test_codex_names_no_imports(self):
        """Codex reads no @imports, so its message lists none and says nothing about them."""
        files = [{"path": "AGENTS.md", "dir": ".", "bytes": 1000, "resolved_path": "AGENTS.md",
                  "imports": [{"path": "imp.md", "resolved_path": "imp.md", "bytes": 10}]},
                 {"path": "svc/AGENTS.md", "dir": "svc", "bytes": 1000, "is_symlink": True,
                  "symlink_target": "../AGENTS.md", "resolved_path": "AGENTS.md",
                  "imports": [{"path": "imp.md", "resolved_path": "imp.md", "bytes": 10}]}]
        status, text = self._run("1999", files)
        self.assertEqual(text, "Codex working in svc/ loads 2000 bytes of instructions (max 1999) from AGENTS.md "
                               "(1000 bytes), svc/AGENTS.md (1000 bytes). " + self.advice())

    def test_an_imported_file_that_carries_the_load_is_named(self):
        chain, directory = [], "."
        for _ in range(5):
            directory = "s" if directory == "." else f"{directory}/s"
            chain.append({"path": f"{directory}/AGENTS.md", "dir": directory, "bytes": 100, "imports": []})
        chain.append({"path": f"{directory}/x/AGENTS.md", "dir": f"{directory}/x", "bytes": 5,
                      "imports": [{"path": "big.md", "bytes": 50000}]})
        status, text = self._run("1000", chain)
        self.assertEqual(text, "Claude Code working in s/s/s/s/s/x/ loads 50505 bytes of instructions (max 1000) "
                               "from big.md (50000 bytes, @imported), s/AGENTS.md (100 bytes), s/s/AGENTS.md "
                               "(100 bytes), s/s/s/AGENTS.md (100 bytes), s/s/s/s/AGENTS.md (100 bytes), +2 more. "
                               + self.advice(imports=True))

    def test_claude_md_alone_is_counted_by_size(self):
        data = ai_data([{"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 5000}], total_bytes=0)
        with env(LUNAR_VAR_max_chain_bytes="100"):
            self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_no_instruction_files_skips(self):
        status, text = self._run("100", [])
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("No instruction files to check", text)

    def test_old_ai_collector_data_skips(self):
        status, text = self._run("100", [{"path": "AGENTS.md", "dir": ".", "bytes": 5000}])
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("upgrade the ai collector", text)


def _docs(files):
    return {"ai": {"instructions": {"root": {"exists": True}, "all": []}, "agent_docs": {"files": files}}}


class TestAgentDocsLength(unittest.TestCase):
    def setUp(self):
        self.main = load_policy("agent_docs_length")

    def test_no_docs_dir_skips(self):
        data = {"ai": {"instructions": {"root": {"exists": True}, "all": []}}}
        self.assertEqual(run(self.main, data, True), CheckStatus.SKIPPED)

    def test_the_skip_names_the_agent_docs_sub_collector(self):
        for module in ("agent_docs_length", "agent_docs_linked"):
            for tool, expected in (
                    ("ai", "No agent docs directory (the ai collector's agent_docs_dirs input), or the ai collector "
                           "ran without its agent-docs sub-collector: add agent-docs to its include:"),
                    ("find", "The ai collector's data has no agent docs — upgrade the ai collector, with agent-docs "
                             "in its include:")):
                data = {"ai": {"instructions": {"root": {"exists": True}, "all": [],
                                                "source": {"tool": tool, "integration": "code"}}}}
                with self.subTest(check=module, tool=tool):
                    self.assertEqual(messages(load_policy(module), data), (CheckStatus.SKIPPED, expected))

    def test_empty_docs_dir_skips(self):
        self.assertEqual(run(self.main, _docs([]), True), CheckStatus.SKIPPED)

    def test_line_cap_message(self):
        with env(LUNAR_VAR_max_doc_lines="300"):
            status, text = messages(self.main, _docs([{"path": ".agents/docs/a.md", "bytes": 10, "lines": 400}]))
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("over the 300-line cap: .agents/docs/a.md (400 lines)", text)

    def test_doc_over_byte_cap_fails_and_is_named(self):
        data = _docs([{"path": ".agents/docs/ok.md", "bytes": 100},
                      {"path": ".agents/docs/huge.md", "bytes": 40000}])
        node = Node.from_component_json(data, bundle_info={"workflows_finished": True})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.main(node).status, CheckStatus.FAIL)
        self.assertIn(".agents/docs/huge.md (40000 bytes)", buf.getvalue())
        self.assertNotIn("ok.md", buf.getvalue())

    def test_symlink_to_another_doc_counts_once(self):
        data = _docs([{"path": ".agents/docs/alias.md", "dir": ".agents/docs", "bytes": 100,
                       "is_symlink": True, "symlink_target": "a.md"},
                      {"path": ".agents/docs/a.md", "dir": ".agents/docs", "bytes": 100}])
        self.assertEqual(run(self.main, data, True), CheckStatus.PASS)

    def test_symlink_to_a_large_file_elsewhere_is_measured(self):
        data = _docs([{"path": ".agents/docs/big.md", "dir": ".agents/docs", "bytes": 90000,
                       "is_symlink": True, "symlink_target": "../../vendor/big.md"}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn(".agents/docs/big.md (90000 bytes)", text)

    def test_symlink_chains_and_absolute_targets_count_once(self):
        data = _docs([{"path": ".agents/docs/b.md", "dir": ".agents/docs", "bytes": 40000, "is_symlink": True,
                       "symlink_target": "a.md", "resolved_path": ".agents/docs/c.md"},
                      {"path": ".agents/docs/a.md", "dir": ".agents/docs", "bytes": 40000, "is_symlink": True,
                       "symlink_target": "/repo/.agents/docs/c.md", "resolved_path": ".agents/docs/c.md"},
                      {"path": ".agents/docs/c.md", "dir": ".agents/docs", "bytes": 40000}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn(".agents/docs/c.md (40000 bytes)", text)
        self.assertNotIn("a.md", text)
        self.assertNotIn("b.md", text)

    def test_docs_through_a_symlinked_directory_count_once(self):
        """.agents/docs -> ../docs/agents, with b.md -> a.md: both entries resolve to docs/agents/a.md."""
        data = _docs([{"path": ".agents/docs/a.md", "dir": ".agents/docs", "bytes": 40000, "is_symlink": False,
                       "resolved_path": "docs/agents/a.md"},
                      {"path": ".agents/docs/b.md", "dir": ".agents/docs", "bytes": 40000, "is_symlink": True,
                       "symlink_target": "a.md", "resolved_path": "docs/agents/a.md"}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("cap: .agents/docs/a.md (40000 bytes). ", text)

    def test_unreadable_docs_are_not_measured(self):
        data = _docs([{"path": ".agents/docs/out.md", "bytes": 0, "is_symlink": True,
                       "symlink_target": "/etc/passwd", "read_error": "outside-repo"}])
        self.assertEqual(run(self.main, data, True), CheckStatus.SKIPPED)

    def test_both_caps_off_skips(self):
        with env(LUNAR_VAR_max_doc_bytes="0", LUNAR_VAR_max_doc_lines="0"):
            self.assertEqual(run(self.main, _docs([{"path": ".agents/docs/a.md", "bytes": 10}]), True),
                             CheckStatus.SKIPPED)

    def test_missing_data_names_the_agent_docs_sub_collector(self):
        status, text = messages(self.main, {})
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("agent-docs", text)

    def test_configured_caps(self):
        data = _docs([{"path": ".agents/docs/a.md", "bytes": 20000, "lines": 400}])
        with env(LUNAR_VAR_max_doc_bytes="16384"):
            self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)
        with env(LUNAR_VAR_max_doc_lines="300"):
            self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)
        with env(LUNAR_VAR_max_doc_bytes="0", LUNAR_VAR_max_doc_lines="500"):
            self.assertEqual(run(self.main, data, True), CheckStatus.PASS)


class TestReferencesResolve(unittest.TestCase):
    def setUp(self):
        self.main = load_policy("references_resolve")

    def test_broken_link_in_doc_fails(self):
        data = _docs([{"path": ".agents/docs/a.md", "references": [
            {"target": "gone.md#x", "kind": "link", "path": ".agents/docs/gone.md", "exists": False}]}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn(".agents/docs/a.md → gone.md#x", text)

    def test_broken_import_fails(self):
        data = _instructions([{"path": "AGENTS.md", "references": [
            {"target": "style.md", "kind": "import", "path": "style.md", "exists": False}]}])
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_references_outside_the_repo_are_not_checked(self):
        data = _instructions([{"path": "AGENTS.md", "references": [
            {"target": "~/.claude/me.md", "kind": "import", "path": None}]}])
        self.assertEqual(run(self.main, data, True), CheckStatus.PASS)

    def test_symlinked_alias_is_not_double_reported(self):
        refs = [{"target": "gone.md", "kind": "link", "path": "gone.md", "exists": False}]
        data = _instructions([{"path": "AGENTS.md", "references": refs},
                              {"path": "CLAUDE.md", "is_symlink": True, "symlink_target": "AGENTS.md",
                               "references": refs}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("1 broken reference in", text)

    def test_cross_directory_symlink_reports_the_real_file(self):
        refs = [{"target": "gone.md", "kind": "link", "path": "gone.md", "exists": False}]
        for order in (1, -1):
            files = [{"path": "svc/AGENTS.md", "dir": "svc", "is_symlink": True, "symlink_target": "../AGENTS.md",
                      "references": refs},
                     {"path": "AGENTS.md", "dir": ".", "is_symlink": False, "references": refs}][::order]
            status, text = messages(self.main, ai_data(files))
            self.assertEqual(status, CheckStatus.FAIL)
            self.assertIn("1 broken reference in agent instructions: AGENTS.md → gone.md", text)

    def test_claude_md_only_skips_as_nothing_to_check(self):
        data = ai_data([{"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 100}],
                       root={"exists": False})
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("No instruction files or agent docs to check", text)
        self.assertNotIn("upgrade", text)

    def test_agents_md_symlinked_to_claude_md_is_still_checked(self):
        """AGENTS.md -> CLAUDE.md: the ai collector scanned the content through the symlink."""
        data = _instructions([
            {"path": "AGENTS.md", "dir": ".", "is_symlink": True, "symlink_target": "CLAUDE.md",
             "references": [{"target": "gone.md", "kind": "link", "path": "gone.md", "exists": False}]},
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "is_symlink": False, "bytes": 100},
        ])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("1 broken reference", text)

    def test_scanned_fields_win_whatever_the_order(self):
        """a/AGENTS.md -> ../CLAUDE.md: the claude collector's CLAUDE.md sorts first but has no references."""
        files = [
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 100, "is_symlink": False},
            {"path": "a/AGENTS.md", "bytes": 100, "is_symlink": True, "symlink_target": "../CLAUDE.md",
             "resolved_path": "CLAUDE.md",
             "references": [{"kind": "link", "target": "gone.md", "path": "gone.md", "exists": False}]},
        ]
        for order in (files, files[::-1]):
            self.assertEqual(run(self.main, ai_data([dict(f) for f in order]), True), CheckStatus.FAIL)

    def test_old_collector_data_skips(self):
        status, text = messages(self.main, ai_data([{"path": "AGENTS.md", "lines": 50, "bytes": 100}]))
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("upgrade the ai collector", text)


class TestNoHiddenUnicode(unittest.TestCase):
    def setUp(self):
        self.main = load_policy("no_hidden_unicode")

    def test_hidden_characters_fail_with_kinds_and_lines(self):
        data = _instructions([{"path": "AGENTS.md", "hidden_unicode": {
            "count": 7, "kinds": {"tag": 6, "bidi": 1}, "line_numbers": [12, 40]}}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("AGENTS.md (1 bidi, 6 tag; lines 12, 40)", text)

    def test_single_line_is_singular(self):
        data = _instructions([{"path": "AGENTS.md", "hidden_unicode": {
            "count": 1, "kinds": {"zero_width": 1}, "line_numbers": [3]}}])
        self.assertIn("AGENTS.md (1 zero_width; line 3)", messages(self.main, data)[1])

    def test_malformed_kinds_still_render(self):
        data = _instructions([{"path": "AGENTS.md", "hidden_unicode": {"count": 2, "kinds": ["tag"], "line_numbers": "x"}}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("AGENTS.md (2 characters)", text)

    def test_hidden_characters_in_agent_docs_fail(self):
        data = _docs([{"path": ".agents/docs/a.md", "hidden_unicode": {"count": 1, "kinds": {"zero_width": 1}, "line_numbers": [3]}}])
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_agents_md_symlinked_to_claude_md_is_still_checked(self):
        data = _instructions([
            {"path": "AGENTS.md", "dir": ".", "is_symlink": True, "symlink_target": "CLAUDE.md",
             "hidden_unicode": {"count": 3, "kinds": {"tag": 3}, "line_numbers": [1]}},
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "is_symlink": False, "bytes": 100},
        ])
        self.assertEqual(run(self.main, data, True), CheckStatus.FAIL)

    def test_count_without_kinds_renders_a_count(self):
        data = _instructions([{"path": "AGENTS.md", "hidden_unicode": {"count": 2}}])
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("AGENTS.md (2 characters)", text)
        self.assertNotIn("()", text)

    def test_no_files_skips(self):
        data = {"ai": {"instructions": {"root": {"exists": False}, "all": []}}}
        status, text = messages(self.main, data)
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("No instruction files or agent docs to check", text)


class TestNoImports(unittest.TestCase):
    def setUp(self):
        self.main = load_policy("no_imports")

    def _run(self, files, docs=None):
        with env(LUNAR_VAR_forbid_imports="true"):
            return messages(self.main, ai_data(files, docs=docs))

    def test_off_by_default_even_without_data(self):
        data = ai_data([{"path": "AGENTS.md", "imports": [], "references": [{"kind": "import", "target": "a.md"}]}])
        for blob in (data, {}):
            for finished in (False, True):
                self.assertEqual(run(self.main, blob, finished), CheckStatus.SKIPPED)
        status, text = messages(self.main, data)
        self.assertIn('Set the `forbid_imports` input to "true"', text)
        with env(LUNAR_VAR_forbid_imports="false"):
            self.assertEqual(run(self.main, data, True), CheckStatus.SKIPPED)

    def test_imports_fail_and_are_named(self):
        status, text = self._run([
            {"path": "AGENTS.md", "imports": [{"path": "docs/style.md", "bytes": 10}],
             "references": [{"kind": "import", "target": "docs/style.md", "path": "docs/style.md", "exists": True},
                            {"kind": "link", "target": "docs/a.md", "path": "docs/a.md", "exists": True}]},
            {"path": "svc/AGENTS.md", "imports": [],
             "references": [{"kind": "import", "target": "./gone.md", "path": "svc/gone.md", "exists": False}]},
        ])
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("2 @imports in AGENTS.md: AGENTS.md → @docs/style.md, svc/AGENTS.md → @./gone.md.", text)

    def test_links_alone_pass(self):
        status, _ = self._run([{"path": "AGENTS.md", "imports": [],
                                "references": [{"kind": "link", "target": "a.md", "path": "a.md", "exists": True}]}])
        self.assertEqual(status, CheckStatus.PASS)

    def test_agent_docs_and_a_standalone_claude_md_are_not_checked(self):
        doc = {"path": ".agents/docs/a.md", "references": [{"kind": "import", "target": "b.md"}]}
        claude = {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 10}
        status, text = self._run([dict(claude)], docs=[doc])
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("No instruction files to check", text)
        status, _ = self._run([{"path": "AGENTS.md", "imports": [], "references": []}, dict(claude)], docs=[doc])
        self.assertEqual(status, CheckStatus.PASS)

    def test_agents_md_symlinked_to_claude_md_is_checked(self):
        status, text = self._run([
            {"path": "AGENTS.md", "is_symlink": True, "symlink_target": "CLAUDE.md", "resolved_path": "CLAUDE.md",
             "imports": [], "references": [{"kind": "import", "target": "x.md", "path": "x.md", "exists": True}]},
            {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "is_symlink": False, "bytes": 100},
        ])
        self.assertEqual(status, CheckStatus.FAIL)

    def test_old_collector_data_skips(self):
        status, text = self._run([{"path": "AGENTS.md", "lines": 50, "bytes": 100}])
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("upgrade the ai collector", text)


class TestNoHtmlComments(unittest.TestCase):
    def setUp(self):
        self.main = load_policy("no_html_comments")

    def _run(self, files, docs=None):
        with env(LUNAR_VAR_forbid_html_comments="true"):
            return messages(self.main, ai_data(files, docs=docs))

    def test_off_by_default_even_without_data(self):
        data = ai_data([{"path": "AGENTS.md", "html_comments": {"count": 1, "line_numbers": [3]}}])
        for blob in (data, {}):
            for finished in (False, True):
                self.assertEqual(run(self.main, blob, finished), CheckStatus.SKIPPED)
        _, text = messages(self.main, data)
        self.assertIn('Set the `forbid_html_comments` input to "true"', text)

    def test_only_true_opts_in(self):
        for main, name in ((self.main, "forbid_html_comments"), (load_policy("no_imports"), "forbid_imports")):
            for value, expected in (("true", CheckStatus.FAIL), (" TRUE\n", CheckStatus.FAIL),
                                    ("True", CheckStatus.FAIL), ("false", CheckStatus.SKIPPED),
                                    ("yes", CheckStatus.SKIPPED), ("1", CheckStatus.SKIPPED),
                                    ("", CheckStatus.SKIPPED), ("on", CheckStatus.SKIPPED),
                                    ("truthy", CheckStatus.SKIPPED), ("\ttrue\r\n", CheckStatus.FAIL),
                                    ("\x0btrue", CheckStatus.SKIPPED), ("true\x0c", CheckStatus.SKIPPED),
                                    ("\u00a0true", CheckStatus.SKIPPED), ("true\u3000", CheckStatus.SKIPPED)):
                files = [{"path": "AGENTS.md", "html_comments": {"count": 1, "line_numbers": [3]},
                          "imports": [{"path": "a.md", "bytes": 1}],
                          "references": [{"kind": "import", "target": "a.md", "path": "a.md", "exists": True}]}]
                with self.subTest(check=name, value=value), env(**{f"LUNAR_VAR_{name}": value}):
                    self.assertEqual(run(main, ai_data(files), True), expected)

    def test_comments_fail_with_files_and_lines(self):
        status, text = self._run(
            [{"path": "AGENTS.md", "html_comments": {"count": 3, "line_numbers": [3, 9]}},
             {"path": "svc/AGENTS.md", "html_comments": {"count": 0, "line_numbers": []}}],
            docs=[{"path": ".agents/docs/a.md", "html_comments": {"count": 1, "line_numbers": [1]}}])
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("HTML comments in agent instructions: .agents/docs/a.md (1 comment; line 1), "
                      "AGENTS.md (3 comments; lines 3, 9).", text)
        self.assertNotIn("svc/AGENTS.md", text)

    def test_no_comments_pass(self):
        status, _ = self._run([{"path": "AGENTS.md", "html_comments": {"count": 0, "line_numbers": []}}])
        self.assertEqual(status, CheckStatus.PASS)

    def test_malformed_line_numbers_still_render(self):
        status, text = self._run([{"path": "AGENTS.md", "html_comments": {"count": 2, "line_numbers": "x"}}])
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("AGENTS.md (2 comments)", text)

    def test_old_collector_data_skips(self):
        status, text = self._run([{"path": "AGENTS.md", "references": [], "imports": [],
                                   "hidden_unicode": {"count": 0, "kinds": {}, "line_numbers": []}}])
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("The ai collector's data has no html_comments — upgrade the ai collector", text)


class TestPlansDirExists(unittest.TestCase):
    def test_plans_dir_absent_fails(self):
        data = {"ai": {"plans_dir": {"exists": False}}}
        self.assertEqual(run(load_policy("plans_dir_exists"), data, True), CheckStatus.FAIL)


class TestDefaultLimits(unittest.TestCase):
    """The byte limits that apply with no inputs set."""

    def setUp(self):
        for name in ("max_bytes", "max_total_bytes", "max_chain_bytes", "max_doc_bytes", "max_doc_lines"):
            self.assertNotIn(f"LUNAR_VAR_{name}", os.environ)

    def test_max_bytes_is_16_kib(self):
        main = load_policy("instruction_file_length")
        for size, expected in ((16384, CheckStatus.PASS), (16385, CheckStatus.FAIL)):
            with self.subTest(size=size):
                data = _instructions([{"path": "AGENTS.md", "lines": 50, "bytes": size}], total_bytes=size)
                status, text = messages(main, data)
                self.assertEqual(status, expected)
        self.assertIn("over the 16384-byte cap: AGENTS.md (16385 bytes)", text)

    def test_max_total_bytes_is_off(self):
        data = _instructions([{"path": "AGENTS.md", "lines": 50, "bytes": 16000},
                              {"path": "svc/AGENTS.md", "lines": 50, "bytes": 16000}], total_bytes=10 ** 6)
        self.assertEqual(run(load_policy("instruction_file_length"), data, True), CheckStatus.PASS)

    def test_max_chain_bytes_is_32_kib(self):
        main = load_policy("instruction_chain_length")
        for nested, expected in ((12768, CheckStatus.PASS), (12769, CheckStatus.FAIL)):
            with self.subTest(chain=20000 + nested):
                data = ai_data([{"path": "AGENTS.md", "bytes": 20000, "imports": []},
                                {"path": "svc/AGENTS.md", "bytes": nested, "imports": []}])
                status, text = messages(main, data)
                self.assertEqual(status, expected)
        self.assertIn("loads 32769 bytes of instructions (max 32768)", text)

    def test_max_doc_bytes_is_16_kib(self):
        main = load_policy("agent_docs_length")
        for size, expected in ((16384, CheckStatus.PASS), (16385, CheckStatus.FAIL)):
            with self.subTest(size=size):
                status, text = messages(main, _docs([{"path": ".agents/docs/a.md", "bytes": size, "lines": 10 ** 6}]))
                self.assertEqual(status, expected)
        self.assertIn(".agents/docs/a.md (16385 bytes)", text)


def manifest_defaults(text=None):
    """{input: default} from lunar-policy.yml's inputs:, each default a double-quoted string on its own line."""
    if text is None:
        text = (Path(__file__).parent / "lunar-policy.yml").read_text()
    defaults, current, inside = {}, None, False
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):
            inside = line == "inputs:"
            continue
        if not inside:
            continue
        key = re.fullmatch(r"  (\w+):\s*", line)
        if key:
            current = key.group(1)
            continue
        default = re.fullmatch(r'    default: "([^"]*)"\s*', line)
        if default:
            defaults[current] = default.group(1)
    return defaults


def code_defaults():
    """{input: fallback} from the policy scripts' byte_input, count_input, variable_or_default and opted_in calls."""
    policy_dir = Path(__file__).parent
    helpers = (policy_dir / "helpers.py").read_text()
    opt_in_default = re.search(r'def opted_in\(.*?variable_or_default\(name, "([^"]*)"\)', helpers, re.S).group(1)
    found = {}
    for path in sorted(policy_dir.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        source = path.read_text()
        for name, default in re.findall(r'(?:byte_input|count_input|variable_or_default)\(\s*"(\w+)",\s*"([^"]*)"\)',
                                        source):
            found.setdefault(name, set()).add(default)
        for name in re.findall(r'opted_in\(\s*c,\s*"(\w+)"', source):
            found.setdefault(name, set()).add(opt_in_default)
    return found


class TestManifestDefaults(unittest.TestCase):
    def test_the_parser_reads_past_blank_lines(self):
        text = ('inputs:\n  a:\n    description: A\n    default: "1"\n\n  b:\n    description: |\n      B\n\n'
                '      more\n    default: "2"\nexample_component_json: |\n  x:\n    default: "3"\n')
        self.assertEqual(manifest_defaults(text), {"a": "1", "b": "2"})

    def test_every_input_default_matches_its_python_fallback(self):
        manifest, code = manifest_defaults(), code_defaults()
        self.assertIn("max_chain_bytes", manifest)
        self.assertEqual(sorted(manifest), sorted(code))
        for name, default in manifest.items():
            with self.subTest(input=name):
                self.assertEqual(code[name], {default})


class TestThirdReviewPolicyRegressions(unittest.TestCase):
    def test_chain_check_skips_when_off_even_without_ai_data(self):
        main = load_policy("instruction_chain_length")
        claude_only = {"ai": {"instructions": {"all": [{"path": "CLAUDE.md", "dir": ".", "bytes": 10}]}}}
        for data in ({}, claude_only):
            for finished in (False, True):
                with env(LUNAR_VAR_max_chain_bytes="0"):
                    self.assertEqual(run(main, data, finished), CheckStatus.SKIPPED)

    def test_unreadable_entries_are_not_counted_as_checked(self):
        entry = {"path": "AGENTS.md", "is_symlink": True, "symlink_target": "/outside/AGENTS.md",
                 "read_error": "outside-repo", "references": [],
                 "hidden_unicode": {"count": 0, "kinds": {}, "line_numbers": []}}
        for module in ("references_resolve", "no_hidden_unicode"):
            with self.subTest(check=module):
                self.assertEqual(run(load_policy(module), ai_data([dict(entry)]), True), CheckStatus.SKIPPED)

    def test_malformed_fields_are_not_counted_as_checked(self):
        for module, field in (("references_resolve", "references"), ("no_hidden_unicode", "hidden_unicode")):
            with self.subTest(check=module):
                data = ai_data([{"path": "AGENTS.md", field: None}])
                self.assertEqual(run(load_policy(module), data, True), CheckStatus.SKIPPED)

    CLAUDE_NOTE = ("Renaming is enough; keep no CLAUDE.md, since Claude Code v2.1.281 and later reads AGENTS.md "
                   "when no CLAUDE.md, .claude/CLAUDE.md or CLAUDE.local.md is in the working directory or above "
                   "it")

    def canonical_naming_message(self, data, canonical=None):
        variables = {"LUNAR_VAR_canonical_filename": canonical} if canonical else {}
        with env(**variables):
            status, text = messages(load_policy("canonical_naming"), data)
        self.assertEqual(status, CheckStatus.FAIL)
        return text

    def test_canonical_naming_messages_for_a_claude_md(self):
        """Full messages, so a reworded CLAUDE.md alias suggestion fails here."""
        root = {"ai": {"instructions": {"root": {"exists": True, "filename": "CLAUDE.md"}}}}
        listed = {"ai": {"instructions": {"root": {"exists": False},
                                          "all": [{"path": "svc/CLAUDE.md", "filename": "CLAUDE.md"}]}}}
        self.assertEqual(self.canonical_naming_message(root),
                         f"Root instruction file is CLAUDE.md — rename it to AGENTS.md. {self.CLAUDE_NOTE}")
        self.assertEqual(self.canonical_naming_message(listed),
                         f"Found CLAUDE.md but no AGENTS.md — rename it to AGENTS.md. {self.CLAUDE_NOTE}")
        other = "Claude Code reads CLAUDE.md and AGENTS.md files, not INSTRUCTIONS.md"
        self.assertEqual(self.canonical_naming_message(root, "INSTRUCTIONS.md"),
                         f"Root instruction file is CLAUDE.md — rename it to INSTRUCTIONS.md. {other}")
        self.assertEqual(self.canonical_naming_message(listed, "INSTRUCTIONS.md"),
                         f"Found CLAUDE.md but no INSTRUCTIONS.md — rename it to INSTRUCTIONS.md. {other}")

    def canonical_naming_error(self, data, value):
        with env(LUNAR_VAR_canonical_filename=value), self.assertRaises(ValueError) as caught:
            run(load_policy("canonical_naming"), data, True)
        return str(caught.exception)

    def test_canonical_naming_rejects_a_claude_file_name(self):
        data = {"ai": {"instructions": {"root": {"exists": True, "filename": "CLAUDE.md"}}}}
        for value in ("CLAUDE.md", "claude.md", "CLAUDE.local.md", " Claude.MD ", "\tCLAUDE.md\n"):
            with self.subTest(value=value):
                self.assertEqual(self.canonical_naming_error(data, value),
                                 f"Policy misconfiguration: canonical_filename is {value.strip()!r}, a Claude Code "
                                 "file the claude policy's claude-md check fails. Use AGENTS.md or another "
                                 "vendor-neutral name.")
        # Without instruction data the misconfiguration is still reported first.
        self.canonical_naming_error({}, "CLAUDE.md")
        for value in ("AGENTS.md", "INSTRUCTIONS.md", "MYCLAUDE.md", "CLAUDE.md.bak"):
            with self.subTest(value=value), env(LUNAR_VAR_canonical_filename=value):
                self.assertEqual(run(load_policy("canonical_naming"), data, True), CheckStatus.FAIL)

    def test_canonical_naming_requires_a_bare_file_name(self):
        """The collector reports the root file by name only, so a path or empty name can never match."""
        data = {"ai": {"instructions": {"root": {"exists": True, "filename": "AGENTS.md"}}}}
        for value in ("docs/AGENTS.md", "./AGENTS.md", ".claude/CLAUDE.md", "./CLAUDE.md", "docs/CLAUDE.md",
                      "/CLAUDE.md", "CLAUDE.md/", ".claude\\CLAUDE.md", "", "   ", ".", " .. "):
            with self.subTest(value=value):
                self.assertEqual(self.canonical_naming_error(data, value),
                                 f"Policy misconfiguration: canonical_filename is {value.strip()!r}; give a bare "
                                 "file name such as AGENTS.md, since the ai collector reports the root instruction "
                                 "file by name only.")
        self.canonical_naming_error({}, "docs/AGENTS.md")

    def test_canonical_naming_strips_the_configured_name(self):
        root = {"ai": {"instructions": {"root": {"exists": True, "filename": "CLAUDE.md"}}}}
        self.assertEqual(self.canonical_naming_message(root, " AGENTS.md "),
                         f"Root instruction file is CLAUDE.md — rename it to AGENTS.md. {self.CLAUDE_NOTE}")
        agents = {"ai": {"instructions": {"root": {"exists": True, "filename": "AGENTS.md"}}}}
        with env(LUNAR_VAR_canonical_filename="AGENTS.md "):
            self.assertEqual(run(load_policy("canonical_naming"), agents, True), CheckStatus.PASS)

    def test_boolean_hidden_unicode_count_is_ignored(self):
        data = ai_data([{"path": "AGENTS.md", "hidden_unicode": {"count": True, "kinds": {}}}])
        self.assertEqual(run(load_policy("no_hidden_unicode"), data, True), CheckStatus.PASS)


class TestByteInputs(unittest.TestCase):
    def parse(self, raw, name="max_bytes"):
        sys.path.insert(0, str(Path(__file__).parent))
        from helpers import byte_input
        with env(**{f"LUNAR_VAR_{name}": raw}):
            return byte_input(name, "32768")

    def assert_rejected(self, raw, expected, name="max_bytes"):
        """The error for `raw`: it holds `expected`, names the input, and stays short."""
        with self.subTest(raw=raw[:50], name=name):
            with self.assertRaises(ValueError) as caught:
                self.parse(raw, name)
            message = str(caught.exception)
            self.assertIn(expected, message)
            self.assertTrue(message.startswith(name), message[:80])
            self.assertLess(len(message), 300)
            return message

    def test_units(self):
        cases = {"16384": 16384, "0": 0, "016": 16, "0KiB": 0,
                 "16KiB": 16384, "2MiB": 2 * 1024 ** 2, "3GiB": 3 * 1024 ** 3, "4TiB": 4 * 1024 ** 4,
                 "5PiB": 5 * 1024 ** 5, "6EiB": 6 * 1024 ** 6,
                 "16Ki": 16384, "2Mi": 2 * 1024 ** 2, "3Gi": 3 * 1024 ** 3, "4Ti": 4 * 1024 ** 4,
                 "5Pi": 5 * 1024 ** 5, "6Ei": 6 * 1024 ** 6,
                 "16KB": 16000, "16kB": 16000, "2MB": 2 * 1000 ** 2, "3GB": 3 * 1000 ** 3, "4TB": 4 * 1000 ** 4,
                 "5PB": 5 * 1000 ** 5, "6EB": 6 * 1000 ** 6,
                 "16k": 16000, "2M": 2 * 1000 ** 2, "3G": 3 * 1000 ** 3, "4T": 4 * 1000 ** 4,
                 "5P": 5 * 1000 ** 5, "6E": 6 * 1000 ** 6}
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.parse(raw), expected)

    def test_ascii_space_tab_cr_and_lf_around_the_value_are_trimmed(self):
        for raw in (" 16KiB ", "\t16KiB", "16KiB\n", "16KiB\r\n", " \t16KiB\t\n\n", "\n16384\n"):
            with self.subTest(raw=raw):
                self.assertEqual(self.parse(raw), 16384)

    def test_other_whitespace_is_rejected(self):
        for raw in ("16KiB\x0b", "\x0c16", "16\x1c", "\x1d16KiB", "16\x85", "16\u00a0", "\u300016",
                    "16\u3000", "16\u2028", "16\u2003KiB", "16 KiB", "16\tKiB", "16\nKiB", "1 6"):
            self.assert_rejected(raw, "must be a whole number of bytes, optionally with a unit")

    def test_signs_are_rejected(self):
        for raw in ("-1", "+100", "-0", "+0", "-16KiB", "+16KiB", "-1Ki", "+1KB", "--1"):
            self.assert_rejected(raw, "must be a whole number of bytes, optionally with a unit")

    def test_bits_suggest_the_matching_units(self):
        for raw, units in {"16Kb": ("16KiB", "16KB"), "16kb": ("16KiB", "16KB"), "16kib": ("16KiB", "16KB"),
                           "16Kib": ("16KiB", "16KB"), "16KiBb": ("16KiB", "16KB"), "16Mb": ("16MiB", "16MB"),
                           "16mb": ("16MiB", "16MB"), "16Mib": ("16MiB", "16MB"), "16gb": ("16GiB", "16GB"),
                           "16Tb": ("16TiB", "16TB"), "1Pb": ("1PiB", "1PB"), "2Eib": ("2EiB", "2EB"),
                           "16b": ("16KiB", "16KB"), "16xb": ("16KiB", "16KB")}.items():
            message = self.assert_rejected(raw, "is in bytes, but a lowercase b means bits: use ")
            for unit in units:
                self.assertIn(unit, message)
            self.assertIn(repr(raw), message)
        message = self.assert_rejected("1.5Mb", "lowercase b means bits: use MiB (powers of 1024) or MB")
        self.assertIn("'1.5Mb'", message)

    def test_bare_k_is_ambiguous(self):
        for raw in ("16K", "1K", "0K"):
            message = self.assert_rejected(raw, "K is ambiguous. Use Ki or KiB for 1024 bytes, or k or KB for "
                                                "1000 bytes")
            self.assertIn(repr(raw), message)

    def test_other_invalid_values(self):
        for raw in ("16ki", "16KIB", "16kiB", "16mB", "16m", "16B", "16iB", "16KiBB", "16Z", "16ZiB", "KiB", "",
                    "1.5Ki", "1.5KiB", "16.0", "32_768", "1_6Ki", "1,024", "0x10", "16KiB16", "\u0661\u0666",
                    "\uff11\uff16", "\u0661\u0666KiB", "16\u00b2", "1e3", "1E3", "16\u200bKiB"):
            message = self.assert_rejected(raw, "must be a whole number of bytes, optionally with a unit, such as "
                                                "16KiB (16384) or 16KB (16000); 0 disables the limit")
            self.assertIn(repr(raw), message)

    def test_values_are_capped_at_the_largest_signed_64_bit_integer(self):
        from helpers import _shown
        self.assertEqual(self.parse(str(2 ** 63 - 1)), 2 ** 63 - 1)
        self.assertEqual(self.parse("000" + str(2 ** 63 - 1)), 2 ** 63 - 1)
        self.assertEqual(self.parse("7EiB"), 7 * 2 ** 60)
        self.assertEqual(self.parse("9EB"), 9 * 10 ** 18)
        for raw in (str(2 ** 63), "8EiB", "10EB", "8192PiB", "9" * 30, "9" * 30 + "EiB", "9" * 5000,
                    "9" * 5000 + "KiB", "1" + "0" * 4400):
            message = self.assert_rejected(raw, f"must be a whole number of bytes no larger than {2 ** 63 - 1}")
            self.assertIn(f"(got {_shown(raw)})", message)
        self.assertIn("(got '99999999999999999999'... (5000 characters))", self.assert_rejected("9" * 5000, "no larger"))

    def test_messages_name_the_input_and_show_the_value_as_given(self):
        for name in ("max_doc_bytes", "max_chain_bytes"):
            for raw, expected in (("16Kb", "a lowercase b means bits"), ("16K", "K is ambiguous"),
                                  ("-1", "optionally with a unit"), ("8EiB", "no larger than")):
                message = self.assert_rejected(raw, expected, name)
                self.assertIn(f"(got {raw!r})", message)
        for raw in (" ", "\n", "\t\r\n", " -1\n"):
            self.assertIn(f"(got {raw!r})", self.assert_rejected(raw, "optionally with a unit"))

    def test_long_values_are_shortened_in_every_message(self):
        for raw in ("9" * 5000 + "Mb", "1" * 5000 + "kb", "0" * 5000 + "b", "1" * 5000 + "K", "x" * 5000,
                    "1" * 5000 + "KiB", "1" * 200 + "Gb"):
            message = self.assert_rejected(raw, "max_bytes")
            self.assertNotIn("9" * 50, message)
            self.assertNotIn("1" * 50, message)
        self.assertIn("such as 16MiB or 16MB", self.assert_rejected("9" * 5000 + "Mb", "means bits"))
        self.assertIn("such as 123456GiB or 123456GB", self.assert_rejected("123456gb", "means bits"))
        self.assertIn("such as 16GiB or 16GB", self.assert_rejected("1234567gb", "means bits"))


class TestCountInputs(unittest.TestCase):
    def parse(self, raw, name="max_lines"):
        sys.path.insert(0, str(Path(__file__).parent))
        from helpers import count_input
        with env(**{f"LUNAR_VAR_{name}": raw}):
            return count_input(name, "300")

    def test_whole_numbers(self):
        for raw, expected in {"300": 300, "0": 0, "0300": 300, " 300\n": 300, "\t12\r\n": 12,
                              str(2 ** 63 - 1): 2 ** 63 - 1}.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.parse(raw), expected)

    def test_anything_else_is_rejected(self):
        for raw in ("-1", "+5", "-0", "1_000", "1,000", "3e2", "30 0", "300\x0b", "\u3000300", "", " ",
                    "\u0661\u0662", "\uff13", "\u00b2", "300 lines", "1.5", "0x10", "16Ki"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as caught:
                    self.parse(raw, "max_doc_lines")
                message = str(caught.exception)
                self.assertTrue(message.startswith("max_doc_lines must be a whole number of lines with no sign"))
                self.assertIn(f"(got {raw!r})", message)

    def test_values_are_capped(self):
        for raw in (str(2 ** 63), "9" * 5000):
            with self.subTest(raw=raw[:30]):
                with self.assertRaises(ValueError) as caught:
                    self.parse(raw)
                self.assertIn(f"max_lines must be a whole number no larger than {2 ** 63 - 1}", str(caught.exception))
                self.assertLess(len(str(caught.exception)), 200)

    def test_line_inputs_drive_the_checks(self):
        data = _instructions([{"path": "AGENTS.md", "dir": ".", "lines": 50, "bytes": 2000}])
        for value, expected in (("49", CheckStatus.FAIL), ("050", CheckStatus.PASS), (" 50\n", CheckStatus.PASS)):
            with self.subTest(value=value), env(LUNAR_VAR_max_lines=value, LUNAR_VAR_min_lines="0"):
                self.assertEqual(run(load_policy("instruction_file_length"), data, True), expected)
        with env(LUNAR_VAR_max_lines="-1"):
            with self.assertRaises(ValueError):
                run(load_policy("instruction_file_length"), data, True)

    def test_unit_values_drive_the_checks(self):
        data = _instructions([{"path": "AGENTS.md", "dir": ".", "lines": 50, "bytes": 20000}])
        with env(LUNAR_VAR_max_bytes="16Ki"):
            self.assertEqual(run(load_policy("instruction_file_length"), data, True), CheckStatus.FAIL)
        with env(LUNAR_VAR_max_bytes="20Ki"):
            self.assertEqual(run(load_policy("instruction_file_length"), data, True), CheckStatus.PASS)
        with env(LUNAR_VAR_max_bytes="20KB"):
            self.assertEqual(run(load_policy("instruction_file_length"), data, True), CheckStatus.PASS)
        with env(LUNAR_VAR_max_bytes="19KiB"):
            self.assertEqual(run(load_policy("instruction_file_length"), data, True), CheckStatus.FAIL)



def ref(target, resolved, kind="link", path=None):
    """A references[] item as the ai collector writes it; `resolved` is None for a missing target."""
    path = path or posixpath.normpath(target.split("#", 1)[0])
    return {"target": target, "kind": kind, "path": path, "exists": resolved is not None, "resolved_path": resolved}


def doc(path, *refs, resolved=None, **extra):
    return {"path": path, "bytes": 10, "lines": 1, "is_symlink": False, "symlink_target": None,
            "resolved_path": resolved or path, "references": list(refs), **extra}


def agents(path, *refs, **extra):
    return {"path": path, "bytes": 10, "lines": 1, "is_symlink": False, "symlink_target": None,
            "resolved_path": path, "references": list(refs), "imports": [], **extra}


class TestAgentDocsLinked(unittest.TestCase):
    def setUp(self):
        self.main = load_policy("agent_docs_linked")

    def check(self, files, docs):
        return messages(self.main, ai_data(files, docs=docs))

    def assert_orphans(self, files, docs, orphans):
        status, text = self.check(files, docs)
        if not orphans:
            self.assertEqual(status, CheckStatus.PASS, text)
            return
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn(f"{len(orphans)} agent {'doc' if len(orphans) == 1 else 'docs'} no AGENTS.md links to", text)
        self.assertIn(": " + ", ".join(orphans) + ". ", text)
        self.assertIn("Link each from the AGENTS.md index, or delete it.", text)

    def test_pending_then_failing_without_data_and_skipping_without_docs(self):
        self.assertEqual(run(self.main, {}, False), CheckStatus.PENDING)
        self.assertEqual(run(self.main, {}, True), CheckStatus.FAIL)
        self.assertEqual(run(self.main, ai_data([agents("AGENTS.md")]), True), CheckStatus.SKIPPED)
        self.assertEqual(run(self.main, ai_data([agents("AGENTS.md")], docs=[]), True), CheckStatus.SKIPPED)
        missing = dict(doc(".agents/docs/a.md"), read_error="missing", resolved_path=None)
        self.assertEqual(run(self.main, ai_data([agents("AGENTS.md")], docs=[missing]), True), CheckStatus.SKIPPED)
        # Docs but no instruction-files data: pending, then failing.
        docs_only = {"ai": {"agent_docs": {"files": [doc(".agents/docs/a.md")]}}}
        self.assertEqual(run(self.main, docs_only, False), CheckStatus.PENDING)
        self.assertEqual(run(self.main, docs_only, True), CheckStatus.FAIL)

    def test_old_data_skips_with_the_upgrade_message(self):
        old_ref = {"target": ".agents/docs/a.md", "kind": "link", "path": ".agents/docs/a.md", "exists": True}
        old_doc = {"path": ".agents/docs/a.md", "bytes": 10, "lines": 1, "references": []}
        for files, docs in (([agents("AGENTS.md", old_ref)], [doc(".agents/docs/a.md")]),
                            ([agents("AGENTS.md")], [doc(".agents/docs/a.md", old_ref)]),
                            ([agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"))], [old_doc])):
            status, text = self.check(files, docs)
            self.assertEqual(status, CheckStatus.SKIPPED)
            self.assertIn("upgrade the ai collector", text)
        # Data from before the ai collector recorded references at all.
        very_old = {"path": "AGENTS.md", "bytes": 10, "lines": 1, "is_symlink": False, "symlink_target": None}
        status, text = self.check([very_old], [doc(".agents/docs/a.md")])
        self.assertEqual(status, CheckStatus.SKIPPED)
        self.assertIn("upgrade the ai collector", text)

    def test_a_claude_md_listed_by_both_collectors_is_not_old_data(self):
        # A custom md_find_command can make the ai collector list a CLAUDE.md the claude collector also records.
        files = [agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"))]
        claude = {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "lines": 1, "bytes": 5,
                  "is_symlink": False, "symlink_target": None}
        data = ai_data(files + [claude], docs=[doc(".agents/docs/a.md")])
        data["ai"]["instructions"]["directories"][0]["files"].append({"filename": "CLAUDE.md", "is_symlink": False})
        self.assertEqual(run(self.main, data, True), CheckStatus.PASS)

    def test_direct_links_and_imports(self):
        files = [agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"),
                        ref(".agents/docs/b.md", ".agents/docs/b.md", kind="import"))]
        docs = [doc(".agents/docs/a.md"), doc(".agents/docs/b.md"), doc(".agents/docs/c.md"),
                doc(".agents/docs/sub/d.md")]
        self.assert_orphans(files, docs, [".agents/docs/c.md", ".agents/docs/sub/d.md"])

    def test_chains_through_other_docs(self):
        files = [agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"))]
        docs = [doc(".agents/docs/a.md", ref("b.md", ".agents/docs/b.md", path=".agents/docs/b.md")),
                doc(".agents/docs/b.md", ref("sub/c.md", ".agents/docs/sub/c.md", path=".agents/docs/sub/c.md")),
                doc(".agents/docs/sub/c.md", ref("../d.md", ".agents/docs/d.md", path=".agents/docs/d.md")),
                doc(".agents/docs/d.md")]
        self.assert_orphans(files, docs, [])

    def test_cycles_terminate_and_a_cycle_alone_is_unreachable(self):
        cycle = [doc(".agents/docs/x.md", ref("y.md", ".agents/docs/y.md", path=".agents/docs/y.md")),
                 doc(".agents/docs/y.md", ref("x.md", ".agents/docs/x.md", path=".agents/docs/x.md")),
                 doc(".agents/docs/z.md", ref("z.md", ".agents/docs/z.md", path=".agents/docs/z.md"))]
        self.assert_orphans([agents("AGENTS.md")], cycle, [".agents/docs/x.md", ".agents/docs/y.md",
                                                           ".agents/docs/z.md"])
        files = [agents("AGENTS.md", ref(".agents/docs/y.md", ".agents/docs/y.md"))]
        self.assert_orphans(files, cycle, [".agents/docs/z.md"])

    def test_anchors_and_relative_paths(self):
        files = [agents("AGENTS.md", ref("./.agents/docs/a.md#setup", ".agents/docs/a.md"),
                        ref(".agents/docs/sub/../b.md", ".agents/docs/b.md"))]
        docs = [doc(".agents/docs/a.md", ref("./sub/c.md#top", ".agents/docs/sub/c.md", path=".agents/docs/sub/c.md")),
                doc(".agents/docs/b.md"),
                doc(".agents/docs/sub/c.md", ref("../d.md#x", ".agents/docs/d.md", path=".agents/docs/d.md")),
                doc(".agents/docs/d.md")]
        self.assert_orphans(files, docs, [])

    def test_case_must_match(self):
        # On a case-sensitive file system, Guide.md doesn't name guide.md: the collector finds no file.
        files = [agents("AGENTS.md", ref(".agents/docs/Guide.md", None))]
        self.assert_orphans(files, [doc(".agents/docs/guide.md")], [".agents/docs/guide.md"])
        # A resolved path that differs only in case is another file.
        files = [agents("AGENTS.md", ref(".agents/docs/Guide.md", ".agents/docs/Guide.md"))]
        self.assert_orphans(files, [doc(".agents/docs/guide.md")], [".agents/docs/guide.md"])

    def test_a_symlinked_docs_directory(self):
        # .agents/docs -> ../docs/agents: docs are found under .agents/docs and resolve under docs/agents.
        docs = [doc(".agents/docs/a.md", ref("b.md", "docs/agents/b.md", path=".agents/docs/b.md"),
                    resolved="docs/agents/a.md"),
                doc(".agents/docs/b.md", resolved="docs/agents/b.md"),
                doc(".agents/docs/c.md", resolved="docs/agents/c.md")]
        for target in ("docs/agents/a.md", ".agents/docs/a.md", "./docs/agents/../agents/a.md#x"):
            with self.subTest(target=target):
                files = [agents("AGENTS.md", ref(target, "docs/agents/a.md"))]
                self.assert_orphans(files, docs, [".agents/docs/c.md"])

    def test_a_symlinked_doc_counts_once(self):
        docs = [doc(".agents/docs/a.md"),
                dict(doc(".agents/docs/alias.md", resolved=".agents/docs/a.md"), is_symlink=True,
                     symlink_target="a.md"),
                doc(".agents/docs/b.md")]
        files = [agents("AGENTS.md", ref(".agents/docs/alias.md", ".agents/docs/a.md"))]
        self.assert_orphans(files, docs, [".agents/docs/b.md"])
        self.assert_orphans([agents("AGENTS.md")], docs, [".agents/docs/a.md", ".agents/docs/b.md"])

    def test_links_from_every_path_a_doc_is_found_at_count(self):
        # sub/alias.md -> ../a.md: the same "b.md" link resolves from each path the doc was found at.
        docs = [doc(".agents/docs/a.md", ref("b.md", ".agents/docs/b.md", path=".agents/docs/b.md")),
                dict(doc(".agents/docs/sub/alias.md", ref("b.md", ".agents/docs/sub/b.md",
                                                          path=".agents/docs/sub/b.md"),
                         resolved=".agents/docs/a.md"), is_symlink=True, symlink_target="../a.md"),
                doc(".agents/docs/b.md"), doc(".agents/docs/sub/b.md"), doc(".agents/docs/c.md")]
        files = [agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"))]
        self.assert_orphans(files, docs, [".agents/docs/c.md"])

    def test_an_agents_md_in_a_docs_directory_is_reached_itself(self):
        # .agents/docs/AGENTS.md is an instruction file: it needs no link, and what it links to is reached.
        files = [agents("AGENTS.md"), agents(".agents/docs/AGENTS.md", ref("a.md", ".agents/docs/a.md",
                                                                              path=".agents/docs/a.md"))]
        docs = [doc(".agents/docs/AGENTS.md", ref("a.md", ".agents/docs/a.md", path=".agents/docs/a.md")),
                doc(".agents/docs/a.md"), doc(".agents/docs/b.md")]
        self.assert_orphans(files, docs, [".agents/docs/b.md"])
        # A docs_dir of docs, holding docs/AGENTS.md.
        files = [agents("AGENTS.md"), agents("docs/AGENTS.md")]
        self.assert_orphans(files, [doc("docs/AGENTS.md"), doc("docs/guide.md")], ["docs/guide.md"])

    def test_a_doc_that_is_an_alias_of_an_agents_md_is_reached(self):
        # .agents/docs/index.md -> ../../AGENTS.md
        files = [agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"))]
        docs = [dict(doc(".agents/docs/index.md", ref(".agents/docs/a.md", None), resolved="AGENTS.md"),
                     is_symlink=True, symlink_target="../../AGENTS.md"),
                doc(".agents/docs/a.md")]
        self.assert_orphans(files, docs, [])

    def test_skips_without_an_agents_md(self):
        # Only a standalone CLAUDE.md, or only an AGENTS.md that couldn't be read.
        claude = {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 10, "lines": 1}
        broken = dict(agents("AGENTS.md"), read_error="missing", resolved_path=None)
        for files in ([claude], [broken], []):
            data = ai_data(files, docs=[doc(".agents/docs/a.md")], root={"exists": False})
            with self.subTest(files=[f["path"] for f in files]):
                status, text = messages(self.main, data)
                self.assertEqual(status, CheckStatus.SKIPPED)
                self.assertIn("The repository has no AGENTS.md to link agent docs from; canonical-naming", text)

    def test_a_link_to_a_directory_reaches_nothing_in_it(self):
        # Not even a README.md: an agent that opens a directory gets a listing.
        files = [agents("AGENTS.md", ref(".agents/docs/", ".agents/docs"))]
        self.assert_orphans(files, [doc(".agents/docs/README.md"), doc(".agents/docs/a.md")],
                            [".agents/docs/README.md", ".agents/docs/a.md"])

    def test_a_doc_linked_only_from_a_nested_agents_md(self):
        files = [agents("AGENTS.md"), agents("svc/AGENTS.md", ref("../.agents/docs/a.md", ".agents/docs/a.md"))]
        self.assert_orphans(files, [doc(".agents/docs/a.md"), doc(".agents/docs/b.md")], [".agents/docs/b.md"])

    def test_a_claude_md_aliased_to_agents_md(self):
        # AGENTS.md -> CLAUDE.md: the ai collector scans CLAUDE.md as well.
        claude = dict(agents("CLAUDE.md", ref(".agents/docs/a.md", ".agents/docs/a.md")), filename="CLAUDE.md")
        alias = dict(agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md")), is_symlink=True,
                     symlink_target="CLAUDE.md", resolved_path="CLAUDE.md")
        self.assert_orphans([alias, claude], [doc(".agents/docs/a.md")], [])

    def test_a_standalone_claude_md_is_not_an_index(self):
        # The claude collector's entries carry no references: only AGENTS.md links count.
        claude = {"path": "CLAUDE.md", "dir": ".", "filename": "CLAUDE.md", "bytes": 10, "lines": 1}
        self.assert_orphans([agents("AGENTS.md"), claude], [doc(".agents/docs/a.md")], [".agents/docs/a.md"])

    def test_a_doc_linked_only_from_an_unreachable_doc(self):
        files = [agents("AGENTS.md", ref(".agents/docs/a.md", ".agents/docs/a.md"))]
        docs = [doc(".agents/docs/a.md"),
                doc(".agents/docs/old.md", ref("new.md", ".agents/docs/new.md", path=".agents/docs/new.md")),
                doc(".agents/docs/new.md")]
        self.assert_orphans(files, docs, [".agents/docs/new.md", ".agents/docs/old.md"])

    def test_imported_files_count_as_reached(self):
        # imports[] lists the files @imports pull in, nested ones too.
        files = [agents("AGENTS.md", ref("shared.md", "shared.md", kind="import"),
                        imports=[{"path": "shared.md", "resolved_path": "shared.md", "bytes": 5},
                                 {"path": ".agents/docs/a.md", "resolved_path": ".agents/docs/a.md", "bytes": 5}])]
        self.assert_orphans(files, [doc(".agents/docs/a.md"), doc(".agents/docs/b.md")], [".agents/docs/b.md"])

    def test_broken_and_outside_links_reach_nothing(self):
        files = [agents("AGENTS.md", ref(".agents/docs/gone.md", None),
                        {"target": "../x.md", "kind": "link", "path": None, "resolved_path": None})]
        self.assert_orphans(files, [doc(".agents/docs/a.md")], [".agents/docs/a.md"])

    def test_many_orphans_are_counted_and_the_list_is_shortened(self):
        docs = [doc(f".agents/docs/{i:02}.md") for i in range(12)]
        status, text = self.check([agents("AGENTS.md")], docs)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("12 agent docs no AGENTS.md links to", text)
        self.assertIn(".agents/docs/04.md, +7 more.", text)

    def test_large_graphs_scale(self):
        def graph(count):
            return [doc(f".agents/docs/{i}.md", *(ref(f"{j}.md", f".agents/docs/{j}.md", path=f".agents/docs/{j}.md")
                                                   for j in range(i + 1, min(i + 30, count))))
                    for i in range(count)]

        files = [agents("AGENTS.md", ref(".agents/docs/0.md", ".agents/docs/0.md"))]
        self.assert_orphans(files, graph(3000), [])
        assert_scales(self, lambda docs: self.assert_orphans(files, docs, []), graph(375), graph(3000), 8)


if __name__ == "__main__":
    unittest.main()
