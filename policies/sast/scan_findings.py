"""Were there findings at or above the threshold in the files the scan analyzed?"""

from lunar_policy import Check, variable_or_default

from scan_record import latest_scan

SEVERITY_ORDER = ["critical", "high", "medium", "low"]


def main(node=None):
    c = Check("scan-findings", "No SAST findings at or above the threshold in the scanned files", node=node)
    with c:
        min_severity = variable_or_default("min_severity", "high").lower()
        if min_severity not in SEVERITY_ORDER:
            raise ValueError(
                f"Policy misconfiguration: 'min_severity' must be one of {SEVERITY_ORDER}, got '{min_severity}'"
            )
        scan = latest_scan(c, "No result: the latest scan attempt ({when}) failed: {error}")
        if scan is not None:
            judged = SEVERITY_ORDER[: SEVERITY_ORDER.index(min_severity) + 1]
            issues_node = c.get_node(".sast.issues")
            issues = issues_node.get_value() if issues_node.exists() else []
            listed = []
            for issue in issues or []:
                if issue.get("severity") in judged:
                    line = (f"{issue.get('severity').capitalize()}: {issue.get('rule')} "
                            f"at {issue.get('file')}:{issue.get('line')}")
                    if line not in listed:
                        listed.append(line)
                        c.fail(line)
            if not listed:
                counts_node = c.get_node(".sast.findings")
                counts = counts_node.get_value() if counts_node.exists() else {}
                over = {s: counts.get(s, 0) for s in judged if counts.get(s, 0)}
                if over:
                    c.fail("Findings at or above " + min_severity + ": "
                           + ", ".join(f"{n} {s}" for s, n in over.items()))
    return c


if __name__ == "__main__":
    main()
