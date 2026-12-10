import posixpath

from lunar_policy import Check

from helpers import (
    CLAUDE, CLAUDE_LOCAL, CLAUDE_MAIN_FILE, CLAUDE_MARKER, MISSING_CLAUDE, agents_target, canonical_name,
    claude_entries, names,
)


def _path(entry):
    return entry.get("path") or entry.get("filename") or CLAUDE


def _kind(entries):
    """"CLAUDE.md", "CLAUDE.local.md", or both, for the files a message names."""
    found = {canonical_name(e.get("filename")) for e in entries}
    return " and ".join(n for n in (CLAUDE, CLAUDE_LOCAL) if n in found) or CLAUDE


def _fix(path):
    target, dot_claude = agents_target(path)
    if dot_claude:
        return f"{path} → {target}, or keep it as a Claude Code rule file under another name in {dot_claude}/rules/"
    return f"{path} → {target}"


def _not_allowed(entries):
    paths = [_path(f) for f in entries]
    any_case = [p for p in paths if posixpath.basename(p) not in (CLAUDE, CLAUDE_LOCAL)
                or any(part != ".claude" and part.lower() == ".claude" for part in p.split("/"))]
    return (
        f"{_kind(entries)} files are not allowed: {names(paths)}. Agent instructions belong in AGENTS.md, which "
        "every agent reads. Matching CLAUDE.md, CLAUDE.local.md and .claude/ in any letter case, first find each "
        "symlink that points to or into a CLAUDE.md or CLAUDE.local.md in this component (the folder the paths "
        "in this message are relative to), directly, through other symlinks, or through a folder symlink in the "
        "path it points to. Look anywhere in the repository, since a link from outside this component would "
        "break too. Replace each symlink found that leads to a file with a copy of that file, and each one that "
        "leads to a folder with a relative symlink straight to that folder (delete the old link first); only "
        "then delete the rest, which lead to nothing. Then delete each CLAUDE.md or CLAUDE.local.md that is a "
        "symlink to an AGENTS.md in its folder or a folder above it in this component (for a file in .claude/ or "
        "a subfolder of it, the folder holding .claude/ instead; an AGENTS.md inside .claude/ doesn't count), "
        "and replace each other one that is a symlink with a copy of the file it leads to, or delete it if it "
        "doesn't lead to a file. Finally, move each file's instructions that the AGENTS.md shown lacks into it, "
        "and delete the file (if that AGENTS.md doesn't exist yet, just rename the file to it): "
        f"{names((_fix(p) for p in paths), sep='; ')}. Instead of the last step, a file that isn't agent "
        "instructions can be renamed to a name that isn't CLAUDE.md or CLAUDE.local.md in any letter case (for "
        "example claude-notes.md)."
        + (f" Names are matched in any letter case ({names(any_case)}): Claude Code reads them on "
           f"case-insensitive filesystems such as macOS's default." if any_case else "")
    )


def main(node=None):
    c = Check("claude-md", "Agent instructions should live in AGENTS.md, not CLAUDE.md", node=node)
    with c:
        if not c.get_node(CLAUDE_MARKER).exists():
            # No marker: a claude collector that predates this check (every CLAUDE.md named exactly so, no
            # CLAUDE.local.md), or none reported.
            claude_files = claude_entries(c)
            main_file = c.get_node(CLAUDE_MAIN_FILE)
            if claude_files:
                c.fail(f"{_not_allowed(claude_files)} The claude collector predates this check: upgrade it "
                       f"to also see CLAUDE.local.md files and names in any letter case (such as claude.md).")
            elif main_file.exists():
                path = main_file.get_value_or_default(".path", None) or CLAUDE
                target = agents_target(path)[0]
                c.fail(
                    f"CLAUDE.md files are not allowed: {path}. Matching CLAUDE.md and .claude/ in any letter case, "
                    "first find each symlink that points to or into a CLAUDE.md in this component (the folder the "
                    "paths in this message are relative to), directly, through other symlinks, or through a "
                    "folder symlink in the path it points to. Look anywhere in the repository, since a link from "
                    "outside this component would break too. Replace each symlink found that leads to a file with "
                    "a copy of that file, and each one that leads to a folder with a relative symlink straight to "
                    "that folder (delete the old link first); only then delete the rest, which lead to nothing. "
                    "Then delete each CLAUDE.md that is a symlink to an AGENTS.md in its folder or a folder above "
                    "it in this component (for a file in .claude/ or a subfolder of it, the folder holding "
                    ".claude/ instead; an AGENTS.md inside .claude/ doesn't count), and replace each other one "
                    "that is a symlink with a copy of the file it leads to, or delete it if it doesn't lead to a "
                    f"file. Finally, move the instructions of {path} that {target} lacks into {target}, and delete "
                    f"{path}. The claude collector predates this check: upgrade it to see every CLAUDE.md and "
                    "CLAUDE.local.md."
                )
            else:
                c.fail(f"Can't confirm there is no CLAUDE.md: {MISSING_CLAUDE}.")
            return c

        claude_files = claude_entries(c)
        if claude_files:
            c.fail(_not_allowed(claude_files))
    return c


if __name__ == "__main__":
    main()
