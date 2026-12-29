"""Unit tests for the sast scan-coverage, scan-findings and executed checks."""

import os
import unittest
from unittest import mock

from lunar_policy import CheckStatus, Node

from executed import main as check_executed
from scan_coverage import main as check_coverage
from scan_findings import main as check_findings

SHA = "c42040ab4c979d0b9e6b25aef49cbac1b5488ea3"


def scan(status="completed", coverage="complete", gaps=None, error="", git_sha=SHA):
    record = {"status": status, "error": error, "git_sha": git_sha,
              "started_at": "2026-12-08T19:44:48Z", "finished_at": "2026-12-08T19:44:51Z"}
    if status == "completed":
        record["coverage"] = {"status": coverage, "gaps": gaps or []}
    return record


def sast(record=None, issues=None, counts=None):
    data = {"source": {"tool": "semgrep", "integration": "code"}}
    if record is not None:
        data["scan"] = record
    if record is not None and record["status"] == "completed":
        issues = issues or []
        if counts is None:
            counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
            for i in issues:
                counts[i["severity"]] += 1
            counts["total"] = len(issues)
        data["findings"] = counts
        data["issues"] = issues
    return {"lang": {"python": {}}, "sast": data}


def run(check, data, finished=True, sha=SHA, **inputs):
    env = {f"LUNAR_VAR_{k}": v for k, v in inputs.items()}
    if sha:
        env["LUNAR_COMPONENT_GIT_SHA"] = sha
    node = Node.from_component_json(data, {"workflows_finished": finished})
    with mock.patch.dict(os.environ, env, clear=False):
        return check(node)


def failures(check):
    return [r.failure_message for r in check._results if r.result == CheckStatus.FAIL]


def skipped(check):
    return any(r.result == CheckStatus.SKIPPED for r in check._results)


HIGH = {"severity": "high", "rule": "test.python.subprocess-shell-true", "file": "src/util.py", "line": 4}
MEDIUM = {"severity": "medium", "rule": "test.typescript.eval", "file": "src/app.ts", "line": 2}
PARTIAL = {"file": "scripts/notify.sh", "language": "bash", "reason": "partial_parse", "line": 3}
IGNORED = {"file": "hidden/job.py", "language": "python", "reason": "ignored_by_repo"}


class ScanCoverageTest(unittest.TestCase):
    def test_pending_while_collection_runs(self):
        c = run(check_coverage, {"lang": {"python": {}}}, finished=False, require_scan="true")
        self.assertEqual(c.status, CheckStatus.PENDING)

    def test_fail_when_no_scan_and_required(self):
        c = run(check_coverage, {"lang": {"python": {}}}, require_scan="true")
        self.assertEqual(failures(c), [f"No SAST scan is recorded for commit {SHA}."])

    def test_skip_when_no_scan_and_not_required(self):
        c = run(check_coverage, {"lang": {"python": {}}})
        self.assertTrue(skipped(c))

    def test_fail_when_the_record_is_for_another_commit(self):
        c = run(check_coverage, sast(scan(git_sha="0" * 40)))
        self.assertEqual(failures(c), [f"The scan on record is for commit {'0' * 40}, not {SHA}."])

    def test_fail_when_the_latest_attempt_failed(self):
        c = run(check_coverage, sast(scan(status="failed", error="ruleset sha256 mismatch")))
        self.assertEqual(failures(c),
                         ["The latest scan attempt (2026-12-08T19:44:51Z) failed: ruleset sha256 mismatch"])

    def test_fail_names_each_gap(self):
        c = run(check_coverage, sast(scan(coverage="incomplete", gaps=[IGNORED, PARTIAL])))
        self.assertEqual(failures(c), ["hidden/job.py: ignored_by_repo",
                                       "scripts/notify.sh: partial_parse at line 3"])

    def test_accepted_gaps_fail_as_exceptions(self):
        accepted = dict(PARTIAL, accepted=True, accepted_reason="bash parser limit")
        c = run(check_coverage, sast(scan(coverage="complete_with_exceptions", gaps=[accepted])))
        self.assertEqual(failures(c),
                         ["scripts/notify.sh: accepted exception (partial_parse at line 3: bash parser limit)"])

    def test_rerun_duplicates_are_listed_once(self):
        c = run(check_coverage, sast(scan(coverage="incomplete", gaps=[PARTIAL, PARTIAL])))
        self.assertEqual(len(failures(c)), 1)

    def test_pass_when_complete(self):
        self.assertEqual(run(check_coverage, sast(scan())).status, CheckStatus.PASS)

    def test_follows_the_latest_attempt_at_one_commit(self):
        # Completed, then a failed rerun, then a completed rerun: the hub keeps
        # only the newest run's record, so each bundle holds just that attempt.
        verdicts = [run(check_coverage, sast(record)).status
                    for record in (scan(), scan(status="failed", error="semgrep exited 7"), scan())]
        self.assertEqual(verdicts, [CheckStatus.PASS, CheckStatus.FAIL, CheckStatus.PASS])


