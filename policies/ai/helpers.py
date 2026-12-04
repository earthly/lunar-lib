"""Helpers shared by the ai policy checks."""

import posixpath
import re

from lunar_policy import variable_or_default

MAX_NAMED = 5

_QUANTITY = re.compile(r"([0-9]+)([A-Za-z]*)")
_TRAILING_LETTERS = re.compile(r"[A-Za-z]+\Z")
_BINARY = ["Ki", "Mi", "Gi", "Ti", "Pi", "Ei"]
_DECIMAL = ["k", "M", "G", "T", "P", "E"]
_QUANTITY_UNITS = {
    **{s: 1024 ** (i + 1) for i, s in enumerate(_BINARY)},
    **{s + "B": 1024 ** (i + 1) for i, s in enumerate(_BINARY)},
    **{s: 1000 ** (i + 1) for i, s in enumerate(_DECIMAL)},
    **{s + "B": 1000 ** (i + 1) for i, s in enumerate(_DECIMAL)},
    "KB": 1000,
    "": 1,
}
# Trimmed around a byte input: YAML block scalars can leave a trailing newline.
_AROUND = " \t\r\n"
MAX_BYTE_INPUT = 2 ** 63 - 1

FIELD_TYPES = {"references": list, "hidden_unicode": dict, "html_comments": dict, "imports": list}

NO_AI_DATA = (
    "No AGENTS.md data found — ensure the ai collector's instruction-files collector is enabled. "
    "Exclude this policy if instruction files are not required for this component."
)


def ai_collector_ran(c):
    """Whether the ai collector reported; fails the check when it did not.

    Only the ai collector writes .ai.instructions.root. While collection is in
    progress .exists() raises NoDataError, so the check stays pending.
    """
    if c.get_node(".ai.instructions.root").exists():
        return True
    c.fail(NO_AI_DATA)
    return False


def no_agent_docs(c):
    """Why there is no agent docs data although the ai collector's instruction-files reported.

    An ai collector whose source tool is "find" (v1.27.0) has no agent-docs sub-collector.
    """
    if c.get_node(".ai.instructions").get_value_or_default(".source.tool", None) == "find":
        return "The ai collector's data has no agent docs — upgrade the ai collector, with agent-docs in its include:"
    return ("No agent docs directory (the ai collector's agent_docs_dirs input), or the ai collector ran without "
            "its agent-docs sub-collector: add agent-docs to its include:")


def file_entries(node):
    """Return the dict entries of a list node's value, or [] when absent."""
    value = node.get_value_or_default(".", []) or []
    return [f for f in value if isinstance(f, dict)] if isinstance(value, list) else []


def instruction_files(c):
    return file_entries(c.get_node(".ai.instructions.all"))


def agent_doc_files(c):
    docs = c.get_node(".ai.agent_docs")
    return file_entries(docs.get_node(".files")) if docs.exists() else []


def ai_instruction_files(c):
    """The all[] entries the ai collector wrote: those listed in .ai.instructions.directories."""
    listed = set()
    for group in file_entries(c.get_node(".ai.instructions.directories")):
        for item in group.get("files") or []:
            if isinstance(item, dict):
                listed.add((group.get("dir"), item.get("filename")))
    return [f for f in instruction_files(c) if (f.get("dir"), f.get("filename")) in listed]


def scanned_files(c, field, docs=True):
    """(entries to check, skip reason) for a field the ai collector scans.

    Covers AGENTS.md files (and files symlinked to or from them) plus, with
    `docs`, agent docs. Each distinct file counts once. The reason is None
    unless there is nothing to check.
    """
    doc_files = agent_doc_files(c) if docs else []
    files = unique_content(instruction_files(c) + doc_files, field)
    checked = [f for f in files if readable(f) and isinstance(f.get(field), FIELD_TYPES.get(field, object))]
    if checked:
        return checked, None
    if any(field not in f for f in ai_instruction_files(c) + doc_files):
        return [], f"The ai collector's data has no {field} — upgrade the ai collector"
    return [], "No instruction files or agent docs to check" if docs else "No instruction files to check"


def opted_in(c, name, what):
    """Whether the `name` input is "true" (any case, ASCII space, tab, CR and LF trimmed); skips the check when not."""
    if str(variable_or_default(name, "false")).strip(_AROUND).lower() == "true":
        return True
    c.skip(f'Not enabled. Set the `{name}` input to "true" to {what}.')
    return False


