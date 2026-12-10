"""Unit tests for the claude-md check.

Component JSON is built the way the claude collector writes it: it appends each
CLAUDE.md and CLAUDE.local.md to ai.instructions.all[], writes the main CLAUDE.md
to ai.native.claude.instruction_file and always writes the
ai.native.claude.instruction_files marker. The collector may be missing, and
during collection (workflows_finished=False) its data may not have landed yet.
"""

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path

from lunar_policy import CheckStatus, Node

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

STEPS = ("Matching CLAUDE.md, CLAUDE.local.md and .claude/ in any letter case, first find each symlink that points to "
         "or into a CLAUDE.md or CLAUDE.local.md in this component (the folder the paths in this message are relative "
         "to), directly, through other symlinks, or through a folder symlink in the path it points to. Look anywhere "
         "in the repository, since a link from outside this component would break too. Replace each symlink found "
         "that leads to a file with a copy of that file, and each one that leads to a folder with a relative symlink "
         "straight to that folder (delete the old link first); only then delete the rest, which lead to nothing. Then "
         "delete each CLAUDE.md or CLAUDE.local.md that is a symlink to an AGENTS.md in its folder or a folder above "
         "it in this component (for a file in .claude/ or a subfolder of it, the folder holding .claude/ instead; an "
         "AGENTS.md inside .claude/ doesn't count), and replace each other one that is a symlink with a copy of the "
         "file it leads to, or delete it if it doesn't lead to a file. Finally, move each file's instructions that "
         "the AGENTS.md shown lacks into it, and delete the file (if that AGENTS.md doesn't exist yet, just rename "
         "the file to it): ")


