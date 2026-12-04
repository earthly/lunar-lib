"""Helpers for the claude-md check."""

import posixpath

AGENTS = "AGENTS.md"
CLAUDE = "CLAUDE.md"
CLAUDE_LOCAL = "CLAUDE.local.md"
MAX_NAMED = 5

# Always written by the claude collector's instruction-file sub-collector.
CLAUDE_MARKER = ".ai.native.claude.instruction_files"
# Written only when a CLAUDE.md exists; older collectors wrote nothing else.
CLAUDE_MAIN_FILE = ".ai.native.claude.instruction_file"

MISSING_CLAUDE = "enable or upgrade the claude collector's instruction-file sub-collector"


def names(items, sep=", "):
    items = list(items)
    shown = sep.join(items[:MAX_NAMED])
    if len(items) > MAX_NAMED:
        shown += f"{sep}+{len(items) - MAX_NAMED} more"
    return shown


def canonical_name(filename):
    """CLAUDE.md or CLAUDE.local.md for a file name in any letter case, else None. Claude Code
    reads claude.md on a case-insensitive filesystem."""
    if not isinstance(filename, str):
        return None
    return {CLAUDE.lower(): CLAUDE, CLAUDE_LOCAL.lower(): CLAUDE_LOCAL}.get(filename.lower())


def agents_target(claude_path):
    """(AGENTS.md path that takes over the file's instructions, the .claude/ directory when the
    file sits in a subfolder of one, else None). A file in .claude/, or in a subfolder of it,
    speaks for the directory that holds .claude/ (its name in any letter case)."""
    parts = (posixpath.dirname(claude_path) or ".").split("/")
    lowered = [p.lower() for p in parts]
    if ".claude" in lowered:
        i = lowered.index(".claude")
        owner, dot_claude = parts[:i], "/".join(parts[: i + 1]) if len(parts) > i + 1 else None
    else:
        owner, dot_claude = [p for p in parts if p != "."], None
    return posixpath.join(*owner, AGENTS) if owner else AGENTS, dot_claude


def claude_entries(c):
    """CLAUDE.md and CLAUDE.local.md entries (names in any letter case), one per path."""
    entries = c.get_node(".ai.instructions.all").get_value_or_default(".", []) or []
    by_path = {}
    for e in entries:
        if not isinstance(e, dict) or canonical_name(e.get("filename")) is None:
            continue
        by_path.setdefault(e.get("path") or e["filename"], e)
    return [by_path[p] for p in sorted(by_path)]