def agent_docs_folder(c):
    """The agent docs folder to name in advice: the first one the ai collector scanned, else its default."""
    docs = c.get_node(".ai.agent_docs")
    dirs = docs.get_value_or_default(".dirs", []) if docs.exists() else []
    first = dirs[0] if isinstance(dirs, list) and dirs else None
    if first is None:
        return ".agents/docs/"
    return "./" if first == "." else f"{first}/"


def agent_docs_advice(folder, file="AGENTS.md", how="", rules=None):
    """How to shrink `file`, as the rest of a sentence; `how` follows "link each doc from <file>".

    `rules` adds where rules for part of the repo go; by default only for an AGENTS.md.
    """
    text = f"move reference material into {folder} and link each doc from {file}{how}, saying when to read it."
    if rules is None:
        rules = posixpath.basename(file) == "AGENTS.md"
    if rules:
        text += " Rules for one part of the repo can go in an AGENTS.md in that part's directory."
    return text


# The claude policy's claude-md check fails these, in any letter case.
CLAUDE_FILES = {"claude.md": "CLAUDE.md", "claude.local.md": "CLAUDE.local.md"}


def claude_kind(entry):
    """CLAUDE.md or CLAUDE.local.md for a Claude file, whatever its letter case, else None."""
    return CLAUDE_FILES.get(posixpath.basename(name(entry)).lower())


def agents_target(path):
    """The AGENTS.md that takes over a Claude file's instructions: one under .claude/ speaks for the directory above it."""
    parts = (posixpath.dirname(path) or ".").split("/")
    lowered = [p.lower() for p in parts]
    owner = parts[:lowered.index(".claude")] if ".claude" in lowered else [p for p in parts if p != "."]
    return posixpath.join(*owner, "AGENTS.md") if owner else "AGENTS.md"


