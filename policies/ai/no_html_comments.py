from lunar_policy import Check

from helpers import ai_collector_ran, name, name_list, num, opted_in, plural, scanned_files


def _render(entry):
    comments = entry["html_comments"]
    count = num(comments, "count")
    numbers = comments.get("line_numbers")
    numbers = [str(n) for n in numbers] if isinstance(numbers, list) else []
    shown = f"{count} {plural(count, 'comment')}"
    if numbers:
        shown += f"; {plural(len(numbers), 'line')} {', '.join(numbers)}"
    return f"{name(entry)} ({shown})"


def main(node=None):
    c = Check("no-html-comments", "Agent instructions should not hide text in HTML comments", node=node)
    with c:
        if not opted_in(c, "forbid_html_comments", "fail on HTML comments in AGENTS.md files and agent docs"):
            return c

        if not ai_collector_ran(c):
            return c

        files, skip = scanned_files(c, "html_comments")
        if skip:
            c.skip(skip)
            return c

        flagged = [f for f in files if num(f["html_comments"], "count") > 0]
        c.assert_true(
            not flagged,
            f"HTML comments in agent instructions: {name_list(flagged, _render)}. GitHub's rendered view hides "
            f"them, but Codex and other agents read them verbatim, so they can carry instructions reviewers "
            f"never see. Remove them, or move maintainer notes somewhere agents don't read.",
        )
    return c


if __name__ == "__main__":
    main()
