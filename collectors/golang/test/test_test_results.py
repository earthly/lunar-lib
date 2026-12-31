#!/usr/bin/env python3
"""Tests for the golang collector's test-results sub-collector.

The fixtures are the unedited output of `go test -json` (Go 1.27.5 and 1.19.13) and of
gotestsum 1.13.0 --jsonfile for a small module, so the expected counts come from reading
its tests. Each test saves a fixture the way a CI step would, keeps a stand-in for the
finished command alive the way the Lunar agent does, runs test-results.sh with `lunar`
stubbed, and reads back what it collected.
"""

import calendar
import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "test-results.sh")
FIXTURES = os.path.join(HERE, "fixtures")

GO_TEST = ["/usr/local/go/bin/go", "test", "-json", "./..."]
GOTESTSUM = ["/go/bin/gotestsum", "--jsonfile", "report.json", "--", "./..."]

# CI runners have GNU awk (RHEL), mawk (Debian, Ubuntu) or busybox (Alpine).
AWKS = [awk for awk in ("busybox", "gawk", "mawk") if shutil.which(awk)]

# The CI context the Lunar agent exports to a command hook on GitHub Actions.
CI_CONTEXT = {
    "LUNAR_CI_PIPELINE_NAME": "CI",
    "LUNAR_CI_PIPELINE_RUN_ID": "36909154652",
    "LUNAR_CI_PIPELINE_RUN_ATTEMPT": "2",
    "LUNAR_CI_JOB_NAME": "test",
    "LUNAR_CI_STEP_INDEX": "4",
}

TIME = re.compile(r'"Time":"([^"Z]+)Z"')


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def at(start, events, tz=timezone.utc):
    """Move the events so the first one happened at `start` (seconds since the epoch)."""

    def ns(stamp):
        seconds, _, fraction = stamp.partition(".")
        return calendar.timegm(time.strptime(seconds, "%Y-%m-%dT%H:%M:%S")) * 10**9 + int(fraction.ljust(9, "0"))

    first = TIME.search(events)
    if not first:
        return events
    shift = int(start * 10**9) - ns(first[1])

    def move(match):
        seconds, fraction = divmod(ns(match[1]) + shift, 10**9)
        local = datetime.fromtimestamp(seconds, tz)
        offset = "Z" if tz is timezone.utc else local.isoformat()[-6:]
        return f'"Time":"{local:%Y-%m-%dT%H:%M:%S}.{fraction:09d}{offset}"'

    return TIME.sub(move, events)


# All that `go test -json ./broken ./missing` prints before Go 1.24: a line for each package.
NOTHING_BUILT = "".join(fixture("go1.19/package-errors.json").splitlines(keepends=True)[:2])


