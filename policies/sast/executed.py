"""Verify SAST scanning was executed."""

from lunar_policy import Check


def main(node=None):
    c = Check("executed", "SAST scan must be executed", node=node)
    with c:
        if not c.get_node(".lang").exists():
            c.skip("No programming language detected in this component")

        c.assert_exists(
            ".sast",
            "No SAST scanning data found. Ensure a scanner (Semgrep, CodeQL, etc.) is configured.",
        )
        # semgrep.auto records a failed attempt instead of writing nothing; it
        # mustn't count as executed. Other scanners never write .sast.scan.
        scan = c.get_value_or_default(".sast.scan", None) or {}
        if scan.get("status") == "failed":
            c.fail(f"The latest SAST scan attempt failed: {scan.get('error') or 'no error recorded'}")
    return c


if __name__ == "__main__":
    main()
