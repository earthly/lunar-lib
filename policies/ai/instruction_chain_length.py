import posixpath

from lunar_policy import Check

from helpers import (agent_docs_advice, agent_docs_folder, byte_input, ai_collector_ran, ai_instruction_files, by_path,
                     claude_kind, content_key, fold_claude, instruction_files, name, name_list, num)

CODEX = "Codex"
CLAUDE = "Claude Code"
CLAUDE_BOTH = "Claude Code with instructionFiles claude-md-and-agents-md"
# Among equal loads, the tool named first.
TOOLS = (CLAUDE, CODEX, CLAUDE_BOTH)


def _depth(directory):
    return 0 if directory == "." else directory.count("/") + 1


def _imports(entry):
    items = entry.get("imports")
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("path"), str)] if isinstance(items, list) else []


def _filename(entry):
    return entry.get("filename") or posixpath.basename(entry.get("path") or "")


def _home(directory):
    """The directory Claude Code loads a file in `directory` for: .claude/ files belong to the one above.

    .claude matches in any letter case, as the claude collector's names do.
    """
    parent, _, last = directory.rpartition("/")
    return (parent or ".") if last.lower() == ".claude" else directory


class _Files:
    """The instruction files, grouped the way each tool finds them."""

    def __init__(self, files):
        files = [f for f in sorted(files, key=name) if isinstance(f.get("dir"), str)]
        self.entries = by_path(files)
        # Codex reads AGENTS.md in each directory, as the path names it.
        self.agents = {}
        # Claude Code reads CLAUDE.md, .claude/CLAUDE.md and CLAUDE.local.md (in any letter case, as the claude
        # collector reports them), and AGENTS.md and .claude/AGENTS.md.
        self.claude = {}
        self.claude_agents = {}
        for f in files:
            if _filename(f) == "AGENTS.md":
                self.agents.setdefault(f["dir"], []).append(f)
                self.claude_agents.setdefault(_home(f["dir"]), []).append(f)
            elif claude_kind(f) and num(f, "bytes") > 0:
                # An empty or dangling Claude file is treated as absent, which errs toward failing.
                self.claude.setdefault(_home(f["dir"]), []).append(f)
        for group in self.claude.values():
            group.sort(key=lambda f: (claude_kind(f) == "CLAUDE.local.md", f["dir"] != _home(f["dir"]), name(f)))
        # The ai collector records imports; a CLAUDE.md symlinked to or from an AGENTS.md has the same ones.
        self.imports = {}
        for f in files:
            if _imports(f):
                self.imports.setdefault(self.key(f), _imports(f))
        self._held = set(self.agents) | set(self.claude) | set(self.claude_agents) | {"."}
        self.directories = sorted(self._held, key=lambda d: (_depth(d), d))
        self._above = {}

    def above(self, directory):
        """The directories at or above `directory` that hold files, root first."""
        if directory not in self._above:
            found, current = [], directory
            while True:
                if current in self._held:
                    found.append(current)
                if current == ".":
                    break
                current = posixpath.dirname(current) or "."
            self._above[directory] = found[::-1]
        return self._above[directory]

    def key(self, entry):
        return content_key(entry, self.entries)


def _codex(files, leaf):
    """Codex in `leaf`: the AGENTS.md of each directory from the root down, no @imports, a symlink read again."""
    chosen = [f for d in files.above(leaf) for f in files.agents.get(d, [])[:1]]
    return sum(num(f, "bytes") for f in chosen), chosen, []


def _claude_files(files, start, leaf, both):
    """The files Claude Code loads started in `start` and working in `leaf`, root first.

    At launch it reads the Claude files at or above `start`, or, when there
    are none, the AGENTS.md files there. Working below `start` it reads each
    directory's Claude files, and its AGENTS.md unless the session found Claude
    files at launch or the directory has Claude files of its own. With
    claude-md-and-agents-md it reads both kinds everywhere.
    """
    chosen = []
    launch = set(files.above(start))
    has_claude = any(files.claude.get(d) for d in launch)
    for d in files.above(leaf):
        claude = files.claude.get(d, [])
        agents = files.claude_agents.get(d, [])
        if both:
            chosen += claude + agents
        elif d in launch:
            chosen += claude if has_claude else agents
        else:
            chosen += claude + ([] if has_claude or claude else agents)
    return chosen


