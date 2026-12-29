#!/usr/bin/env python3
"""Tests for the `.sca` findings the grype `auto` / `rescan` collector writes.

auto.sh runs `grype dir:.` and normalizes the matches into `.sca`. The tests stub
`grype` (canned scan results) and `lunar` (logs every `collect` payload to
$CAPTURE) on PATH and drive the real script as a subprocess.
"""

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(__file__)
AUTO = os.path.abspath(os.path.join(HERE, "..", "auto.sh"))

if not os.path.exists(AUTO):
    raise FileNotFoundError(f"{AUTO} is missing: the Earthfile test target must COPY auto.sh")


class AutoFindingsTest(unittest.TestCase):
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
    # A match with neither: no fix.available, no cvss, no related ids.
    PLAIN_MATCH = {
        "vulnerability": {"id": "CVE-2026-0001", "severity": "High", "description": "curl flaw",
                          "fix": {"state": "fixed", "versions": ["8.2.0"]}},
        "artifact": {"name": "curl", "version": "8.1.0", "type": "deb"},
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="grype-auto-test-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.capture = os.path.join(self.tmp, "collect.log")
        self.results = os.path.join(self.tmp, "grype-results.json")
        # lunar stub: log each `collect` call's args and piped payload.
        self._stub(
            "lunar",
            textwrap.dedent(
                """\
                #!/bin/sh
                printf 'ARGS: %s\\n' "$*" >> "$CAPTURE"
                data="$(cat)"
                if [ -n "$data" ]; then printf 'STDIN: %s\\n' "$data" >> "$CAPTURE"; fi
                """
            ),
        )
        # grype stub: emit the canned scan results.
        self._stub("grype", '#!/bin/sh\ncat "$RESULTS"\n')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(body)
        os.chmod(path, 0o755)

    def collected(self, path):
        """The payload the script wrote to `path` via `lunar collect -j <path> -`."""
        with open(self.capture) as f:
            lines = f.read().splitlines()
        for i, ln in enumerate(lines):
            if ln.startswith("ARGS:") and f" {path} " in ln + " ":
                for nxt in lines[i + 1 :]:
                    if nxt.startswith("STDIN: "):
                        return json.loads(nxt[len("STDIN: ") :])
                    if nxt.startswith("ARGS:"):
                        break
        return None

    def scan(self, matches):
        with open(self.results, "w") as f:
            json.dump({"descriptor": {"version": "0.120.1"}, "matches": matches}, f)
        result = subprocess.run(
            ["bash", AUTO],
            cwd=self.tmp,
            env={"PATH": self.bin + ":" + os.environ["PATH"], "CAPTURE": self.capture,
                 "RESULTS": self.results},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        sca = self.collected(".sca")
        self.assertIsNotNone(sca, msg=result.stderr)
        return sca

    def test_fix_dates_and_cvss_are_copied_onto_the_finding(self):
        [finding] = self.scan([self.MATCH])["findings"]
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
            "fixable", "aliases", "fix_dates", "cvss"])

    def test_both_are_absent_when_grype_reports_neither(self):
        sca = self.scan([self.PLAIN_MATCH])
        del sca["source"]
        self.assertEqual(sca, {
            "vulnerabilities": {"critical": 0, "high": 1, "medium": 0, "low": 0, "total": 1},
            "findings": [{
                "severity": "high", "package": "curl", "version": "8.1.0", "ecosystem": "deb",
                "cve": "CVE-2026-0001", "title": "curl flaw", "fix_version": "8.2.0",
                "fixable": True}],
            "summary": {"has_critical": False, "has_high": True, "all_fixable": True}})

    def test_a_distro_record_repeating_the_nvd_score_is_written_once(self):
        nvd = {"source": "nvd@nist.gov", "type": "Primary", "version": "3.1", "metrics": {"baseScore": 7.5}}
        match = {"vulnerability": {"id": "CVE-2099-0001", "severity": "High",
                                   "fix": {"state": "fixed", "versions": ["1.0.1"]}, "cvss": [nvd]},
                 "relatedVulnerabilities": [{"id": "CVE-2099-0001", "cvss": [nvd]}],
                 "artifact": {"name": "libexample", "version": "1.0.0", "type": "deb"}}
        [finding] = self.scan([match])["findings"]
        self.assertEqual(finding["cvss"], [
            {"id": "CVE-2099-0001", "source": "nvd@nist.gov", "type": "Primary", "version": "3.1", "score": 7.5}])

    def test_empty_lists_are_omitted_not_written_empty(self):
        match = json.loads(json.dumps(self.MATCH))
        match["vulnerability"]["fix"]["available"] = []
        match["vulnerability"]["cvss"] = []
        match["relatedVulnerabilities"][0]["cvss"] = []
        [finding] = self.scan([match])["findings"]
        self.assertNotIn("fix_dates", finding)
        self.assertNotIn("cvss", finding)


if __name__ == "__main__":
    unittest.main()