def _and(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def fold_claude(entries, table=None):
    """Where Claude files' instructions go, as a clause; the claude policy's claude-md check gives the steps.

    A Claude file that is the same file as its AGENTS.md is named as such, so it isn't read as content to merge.
    `table` (from by_path) lets a symlink be followed through other entries.
    """
    how = "as the claude policy's claude-md check describes"

    def same_as_agents(entry):
        target = agents_target(name(entry))
        held = (table or {}).get(target)
        return content_key(entry, table) == (content_key(held, table) if held else target)

    linked = [name(e) for e in entries if e.get("is_symlink") and same_as_agents(e)]
    if len(entries) == 1:
        entry, path = entries[0], name(entries[0])
        target = agents_target(path)
        if not linked:
            return f"fold {path} into {target} {how}"
        direct = posixpath.normpath(posixpath.join(entry.get("dir") or posixpath.dirname(path) or ".",
                                                   entry.get("symlink_target") or ""))
        what = f"a symlink to {target}" if direct == target else f"the same file as {target}"
        return f"handle {path} ({what}) {how}"
    if len(linked) == len(entries):
        return f"handle each Claude file, the same file as its AGENTS.md, {how}"
    text = f"fold each Claude file into its AGENTS.md {how}"
    if not linked:
        return text
    if len(linked) == 1:
        return text + f" ({linked[0]} is the same file as its AGENTS.md)"
    if len(linked) <= MAX_NAMED:
        return text + f" ({_and(linked)} are the same files as their AGENTS.md)"
    return text + f" ({len(linked)} of them are the same files as their AGENTS.md)"


def readable(entry):
    """Whether the collector read the file's content."""
    return "read_error" not in entry


def name(entry):
    return entry.get("path") or entry.get("filename") or "(unnamed)"


def name_list(items, render):
    shown = ", ".join(render(item) for item in items[:MAX_NAMED])
    if len(items) > MAX_NAMED:
        shown += f", +{len(items) - MAX_NAMED} more"
    return shown


def num(entry, key):
    value = entry.get(key, 0)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def over(files, key, limit):
    """Files whose `key` exceeds `limit`, largest first."""
    return sorted((f for f in files if num(f, key) > limit), key=lambda f: num(f, key), reverse=True)


def describe(files, key, unit):
    return name_list(files, lambda f: f"{name(f)} ({num(f, key)} {unit})")


def plural(count, word):
    return word if count == 1 else word + "s"


def by_path(entries):
    """Entries by normalized path, for following symlinks from one entry to another."""
    return {posixpath.normpath(e["path"]): e for e in entries if isinstance(e.get("path"), str) and e["path"]}


def content_key(entry, entries=None):
    """Entries with the same content share a key: the file they finally resolve to.

    The ai collector records it as resolved_path, for regular files too (one
    reached through a symlinked directory). For entries without it, a symlink
    is followed through `entries` (from by_path) as far as they go, stopping at
    a loop; any other entry is keyed by its path.
    """
    seen = set()
    while True:
        path = entry.get("path") or entry.get("filename") or ""
        resolved = entry.get("resolved_path")
        if isinstance(resolved, str) and resolved:
            return posixpath.normpath(resolved)
        target = entry.get("symlink_target")
        if not (entry.get("is_symlink") and isinstance(target, str) and target):
            return posixpath.normpath(path) if path else path
        base = entry.get("dir") or posixpath.dirname(path) or "."
        key = posixpath.normpath(posixpath.join(base, target))
        following = (entries or {}).get(key)
        if following is None or key in seen:
            return key
        seen.add(key)
        entry = following


def unique_content(files, field):
    """One entry per distinct file, preferring one that carries `field`, then a non-symlink, then the first by name.

    AGENTS.md -> CLAUDE.md and CLAUDE.md -> AGENTS.md each count once, whichever
    collector recorded the scanned fields.
    """
    def rank(entry):
        return (field in entry, not entry.get("is_symlink", False))

    chosen = {}
    entries = by_path(files)
    for entry in sorted(files, key=name):
        key = content_key(entry, entries)
        if key not in chosen or rank(entry) > rank(chosen[key]):
            chosen[key] = entry
    return list(chosen.values())


def _shown(value):
    return repr(value) if len(value) <= 40 else f"{value[:20]!r}... ({len(value)} characters)"


def _whole(digits):
    """The value of a run of ASCII digits, or None when it is over MAX_BYTE_INPUT."""
    digits = digits.lstrip("0") or "0"
    if len(digits) > len(str(MAX_BYTE_INPUT)) or int(digits) > MAX_BYTE_INPUT:
        return None
    return int(digits)


def count_input(name, default):
    """A count input (lines): a whole number, at most 2**63 - 1.

    ASCII digits only: a sign, a unit, and whitespace other than ASCII space,
    tab, CR and LF around the value are rejected.
    """
    value = str(variable_or_default(name, default))
    raw = value.strip(_AROUND)
    number = _whole(raw) if raw and raw.isascii() and raw.isdigit() else None
    if number is not None:
        return number
    if raw and raw.isascii() and raw.isdigit():
        raise ValueError(f"{name} must be a whole number no larger than {MAX_BYTE_INPUT} (got {_shown(value)})")
    raise ValueError(f"{name} must be a whole number of lines with no sign, such as 300; 0 disables the limit "
                     f"(got {_shown(value)})")


def byte_input(name, default):
    """A byte-count input: a whole number of bytes, optionally with a unit, at most 2**63 - 1.

    IEC units are powers of 1024 (16KiB = 16384) and SI units powers of 1000
    (16KB = 16000; kB is the same). Kubernetes-style Ki and k mean the same as
    KiB and KB. Units are case-sensitive; a lowercase b (bits), a bare K, a sign
    and whitespace other than ASCII space, tab, CR and LF around the value are
    rejected. Error messages show the value as given.
    """
    value = str(variable_or_default(name, default))
    raw = value.strip(_AROUND)
    match = _QUANTITY.fullmatch(raw)
    if match and match.group(2) in _QUANTITY_UNITS:
        number = _whole(match.group(1))
        if number is not None and number * _QUANTITY_UNITS[match.group(2)] <= MAX_BYTE_INPUT:
            return number * _QUANTITY_UNITS[match.group(2)]
        raise ValueError(f"{name} must be a whole number of bytes no larger than {MAX_BYTE_INPUT} "
                         f"(got {_shown(value)})")
    if raw.endswith("b"):
        letters = _TRAILING_LETTERS.search(raw)
        prefix = letters.group(0)[0].upper() if letters else "K"
        prefix = prefix if prefix in "KMGTPE" else "K"
        number = match.group(1) if match and len(match.group(1)) <= 6 else "16"
        raise ValueError(f"{name} is in bytes, but a lowercase b means bits: use {prefix}iB "
                         f"(powers of 1024) or {prefix}B (powers of 1000), such as {number}{prefix}iB or "
                         f"{number}{prefix}B (got {_shown(value)})")
    if match and match.group(2) == "K":
        raise ValueError(f"{name}: K is ambiguous. Use Ki or KiB for 1024 bytes, or k or KB for 1000 bytes "
                         f"(got {_shown(value)})")
    raise ValueError(f"{name} must be a whole number of bytes, optionally with a unit, such as 16KiB (16384) "
                     f"or 16KB (16000); 0 disables the limit (got {_shown(value)})")
