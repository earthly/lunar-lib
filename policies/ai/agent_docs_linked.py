import posixpath

from lunar_policy import Check

from helpers import (ai_collector_ran, ai_instruction_files, agent_doc_files, content_key, instruction_files, name,
                     name_list, no_agent_docs, plural, readable, unique_content)

NO_DOCS_DATA = (
    "No ai collector data found — ensure the ai collector's agent-docs and instruction-files "
    "sub-collectors are enabled. Exclude this check if agent docs are not used."
)
NO_AGENTS_MD = ("The repository has no AGENTS.md to link agent docs from; "
                "canonical-naming and instruction-file-exists cover that")
UPGRADE = "The ai collector's data has no resolved link targets — upgrade the ai collector"


def _references(entry):
    refs = entry.get("references")
    return [r for r in refs if isinstance(r, dict)] if isinstance(refs, list) else []


def _targets(entry):
    """The files `entry` links to or @imports, by the path each finally resolves to."""
    items = _references(entry) + [i for i in entry.get("imports") or [] if isinstance(i, dict)]
    return {posixpath.normpath(i["resolved_path"]) for i in items if isinstance(i.get("resolved_path"), str)
            and i["resolved_path"]}


def unreachable(roots, docs):
    """The docs no chain of links or @imports from `roots` reaches, through other docs.

    A root is reached itself, so an AGENTS.md (or an alias of one) in a docs
    directory is no orphan.
    """
    by_key = {}
    for doc in docs:
        by_key.setdefault(content_key(doc), []).append(doc)
    reached = set()
    frontier = {content_key(root) for root in roots}.union(*(_targets(root) for root in roots))
    while frontier:
        key = frontier.pop()
        if key in reached:
            continue
        reached.add(key)
        for doc in by_key.get(key, []):
            frontier |= _targets(doc) - reached
    return [doc for doc in unique_content(docs, "references") if content_key(doc) not in reached]


def main(node=None):
    c = Check("agent-docs-linked", "Every agent doc should be reachable by links from AGENTS.md", node=node)
    with c:
        # agent-docs writes nothing without a docs directory, so the
        # instruction-files root is what shows the ai collector ran.
        if not c.get_node(".ai.agent_docs").exists():
            if c.get_node(".ai.instructions.root").exists():
                c.skip(no_agent_docs(c))
            else:
                c.fail(NO_DOCS_DATA)
            return c
        if not ai_collector_ran(c):
            return c

        docs = [f for f in agent_doc_files(c) if readable(f)]
        if not docs:
            c.skip("No agent docs to check")
            return c
        # The AGENTS.md files the ai collector scanned, and files symlinked to or from them.
        roots = [f for f in instruction_files(c) if isinstance(f.get("references"), list)]
        ai_files = ai_instruction_files(c)
        if any("resolved_path" not in doc for doc in docs) or any(
                "resolved_path" not in ref for f in roots + docs for ref in _references(f)) or (
                ai_files and not any(isinstance(f.get("references"), list) for f in ai_files)):
            c.skip(UPGRADE)
            return c
        if not any(readable(f) for f in roots):
            c.skip(NO_AGENTS_MD)
            return c

        orphans = sorted(unreachable(roots, docs), key=name)
        count = len(orphans)
        c.assert_true(
            not orphans,
            f"{count} agent {plural(count, 'doc')} no AGENTS.md links to, directly or through other docs: "
            f"{name_list(orphans, name)}. Agents find docs by following links from AGENTS.md, so they never "
            f"read these. Link each from the AGENTS.md index, or delete it.",
        )
    return c


if __name__ == "__main__":
    main()
