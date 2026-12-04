import posixpath

from lunar_policy import Check

from helpers import (agent_docs_advice, agent_docs_folder, agents_target, by_path, byte_input, claude_kind,
                     content_key, count_input, describe, fold_claude, name, num, over)


def _basename(entry):
    return posixpath.basename(name(entry))


def _sentence(text):
    return text[0].upper() + text[1:]


def measured(entries):
    """One entry per file to measure: every regular file, and a symlink only to a file none of them is.

    Only the ai collector records where a symlink finally resolves (resolved_path, spelled as on disk); a symlink
    without it is skipped.
    """
    table = by_path(entries)
    files = [f for f in entries if not f.get("is_symlink", False)]
    keys = {content_key(f, table) for f in files}
    extra = {}
    for f in sorted(entries, key=name):
        if f.get("is_symlink") and isinstance(f.get("resolved_path"), str) and f["resolved_path"]:
            extra.setdefault(content_key(f, table), f)
    return files + [f for key, f in extra.items() if key not in keys]


def advice(files, folder):
    """What to do about the files over a cap, per kind.

    A Claude file folds into an AGENTS.md as the claude policy's claude-md
    check describes, an AGENTS.md sheds reference material into the agent
    docs folder, and any other file links docs there.
    """
    claude = [f for f in files if claude_kind(f)]
    agents = [f for f in files if not claude_kind(f) and _basename(f) == "AGENTS.md"]
    others = [f for f in files if not claude_kind(f) and _basename(f) != "AGENTS.md"]
    out = []
    single = name(agents[0]) if len(agents) == 1 else None
    if claude:
        fold = _sentence(fold_claude(claude))
        targets = {agents_target(name(f)) for f in claude}
        grown = next(iter(targets)) if len(targets) == 1 else None
        if single and targets <= {single}:
            out.append(f"{fold}; then {agent_docs_advice(folder, single)}")
        elif agents:
            if targets <= {name(f) for f in agents}:
                subject = "each AGENTS.md file over the cap"
            else:
                later = f"{grown} (if it then grows too big)" if grown else "any AGENTS.md that then grows too big"
                subject = f"each of {single} and {later}" if single else f"each AGENTS.md file over the cap and {later}"
            out.append(f"{fold}. For {subject}, {agent_docs_advice(folder, 'that file', rules=True)}")
        else:
            how = agent_docs_advice(folder, grown) if grown else agent_docs_advice(folder, "that file", rules=True)
            out.append(f"{fold}; if {grown or 'an AGENTS.md'} grows too big, {how}")
    elif single:
        out.append(_sentence(agent_docs_advice(folder, single)))
    elif agents:
        out.append(f"For each AGENTS.md file over the cap, {agent_docs_advice(folder, 'that file', rules=True)}")
    if len(others) == 1:
        out.append(_sentence(agent_docs_advice(folder, name(others[0]))))
    elif others:
        kinds = " or ".join(sorted({_basename(f) for f in others}))
        out.append(f"For each {kinds} file over the cap, {agent_docs_advice(folder, 'that file')}")
    return " ".join(out)


def main(node=None):
    c = Check("instruction-file-length", "Instruction files should be within reasonable length bounds", node=node)
    with c:
        instructions = c.get_node(".ai.instructions")
        if not instructions.exists():
            c.fail(
                "No instruction file data found — ensure the ai collector is enabled. "
                "Exclude this policy if instruction files are not required for this component."
            )
            return c

        exists = instructions.get_value_or_default(".root.exists", False)
        if not exists:
            c.fail("No agent instruction file found at repository root")
            return c

        min_lines = count_input("min_lines", "10")
        max_lines = count_input("max_lines", "300")
        max_bytes = byte_input("max_bytes", "16384")
        max_total_bytes = byte_input("max_total_bytes", "0")

        root_lines = instructions.get_value_or_default(".root.lines", 0)

        if min_lines > 0:
            c.assert_greater_or_equal(
                root_lines, min_lines,
                f"Root instruction file has {root_lines} lines — too short to be useful. "
                f"Add project overview, build commands, and architecture notes."
            )

        # The caps below apply to every instruction file, not just the root one.
        # `total_bytes` only sums the AGENTS.md files the ai collector found, so a
        # CLAUDE.md the claude collector appended to all[] is invisible to it.
        all_files = instructions.get_value_or_default(".all", []) or []
        files = measured([f for f in all_files if isinstance(f, dict)])
        if not files:
            files = [{
                "filename": instructions.get_value_or_default(".root.filename", "AGENTS.md"),
                "lines": root_lines,
                "bytes": instructions.get_value_or_default(".root.bytes", 0),
            }]

        too_long = over(files, "lines", max_lines) if max_lines > 0 else []
        too_big = over(files, "bytes", max_bytes) if max_bytes > 0 else []
        total_bytes = instructions.get_value_or_default(".total_bytes", 0)
        folder = agent_docs_folder(c) if too_long or too_big or 0 < max_total_bytes < total_bytes else None

        if max_lines > 0:
            c.assert_less_or_equal(
                max((num(f, "lines") for f in files), default=0), max_lines,
                f"Instruction files over the {max_lines}-line cap: {describe(too_long, 'lines', 'lines')}. "
                f"Too long wastes context window budget. {advice(too_long, folder)}"
            )

        if max_bytes > 0:
            c.assert_less_or_equal(
                max((num(f, "bytes") for f in files), default=0), max_bytes,
                f"Instruction files over the {max_bytes}-byte cap: {describe(too_big, 'bytes', 'bytes')}. "
                f"{advice(too_big, folder)}"
            )

        if max_total_bytes > 0:
            c.assert_less_or_equal(
                total_bytes, max_total_bytes,
                f"Combined AGENTS.md files are {total_bytes} bytes (max {max_total_bytes}). "
                f"Move reference material into {folder} and link each doc from AGENTS.md, saying when to read it."
            )
    return c


if __name__ == "__main__":
    main()
