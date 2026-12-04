from lunar_policy import Check, variable_or_default

# The claude policy's claude-md check fails these files, so neither can be the canonical name.
from helpers import CLAUDE_FILES


def main(node=None):
    c = Check("canonical-naming", "Root instruction file should use canonical vendor-neutral name", node=node)
    with c:
        canonical = variable_or_default("canonical_filename", "AGENTS.md").strip()
        if canonical in ("", ".", "..") or "/" in canonical or "\\" in canonical:
            raise ValueError(
                f"Policy misconfiguration: canonical_filename is {canonical!r}; give a bare file name such as "
                "AGENTS.md, since the ai collector reports the root instruction file by name only."
            )
        if canonical.lower() in CLAUDE_FILES:
            raise ValueError(
                f"Policy misconfiguration: canonical_filename is {canonical!r}, a Claude Code file the claude "
                "policy's claude-md check fails. Use AGENTS.md or another vendor-neutral name."
            )
        instructions = c.get_node(".ai.instructions")
        if not instructions.exists():
            c.fail(
                "No instruction file data found — ensure the ai collector is enabled. "
                "Exclude this policy if instruction files are not required for this component."
            )
            return c

        claude_note = (
            "Renaming is enough; keep no CLAUDE.md, since Claude Code v2.1.281 and later reads AGENTS.md when "
            "no CLAUDE.md, .claude/CLAUDE.md or CLAUDE.local.md is in the working directory or above it"
        ) if canonical == "AGENTS.md" else f"Claude Code reads CLAUDE.md and AGENTS.md files, not {canonical}"

        root_exists = instructions.get_value_or_default(".root.exists", False)
        if root_exists:
            actual = instructions.get_value_or_default(".root.filename", "")
            if actual != canonical:
                if actual == "CLAUDE.md":
                    c.fail(f"Root instruction file is {actual} — rename it to {canonical}. {claude_note}")
                else:
                    c.fail(
                        f"Root instruction file is {actual} — rename to {canonical} "
                        f"(the vendor-neutral name most coding agents read)"
                    )
            return c

        # Root not found — check tool-specific files in all[]
        all_files = instructions.get_value_or_default(".all", [])
        if not all_files:
            c.fail("No agent instruction file found at repository root")
            return c

        # Tool-specific files exist but no canonical AGENTS.md
        names = [f.get("filename", "") for f in all_files if isinstance(f, dict)]
        if "CLAUDE.md" in names:
            c.fail(f"Found CLAUDE.md but no {canonical} — rename it to {canonical}. {claude_note}")
        else:
            found = ", ".join(names[:3]) or "tool-specific files"
            c.fail(
                f"Found {found} but no {canonical} — create {canonical} as the "
                f"vendor-neutral root instruction file"
            )
    return c


if __name__ == "__main__":
    main()
