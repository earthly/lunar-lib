"""Reads `.sast.scan`, the record semgrep.auto writes for each attempt.

The hub keeps only a code collector's newest run at a commit, and `auto` writes
a record even when its attempt fails, so this record is the latest attempt.
"""

import os

from lunar_policy import variable_or_default


def latest_scan(c, failed_message):
    """The completed scan for the evaluated commit, or None once a result is set.

    Absent data stays PENDING while collection runs (Node.exists() raises then);
    afterwards it fails with require_scan and skips without it.
    """
    node = c.get_node(".sast.scan")
    if not node.exists():
        sha = os.environ.get("LUNAR_COMPONENT_GIT_SHA", "")
        if variable_or_default("require_scan", "false").lower() == "true":
            c.fail(f"No SAST scan is recorded for commit {sha or 'under evaluation'}.")
            return None
        # Only semgrep.auto writes .sast.scan, so without require_scan its
        # absence means this component doesn't use it.
        c.skip("No SAST scan record, and require_scan is off")
    scan = node.get_value() or {}
    sha = os.environ.get("LUNAR_COMPONENT_GIT_SHA", "")
    if sha and scan.get("git_sha") and scan["git_sha"] != sha:
        c.fail(f"The scan on record is for commit {scan['git_sha']}, not {sha}.")
        return None
    if scan.get("status") != "completed":
        when = scan.get("finished_at") or scan.get("started_at") or "an unknown time"
        c.fail(failed_message.format(when=when, error=scan.get("error") or "no error recorded"))
        return None
    return scan