def load(filename):
    spec = importlib.util.spec_from_file_location(filename, HERE / f"{filename}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


def failures(main, data, finished=True):
    """Return (status, failure messages, one per failing result)."""
    node = Node.from_component_json(data, bundle_info={"workflows_finished": finished})
    with contextlib.redirect_stdout(io.StringIO()):
        check = main(node)
    results = getattr(check, "_results", [])
    return check.status, [r.failure_message or "" for r in results if r.result == CheckStatus.FAIL]


def run(main, data, finished=True):
    """Return (status, failure messages joined into one string)."""
    status, messages = failures(main, data, finished)
    return status, " | ".join(messages)


def claude(path="CLAUDE.md", symlink=None, **extra):
    d = path.rsplit("/", 1)[0] if "/" in path else "."
    return dict({"path": path, "dir": d, "filename": path.rsplit("/", 1)[-1], "lines": 1, "bytes": 10,
                 "is_symlink": symlink is not None, "symlink_target": symlink}, **extra)


AGENTS_ENTRY = {"path": "AGENTS.md", "dir": ".", "filename": "AGENTS.md", "lines": 3, "bytes": 30}


def repo(claude_files=(), collector=True, others=(AGENTS_ENTRY,)):
    """Component JSON with the given CLAUDE files and other collectors' entries (others)."""
    data = {"ai": {"instructions": {"all": list(others)}}}
    if collector:
        data["ai"]["instructions"]["all"] += list(claude_files)
        named = [f for f in claude_files if f["filename"] == "CLAUDE.md"]
        native = {"instruction_files": {"file_count": len(named), "local_file_count": len(claude_files) - len(named),
                                        "source": {"tool": "find", "integration": "code"}}}
        if named:
            main = next((f for f in named if f["path"] == "CLAUDE.md"), named[0])
            native["instruction_file"] = dict({k: v for k, v in main.items() if k not in ("dir", "filename")},
                                              exists=True)
        data["ai"]["native"] = {"claude": native}
    return data


class TestClaudeMd(unittest.TestCase):
    def setUp(self):
        self.main = load("claude_md")

    def test_no_claude_md_passes(self):
        self.assertEqual(run(self.main, repo([]))[0], CheckStatus.PASS)
        self.assertEqual(run(self.main, repo([], others=()))[0], CheckStatus.PASS)

    def test_every_kind_of_claude_md_fails(self):
        cases = {
            "standalone": claude(),
            "symlink to AGENTS.md": claude(symlink="AGENTS.md"),
            "@AGENTS.md import": claude(is_import_only=True),
            "empty": claude(lines=0, bytes=0),
            "dangling symlink": claude(symlink="missing.md", lines=0, bytes=0),
            "symlink loop": claude(symlink="CLAUDE.md", lines=0, bytes=0),
        }
        for name, entry in cases.items():
            with self.subTest(name):
                status, text = run(self.main, repo([entry]))
                self.assertEqual(status, CheckStatus.FAIL)
                self.assertIn("CLAUDE.md files are not allowed: CLAUDE.md.", text)

    def test_every_place_fails_and_names_the_agents_md_to_move_into(self):
        for path, agents in ((".claude/CLAUDE.md", "AGENTS.md"), ("svc/CLAUDE.md", "svc/AGENTS.md"),
                             ("svc/.claude/CLAUDE.md", "svc/AGENTS.md"), ("CLAUDE.local.md", "AGENTS.md"),
                             ("svc/CLAUDE.local.md", "svc/AGENTS.md"), (".claude/CLAUDE.local.md", "AGENTS.md"),
                             ("a/.claude/CLAUDE.local.md", "a/AGENTS.md")):
            with self.subTest(path=path):
                status, text = run(self.main, repo([claude(path)]))
                self.assertEqual(status, CheckStatus.FAIL)
                kind = "CLAUDE.local.md" if path.endswith("local.md") else "CLAUDE.md"
                self.assertIn(f"{kind} files are not allowed: {path}.", text)
                self.assertIn(f"just rename the file to it): {path} → {agents}.", text)

    def test_files_in_a_dot_claude_subfolder_go_to_the_agents_md_above_or_become_rules(self):
        # Claude Code reads .claude/rules/ files as rules; no other agent reads .claude/.
        for path, agents, rules in ((".claude/rules/CLAUDE.md", "AGENTS.md", ".claude/rules/"),
                                    (".claude/rules/CLAUDE.local.md", "AGENTS.md", ".claude/rules/"),
                                    ("a/.claude/sub/CLAUDE.md", "a/AGENTS.md", "a/.claude/rules/"),
                                    (".claude/.claude/CLAUDE.local.md", "AGENTS.md", ".claude/rules/"),
                                    ("A/.Claude/sub/claude.md", "A/AGENTS.md", "A/.Claude/rules/")):
            with self.subTest(path=path):
                status, text = run(self.main, repo([claude(path)]))
                self.assertEqual(status, CheckStatus.FAIL)
                self.assertIn(f"{path} → {agents}, or keep it as a Claude Code rule file under another name "
                              f"in {rules}.", text)

    def test_names_in_any_case_fail(self):
        # On a case-insensitive filesystem Claude Code reads claude.md in place of AGENTS.md.
        for path, agents in (("claude.md", "AGENTS.md"), ("a/Claude.md", "a/AGENTS.md"),
                             ("claude.local.md", "AGENTS.md"), (".Claude/CLAUDE.md", "AGENTS.md"),
                             ("a/.CLAUDE/claude.LOCAL.md", "a/AGENTS.md")):
            with self.subTest(path=path):
                status, text = run(self.main, repo([claude(path)]))
                self.assertEqual(status, CheckStatus.FAIL)
                kind = "CLAUDE.local.md" if path.lower().endswith("local.md") else "CLAUDE.md"
                self.assertIn(f"{kind} files are not allowed: {path}.", text)
                self.assertIn(f"just rename the file to it): {path} → {agents}.", text)
                self.assertIn(f"Names are matched in any letter case ({path}): Claude Code reads them on "
                              "case-insensitive filesystems", text)
        _, text = run(self.main, repo([claude()]))
        self.assertNotIn("Names are matched in any letter case", text)

    def test_message_says_the_file_is_not_allowed_without_claiming_it_hides_agents_md(self):
        _, text = run(self.main, repo([claude(symlink="missing.md", lines=0, bytes=0)]))
        self.assertIn("CLAUDE.md files are not allowed: CLAUDE.md. Agent instructions belong in AGENTS.md, "
                      "which every agent reads.", text)
        # The steps delete a dangling CLAUDE.md before the rename.
        self.assertIn(f"which every agent reads. {STEPS}CLAUDE.md → AGENTS.md.", text)
        self.assertNotIn("hide", text)

    def test_message_names_both_kinds_and_truncates(self):
        _, text = run(self.main, repo([claude(), claude("CLAUDE.local.md")]))
        self.assertIn("CLAUDE.md and CLAUDE.local.md files are not allowed: CLAUDE.local.md, CLAUDE.md.", text)
        _, text = run(self.main, repo([claude(f"s{i}/CLAUDE.md") for i in range(7)]))
        self.assertIn("s4/CLAUDE.md, +2 more.", text)
        self.assertIn("s4/CLAUDE.md → s4/AGENTS.md; +2 more.", text)

    def test_dot_claude_claude_local_md_fails(self):
        # Claude Code reads it once a session touches .claude/, or starts there.
        data = repo([claude(".claude/CLAUDE.local.md"), claude("svc/.claude/CLAUDE.local.md")])
        status, text = run(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("CLAUDE.local.md files are not allowed: .claude/CLAUDE.local.md, svc/.claude/CLAUDE.local.md.",
                      text)

    def test_duplicate_entries_count_once(self):
        _, text = run(self.main, repo([claude(), claude(is_import_only=True)]))
        self.assertIn("not allowed: CLAUDE.md. ", text)

    def test_entries_of_other_files_are_ignored(self):
        others = (AGENTS_ENTRY, {"path": "GEMINI.md", "filename": "GEMINI.md"}, "not an entry", None)
        self.assertEqual(run(self.main, repo([], others=others))[0], CheckStatus.PASS)

    def test_entry_without_a_path_is_named_by_its_filename(self):
        data = repo([])
        data["ai"]["instructions"]["all"].append({"filename": "claude.md", "lines": 1, "bytes": 3})
        status, text = run(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("CLAUDE.md files are not allowed: claude.md.", text)

    def test_a_file_that_is_not_instructions_can_be_renamed(self):
        _, text = run(self.main, repo([claude("docs/Claude.md")]))
        self.assertIn("Instead of the last step, a file that isn't agent instructions can be renamed to a name that "
                      "isn't CLAUDE.md or CLAUDE.local.md in any letter case (for example claude-notes.md).", text)
        _, text = run(self.main, repo([claude("CLAUDE.local.md")]))
        self.assertIn("isn't CLAUDE.md or CLAUDE.local.md in any letter case", text)


class TestClaudeMdCollectionStates(unittest.TestCase):
    def setUp(self):
        self.main = load("claude_md")

    def test_no_collector_data_pends_during_collection_and_fails_after(self):
        data = repo([], collector=False)
        self.assertEqual(run(self.main, data, finished=False)[0], CheckStatus.PENDING)
        status, text = run(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertIn("Can't confirm there is no CLAUDE.md: enable or upgrade the claude collector's "
                      "instruction-file sub-collector.", text)

    def test_marker_present_during_collection_decides(self):
        self.assertEqual(run(self.main, repo([claude()]), finished=False)[0], CheckStatus.FAIL)
        self.assertEqual(run(self.main, repo([]), finished=False)[0], CheckStatus.PASS)

    def test_collector_without_the_marker_reports_every_file_and_is_told_to_upgrade(self):
        # A claude collector that predates this check writes no marker, but appends every CLAUDE.md to all[].
        data = repo([claude("a/CLAUDE.md"), claude("b/CLAUDE.md"), claude(".claude/CLAUDE.md", symlink="../AGENTS.md")])
        del data["ai"]["native"]["claude"]["instruction_files"]
        status, messages = failures(self.main, data)
        self.assertEqual(status, CheckStatus.FAIL)
        self.assertEqual(len(messages), 1)
        text = messages[0]
        self.assertIn("CLAUDE.md files are not allowed: .claude/CLAUDE.md, a/CLAUDE.md, b/CLAUDE.md.", text)
        self.assertIn(f"{STEPS}.claude/CLAUDE.md → AGENTS.md; a/CLAUDE.md → a/AGENTS.md; "
                      "b/CLAUDE.md → b/AGENTS.md.", text)
        self.assertIn("The claude collector predates this check: upgrade it to also see CLAUDE.local.md files "
                      "and names in any letter case (such as claude.md).", text)
        self.assertEqual(run(self.main, data, finished=False)[0], CheckStatus.PENDING)

    def test_collector_without_the_marker_or_entries_names_its_main_file(self):
        for path, agents in (("CLAUDE.md", "AGENTS.md"), ("svc/CLAUDE.md", "svc/AGENTS.md")):
            with self.subTest(path=path):
                data = repo([claude(path)])
                del data["ai"]["native"]["claude"]["instruction_files"]
                data["ai"]["instructions"]["all"] = [AGENTS_ENTRY]
                data["ai"]["native"]["claude"]["instruction_file"]["path"] = path
                status, messages = failures(self.main, data)
                self.assertEqual(status, CheckStatus.FAIL)
                self.assertEqual(len(messages), 1)
                text = messages[0]
                self.assertIn(f"CLAUDE.md files are not allowed: {path}. Matching CLAUDE.md and .claude/ in any letter "
                              "case, first find each symlink that points to or into a CLAUDE.md in this component "
                              "(the folder the paths in this message are relative to), directly, through other "
                              "symlinks, or through a folder symlink in the path it points to. Look anywhere in the "
                              "repository, since a link from outside this component would break too. Replace each "
                              "symlink found that leads to a file with a copy of that file, and each one that leads "
                              "to a folder with a relative symlink straight to that folder (delete the old link "
                              "first); only then delete the rest, which lead to nothing. Then delete each CLAUDE.md "
                              "that is a symlink to an AGENTS.md in its folder or a folder above it in this component "
                              "(for a file in .claude/ or a subfolder of it, the folder holding .claude/ instead; an "
                              "AGENTS.md inside .claude/ doesn't count), and replace each other one that is a symlink "
                              "with a copy of the file it leads to, or delete it if it doesn't lead to a file. "
                              f"Finally, move the instructions of {path} that {agents} lacks into {agents}, and delete "
                              f"{path}. The claude collector predates this check: upgrade it to see every CLAUDE.md "
                              "and CLAUDE.local.md.", text)


if __name__ == "__main__":
    unittest.main()
