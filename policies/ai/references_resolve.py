from lunar_policy import Check

from helpers import ai_collector_ran, name, name_list, plural, scanned_files


def main(node=None):
    c = Check("references-resolve", "Links and @imports in agent instructions should point at files that exist", node=node)
    with c:
        if not ai_collector_ran(c):
            return c

        files, skip = scanned_files(c, "references")
        if skip:
            c.skip(skip)
            return c

        broken = []
        for entry in files:
            for ref in entry.get("references") or []:
                if isinstance(ref, dict) and ref.get("exists") is False:
                    broken.append((name(entry), ref.get("target", ""), ref.get("kind", "link")))

        c.assert_true(
            not broken,
            f"{len(broken)} broken {plural(len(broken), 'reference')} in agent instructions: "
            f"{name_list(broken, lambda b: f'{b[0]} → {b[1]}' + (' (@import)' if b[2] == 'import' else ''))}. "
            f"Agents follow these paths; fix or remove them.",
        )
    return c


if __name__ == "__main__":
    main()
