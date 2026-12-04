from lunar_policy import Check

from helpers import (agent_doc_files, byte_input, count_input, describe, no_agent_docs, over, readable,
                     unique_content)

NO_DOCS_DATA = (
    "No ai collector data found — ensure the ai collector's agent-docs and instruction-files "
    "sub-collectors are enabled. Exclude this check if agent docs are not used."
)


def main(node=None):
    c = Check("agent-docs-length", "Agent docs should each fit in a reasonable context budget", node=node)
    with c:
        max_doc_bytes = byte_input("max_doc_bytes", "16384")
        max_doc_lines = count_input("max_doc_lines", "0")
        if max_doc_bytes <= 0 and max_doc_lines <= 0:
            c.skip("max_doc_bytes and max_doc_lines are both off")
            return c

        # agent-docs writes nothing without a docs directory, so the
        # instruction-files root is what shows the ai collector ran.
        if not c.get_node(".ai.agent_docs").exists():
            if c.get_node(".ai.instructions.root").exists():
                c.skip(no_agent_docs(c))
            else:
                c.fail(NO_DOCS_DATA)
            return c

        # A symlinked doc is measured at its target, once.
        files = [f for f in unique_content(agent_doc_files(c), "bytes") if readable(f)]
        if not files:
            c.skip("No agent docs to check")
            return c

        for key, limit, unit in (("bytes", max_doc_bytes, "byte"), ("lines", max_doc_lines, "line")):
            if limit <= 0:
                continue
            too_big = over(files, key, limit)
            c.assert_true(
                not too_big,
                f"Agent docs over the {limit}-{unit} cap: {describe(too_big, key, key)}. "
                f"Split each into smaller topic files and link them from AGENTS.md.",
            )
    return c


if __name__ == "__main__":
    main()