def _loaded(files, chosen):
    """(bytes, files read, [(imported file, bytes)]): each file and import counted once, by the file it resolves to."""
    counted = {}
    # A file first counted as another's import still has its own @imports expanded when it is chosen.
    expanded = set()
    read = []
    for entry in chosen:
        key = files.key(entry)
        if key in expanded:
            continue
        expanded.add(key)
        counted.setdefault(key, num(entry, "bytes"))
        read.append(entry)
        for item in files.imports.get(key, []):
            resolved = item.get("resolved_path")
            counted.setdefault(posixpath.normpath(resolved if isinstance(resolved, str) and resolved else item["path"]),
                               num(item, "bytes"))
    own = {files.key(entry) for entry in read}
    return sum(counted.values()), read, [(key, size) for key, size in counted.items() if key not in own]


def tool_loads(files):
    """{tool: (session start, working directory, bytes, names, [(imported file, bytes)])}: the most each tool loads.

    Codex in each directory, and Claude Code working in each directory, in
    its default mode (from each session start that changes what it loads)
    and with claude-md-and-agents-md.
    """
    files = _Files(files)
    best = {}

    def consider(tool, start, leaf, result):
        total, read, imported = result
        rank = (total, start == leaf)
        if tool not in best or rank > best[tool][0]:
            best[tool] = (rank, (start, leaf, total, [name(f) for f in read], imported))

    for leaf in files.directories:
        consider(CODEX, leaf, leaf, _codex(files, leaf))
        consider(CLAUDE_BOTH, leaf, leaf, _loaded(files, _claude_files(files, leaf, leaf, True)))
        # In default mode only two loads differ by session start: one found no Claude file at launch, so it
        # reads AGENTS.md where a directory has no Claude file; the other reads every Claude file and no AGENTS.md.
        first_claude = next((d for d in files.above(leaf) if files.claude.get(d)), None)
        if first_claude != ".":
            start = leaf if first_claude is None else "."
            consider(CLAUDE, start, leaf, _loaded(files, _claude_files(files, start, leaf, False)))
        if first_claude is not None:
            consider(CLAUDE, leaf, leaf, _loaded(files, _claude_files(files, leaf, leaf, False)))
    return {tool: result for tool, (_, result) in best.items()}


def _largest_chain(files):
    """The largest load of any tool: (tool, session start, working directory, bytes, names, imports)."""
    loads = tool_loads(files)
    tool = max(TOOLS, key=lambda t: (loads[t][2], -TOOLS.index(t)))
    return (tool, *loads[tool])


def _fold(files, chain):
    """What to do first about the Claude files in `chain`, which the claude policy's claude-md check fails."""
    entries = {}
    for f in files:
        entries.setdefault(name(f), f)
    claude = [entries[n] for n in chain if n in entries and claude_kind(entries[n])]
    if not claude:
        return ""
    fold = fold_claude(claude, by_path(files))
    return f"{fold[0].upper()}{fold[1:]}. "


def _where(directory):
    return "at the component root" if directory == "." else f"in {directory}/"


def main(node=None):
    c = Check(
        "instruction-chain-length",
        "What an agent loads in one directory should fit in a reasonable context budget",
        node=node,
    )
    with c:
        max_chain_bytes = byte_input("max_chain_bytes", "32768")
        if max_chain_bytes <= 0:
            c.skip("max_chain_bytes is 0")
            return c

        if not ai_collector_ran(c):
            return c

        files = instruction_files(c)
        if not files:
            c.skip("No instruction files to check")
            return c
        ai_files = ai_instruction_files(c)
        if ai_files and not any("imports" in f for f in ai_files):
            c.skip("The ai collector's data has no imports — upgrade the ai collector")
            return c

        tool, start, leaf, chain_bytes, chain, imports = _largest_chain(files)
        where = f"working {_where(leaf)}" if start == leaf else f"started {_where(start)} and working {_where(leaf)}"
        sizes = {}
        for f in files:
            sizes.setdefault(name(f), num(f, "bytes"))
        parts = [(n, f"{sizes.get(n, 0)} bytes", sizes.get(n, 0)) for n in chain]
        parts += [(path, f"{size} bytes, @imported", size) for path, size in imports]
        largest = sorted(parts, key=lambda part: part[2], reverse=True)
        sources = name_list(largest, lambda part: f"{part[0]} ({part[1]})") or "no files"
        advice = ""
        if chain_bytes > max_chain_bytes:
            docs = agent_docs_advice(agent_docs_folder(c), how=" instead of @-importing it" if imports else "")
            advice = _fold(files, chain) + docs[0].upper() + docs[1:]
        c.assert_less_or_equal(
            chain_bytes, max_chain_bytes,
            f"{tool} {where} loads {chain_bytes} bytes of instructions "
            f"(max {max_chain_bytes}) from {sources}. {advice}",
        )
    return c


if __name__ == "__main__":
    main()
