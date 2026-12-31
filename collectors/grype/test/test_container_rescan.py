#!/usr/bin/env python3
"""Tests for the grype container-scan / container-rescan collector.

container-rescan.sh resolves the image to scan out of the docker collector's
pushed-image record in Component JSON, fetched with `lunar component get-json`.
The regression these tests lock in: the on-push (after-json) run must pin the
lookup to its own commit — `--git-sha "$LUNAR_COMPONENT_GIT_SHA"`, plus
`--pr "$LUNAR_COMPONENT_PR"` on a PR. The Hub resolves an unqualified lookup to
the default branch's latest snapshot (`WHERE pr IS NULL`), so without the flags
a PR run reads main's Component JSON and a main run reads whatever commit landed
after it; neither carries the images this commit pushed, so the scan skips.

The mirror-image regression is just as important: the cron `container-rescan`
on the default branch must stay unpinned. It gets a `head_sha` dimension (the
latest *ingested* main commit, which may not be collected yet) but no `pr`, so
pinning there would resolve nothing and silently stop the re-scan.

The `lunar` stub returns PR-scoped JSON only when `--pr` is present (mirroring
the Hub), one commit's JSON for `--git-sha` alone when that commit has a
fixture, and logs its calls to $CAPTURE; the real script runs as a subprocess
with a stubbed `grype`.
"""

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(__file__)
COLLECTOR = os.path.abspath(os.path.join(HERE, ".."))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="grype-test-")
        self.bin = os.path.join(self.tmp, "bin")
        self.mock = os.path.join(self.tmp, "mock")
        os.makedirs(self.bin)
        os.makedirs(self.mock)
        self.capture = os.path.join(self.tmp, "collect.log")
        self._write_stubs()
        # Defaults: both snapshots carry a pushed image, but *different* ones, so
        # which JSON the script read is visible in the scanned ref.
        self.fixture("main.json", self.MAIN_JSON)
        self.fixture("pr.json", self.PR_JSON)
        self.fixture("no-push.json", self.NO_PUSH_JSON)
        self.fixture("grype-results.json", self.GRYPE_RESULTS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(body)
        os.chmod(path, 0o755)

    def _write_stubs(self):
        # lunar stub: `component get-json` returns the PR-scoped fixture only
        # when --pr is passed, else the default-branch fixture — exactly the
        # distinction the Hub makes. get-json calls are logged under GETJSON so
        # the test can assert on the exact flags; `collect` args and any piped
        # stdin are logged too.
        self._stub(
            "lunar",
            textwrap.dedent(
                """\
                #!/bin/sh
                if [ "$1" = "component" ] && [ "$2" = "get-json" ]; then
                  printf 'GETJSON: %s\\n' "$*" >> "$CAPTURE"
                  # Test seams, both off by default. Each names a countdown file
                  # holding the number of remaining calls that should misbehave;
                  # -1 means forever. This is how the Hub's mat lag is modelled:
                  # the read either fails outright (the sha's row has not
                  # materialized) or succeeds while still missing the push
                  # record that dispatched the wave.
                  if [ -n "$GETJSON_FAIL" ] && [ -f "$GETJSON_FAIL" ]; then
                    n=$(cat "$GETJSON_FAIL")
                    if [ "$n" -ne 0 ]; then
                      [ "$n" -gt 0 ] && echo $((n - 1)) > "$GETJSON_FAIL"
                      echo "rpc error: code = NotFound desc = no component json for git_sha" >&2
                      exit 1
                    fi
                  fi
                  if [ -n "$GETJSON_STALE" ] && [ -f "$GETJSON_STALE" ]; then
                    n=$(cat "$GETJSON_STALE")
                    if [ "$n" -ne 0 ]; then
                      [ "$n" -gt 0 ] && echo $((n - 1)) > "$GETJSON_STALE"
                      cat "$MOCK_DIR/no-push.json"
                      exit 0
                    fi
                  fi
                  for a in "$@"; do
                    if [ "$a" = "--pr" ]; then cat "$MOCK_DIR/pr.json"; exit 0; fi
                  done
                  # --git-sha alone resolves that one commit, which need not be
                  # main's latest. A commit with no sha-<sha>.json fixture
                  # resolves to main.json.
                  sha=""; prev=""
                  for a in "$@"; do
                    [ "$prev" = "--git-sha" ] && sha="$a"
                    prev="$a"
                  done
                  if [ -n "$sha" ] && [ -f "$MOCK_DIR/sha-$sha.json" ]; then
                    cat "$MOCK_DIR/sha-$sha.json"; exit 0
                  fi
                  cat "$MOCK_DIR/main.json"
                  exit 0
                fi
                if [ "$1" = "sql" ] && [ "$2" = "connection-string" ]; then
                  if [ -n "$SQL_DOWN" ]; then echo "Error: rpc error" >&2; exit 1; fi
                  echo "postgres://sqlapi_user@stub/hub"; exit 0
                fi
                printf 'ARGS: %s\\n' "$*" >> "$CAPTURE"
                data="$(cat)"
                if [ -n "$data" ]; then printf 'STDIN: %s\\n' "$data" >> "$CAPTURE"; fi
                """
            ),
        )
        # psql stub: the default-branch commits that recorded a push, newest first,
        # as `sha<TAB>cmds`. No fixture means none did.
        self._stub(
            "psql",
            textwrap.dedent(
                """\
                #!/bin/sh
                printf 'PSQL: %s\\n' "$(printf '%s' "$*" | tr '\\n' ' ')" >> "$CAPTURE"
                if [ -n "$PSQL_FAIL" ]; then echo "psql: error: connection refused" >&2; exit 2; fi
                # A pgbouncer in front of the SQL API refuses these.
                if [ -n "$PGOPTIONS" ]; then echo "FATAL: unsupported startup parameter in options" >&2; exit 2; fi
                if [ -f "$MOCK_DIR/pushes.tsv" ]; then cat "$MOCK_DIR/pushes.tsv"; fi
                """
            ),
        )
        # grype stub: emit the canned scan results (the script redirects stdout
        # to its results file and reads the version back out of the JSON).
        self._stub(
            "grype",
            textwrap.dedent(
                """\
                #!/bin/sh
                printf 'GRYPE: %s\\n' "$*" >> "$CAPTURE"
                cat "$MOCK_DIR/grype-results.json"
                """
            ),
        )

    def fixture(self, name, content):
        with open(os.path.join(self.mock, name), "w") as f:
            f.write(content)

    def run_script(self, env):
        full_env = {
            "PATH": self.bin + ":" + os.environ["PATH"],
            "MOCK_DIR": self.mock,
            "CAPTURE": self.capture,
        }
        full_env.update(env)
        result = subprocess.run(
            ["bash", os.path.join(COLLECTOR, "container-rescan.sh")],
            env=full_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        log = ""
        if os.path.exists(self.capture):
            with open(self.capture) as f:
                log = f.read()
        return result, log

    @staticmethod
    def getjson_calls(log):
        return [ln for ln in log.splitlines() if ln.startswith("GETJSON:")]

    @staticmethod
    def collected(log, path):
        """The payload the script wrote to `path` via `lunar collect -j <path> -`."""
        lines = log.splitlines()
        for i, ln in enumerate(lines):
            if ln.startswith("ARGS:") and f" {path} " in ln + " ":
                for nxt in lines[i + 1 :]:
                    if nxt.startswith("STDIN: "):
                        return json.loads(nxt[len("STDIN: ") :])
                    if nxt.startswith("ARGS:"):
                        break
        return None

    MAIN_IMAGE = "earthly/lunar-hub:main-abc123"
    PR_IMAGE = "earthly/lunar-hub:pr-2151"

    MAIN_JSON = json.dumps(
        {"containers": {"native": {"docker": {"cicd": {"cmds": [
            {"cmd": f"docker push {MAIN_IMAGE}"}]}}}}}
    )
    PR_JSON = json.dumps(
        {"containers": {"native": {"docker": {"cicd": {"cmds": [
            {"cmd": f"docker push {PR_IMAGE}"}]}}}}}
    )
    # Built but never pushed — nothing shipped, so nothing to scan.
    NO_PUSH_JSON = json.dumps(
        {"containers": {"native": {"docker": {"cicd": {"cmds": [
            {"cmd": "docker build -t earthly/lunar-hub:local ."}]}}}}}
    )

    GRYPE_RESULTS = json.dumps({
        "descriptor": {"version": "0.87.0"},
        "distro": {"name": "debian", "version": "12"},
        "matches": [{
            "vulnerability": {
                "id": "CVE-2026-0001", "severity": "High",
                "description": "curl flaw",
                "fix": {"state": "fixed", "versions": ["8.2.0"]},
            },
            "artifact": {"name": "curl", "version": "8.1.0", "type": "deb"},
        }],
    })

    # An after-json run on a PR: the Hub sets both dimensions.
    PR_ENV = {
        "LUNAR_COMPONENT_ID": "github.com/acme/backend",
        "LUNAR_COLLECTOR_NAME": "grype.container-scan",
        "LUNAR_COMPONENT_PR": "2151",
        "LUNAR_COMPONENT_GIT_SHA": "bb0707e34",
    }
    # The cron re-scan: head_sha is set, pr is not.
    CRON_ENV = {
        "LUNAR_COMPONENT_ID": "github.com/acme/backend",
        "LUNAR_COLLECTOR_NAME": "grype.container-rescan",
        "LUNAR_COMPONENT_GIT_SHA": "deadbeef",
    }


class PRScopedLookupTest(Base):
    def test_pr_run_scans_the_image_this_pr_pushed(self):
        # The fix: pin get-json to (sha, pr) so the PR's own pushed image is
        # found. Pre-fix this read main's JSON and scanned MAIN_IMAGE instead.
        result, log = self.run_script(dict(self.PR_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        calls = self.getjson_calls(log)
        self.assertEqual(len(calls), 1, msg=log)
        self.assertIn("--pr 2151", calls[0])
        self.assertIn("--git-sha bb0707e34", calls[0])
        self.assertIn(f"Scanning image: {self.PR_IMAGE}", result.stderr)
        self.assertNotIn(self.MAIN_IMAGE, result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertIsNotNone(scan, msg=log)
        self.assertEqual(scan["image"], self.PR_IMAGE)
        self.assertEqual(scan["source"]["integration"], "after-json")

    def test_pr_without_sha_still_narrows_to_the_pr(self):
        # head_sha absent but pr set: degrade to --pr alone rather than falling
        # back to the default-branch snapshot.
        env = dict(self.PR_ENV)
        del env["LUNAR_COMPONENT_GIT_SHA"]
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        call = self.getjson_calls(log)[0]
        self.assertIn("--pr 2151", call)
        self.assertNotIn("--git-sha", call)
        self.assertIn(f"Scanning image: {self.PR_IMAGE}", result.stderr)


class DefaultBranchLookupTest(Base):
    def test_cron_run_is_not_pinned(self):
        # AC: the cron / default-branch path must keep the unqualified lookup.
        # Its head_sha is the latest ingested main commit, which may have no
        # collected snapshot — pinning to it would resolve nothing and stop the
        # re-scan. So --git-sha must NOT be passed just because it is set.
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        calls = self.getjson_calls(log)
        self.assertEqual(len(calls), 1, msg=log)
        self.assertNotIn("--git-sha", calls[0])
        self.assertNotIn("--pr", calls[0])
        self.assertIn(f"Scanning image: {self.MAIN_IMAGE}", result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["image"], self.MAIN_IMAGE)
        self.assertEqual(scan["source"]["integration"], "cron")

    def test_after_json_push_to_main_reads_its_own_commit(self):
        # main moved on before the read (a [skip ci] bot commit seconds after
        # the push), so the default branch's latest snapshot no longer carries
        # this commit's push record. Pre-fix the unpinned read got that newer
        # commit, found no push, and skipped; the on-push run must pin its sha.
        self.fixture("main.json", self.NO_PUSH_JSON)
        self.fixture("sha-deadbeef.json", self.MAIN_JSON)
        env = dict(self.CRON_ENV, LUNAR_COLLECTOR_NAME="grype.container-scan",
                   LUNAR_CONTAINER_SCAN_TEST_RESOLVE_BUDGET="2",
                   LUNAR_CONTAINER_SCAN_TEST_BACKOFF_STEP="1")
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        calls = self.getjson_calls(log)
        self.assertEqual(len(calls), 1, msg=log)
        self.assertIn("--git-sha deadbeef", calls[0])
        self.assertNotIn("--pr", calls[0])
        self.assertIn(f"Scanning image: {self.MAIN_IMAGE}", result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertIsNotNone(scan, msg=log)
        self.assertEqual(scan["image"], self.MAIN_IMAGE)
        self.assertEqual(scan["source"]["integration"], "after-json")
        self.assertEqual(scan["source"]["collected_sha"], "deadbeef")


class SkipSafetyTest(Base):
    def test_skips_cleanly_when_nothing_was_pushed(self):
        # Built but not pushed: no image shipped, so skip without failing the run
        # and without writing .container_scan.
        self.fixture("main.json", self.NO_PUSH_JSON)
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("No pushed container image to scan", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_skips_cleanly_when_get_json_returns_nothing(self):
        # A failed read must not fail the cron run (it re-runs next tick) — but
        # it is no longer reported as "no pushed container image", which is the
        # conflation ENG-1831 fixes. See ResolveRaceTest for the after-json leg,
        # where the same failure IS fatal because the wave is fire-once.
        self._stub("lunar", '#!/bin/sh\n[ "$1" = "sql" ] && echo postgres://stub && exit 0\nexit 1\n')
        result, _ = self.run_script(dict(
            self.CRON_ENV,
            LUNAR_CONTAINER_SCAN_TEST_READ_BUDGET="2",
            LUNAR_CONTAINER_SCAN_TEST_BACKOFF_STEP="1",
        ))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("Could not read Component JSON", result.stderr)
        self.assertNotIn("No pushed container image to scan", result.stderr)

    def test_container_image_input_bypasses_get_json(self):
        # An explicitly pinned image needs no Component JSON lookup at all.
        env = dict(self.PR_ENV, LUNAR_VAR_CONTAINER_IMAGE="ghcr.io/acme/api:v1")
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.getjson_calls(log), [])
        self.assertIn("Scanning image: ghcr.io/acme/api:v1", result.stderr)


class LastPushFallbackTest(Base):
    """ENG-2040. main's latest commit often pushes nothing: a [skip ci] bot
    commit that pins the deploy, a docs change with a path-filtered build. The
    cron re-scan resolved its images from that commit alone, so it skipped every
    night until an image push was the latest commit again, and each skip
    recorded an empty run that replaced the previous re-scan's results.
    """

    OLD_SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
    OLD_IMAGE = "earthly/lunar-hub:main-a1b2c3d4"

    def setUp(self):
        super().setUp()
        self.fixture("main.json", self.NO_PUSH_JSON)

    def pushes(self, *commits):
        """The lookup's rows: (sha, [docker commands]), newest first."""
        self.fixture("pushes.tsv", "".join(
            f"{sha}\t{json.dumps([{'cmd': c} for c in cmds])}\n" for sha, cmds in commits))

    @staticmethod
    def lookups(log):
        return [ln for ln in log.splitlines() if ln.startswith("PSQL:")]

    def test_the_last_pushed_image_is_rescanned(self):
        self.pushes((self.OLD_SHA, ["docker build -t app .", f"docker push {self.OLD_IMAGE}"]))
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("re-scanning what a1b2c3d4 pushed", result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertEqual([i["image"] for i in scan["images"]], [self.OLD_IMAGE])
        # The run still belongs to the latest commit; pushed_sha says whose image it is.
        self.assertEqual(scan["source"]["collected_sha"], "deadbeef")
        self.assertEqual(scan["source"]["pushed_sha"], self.OLD_SHA)

    def test_a_commit_whose_command_names_no_ref_is_passed_over(self):
        # The SQL filter is only a prefilter: a push with no resolvable ref is not a
        # target. The newest commit that has one wins over any older push.
        self.pushes(("f" * 40, ["docker buildx build --push ."]),
                    (self.OLD_SHA, [f"docker buildx build --push -t {self.OLD_IMAGE} ."]),
                    ("c" * 40, ["docker push earthly/lunar-hub:main-cccccccc"]))
        _, log = self.run_script(dict(self.CRON_ENV))
        scan = self.collected(log, ".container_scan")
        self.assertEqual([i["image"] for i in scan["images"]], [self.OLD_IMAGE])
        self.assertEqual(scan["source"]["pushed_sha"], self.OLD_SHA)

    def test_a_latest_commit_that_pushed_needs_no_lookup(self):
        self.fixture("main.json", self.MAIN_JSON)
        self.pushes((self.OLD_SHA, [f"docker push {self.OLD_IMAGE}"]))
        _, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(self.lookups(log), [])
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["image"], self.MAIN_IMAGE)
        self.assertNotIn("pushed_sha", scan["source"])

    def test_a_latest_commit_with_no_data_of_its_own_falls_back_too(self):
        # A monorepo component the commit didn't touch: get-json has nothing to return.
        self.pushes((self.OLD_SHA, [f"docker push {self.OLD_IMAGE}"]))
        forever = os.path.join(self.tmp, "fail")
        with open(forever, "w") as f:
            f.write("-1")
        _, log = self.run_script(dict(
            self.CRON_ENV, GETJSON_FAIL=forever,
            LUNAR_CONTAINER_SCAN_TEST_READ_BUDGET="1", LUNAR_CONTAINER_SCAN_TEST_BACKOFF_STEP="1"))
        self.assertEqual(self.collected(log, ".container_scan")["image"], self.OLD_IMAGE)

    def test_a_component_that_never_pushed_is_skipped(self):
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(len(self.lookups(log)), 1, msg=log)
        self.assertIn("None of the last 500 default-branch commits pushed an image", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_a_failed_lookup_skips_the_commit(self):
        # Some hubs don't let collector pods reach the SQL API at all.
        self.pushes((self.OLD_SHA, [f"docker push {self.OLD_IMAGE}"]))
        for broken in ("SQL_DOWN", "PSQL_FAIL"):
            with self.subTest(broken):
                result, log = self.run_script(dict(self.CRON_ENV, **{broken: "1"}))
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                self.assertIn("couldn't be looked up in the SQL API", result.stderr)
                self.assertIsNone(self.collected(log, ".container_scan"))

    def test_a_failed_lookup_never_wipes_the_history(self):
        # Exiting 0 records an empty run, which replaces the last one and its history.
        scan = {"source": {"tool": "grype", "integration": "cron"}, "history": [{"vulnerabilities": {"total": 3}}]}
        self.fixture("main.json", json.dumps(dict(json.loads(self.NO_PUSH_JSON), container_scan=scan)))
        result, log = self.run_script(dict(self.CRON_ENV, PSQL_FAIL="1"))
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn(".container_scan.history is kept", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_only_the_default_branch_cron_falls_back(self):
        # The on-push scan and a PR's cron are about one commit's own images.
        self.pushes((self.OLD_SHA, [f"docker push {self.OLD_IMAGE}"]))
        self.fixture("pr.json", self.NO_PUSH_JSON)
        on_push = dict(self.CRON_ENV, LUNAR_COLLECTOR_NAME=self.PR_ENV["LUNAR_COLLECTOR_NAME"])
        for env in (on_push, dict(self.CRON_ENV, LUNAR_COMPONENT_PR="7")):
            with self.subTest(env):
                result, log = self.run_script(dict(env, LUNAR_CONTAINER_SCAN_TEST_RESOLVE_BUDGET="0"))
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                self.assertEqual(self.lookups(log), [])
                self.assertIsNone(self.collected(log, ".container_scan"))

    def test_history_still_comes_from_the_latest_commit(self):
        prior = {"source": {"tool": "grype", "integration": "cron", "collected_at": "2026-09-10T03:00:00Z"},
                 "image": self.OLD_IMAGE, "vulnerabilities": {"total": 3}, "summary": {"has_high": True}}
        self.fixture("main.json", json.dumps(dict(json.loads(self.NO_PUSH_JSON), container_scan=prior)))
        self.pushes((self.OLD_SHA, [f"docker push {self.OLD_IMAGE}"]))
        _, log = self.run_script(dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5"))
        self.assertEqual(self.collected(log, ".container_scan")["history"], [prior])

    def test_the_lookup_reads_only_this_components_default_branch(self):
        self.run_script(dict(self.CRON_ENV, LUNAR_COMPONENT_ID="github.com/acme/o'brien"))
        with open(self.capture) as f:
            self.assertIn("component_id = 'github.com/acme/o''brien' AND pr IS NULL", f.read())


class MultiImageTest(Base):
    """Every distinct pushed ref is scanned; the blob keeps its single-image
    fields for the primary (last pushed) image and adds per-image detail."""

    IMAGES = [
        "earthly/lunar-hub:abc12345",
        "earthly/lunar-dashboards:abc12345",
        "earthly/lunar-snippet-init:abc12345",
    ]
    MULTI_JSON = json.dumps(
        {"containers": {"native": {"docker": {"cicd": {"cmds": [
            {"cmd": f"docker build -t {IMAGES[0]} ."},
            {"cmd": f"docker push {IMAGES[0]}"},
            {"cmd": f"docker push {IMAGES[1]}"},
            {"cmd": f"docker push {IMAGES[0]}"},  # same ref pushed twice: one scan
            {"cmd": f"docker buildx build --push -t {IMAGES[2]} ."},
        ]}}}}}
    )

    @staticmethod
    def scanned_refs(log):
        return [ln.split()[1] for ln in log.splitlines() if ln.startswith("GRYPE:")]

    def failing_scanner(self, bad_ref):
        self._stub(
            "grype",
            "#!/bin/sh\n"
            "printf 'GRYPE: %s\\n' \"$*\" >> \"$CAPTURE\"\n"
            f"if [ \"$1\" = \"{bad_ref}\" ]; then echo \"failed to pull image: unauthorized\" >&2; exit 1; fi\n"
            "cat \"$MOCK_DIR/grype-results.json\"\n",
        )

    def test_scans_every_pushed_image_once_in_push_order(self):
        self.fixture("main.json", self.MULTI_JSON)
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.scanned_refs(log), self.IMAGES)
        for ref in self.IMAGES:
            self.assertIn(f"Scanning image: {ref}", result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertIsNotNone(scan, msg=log)
        # Primary = the most recently pushed image, exactly what `| last` picked before.
        self.assertEqual(scan["image"], self.IMAGES[2])
        self.assertEqual(scan["os"], {"family": "debian", "version": "12"})
        self.assertEqual([i["image"] for i in scan["images"]], self.IMAGES)
        self.assertTrue(all(i["tool"] == "grype" for i in scan["images"]))
        self.assertEqual(scan["images"][0]["vulnerabilities"]["total"], 1)
        # Counts, findings and summary span every image.
        self.assertEqual(scan["vulnerabilities"], {"critical": 0, "high": 3, "medium": 0, "low": 0, "total": 3})
        self.assertEqual([f["image"] for f in scan["findings"]], self.IMAGES)
        self.assertTrue(scan["summary"]["has_high"])
        self.assertNotIn("errors", scan)
        # Raw native output is kept for the primary image only.
        self.assertEqual(len(self.collected(log, ".container_scan.native.grype.matches")), 1)

    def test_single_image_blob_keeps_its_shape(self):
        # One pushed image: the same top-level fields as before, plus images[].
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["image"], self.MAIN_IMAGE)
        self.assertEqual(scan["vulnerabilities"], {"critical": 0, "high": 1, "medium": 0, "low": 0, "total": 1})
        self.assertEqual(scan["summary"], {"has_critical": False, "has_high": True, "all_fixable": True})
        self.assertEqual([i["image"] for i in scan["images"]], [self.MAIN_IMAGE])
        self.assertEqual(scan["findings"][0]["image"], self.MAIN_IMAGE)
        self.assertEqual(scan["findings"][0]["cve"], "CVE-2026-0001")


    def test_records_the_other_ids_of_an_advisory_as_aliases(self):
        # grype keys a GitHub advisory by its GHSA id and lists the CVE as related,
        # so an exemption written against the CVE can still match it.
        results = json.loads(self.GRYPE_RESULTS)
        results["matches"] = [
            {"vulnerability": {"id": "GHSA-xm6h-2993-3ch9", "severity": "High",
                               "fix": {"state": "fixed", "versions": ["8.0.0"]}},
             "relatedVulnerabilities": [{"id": "CVE-2026-140230"}, {"id": "GHSA-xm6h-2993-3ch9"}],
             "artifact": {"name": "tar", "version": "7.5.22", "type": "npm"}},
            results["matches"][0],
        ]
        self.fixture("grype-results.json", json.dumps(results))
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        tar, curl = self.collected(log, ".container_scan")["findings"]
        self.assertEqual(tar["cve"], "GHSA-xm6h-2993-3ch9")
        self.assertEqual(tar["aliases"], ["CVE-2026-140230"])
        self.assertNotIn("aliases", curl)

    def test_one_failing_image_is_recorded_and_the_rest_still_scan(self):
        self.fixture("main.json", self.MULTI_JSON)
        self.failing_scanner(self.IMAGES[1])
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn(f"Grype image scan failed for {self.IMAGES[1]}", result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertEqual([i["image"] for i in scan["images"]], [self.IMAGES[0], self.IMAGES[2]])
        self.assertEqual(scan["errors"], [{"image": self.IMAGES[1], "error": "failed to pull image: unauthorized"}])
        self.assertEqual(scan["vulnerabilities"]["total"], 2)
        self.assertEqual(scan["image"], self.IMAGES[2])
        self.assertIn("2 scanned image(s); 1 could not be scanned", result.stderr)

    def test_nothing_is_written_when_no_image_could_be_scanned(self):
        self.failing_scanner(self.MAIN_IMAGE)
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("could not scan any", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_container_image_input_accepts_a_list(self):
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_IMAGE="ghcr.io/acme/api:v1, ghcr.io/acme/worker:v1")
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.getjson_calls(log), [])
        self.assertEqual(self.scanned_refs(log), ["ghcr.io/acme/api:v1", "ghcr.io/acme/worker:v1"])
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["image"], "ghcr.io/acme/worker:v1")
        self.assertEqual([i["image"] for i in scan["images"]], ["ghcr.io/acme/api:v1", "ghcr.io/acme/worker:v1"])


class FixDatesAndCvssTest(Base):
    """Each finding carries grype's fix-availability dates and the CVSS scores of the
    advisory and its related ids. Both keys are omitted, never written empty, when
    grype reports nothing."""

    MATCH = {
        "vulnerability": {
            "id": "GHSA-qppj-fm5r-hxr3", "severity": "Medium",
            "fix": {"state": "fixed", "versions": ["0.17.0"], "available": [
                {"version": "0.17.0", "date": "2023-10-14", "kind": "first-observed"},
                {"version": "0.18.0", "date": "2023-11-08"}]},
            "cvss": [{"type": "Secondary", "version": "3.1",
                      "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:L",
                      "metrics": {"baseScore": 5.3, "impactScore": 1.5}, "vendorMetadata": {}}],
        },
        "relatedVulnerabilities": [
            {"id": "CVE-2023-44487", "cvss": [
                {"source": "nvd@nist.gov", "type": "Primary", "version": "3.1",
                 "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H",
                 "metrics": {"baseScore": 7.5}, "vendorMetadata": {}}]},
            {"id": "GO-2023-2102"},
        ],
        "artifact": {"name": "golang.org/x/net", "version": "v0.10.0", "type": "go-module"},
    }

    def findings(self, matches=None):
        if matches is not None:
            results = json.loads(self.GRYPE_RESULTS)
            results["matches"] = matches
            self.fixture("grype-results.json", json.dumps(results))
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return self.collected(log, ".container_scan")["findings"]

    def test_fix_dates_and_cvss_are_copied_onto_the_finding(self):
        [finding] = self.findings([self.MATCH])
        self.assertEqual(finding["fix_dates"], [
            {"version": "0.17.0", "date": "2023-10-14", "kind": "first-observed"},
            {"version": "0.18.0", "date": "2023-11-08"}])
        # The advisory's own score (grype gives it no source) first, then each related id's.
        self.assertEqual(finding["cvss"], [
            {"id": "GHSA-qppj-fm5r-hxr3", "type": "Secondary", "version": "3.1", "score": 5.3},
            {"id": "CVE-2023-44487", "source": "nvd@nist.gov", "type": "Primary", "version": "3.1", "score": 7.5}])
        # Appended after the existing keys, which keep their order.
        self.assertEqual(list(finding), [
            "severity", "package", "version", "ecosystem", "cve", "title", "fix_version",
            "fixable", "image", "aliases", "fix_dates", "cvss"])

    def test_both_are_absent_when_grype_reports_neither(self):
        # The stock match has no fix.available and no cvss: the finding is unchanged.
        [finding] = self.findings()
        self.assertEqual(finding, {
            "severity": "high", "package": "curl", "version": "8.1.0", "ecosystem": "deb",
            "cve": "CVE-2026-0001", "title": "curl flaw", "fix_version": "8.2.0",
            "fixable": True, "image": self.MAIN_IMAGE})

    def test_empty_lists_are_omitted_not_written_empty(self):
        match = json.loads(json.dumps(self.MATCH))
        match["vulnerability"]["fix"]["available"] = []
        match["vulnerability"]["cvss"] = []
        match["relatedVulnerabilities"][0]["cvss"] = []
        [finding] = self.findings([match])
        self.assertNotIn("fix_dates", finding)
        self.assertNotIn("cvss", finding)


class PushFormsTest(Base):
    """Every docker form that ships an image is scanned; forms that don't push are not."""

    CMDS = [
        "docker image push reg/a:1",
        "docker buildx build --push=true -t reg/b:1 .",
        "docker buildx build --output type=registry -t reg/c:1 .",
        "docker buildx build -o type=image,name=reg/d:1,push=true .",
        "docker buildx build --push=false -t reg/no:1 .",
        "docker buildx build --output type=image,push=false -t reg/no:2 .",
        "docker buildx build --output type=docker -t reg/no:3 .",
        "docker image ls",
    ]

    def test_scans_each_pushing_form_and_skips_the_rest(self):
        self.fixture("main.json", json.dumps(
            {"containers": {"native": {"docker": {"cicd": {"cmds": [{"cmd": c} for c in self.CMDS]}}}}}))
        result, log = self.run_script(dict(self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        scanned = [ln.split()[1] for ln in log.splitlines() if ln.startswith("GRYPE:")]
        self.assertEqual(scanned, ["reg/a:1", "reg/b:1", "reg/c:1", "reg/d:1"])


class ProvenanceTest(Base):
    """`.container_scan` must say WHEN it was collected and WHAT bytes it scanned.

    Without those, a re-scan that never refreshed this commit is
    indistinguishable from a fresh one: the release page renders a five-day-old
    count as current (ENG-1811). `collected_at` dates the payload;
    `collected_sha` names the commit the run was bound to; the resolved registry
    digest is the only field that ties the numbers to an actual artifact — the
    recorded ref is a floating tag.
    """

    DIGEST = "sha256:" + "a" * 64
    OTHER_DIGEST = "sha256:" + "c" * 64

    def with_repo_digests(self, repo_digests):
        """Re-emit the canned scan results with the registry's repo digests."""
        results = json.loads(self.GRYPE_RESULTS)
        results["source"] = {"type": "image", "target": {
            "userInput": self.MAIN_IMAGE, "repoDigests": repo_digests}}
        self.fixture("grype-results.json", json.dumps(results))

    def scan(self, env=None):
        result, log = self.run_script(dict(env or self.CRON_ENV))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertIsNotNone(scan, msg=log)
        return scan

    def test_source_is_dated_and_names_the_commit_it_ran_at(self):
        source = self.scan()["source"]
        self.assertRegex(source["collected_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual(source["collected_sha"], "deadbeef")

    def test_collected_sha_is_omitted_when_the_runtime_sets_none(self):
        env = dict(self.CRON_ENV)
        del env["LUNAR_COMPONENT_GIT_SHA"]
        source = self.scan(env)["source"]
        self.assertNotIn("collected_sha", source)
        self.assertIn("collected_at", source)

    def test_digest_is_recorded_for_the_primary_image_and_per_image(self):
        self.with_repo_digests(["earthly/lunar-hub@" + self.DIGEST])
        scan = self.scan()
        self.assertEqual(scan["digest"], self.DIGEST)
        self.assertEqual(scan["images"][0]["digest"], self.DIGEST)
        # The floating ref is still recorded — the digest is added alongside it.
        self.assertEqual(scan["image"], self.MAIN_IMAGE)

    def test_the_digest_matching_the_scanned_repo_wins(self):
        self.with_repo_digests(["someone/else@" + self.OTHER_DIGEST,
                                "earthly/lunar-hub@" + self.DIGEST])
        self.assertEqual(self.scan()["digest"], self.DIGEST)

    def test_no_digest_is_invented_when_the_registry_reports_none(self):
        # The stock fixture has no repo digests at all (a local-only image).
        scan = self.scan()
        self.assertNotIn("digest", scan)
        self.assertNotIn("digest", scan["images"][0])

    def test_ambiguous_repo_digests_are_left_unresolved(self):
        # Several digests, none for the repo scanned: recording either would
        # claim the scan covered bytes it never saw.
        self.with_repo_digests(["someone/else@" + self.OTHER_DIGEST,
                                "third/party@sha256:" + "d" * 64])
        self.assertNotIn("digest", self.scan())

    def test_a_malformed_repo_digest_is_rejected(self):
        self.with_repo_digests(["earthly/lunar-hub@notadigest"])
        self.assertNotIn("digest", self.scan())


class ScanHistoryTest(Base):
    """`container_scan_history_size` keeps a bounded audit trail of past scans.

    Mirrors `.sca.history[]`: cron-only (its record is replaced wholesale, so
    the array cannot self-concatenate), counts + provenance only, and a read
    failure skips the re-scan rather than writing a record that would wipe the
    trail.
    """

    PRIOR_DIGEST = "sha256:" + "b" * 64
    PRIOR_SCAN = {
        "source": {"tool": "grype", "integration": "after-json",
                   "collected_at": "2026-09-10T03:00:00Z", "collected_sha": "cafe1234"},
        "image": "earthly/lunar-hub:main-old",
        "digest": PRIOR_DIGEST,
        "vulnerabilities": {"critical": 1, "high": 2, "medium": 0, "low": 0, "total": 3},
        "summary": {"has_critical": True, "has_high": True, "all_fixable": False},
        # The arrays the hub concatenates across collectors — snapshotting these
        # would double them on every re-scan.
        "findings": [{"cve": "CVE-2026-OLD", "image": "earthly/lunar-hub:main-old"}],
        "images": [{"image": "earthly/lunar-hub:main-old", "tool": "grype"}],
        "native": {"grype": {"matches": [1, 2, 3]}},
    }

    def main_with_scan(self, scan):
        self.fixture("main.json", json.dumps({
            "containers": {"native": {"docker": {"cicd": {"cmds": [
                {"cmd": f"docker push {self.MAIN_IMAGE}"}]}}}},
            "container_scan": scan,
        }))

    def run_ok(self, env):
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return result, log

    def test_history_is_off_by_default(self):
        self.main_with_scan(self.PRIOR_SCAN)
        _, log = self.run_ok(dict(self.CRON_ENV))
        self.assertNotIn("history", self.collected(log, ".container_scan"))

    def test_the_previous_scan_is_snapshotted_with_its_provenance(self):
        self.main_with_scan(self.PRIOR_SCAN)
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5")
        _, log = self.run_ok(env)
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["history"], [{
            "source": self.PRIOR_SCAN["source"],
            "image": "earthly/lunar-hub:main-old",
            "digest": self.PRIOR_DIGEST,
            "vulnerabilities": self.PRIOR_SCAN["vulnerabilities"],
            "summary": self.PRIOR_SCAN["summary"],
        }])
        # The live fields are this run's, not the snapshot's.
        self.assertEqual(scan["vulnerabilities"]["total"], 1)
        self.assertEqual(scan["source"]["integration"], "cron")

    def test_the_snapshot_omits_the_arrays_the_hub_concatenates(self):
        self.main_with_scan(self.PRIOR_SCAN)
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5")
        _, log = self.run_ok(env)
        entry = self.collected(log, ".container_scan")["history"][0]
        for concatenated in ("findings", "images", "native", "history"):
            self.assertNotIn(concatenated, entry)

    def test_history_is_bounded_and_keeps_the_oldest_entry(self):
        prior = dict(self.PRIOR_SCAN, history=[
            {"source": {"integration": "code", "collected_at": f"2026-09-0{i}T03:00:00Z"}}
            for i in range(1, 5)
        ])
        self.main_with_scan(prior)
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="3")
        _, log = self.run_ok(env)
        history = self.collected(log, ".container_scan")["history"]
        self.assertEqual(len(history), 3)
        # The first scan on record (the release-time one) survives; the
        # second-oldest is what gets dropped.
        self.assertEqual(history[0]["source"]["collected_at"], "2026-09-01T03:00:00Z")
        self.assertEqual(history[1]["source"]["collected_at"], "2026-09-04T03:00:00Z")
        self.assertEqual(history[2]["image"], "earthly/lunar-hub:main-old")

    def test_no_history_key_when_there_is_nothing_to_snapshot(self):
        # First ever scan: an empty array would be noise.
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="3")
        _, log = self.run_ok(env)
        self.assertNotIn("history", self.collected(log, ".container_scan"))

    def test_the_on_push_scan_never_writes_history(self):
        # An after-json record is concatenated, not replaced, so a history[] on
        # it would grow without bound on every push. Run it on the default
        # branch, where it reads the very Component JSON the cron reads — then
        # the cron-only fence is the only thing keeping history out of it. (A PR
        # run would pass vacuously: its PR-scoped snapshot has no prior scan.)
        self.main_with_scan(self.PRIOR_SCAN)
        env = dict(
            self.CRON_ENV,
            LUNAR_COLLECTOR_NAME=self.CRON_ENV["LUNAR_COLLECTOR_NAME"].replace(
                "container-rescan", "container-scan"),
            LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5",
        )
        _, log = self.run_ok(env)
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["source"]["integration"], "after-json")
        self.assertNotIn("history", scan)

    def test_a_pinned_image_still_reads_the_component_json_for_history(self):
        self.main_with_scan(self.PRIOR_SCAN)
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_IMAGE="ghcr.io/acme/api:v1",
                   LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5")
        _, log = self.run_ok(env)
        self.assertEqual(len(self.getjson_calls(log)), 1, msg=log)
        self.assertEqual(len(self.collected(log, ".container_scan")["history"]), 1)

    def test_a_pinned_image_reads_nothing_when_history_is_off(self):
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_IMAGE="ghcr.io/acme/api:v1")
        _, log = self.run_ok(env)
        self.assertEqual(self.getjson_calls(log), [])

    def test_an_unreadable_component_json_fails_instead_of_wiping_history(self):
        # The cron record is replaced wholesale: writing one without history
        # destroys the trail, and so does the empty record of a run that exits 0.
        # Fail, keep the last good record, retry next tick.
        self._stub(
            "lunar",
            "#!/bin/sh\n"
            "if [ \"$1\" = \"component\" ]; then printf 'GETJSON: %s\\n' \"$*\" >> \"$CAPTURE\"; exit 1; fi\n"
            "printf 'ARGS: %s\\n' \"$*\" >> \"$CAPTURE\"\n",
        )
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_IMAGE="ghcr.io/acme/api:v1",
                   LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5")
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("failing this re-scan", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))
        # It bails before paying for the scan, too.
        self.assertNotIn("Scanning image:", result.stderr)

    def test_carried_forward_duplicates_are_collapsed(self):
        # A component running both scanners' crons has two cron records, so the
        # merged history each one reads holds the other's entries as well.
        # Without the dedupe every record would re-absorb and re-emit them.
        dup = {"source": {"tool": "other", "integration": "cron",
                          "collected_at": "2026-09-02T03:00:00Z"}}
        prior = dict(self.PRIOR_SCAN, history=[dup, dup, dup])
        self.main_with_scan(prior)
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="5")
        _, log = self.run_ok(env)
        history = self.collected(log, ".container_scan")["history"]
        self.assertEqual(len(history), 2, msg=history)
        self.assertEqual(history[0], dup)
        self.assertEqual(history[1]["image"], "earthly/lunar-hub:main-old")

    def test_a_non_numeric_history_size_is_treated_as_off(self):
        self.main_with_scan(self.PRIOR_SCAN)
        env = dict(self.CRON_ENV, LUNAR_VAR_CONTAINER_SCAN_HISTORY_SIZE="lots")
        _, log = self.run_ok(env)
        self.assertNotIn("history", self.collected(log, ".container_scan"))

class ResolveRaceTest(Base):
    """ENG-1831. The after-json wave is dispatched off the LIVE merged blob
    (hub.merged_collection_blobs) the moment the push record lands, but
    `lunar component get-json` reads through public.components[_latest] ->
    mat.component_json, a copy the Hub drains asynchronously. So the collector
    can be dispatched by a record it cannot yet read, and sha-pinning does not
    help — a pinned read goes through the same mat copy.

    Pre-fix the resolve was swallowed four ways on one line (`2>/dev/null`,
    `|| echo ""`, a silenced jq, then the shared `exit 0`), so the run recorded
    `finished, exit_code 0` and submitted an empty collection record. Because
    the wave is fire-once per (component, sha), that commit was never scanned.

    Measured on an internal Hub over 12 days (452 container-scan waves on one
    component): 66 shas had a push record that landed BEFORE the run started
    and still scanned nothing.
    """

    # Budgets/backoff shrunk via the script's test seam so the suite exercises
    # the real retry loop without sleeping for real.
    FAST = {
        "LUNAR_CONTAINER_SCAN_TEST_READ_BUDGET": "4",
        "LUNAR_CONTAINER_SCAN_TEST_RESOLVE_BUDGET": "4",
        "LUNAR_CONTAINER_SCAN_TEST_BACKOFF_STEP": "1",
    }

    def countdown(self, name, n):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            f.write(str(n))
        return path

    def test_stale_read_is_retried_until_the_push_record_appears(self):
        # THE REGRESSION. The first two reads succeed but predate the push
        # record (the mat copy has not drained), the third carries it. Pre-fix
        # the first read won and the commit was never scanned.
        env = dict(self.PR_ENV, **self.FAST,
                   GETJSON_STALE=self.countdown("stale", 2))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(len(self.getjson_calls(log)), 3, msg=log)
        self.assertIn(f"Scanning image: {self.PR_IMAGE}", result.stderr)
        scan = self.collected(log, ".container_scan")
        self.assertIsNotNone(scan, msg=log)
        self.assertEqual(scan["image"], self.PR_IMAGE)

    def test_failed_read_is_retried_until_the_row_materializes(self):
        # The other shape: get-json returns NotFound until the sha's row drains.
        env = dict(self.PR_ENV, **self.FAST,
                   GETJSON_FAIL=self.countdown("fail", 2))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(len(self.getjson_calls(log)), 3, msg=log)
        scan = self.collected(log, ".container_scan")
        self.assertEqual(scan["image"], self.PR_IMAGE)

    def test_happy_path_reads_once_and_never_sleeps(self):
        # The retry must cost nothing when the record is already readable —
        # otherwise every wave pays for the race. One call, no wait line.
        result, log = self.run_script(dict(self.PR_ENV, **self.FAST))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(len(self.getjson_calls(log)), 1, msg=log)
        self.assertNotIn("Waited", result.stderr)

    def test_persistent_read_failure_fails_the_after_json_run(self):
        # Fire-once: a swallowed read loses this commit's scan forever, so the
        # run has to show as failed rather than `finished, exit_code 0`.
        env = dict(self.PR_ENV, **self.FAST,
                   GETJSON_FAIL=self.countdown("fail", -1))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("Could not read Component JSON", result.stderr)
        self.assertIn("fire-once", result.stderr)
        # The CLI's own error reaches the run log instead of /dev/null.
        self.assertIn("get-json: rpc error", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))
        # ...and it is NOT reported as "nothing was pushed".
        self.assertNotIn("No pushed container image to scan", result.stderr)

    def test_persistent_no_push_ref_still_exits_zero_but_says_why(self):
        # A read that keeps succeeding with no pushed ref is ambiguous: the hook
        # fires on .containers.native.docker.cicd.cmds, which the docker
        # collector writes for ANY traced docker command, so "docker ran" is
        # enough to dispatch a wave (169 of those 452 waves never had a push
        # record at all). Failing here would redden a legitimate state — so it
        # waits out the resolve budget, then exits 0 saying the read SUCCEEDED.
        env = dict(self.PR_ENV, **self.FAST,
                   GETJSON_STALE=self.countdown("stale", -1))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("No pushed container image to scan", result.stderr)
        self.assertIn("successfully", result.stderr)
        self.assertIn("Waited", result.stderr)
        self.assertGreater(len(self.getjson_calls(log)), 1, msg=log)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_cron_does_not_wait_for_a_push_ref_to_appear(self):
        # The cron re-scan is not dispatched off a record, so it has no race to
        # lose to and runs again on the next tick. Waiting on every tick across
        # a fleet would be pure cost, so the resolve budget is zero there.
        env = dict(self.CRON_ENV, **self.FAST,
                   GETJSON_STALE=self.countdown("stale", -1))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(len(self.getjson_calls(log)), 1, msg=log)
        self.assertNotIn("Waited", result.stderr)

    def test_cron_read_failure_skips_instead_of_failing(self):
        # Not fire-once, so a persistent read failure stays skip-safe — but the
        # message must no longer claim nothing was pushed.
        env = dict(self.CRON_ENV, **self.FAST,
                   GETJSON_FAIL=self.countdown("fail", -1))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("Could not read Component JSON", result.stderr)
        self.assertIn("next scheduled run", result.stderr)
        self.assertNotIn("No pushed container image to scan", result.stderr)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_cli_error_is_surfaced_without_cobras_usage_block(self):
        # Dropping `2>/dev/null` is the point — the operator must see WHY the
        # read failed. But the real CLI prints ~18 lines of flag usage after
        # any error, so only the error itself is surfaced.
        self._stub("lunar", textwrap.dedent("""\
            #!/bin/sh
            if [ "$1" = "component" ] && [ "$2" = "get-json" ]; then
              printf 'GETJSON: %s\\n' "$*" >> "$CAPTURE"
              echo "Error: failed to fetch component JSON: rpc error: code = NotFound" >&2
              echo "Usage:" >&2
              echo "  lunar component get-json [flags]" >&2
              echo "      --git-sha string   The specific git SHA" >&2
              exit 1
            fi
            if [ "$1" = "sql" ]; then echo postgres://stub; fi
            """))
        env = dict(self.CRON_ENV, **self.FAST)
        result, _ = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("get-json: Error: failed to fetch component JSON", result.stderr)
        self.assertNotIn("Usage:", result.stderr)
        self.assertNotIn("--git-sha string", result.stderr)

class DbSourceTest(Base):
    """`db_auto_update` decides which vulnerability DB the image scans use. Off
    (the default) they scan the DB baked into the image. On, they download the
    current DB once per run and scan every image against it. A download that
    keeps failing fails the run, because a scan against the stale baked DB reads
    as clean."""

    IMAGES = ["earthly/lunar-hub:abc12345", "earthly/lunar-dashboards:abc12345"]
    TWO_IMAGE_JSON = json.dumps(
        {"containers": {"native": {"docker": {"cicd": {"cmds": [
            {"cmd": f"docker push {IMAGES[0]}"},
            {"cmd": f"docker push {IMAGES[1]}"},
        ]}}}}}
    )

    def setUp(self):
        super().setUp()
        self.fixture("main.json", self.TWO_IMAGE_JSON)
        # Logs the DB env on every call. `db update` fails while the countdown in
        # $DB_UPDATE_FAIL is non-zero (-1 = always).
        self._stub(
            "grype",
            textwrap.dedent(
                """\
                #!/bin/sh
                printf 'GRYPE: %s | cache=%s auto=%s\\n' "$*" "$GRYPE_DB_CACHE_DIR" "$GRYPE_DB_AUTO_UPDATE" >> "$CAPTURE"
                if [ "$1" = "db" ] && [ "$2" = "update" ]; then
                  if [ -n "$DB_UPDATE_FAIL" ] && [ -f "$DB_UPDATE_FAIL" ]; then
                    n=$(cat "$DB_UPDATE_FAIL")
                    if [ "$n" -ne 0 ]; then
                      [ "$n" -gt 0 ] && echo $((n - 1)) > "$DB_UPDATE_FAIL"
                      echo "failed to download the vulnerability DB" >&2
                      exit 1
                    fi
                  fi
                  exit 0
                fi
                cat "$MOCK_DIR/grype-results.json"
                """
            ),
        )

    def failing_db_updates(self, n):
        path = os.path.join(self.tmp, "db-update-fail")
        with open(path, "w") as f:
            f.write(str(n))
        return {"DB_UPDATE_FAIL": path}

    @staticmethod
    def grype_calls(log):
        return [ln[len("GRYPE: "):] for ln in log.splitlines() if ln.startswith("GRYPE:")]

    def env(self, **extra):
        return dict(self.CRON_ENV, LUNAR_CONTAINER_SCAN_TEST_BACKOFF_STEP="1", **extra)

    def test_baked_db_by_default(self):
        result, log = self.run_script(self.env())
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.grype_calls(log), [
            f"{ref} -o json | cache=/opt/grype/db auto=false" for ref in self.IMAGES])

    def test_auto_update_downloads_once_then_scans_every_image_against_it(self):
        result, log = self.run_script(self.env(LUNAR_VAR_DB_AUTO_UPDATE="true"))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.grype_calls(log), [
            "db update | cache=/var/tmp/lunar-grype-db auto=",
        ] + [f"{ref} -o json | cache=/var/tmp/lunar-grype-db auto=false" for ref in self.IMAGES])
        scan = self.collected(log, ".container_scan")
        self.assertEqual([i["image"] for i in scan["images"]], self.IMAGES)

    def test_a_transient_download_failure_is_retried(self):
        env = self.env(LUNAR_VAR_DB_AUTO_UPDATE="true", **self.failing_db_updates(1))
        result, log = self.run_script(env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        calls = self.grype_calls(log)
        self.assertEqual([c.split(" | ")[0] for c in calls],
                         ["db update", "db update"] + [f"{ref} -o json" for ref in self.IMAGES])

    def test_a_failed_download_fails_the_run_instead_of_scanning_stale(self):
        env = self.env(LUNAR_VAR_DB_AUTO_UPDATE="true", **self.failing_db_updates(-1))
        result, log = self.run_script(env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not scanning against the stale image-baked DB", result.stderr)
        self.assertEqual([c.split(" | ")[0] for c in self.grype_calls(log)], ["db update"] * 3)
        self.assertIsNone(self.collected(log, ".container_scan"))

    def test_nothing_pushed_downloads_nothing(self):
        self.fixture("main.json", self.NO_PUSH_JSON)
        result, log = self.run_script(self.env(LUNAR_VAR_DB_AUTO_UPDATE="true"))
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.grype_calls(log), [])


if __name__ == "__main__":
    unittest.main()
