"""Unit tests for packed-entrypoints-exist.

The check reads the records the nodejs collector's npm-packed-entrypoints
sub-collector writes to `.lang.nodejs.packed_packages`, one per `npm pack` it
inspected in CI, and fails when an archive is missing a file its package.json
promises or could not be inspected. Records from every CI run of the commit
accumulate, so a re-run has to replace its own earlier attempt without hiding
another run's archive. With `require_packed_entrypoints`, a Node.js project that
CI inspected no archive for fails instead of skipping.
"""

import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "checks"))

from lunar_policy import CheckStatus, Node  # noqa: E402

from packed_entrypoints_exist import NO_EVIDENCE, check_packed_entrypoints_exist  # noqa: E402

VAR = "LUNAR_VAR_require_packed_entrypoints"
NOT_INSPECTED = "No packed npm package was inspected in CI"
NO_PROJECT = "No Node.js project detected and no packed npm package inspected in CI"
MISSING_IMPORT = {"field": "exports", "key": "./button", "condition": "import", "target": "./dist/button.mjs"}
BUTTON_MESSAGE = (
    "`@acme/ui/button` points to `./dist/button.mjs` for `import`, but that file is missing from the package "
    "(acme-ui-1.0.0.tgz, packed in CI / pack). Check the build output and the package's `files` list."
)


def record(missing=(), checked=2, unsupported=(), **fields):
    """A record as collectors/nodejs/npm-packed-entrypoints.sh writes it."""
    base = {
        "archive": "acme-ui-1.0.0.tgz",
        "source": {"tool": "npm", "integration": "ci"},
        "pipeline": "CI",
        "run_id": "100",
        "attempt": 1,
        "job": "pack",
        "step": 5,
        "digest": "sha256:9f2c5b1a7d3e4f60889ab0cc12de34f5678901234567890abcdef1234567890a",
        "name": "@acme/ui",
        "version": "1.0.0",
        "checked_target_count": checked,
        "missing_targets": list(missing),
        "unsupported_targets": list(unsupported),
    }
    base.update(fields)
    return base


def error_record(error, **fields):
    base = record(**fields)
    for key in ("name", "version", "checked_target_count", "missing_targets", "unsupported_targets"):
        del base[key]
    base["error"] = error
    return base


def run_check(records, require=None, finished=True, nodejs=None):
    if nodejs is None:
        nodejs = {} if records is None else {"packed_packages": records}
    node = Node.from_component_json({"lang": {"nodejs": nodejs}}, bundle_info={"workflows_finished": finished})
    with contextlib.redirect_stdout(io.StringIO()):
        return check_packed_entrypoints_exist(node=node, require=require)


def outcome(check):
    """Check.status reports a skip as PASS; a skip is a SKIPPED result."""
    if any(r.result == CheckStatus.SKIPPED for r in check._results):
        return CheckStatus.SKIPPED
    return check.status


def failures(check):
    return [r.failure_message for r in check._results if r.result == CheckStatus.FAIL]


def skip_reason(check):
    return next(r.failure_message for r in check._results if r.result == CheckStatus.SKIPPED)


class IsolatedVar(unittest.TestCase):
    def setUp(self):
        self._saved = os.environ.pop(VAR, None)

    def tearDown(self):
        os.environ.pop(VAR, None)
        if self._saved is not None:
            os.environ[VAR] = self._saved