class TestResults(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="go-test-results-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.work = os.path.join(self.tmp, "work")
        self.bin = os.path.join(self.tmp, "bin")
        self.capture = os.path.join(self.tmp, "collect.jsonl")
        self.report = os.path.join(self.work, "report.json")
        os.makedirs(self.work)
        os.makedirs(self.bin)
        self.executable(
            "lunar",
            """\
            #!/usr/bin/env python3
            import json, os, sys
            with open(os.environ["CAPTURE"], "a") as f:
                f.write(json.dumps(sys.argv[1:]) + "\\n")
            """,
        )

    def executable(self, name, text):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))
        os.chmod(path, 0o755)
        return path

    def spawn(self, argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def command(self, stdout=subprocess.DEVNULL):
        """A stand-in for the finished command: still there, with its stdout open. Returns its pid."""
        return self.spawn(["sleep", "60"], stdout=stdout).pid

    def redirected(self, output, mode="w"):
        """`command > report.json` (or >> with mode "a"). Returns the command's pid."""
        with open(self.report, mode, encoding="utf-8") as f:
            pid = self.command(f)
            f.write(at(time.time() + 1, output))
        return pid

    def teed(self, output, stdout=subprocess.DEVNULL, before=""):
        """`<before> command | tee report.json`, with tee's own stdout going to `stdout`."""
        read, write = os.pipe()
        self.spawn(["sh", "-c", f"{before} exec tee report.json"], cwd=self.work, stdin=read, stdout=stdout)
        os.close(read)
        pid = self.command(write)
        with open(write, "w", encoding="utf-8") as f:
            f.write(at(time.time() + 1, output))
        return pid

    def run_collector(self, pid, argv=GO_TEST, exit_code=0, ci=None, awk=AWKS[0], env=None, expect_exit=0):
        if os.path.exists(self.capture):
            os.remove(self.capture)
        self.executable("awk", '#!/bin/sh\nexec busybox awk "$@"\n' if awk == "busybox" else f'#!/bin/sh\nexec {awk} "$@"\n')
        full = {k: v for k, v in os.environ.items() if not k.startswith(("LUNAR_", "GOTESTSUM_"))}
        full.update(
            PATH=self.bin + os.pathsep + full["PATH"],
            TZ="UTC",
            CAPTURE=self.capture,
            LUNAR_CI_COMMAND=json.dumps(argv, separators=(",", ":")),
            LUNAR_CI_COMMAND_PID=str(pid),
        )
        if exit_code is not None:
            full["LUNAR_CI_COMMAND_EXIT_CODE"] = str(exit_code)
        full.update(CI_CONTEXT if ci is None else ci)
        full.update(env or {})
        proc = subprocess.run(["bash", SCRIPT], cwd=self.work, env=full, capture_output=True, text=True)
        self.assertEqual(proc.returncode, expect_exit, f"exit {proc.returncode}: {proc.stderr}")
        return proc

    def collected(self):
        """Map of collected path -> parsed JSON value."""
        if not os.path.exists(self.capture):
            return {}
        with open(self.capture) as f:
            (line,) = f
        argv = json.loads(line)
        self.assertEqual(argv[:2], ["collect", "-j"])
        return {path: json.loads(value) for path, value in zip(argv[2::2], argv[3::2])}

    def the_run(self):
        (run,) = self.collected()[".testing.runs"]
        return run

    def assert_counts(self, passed, failed=0, skipped=0, package_errors=0):
        run = self.the_run()
        got = tuple(run[k] for k in ("total", "passed", "failed", "skipped", "package_errors"))
        self.assertEqual(got, (passed + failed + skipped, passed, failed, skipped, package_errors))

    def assert_results(self, all_passing, passed, failed=0, skipped=0, package_errors=0, tool="go test", **run):
        """Check everything that was collected, for a unit-test command."""
        counts = {"total": passed + failed + skipped, "passed": passed, "failed": failed, "skipped": skipped}
        ci = {"pipeline": "CI", "run_id": "36909154652", "attempt": 2, "job": "test", "step": 4}
        self.assertEqual(
            self.collected(),
            {
                ".lang.go.tests.results": {
                    **counts,
                    "package_errors": package_errors,
                    "source": {"tool": tool, "integration": "ci"},
                },
                ".testing.results": counts,
                ".testing.all_passing": all_passing,
                ".testing.runs": [
                    {
                        **ci,
                        "tool": tool,
                        "suite": "unit",
                        "command": "go test -json ./...",
                        **run,
                        **counts,
                        "package_errors": package_errors,
                        "all_passing": all_passing,
                    }
                ],
            },
        )

    # Counting

    def test_counts(self):
        for name, exit_code, passed, failed, skipped, package_errors in [
            # Three packages: subtests two levels deep, a skipped test, a cached result, no
            # test files in one. One test prints a "fail" event.
            ("go1.27/pass.json", 0, 6, 0, 1, 0),
            # A failed test, a failed, a skipped and a passed subtest, and a test that fails
            # although its subtest passed. The parent of the failed subtest isn't a failure.
            ("go1.27/fail.json", 1, 4, 3, 1, 0),
            # Two packages that didn't build and one whose TestMain exits, next to a good one.
            ("go1.27/package-errors.json", 1, 2, 0, 0, 3),
            ("go1.19/package-errors.json", 1, 2, 0, 0, 3),
            # The third test never ran.
            ("go1.27/panic.json", 1, 2, 1, 0, 0),
            ("go1.19/panic.json", 1, 2, 1, 0, 0),
            # The test that was running when -timeout expired has no result of its own.
            ("go1.27/timeout.json", 1, 2, 1, 0, 0),
            # -count=2 with two tests that only fail the first time.
            ("go1.27/count.json", 1, 2, 2, 0, 0),
            # -bench: a test, an example, a fuzz seed and a benchmark.
            ("go1.27/benchmark.json", 0, 3, 0, 0, 0),
            # Quotes, backslashes, duplicates and slashes in subtest names.
            ("go1.27/names.json", 1, 15, 1, 0, 0),
            # Go before 1.20 has no result for a passing test that printed an unfinished line.
            ("go1.19/unfinished-line.json", 0, 2, 0, 0, 0),
        ]:
            pid = self.redirected(fixture(name))
            for awk in AWKS:
                with self.subTest(name, awk=awk):
                    self.run_collector(pid, exit_code=exit_code, awk=awk)
                    self.assert_results(exit_code == 0, passed, failed, skipped, package_errors, exit_code=exit_code)

    def test_no_package_built(self):
        self.run_collector(self.redirected(NOTHING_BUILT), exit_code=1)
        self.assert_results(False, 0, package_errors=2, exit_code=1)

    def test_gotestsum_reruns_count_once(self):
        # --rerun-fails appends every rerun to the same file. In rerun.json a test and a
        # subtest failed and then passed; in rerun-generated-name.json the subtest had
        # another name the second time.
        for name, passed in [
            ("go1.27/rerun.json", 6),
            ("go1.19/rerun.json", 6),
            ("go1.27/rerun-generated-name.json", 1),
        ]:
            for awk in AWKS:
                with self.subTest(name, awk=awk):
                    self.run_collector(self.redirected(fixture(name)), GOTESTSUM, awk=awk)
                    command = "gotestsum --jsonfile report.json -- ./..."
                    self.assert_results(True, passed, tool="gotestsum", command=command, exit_code=0)

    def test_failure_that_no_rerun_fixed(self):
        # The same output without its reruns, as when gotestsum gives up.
        first = fixture("go1.27/rerun.json").splitlines(keepends=True)
        end = next(i for i, line in enumerate(first) if '"Action":"fail"' in line and '"Test"' not in line)
        self.run_collector(self.redirected("".join(first[: end + 1])), GOTESTSUM, exit_code=1)
        self.assertEqual((self.the_run()["failed"], self.the_run()["all_passing"]), (2, False))

    def test_no_tests(self):
        for exit_code in (0, None):
            with self.subTest(exit_code=exit_code):
                proc = self.run_collector(self.redirected(fixture("go1.27/no-tests.json")), exit_code=exit_code)
                self.assertIn("No tests ran", proc.stderr)
                self.assertEqual(self.collected(), {})

    # Exit codes and incomplete output

    def test_exit_code_overrides_passing_tests(self):
        # The events show nothing wrong, but the command failed.
        self.run_collector(self.redirected(fixture("go1.27/pass.json")), exit_code=1)
        self.assert_results(False, 6, skipped=1, exit_code=1)

    def test_agent_without_exit_codes(self):
        self.run_collector(self.redirected(fixture("go1.27/pass.json")), exit_code=None)
        self.assert_results(True, 6, skipped=1)
        self.run_collector(self.redirected(fixture("go1.27/fail.json")), exit_code=None)
        self.assert_results(False, 4, 3, 1)
        self.run_collector(self.redirected(fixture("go1.19/package-errors.json")), exit_code="?")
        self.assert_results(False, 2, package_errors=3)

    def test_failed_before_any_test(self):
        # `go test -json -p=x > report.json` prints its error to stderr.
        self.run_collector(self.redirected(""), exit_code=2)
        self.assert_results(False, 0, exit_code=2)
        self.run_collector(self.redirected(""), exit_code=None)
        self.assertEqual(self.collected(), {})

    def test_killed_command_is_incomplete(self):
        self.run_collector(self.redirected(fixture("go1.27/killed.json")), exit_code=137)
        self.assert_results(False, 3, exit_code=137, incomplete=True)

    def test_truncated_output_never_passes(self):
        text = fixture("go1.27/pass.json")
        lines = text.splitlines(keepends=True)
        last_package = max(i for i, line in enumerate(lines) if '"Action":"start"' in line)
        cuts = ["".join(lines[:n]) for n in (1, 2, len(lines) // 2, last_package + 1, len(lines) - 1)]
        for output in [*cuts, text[:40], text[: len(text) // 2], text[:-10]]:
            with self.subTest(ends=output[-60:]):
                self.run_collector(self.redirected(output), exit_code=None)
                self.assertEqual(self.collected()[".testing.all_passing"], False)
                self.assertEqual(self.the_run()["incomplete"], True)

    # Finding the output

    def test_tee(self):
        self.run_collector(self.teed(fixture("go1.27/fail.json")), exit_code=1)
        self.assert_results(False, 4, 3, 1, exit_code=1)

    def test_tee_with_other_files_open(self):
        pid = self.teed(fixture("go1.27/fail.json"), before="exec 3> debug.log; echo starting >&3;")
        self.run_collector(pid, exit_code=1)
        self.assert_results(False, 4, 3, 1, exit_code=1)

    def too_much_for(self, pipe):
        """Output that fills tee's stdout, so that the end of it is still waiting in go's."""
        output = fixture("go1.27/fail.json")
        lines = output.splitlines(keepends=True)
        noise = next(line for line in lines if '"Action":"output"' in line)
        size = fcntl.fcntl(pipe, fcntl.F_GETPIPE_SZ) * 3 // 2
        return "".join(lines[:3] + [noise] * ((size - len(output)) // len(noise)) + lines[3:])

    def test_waits_for_tee_to_write_everything(self):
        # `go test -json | tee report.json | slow-formatter`
        read, write = os.pipe()
        pid = self.teed(self.too_much_for(write), stdout=write)
        os.close(write)

        def format_slowly():
            time.sleep(0.5)
            with open(read, "rb") as f:
                f.read()

        formatter = threading.Thread(target=format_slowly, daemon=True)
        formatter.start()
        self.run_collector(pid, exit_code=1)
        self.assert_results(False, 4, 3, 1, exit_code=1)

    def test_gives_up_on_a_stuck_tee(self):
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        pid = self.teed(self.too_much_for(write), stdout=write)
        os.close(write)
        proc = self.run_collector(pid, exit_code=1, expect_exit=1)
        self.assertIn("tee is still writing", proc.stderr)
        self.assertEqual(self.collected(), {})

    def test_output_that_was_not_saved(self):
        # The reader has a file open, but it isn't tee, so there's no telling what's in it.
        read, write = os.pipe()
        self.spawn(["sh", "-c", "exec 3> other.log; exec cat"], cwd=self.work, stdin=read, stdout=subprocess.DEVNULL)
        os.close(read)
        piped = self.command(write)
        os.close(write)
        for pid in (piped, self.command()):
            proc = self.run_collector(pid, exit_code=1)
            self.assertIn("wasn't saved with '> file' or '| tee file'", proc.stderr)
            self.assertEqual(self.collected(), {})

    def test_appended_reports_are_counted_separately(self):
        passes, fails = fixture("go1.27/pass.json"), fixture("go1.27/fail.json")
        for earlier, output, exit_code, counts in [
            (fails, passes, 0, (6, 0, 1)),
            (fixture("go1.19/package-errors.json"), fails, 1, (4, 3, 1)),
            # No times here, but it must be an earlier command's because this one passed.
            (NOTHING_BUILT, passes, 0, (6, 0, 1)),
        ]:
            with self.subTest(earlier=earlier[:80]):
                with open(self.report, "w") as f:
                    f.write(at(time.time() - 60, earlier))
                self.run_collector(self.redirected(output, mode="a"), exit_code=exit_code)
                self.assert_results(exit_code == 0, *counts, exit_code=exit_code)

    def test_clock_changed_during_the_run(self):
        # A package has results from before the command started and from after it, so the
        # clock is off and none of the output is an earlier command's.
        lines = fixture("go1.27/pass.json").splitlines(keepends=True)
        first_result = next(i for i, line in enumerate(lines) if '"Action":"pass"' in line)
        with open(self.report, "w") as f:
            f.write(at(time.time() - 60, "".join(lines[: first_result + 1])))
        self.run_collector(self.redirected("".join(lines[first_result + 1 :]), mode="a"))
        self.assert_results(True, 6, skipped=1, exit_code=0)

    def test_appended_reports_in_another_time_zone(self):
        eastern = timezone(timedelta(hours=-5))
        with open(self.report, "w") as f:
            f.write(at(time.time() - 60, fixture("go1.27/fail.json"), eastern))
            f.flush()
            pid = self.command(f)
            f.write(at(time.time() + 1, fixture("go1.27/pass.json"), eastern))
        self.run_collector(pid, env={"TZ": "EST5"})
        self.assert_results(True, 6, skipped=1, exit_code=0)

    def test_report_from_an_earlier_command(self):
        # gotestsum stopped on a bad flag and never opened the file.
        with open(self.report, "w") as f:
            f.write(at(time.time() - 60, fixture("go1.27/pass.json")))
        os.utime(self.report, (time.time() - 60,) * 2)
        proc = self.run_collector(self.command(), GOTESTSUM, exit_code=3)
        self.assertIn("is from an earlier command", proc.stderr)
        self.assert_counts(0)
        self.run_collector(self.command(), GOTESTSUM, exit_code=None)
        self.assertEqual(self.collected(), {})

    def test_gotestsum_jsonfile(self):
        pid = self.redirected(fixture("go1.27/pass.json"))
        for argv, env in [
            (["gotestsum", "--jsonfile", "report.json"], {}),
            (["gotestsum", "--jsonfile=report.json", "--", "./..."], {}),
            (["gotestsum", "./..."], {"GOTESTSUM_JSONFILE": "report.json"}),
            (["gotestsum", "--jsonfile", self.report], {"GOTESTSUM_JSONFILE": "other.json"}),
        ]:
            with self.subTest(argv=argv):
                self.run_collector(pid, argv, env=env)
                self.assert_counts(6, skipped=1)

    def test_gotestsum_without_a_report(self):
        proc = self.run_collector(self.command(), ["gotestsum", "./..."])
        self.assertIn("gotestsum ran without --jsonfile", proc.stderr)
        proc = self.run_collector(self.command(), GOTESTSUM)
        self.assertIn("gotestsum didn't write report.json", proc.stderr)
        self.assertEqual(self.collected(), {})

    def test_go_test_under_gotestsum_is_left_to_gotestsum(self):
        reader = self.executable("gotestsum", "#!/bin/sh\nwhile read -r line; do :; done\n")
        read, write = os.pipe()
        self.spawn([reader], stdin=read)
        os.close(read)
        pid = self.command(write)
        os.close(write)
        proc = self.run_collector(pid)
        self.assertEqual((proc.stderr, self.collected()), ("", {}))

    def test_only_go_test_json(self):
        pid = self.redirected(fixture("go1.27/pass.json"))
        for argv in (
            ["go", "test", "./..."],
            ["go", "test", "-json=false", "./..."],
            ["go", "test", "./...", "-args", "-json"],
            ["go", "list", "-json", "test"],
            ["go", "-C", "test", "list", "-json"],
            ["gotestsum", "tool", "slowest", "--jsonfile", "report.json"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_collector(pid, argv).stderr, "")
                self.assertEqual(self.collected(), {})
        for argv in (
            ["go", "test", "--json", "./..."],
            ["go", "test", "-json=true", "./..."],
            ["go", "-C", "api", "test", "-json"],
            ["go", "-C=api", "test", "-json"],
        ):
            with self.subTest(argv=argv):
                self.run_collector(pid, argv)
                self.assert_counts(6, skipped=1)

    def test_awk_failure_is_an_error(self):
        proc = self.run_collector(self.redirected(fixture("go1.27/fail.json")), awk="false", expect_exit=1)
        self.assertIn("Could not read the go test -json output", proc.stderr)
        self.assertEqual(self.collected(), {})

    # Describing the run

    def test_suite(self):
        pid = self.redirected(fixture("go1.27/pass.json"))
        for args, pattern, suite in [
            (["./..."], None, "unit"),
            (["-tags=integration", "./..."], None, "integration"),
            (["-tags", "Integration,linux", "./..."], None, "integration"),
            (["-run", "TestE2E", "./..."], None, "integration"),
            (["./test/acceptance/..."], None, "integration"),
            # A package that talks to other products, not integration tests.
            (["./integrations/..."], None, "unit"),
            # Neither what was left out, nor output paths, nor the tests' own arguments.
            (["-skip", "TestIntegration", "./..."], None, "unit"),
            (["-skip=TestIntegration", "./..."], None, "unit"),
            (["-coverprofile=/home/runner/e2e-app/cover.out", "./..."], None, "unit"),
            (["-coverprofile", "/home/runner/e2e-app/cover.out", "./..."], None, "unit"),
            (["./...", "-args", "-suite=integration"], None, "unit"),
            (["./smoke/..."], "smoke|contract", "integration"),
            (["-tags=integration", "./..."], "smoke|contract", "unit"),
            (["-tags=integration", "./..."], "", "unit"),
        ]:
            with self.subTest(args=args, pattern=pattern):
                env = {} if pattern is None else {"LUNAR_VAR_INTEGRATION_PATTERN": pattern}
                self.run_collector(pid, ["go", "test", "-json", *args], env=env)
                self.assertEqual(self.the_run()["suite"], suite)

    def test_command(self):
        pid = self.redirected(fixture("go1.27/pass.json"))
        packages = [f"example.com/shop/internal/package{i}" for i in range(200)]
        for argv, command in [
            (["/opt/go/bin/go", "test", "-json", "-run", r'^TestSay"hi"\d$', "./..."],
             r'go test -json -run ^TestSay"hi"\d$ ./...'),
            (["go", "test", "-json", "./...", "-args", "-db=staging"], "go test -json ./..."),
        ]:
            with self.subTest(argv=argv):
                self.run_collector(pid, argv)
                self.assertEqual(self.the_run()["command"], command)
        self.run_collector(pid, ["go", "test", "-json", *packages])
        command = self.the_run()["command"]
        self.assertLess(len(command), 1100)
        self.assertTrue(command.startswith(f"go test -json {packages[0]} ") and command.endswith(" ..."), command)

    def test_ci_context(self):
        pid = self.redirected(fixture("go1.27/pass.json"))
        fields = ("pipeline", "run_id", "attempt", "job", "step")
        for ci, want in [
            ({}, ("", "", 1, "", 0)),
            ({**CI_CONTEXT, "LUNAR_CI_PIPELINE_NAME": 'Go "CI" \\ nightly', "LUNAR_CI_JOB_NAME": "it\ttest"},
             ('Go "CI" \\ nightly', "36909154652", 2, "it test", 4)),
            # These two go into the JSON unquoted.
            ({"LUNAR_CI_PIPELINE_RUN_ATTEMPT": "2x", "LUNAR_CI_STEP_INDEX": "four"}, ("", "", 1, "", 0)),
        ]:
            with self.subTest(ci=ci):
                self.run_collector(pid, ci=ci)
                self.assertEqual(tuple(self.the_run()[k] for k in fields), want)


if __name__ == "__main__":
    unittest.main()
