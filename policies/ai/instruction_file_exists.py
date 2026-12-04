from lunar_policy import Check

from helpers import claude_kind

# Personal by convention, in any letter case: it doesn't stand in for a shared instruction file.
PERSONAL = "CLAUDE.local.md"


def _personal(entry):
    return claude_kind(entry) == PERSONAL


def main(node=None):
    c = Check("instruction-file-exists", "Agent instruction file should exist at repo root", node=node)
    with c:
        instructions = c.get_node(".ai.instructions")
        if not instructions.exists():
            c.fail(
                "No instruction file data found — ensure the ai collector is enabled. "
                "Exclude this policy if instruction files are not required for this component."
            )
            return c

        root_exists = instructions.get_value_or_default(".root.exists", False)
        all_files = instructions.get_value_or_default(".all", []) or []
        shared = [f for f in all_files if isinstance(f, dict) and not _personal(f)]

        if root_exists or shared:
            return c

        personal = " (a CLAUDE.local.md is personal and doesn't count)" if any(
            isinstance(f, dict) and _personal(f) for f in all_files) else ""
        c.fail(f"No agent instruction file found at repository root{personal}. Create an AGENTS.md there")
    return c


if __name__ == "__main__":
    main()
