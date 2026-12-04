from lunar_policy import Check

from helpers import ai_collector_ran, name, name_list, opted_in, plural, scanned_files


def main(node=None):
    c = Check("no-imports", "AGENTS.md should not depend on @imports, which most agents read as plain text", node=node)
    with c:
        if not opted_in(c, "forbid_imports", "fail on @imports in AGENTS.md"):
            return c

        if not ai_collector_ran(c):
            return c

        files, skip = scanned_files(c, "imports", docs=False)
        if skip:
            c.skip(skip)
            return c

        found = []
        for entry in files:
            for ref in entry.get("references") or []:
                if isinstance(ref, dict) and ref.get("kind") == "import":
                    found.append((name(entry), ref.get("target", "")))

        c.assert_true(
            not found,
            f"{len(found)} @{plural(len(found), 'import')} in AGENTS.md: "
            f"{name_list(found, lambda item: f'{item[0]} → @{item[1]}')}. "
            f"Codex, Copilot and Zed read @path as plain text, so the imported files reach only Claude Code, "
            f"Gemini CLI and Amp. Inline what every agent needs, or link to the file and say when to read it.",
        )
    return c


if __name__ == "__main__":
    main()
