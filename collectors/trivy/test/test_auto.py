#!/usr/bin/env python3
"""Tests for the `.sca` findings the trivy `auto` / `rescan` collector writes.

auto.sh runs `trivy fs` and normalizes the vulnerabilities into `.sca`. The tests
stub `trivy` (a version plus canned scan results) and `lunar` (logs every
`collect` payload to $CAPTURE) on PATH and drive the real script as a subprocess.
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
    """Each finding carries the V3 and V4 CVSS base scores trivy reports per source,
    the version read off the vector. V2 is ignored, and the key is omitted, never
    written empty, when nothing is left."""

    VULN = {
        "Severity": "HIGH", "PkgName": "golang.org/x/net", "InstalledVersion": "v0.10.0",
        "VulnerabilityID": "CVE-2023-39325", "Title": "rapid stream resets", "FixedVersion": "0.17.0",
        "VendorIDs": ["GHSA-4374-p667-p6c8"],
        "CVSS": {
            "nvd": {"V2Vector": "AV:N/AC:L/Au:N/C:N/I:N/A:P", "V2Score": 5,
                    "V3Vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H", "V3Score": 7.5},
            "ghsa": {"V3Vector": "CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H", "V3Score": 7.5,
                     "V40Vector": "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:N/VA:H/SC:N/SI:N/SA:N",
                     "V40Score": 8.7},
            "redhat": {"V3Score": 5.9},
            "bitnami": {"V2Vector": "AV:N/AC:L/Au:N/C:N/I:N/A:C", "V2Score": 7.8},
        },
    }
    # A vulnerability trivy reports no CVSS for.
    PLAIN_VULN = {
        "Severity": "HIGH", "PkgName": "curl", "InstalledVersion": "8.1.0",
        "VulnerabilityID": "CVE-2026-0001", "Title": "curl flaw", "FixedVersion": "8.2.0",
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="trivy-auto-test-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.capture = os.path.join(self.tmp, "collect.log")
        self.results = os.path.join(self.tmp, "trivy-results.json")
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
        # trivy stub: report a version, and emit the canned scan results.
        self._stub(
            "trivy",
            textwrap.dedent(
                """\
                #!/bin/sh
                if [ "$1" = "version" ]; then echo '{"Version":"0.76.1"}'; exit 0; fi
                cat "$RESULTS"
                """
            ),
        )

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

    def scan(self, vulns):
        with open(self.results, "w") as f:
            json.dump({"Results": [{"Type": "gomod", "Vulnerabilities": vulns}]}, f)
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

    def test_v3_and_v4_scores_are_copied_per_source(self):
        [finding] = self.scan([self.VULN])["findings"]
        # A V3 score with no vector prefix to read the minor version from is "3".
        self.assertEqual(finding["cvss"], [
            {"id": "CVE-2023-39325", "source": "nvd", "version": "3.1", "score": 7.5},
            {"id": "CVE-2023-39325", "source": "ghsa", "version": "3.0", "score": 7.5},
            {"id": "CVE-2023-39325", "source": "ghsa", "version": "4.0", "score": 8.7},
            {"id": "CVE-2023-39325", "source": "redhat", "version": "3", "score": 5.9}])
        # Appended after the existing keys, which keep their order.
        self.assertEqual(list(finding), [
            "severity", "package", "version", "ecosystem", "cve", "title", "fix_version",
            "fixable", "aliases", "cvss"])

    def test_cvss_is_absent_when_trivy_reports_none(self):
        sca = self.scan([self.PLAIN_VULN])
        del sca["source"]
        self.assertEqual(sca, {
            "vulnerabilities": {"critical": 0, "high": 1, "medium": 0, "low": 0, "total": 1},
            "findings": [{
                "severity": "high", "package": "curl", "version": "8.1.0", "ecosystem": "gomod",
                "cve": "CVE-2026-0001", "title": "curl flaw", "fix_version": "8.2.0",
                "fixable": True}],
            "summary": {"has_critical": False, "has_high": True, "all_fixable": True}})

    def test_v2_only_scores_are_omitted_not_written_empty(self):
        vuln = dict(self.VULN, CVSS={"bitnami": self.VULN["CVSS"]["bitnami"]})
        [finding] = self.scan([vuln])["findings"]
        self.assertNotIn("cvss", finding)


if __name__ == "__main__":
    unittest.main()