class VerdictTest(IsolatedVar):
    def test_every_checked_file_present_passes(self):
        c = run_check([record()])
        self.assertEqual(outcome(c), CheckStatus.PASS)
        self.assertEqual(failures(c), [])

    def test_passes_with_entries_it_cannot_evaluate(self):
        unsupported = [{"field": "exports", "key": "./features/*", "reason": "subpath pattern"}]
        self.assertEqual(outcome(run_check([record(unsupported=unsupported)])), CheckStatus.PASS)

    def test_missing_export_fails_naming_the_import_and_the_run(self):
        c = run_check([record(missing=[MISSING_IMPORT])])
        self.assertEqual(outcome(c), CheckStatus.FAIL)
        self.assertEqual(failures(c), [BUTTON_MESSAGE])

    def test_each_missing_file_is_its_own_finding(self):
        missing = [
            {"field": "main", "target": "./dist/index.cjs"},
            {"field": "bin", "key": "acme-ui", "target": "./dist/cli.cjs"},
            {"field": "exports", "key": ".", "target": "./dist/index.mjs"},
            {"field": "exports", "key": "./button", "condition": "node.import", "target": "./dist/button.mjs"},
        ]
        found = failures(run_check([record(missing=missing, checked=6)]))
        self.assertEqual(
            [m.split(", but that file is missing")[0] for m in found],
            [
                "`main` of `@acme/ui` points to `./dist/index.cjs`",
                "The `acme-ui` command of `@acme/ui` points to `./dist/cli.cjs`",
                "`@acme/ui` points to `./dist/index.mjs`",
                "`@acme/ui/button` points to `./dist/button.mjs` for `node.import`",
            ],
        )

    def test_archive_that_could_not_be_inspected_fails_with_the_reason(self):
        c = run_check([error_record("tar could not read the archive: gzip: stdin: not in gzip format")])
        self.assertEqual(outcome(c), CheckStatus.FAIL)
        self.assertEqual(
            failures(c),
            [
                "The npm package could not be inspected (acme-ui-1.0.0.tgz, packed in CI / pack): "
                "tar could not read the archive: gzip: stdin: not in gzip format"
            ],
        )

    def test_failed_pack_that_left_no_archive_fails(self):
        no_archive = error_record("No .tgz archive in packed after npm pack.")
        del no_archive["archive"], no_archive["digest"]
        self.assertEqual(
            failures(run_check([no_archive])),
            ["The npm package could not be inspected (packed in CI / pack): No .tgz archive in packed after npm pack."],
        )

    def test_package_with_nothing_to_check_skips_and_says_why(self):
        c = run_check([record(checked=0)])
        self.assertEqual(outcome(c), CheckStatus.SKIPPED)
        self.assertEqual(skip_reason(c), "The packed package names no file in main, bin or exports that this check can verify.")

        unsupported = [{"field": "exports", "key": "./*", "reason": "subpath pattern"}]
        c = run_check([record(checked=0, unsupported=unsupported)])
        self.assertEqual(outcome(c), CheckStatus.SKIPPED)
        self.assertIn("Entries it can't evaluate yet are listed in unsupported_targets.", skip_reason(c))


class SeveralRecordsTest(IsolatedVar):
    def test_rerun_that_fixes_the_package_replaces_the_broken_attempt(self):
        records = [record(missing=[MISSING_IMPORT], attempt=1), record(attempt=2)]
        self.assertEqual(outcome(run_check(records)), CheckStatus.PASS)
        self.assertEqual(outcome(run_check(records[::-1])), CheckStatus.PASS)

    def test_rerun_that_breaks_the_package_replaces_the_good_attempt(self):
        records = [record(attempt=1), record(missing=[MISSING_IMPORT], attempt=2)]
        self.assertEqual(outcome(run_check(records)), CheckStatus.FAIL)
        self.assertEqual(outcome(run_check(records[::-1])), CheckStatus.FAIL)

    def test_broken_release_archive_fails_after_the_pull_request_archive_passed(self):
        # Same commit, two runs: both are attempt 1, so the attempt alone can't
        # tell them apart. The good pull request archive must not hide the release's.
        pr = record(pipeline="CI", run_id="100")
        release = record(missing=[MISSING_IMPORT], pipeline="Release", run_id="200", job="publish")
        for records in ([pr, release], [release, pr]):
            c = run_check(records)
            self.assertEqual(outcome(c), CheckStatus.FAIL)
            self.assertEqual(len(failures(c)), 1)
            self.assertIn("packed in Release / publish", failures(c)[0])

    def test_rerun_does_not_stand_in_for_another_job_or_step(self):
        broken = record(missing=[MISSING_IMPORT], attempt=1)
        for other in (record(attempt=2, job="pack-docs"), record(attempt=2, step=9), record(attempt=2, run_id="200")):
            with self.subTest(other=(other["run_id"], other["job"], other["step"])):
                self.assertEqual(outcome(run_check([broken, other])), CheckStatus.FAIL)

    def test_two_packages_packed_in_one_step_are_both_checked(self):
        ui = record()
        icons = record(missing=[{"field": "main", "target": "./index.js"}], name="@acme/icons", archive="acme-icons-1.0.0.tgz", checked=1)
        c = run_check([ui, icons])
        self.assertEqual(outcome(c), CheckStatus.FAIL)
        self.assertIn("`main` of `@acme/icons` points to `./index.js`", failures(c)[0])

    def test_workspace_pack_names_the_package_with_the_missing_file(self):
        # What the collector records for one `npm pack --workspaces` or `pnpm -r pack`.
        for tool in ("npm", "pnpm"):
            with self.subTest(tool=tool):
                source = {"tool": tool, "integration": "ci"}
                ui = record(source=source)
                icons = record(missing=[MISSING_IMPORT], name="@acme/icons", archive="acme-icons-1.0.0.tgz", source=source)
                c = run_check([ui, icons])
                self.assertEqual(outcome(c), CheckStatus.FAIL)
                self.assertEqual(failures(c), [BUTTON_MESSAGE.replace("@acme/ui", "@acme/icons").replace("acme-ui", "acme-icons")])

    def test_same_problem_in_identical_runs_is_reported_once(self):
        records = [record(missing=[MISSING_IMPORT], run_id="100"), record(missing=[MISSING_IMPORT], run_id="101")]
        self.assertEqual(failures(run_check(records)), [BUTTON_MESSAGE])

    def test_record_stored_twice_counts_once(self):
        # Lunar keeps every record it is sent, so the same pack can appear twice.
        self.assertEqual(failures(run_check([record(missing=[MISSING_IMPORT])] * 2)), [BUTTON_MESSAGE])
        self.assertEqual(outcome(run_check([record()] * 2)), CheckStatus.PASS)

    def test_new_run_does_not_clear_an_earlier_runs_failure(self):
        # Only a re-run of the failed run (a higher attempt) or a new commit clears it.
        records = [record(missing=[MISSING_IMPORT], run_id="100"), record(run_id="101")]
        self.assertEqual(outcome(run_check(records)), CheckStatus.FAIL)

    def test_package_with_nothing_to_check_does_not_hide_one_that_passes(self):
        self.assertEqual(outcome(run_check([record(checked=0), record(run_id="200")])), CheckStatus.PASS)