class ScanFindingsTest(unittest.TestCase):
    def test_pending_while_collection_runs(self):
        c = run(check_findings, {"lang": {"python": {}}}, finished=False, require_scan="true")
        self.assertEqual(c.status, CheckStatus.PENDING)

    def test_no_result_when_the_latest_attempt_failed(self):
        c = run(check_findings, sast(scan(status="failed", error="time budget of 1200 s exceeded")))
        self.assertEqual(failures(c), ["No result: the latest scan attempt (2026-12-08T19:44:51Z) "
                                       "failed: time budget of 1200 s exceeded"])

    def test_fail_lists_each_finding_at_the_threshold(self):
        c = run(check_findings, sast(scan(), issues=[HIGH, MEDIUM]))
        self.assertEqual(failures(c), ["High: test.python.subprocess-shell-true at src/util.py:4"])

    def test_pass_below_the_threshold(self):
        self.assertEqual(run(check_findings, sast(scan(), issues=[MEDIUM])).status, CheckStatus.PASS)

    def test_lower_threshold(self):
        c = run(check_findings, sast(scan(), issues=[MEDIUM]), min_severity="medium")
        self.assertEqual(failures(c), ["Medium: test.typescript.eval at src/app.ts:2"])

    def test_counts_without_listed_issues_still_fail(self):
        counts = {"critical": 0, "high": 3, "medium": 0, "low": 0, "total": 3}
        c = run(check_findings, sast(scan(), issues=[], counts=counts))
        self.assertEqual(failures(c), ["Findings at or above high: 3 high"])

    def test_partial_scan_without_findings_is_not_verified_clean(self):
        # The two answers stay separate: no findings in what was scanned, but
        # coverage fails, so the commit doesn't read as verified clean.
        data = sast(scan(coverage="incomplete", gaps=[PARTIAL]), issues=[MEDIUM])
        self.assertEqual(run(check_findings, data).status, CheckStatus.PASS)
        self.assertEqual(run(check_coverage, data).status, CheckStatus.FAIL)

    def test_skip_when_no_scan_and_not_required(self):
        self.assertTrue(skipped(run(check_findings, {"lang": {"python": {}}})))

    def test_bad_threshold_is_an_error(self):
        # Like max-severity: a misconfiguration surfaces as an error, not a verdict.
        with self.assertRaises(ValueError):
            run(check_findings, sast(scan()), min_severity="severe")


class ExecutedTest(unittest.TestCase):
    def test_fail_when_the_latest_attempt_failed(self):
        c = run(check_executed, sast(scan(status="failed", error="semgrep exited 2")))
        self.assertEqual(failures(c), ["The latest SAST scan attempt failed: semgrep exited 2"])

    def test_unchanged_for_scanners_without_a_scan_record(self):
        data = {"lang": {"go": {}}, "sast": {"source": {"tool": "codeql", "integration": "ci"}}}
        self.assertEqual(run(check_executed, data).status, CheckStatus.PASS)

    def test_unchanged_while_collection_runs(self):
        data = {"lang": {"go": {}}, "sast": {"source": {"tool": "codeql", "integration": "ci"}}}
        self.assertEqual(run(check_executed, data, finished=False).status, CheckStatus.PASS)

    def test_completed_scan_passes(self):
        self.assertEqual(run(check_executed, sast(scan())).status, CheckStatus.PASS)


if __name__ == "__main__":
    unittest.main()
