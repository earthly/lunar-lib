from lunar_policy import Check

from helpers import ai_collector_ran, name, name_list, plural, scanned_files


def _render(entry):
    hidden = entry["hidden_unicode"]
    kinds = hidden.get("kinds")
    kinds = kinds if isinstance(kinds, dict) else {}
    shown = ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
    shown = shown or f"{hidden.get('count')} characters"
    numbers = hidden.get("line_numbers")
    numbers = [str(n) for n in numbers] if isinstance(numbers, list) else []
    if not numbers:
        return f"{name(entry)} ({shown})"
    return f"{name(entry)} ({shown}; {plural(len(numbers), 'line')} {', '.join(numbers)})"


def _count(entry):
    count = entry["hidden_unicode"].get("count")
    return count if isinstance(count, (int, float)) and not isinstance(count, bool) else 0


def main(node=None):
    c = Check("no-hidden-unicode", "Agent instructions should not contain invisible Unicode", node=node)
    with c:
        if not ai_collector_ran(c):
            return c

        files, skip = scanned_files(c, "hidden_unicode")
        if skip:
            c.skip(skip)
            return c

        flagged = [f for f in files if isinstance(f["hidden_unicode"], dict) and _count(f) > 0]
        c.assert_true(
            not flagged,
            f"Invisible Unicode in agent instructions: {name_list(flagged, _render)}. "
            f"Agents read these characters but reviewers can't see them, so they can carry hidden "
            f"instructions (kinds: tag characters, bidi controls, zero-width characters and joiners, "
            f"stray variation selectors, blank fillers, invisible format and line separator characters). Remove them.",
        )
    return c


if __name__ == "__main__":
    main()