class NoRecordTest(IsolatedVar):
    PROJECT = {"project_exists": True, "package_json_exists": True}

    def test_skips_by_default(self):
        for nodejs in ({}, self.PROJECT, {"packed_packages": []}):
            with self.subTest(nodejs=nodejs):
                c = run_check(None, nodejs=nodejs)
                self.assertEqual(outcome(c), CheckStatus.SKIPPED)
                self.assertEqual(skip_reason(c), NOT_INSPECTED)

    def test_pending_while_ci_is_still_running(self):
        for require in ("false", "true"):
            with self.subTest(require=require):
                c = run_check(None, require=require, finished=False, nodejs=self.PROJECT)
                self.assertEqual(outcome(c), CheckStatus.PENDING)

    def test_required_fails_a_nodejs_project_once_ci_has_finished(self):
        for nodejs in (self.PROJECT, dict(self.PROJECT, packed_packages=[])):
            with self.subTest(nodejs=nodejs):
                c = run_check(None, require="true", nodejs=nodejs)
                self.assertEqual(outcome(c), CheckStatus.FAIL)
                self.assertEqual(failures(c), [NO_EVIDENCE])

    def test_required_skips_a_component_that_is_not_a_nodejs_project(self):
        for nodejs in ({}, {"project_exists": False}, {"npm": {"cicd": {"cmds": [{"cmd": "npm ci", "version": "10.2.4"}]}}}):
            with self.subTest(nodejs=nodejs):
                c = run_check(None, require="true", nodejs=nodejs)
                self.assertEqual(outcome(c), CheckStatus.SKIPPED)
                self.assertEqual(skip_reason(c), NO_PROJECT)

    def test_required_is_read_from_the_policy_input(self):
        os.environ[VAR] = "true"
        self.assertEqual(outcome(run_check(None, nodejs=self.PROJECT)), CheckStatus.FAIL)
        os.environ[VAR] = " True "
        self.assertEqual(outcome(run_check(None, nodejs=self.PROJECT)), CheckStatus.FAIL)

    def test_required_value_that_is_not_true_or_false_fails(self):
        c = run_check(None, require="yes", nodejs=self.PROJECT)
        self.assertEqual(outcome(c), CheckStatus.FAIL)
        self.assertEqual(failures(c), ['require_packed_entrypoints must be "true" or "false", got "yes"'])

    def test_required_does_not_change_the_verdict_on_recorded_archives(self):
        self.assertEqual(outcome(run_check([record()], require="true")), CheckStatus.PASS)
        self.assertEqual(outcome(run_check([record(missing=[MISSING_IMPORT])], require="true")), CheckStatus.FAIL)


if __name__ == "__main__":
    unittest.main()
