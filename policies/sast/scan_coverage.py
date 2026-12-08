"""Did the latest scan finish scanning the intended code?"""

from lunar_policy import Check

from scan_record import latest_scan


def describe(gap):
    where = f" at line {gap['line']}" if gap.get("line") else ""
    if gap.get("accepted"):
        reason = gap.get("accepted_reason") or "no reason given"
        return f"{gap.get('file')}: accepted exception ({gap.get('reason')}{where}: {reason})"
    return f"{gap.get('file')}: {gap.get('reason')}{where}"


def main(node=None):
    c = Check("scan-coverage", "SAST scan covered every in-scope file", node=node)
    with c:
        scan = latest_scan(c, "The latest scan attempt ({when}) failed: {error}")
        if scan is not None:
            coverage = scan.get("coverage") or {}
            if coverage.get("status") != "complete":
                seen = []
                # A rerun at one commit can repeat entries; list each gap once.
                for gap in coverage.get("gaps") or []:
                    line = describe(gap)
                    if line not in seen:
                        seen.append(line)
                        c.fail(line)
                if not seen:
                    c.fail(f"Coverage is {coverage.get('status') or 'not recorded'}.")
    return c


if __name__ == "__main__":
    main()
