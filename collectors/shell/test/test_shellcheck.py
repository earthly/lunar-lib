#!/usr/bin/env python3
"""Tests for the shell collector's shellcheck sub-collector.

The real shellcheck.sh runs as a subprocess with `shellcheck` and `lunar`
stubbed on PATH. The shellcheck stub prints the JSON in $SC_FIXTURE; the
lunar stub logs each `collect` path and its piped payload to $CAPTURE.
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

# Linux MAX_ARG_STRLEN: each argv or env string, with its terminating NUL,
# must fit in this many bytes.
MAX_ARG_STRLEN = 131072

# Environment that makes python3 decode stdin strictly as UTF-8.
STRICT_UTF8_ENV = {"LANG": "en_US.UTF-8"}
UNSET_FOR_LOCALE = ("LC_ALL", "LC_CTYPE", "PYTHONUTF8", "PYTHONIOENCODING")

LEVELS = ["error", "warning", "info", "style"]


def finding(i, level):
    return {
        "file": f"scripts/s{i % 40}.sh",
        "line": i + 1,
        "endLine": i + 1,
        "column": 3,
        "endColumn": 9,
        "level": level,
        "code": 2086,
        "message": "Double quote to prevent globbing and word splitting.",
        "fix": None,
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="shellcheck-test-")
        self.bin = os.path.join(self.tmp, "bin")
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.bin)
        os.makedirs(self.work)
        self.capture = os.path.join(self.tmp, "collect.log")
        self.fixture = os.path.join(self.tmp, "shellcheck.json")
        self.set_findings("[]")
        self._stub(
            "lunar",
            textwrap.dedent(
                """\
                #!/bin/sh
                if [ "$1" = "collect" ]; then
                  path=""
                  next=""
                  for a in "$@"; do
                    if [ "$next" = "1" ]; then path="$a"; next=""; continue; fi
                    if [ "$a" = "-j" ]; then next=1; fi
                  done
                  payload=$(cat)
                  printf 'COLLECT %s\\n%s\\nENDCOLLECT\\n' "$path" "$payload" >> "$CAPTURE"
                fi
                exit 0
                """
            ),
        )
        self._stub(
            "shellcheck",
            textwrap.dedent(
                """\
                #!/bin/sh
                if [ "$1" = "--version" ]; then
                  printf 'ShellCheck - shell script analysis tool\\nversion: 0.11.0\\n'
                  exit 0
                fi
                out=$(cat "$SC_FIXTURE")
                printf '%s' "$out"
                if [ -z "$out" ] || [ "$out" = "[]" ]; then exit 0; fi
                exit 1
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

    def set_findings(self, raw):
        if isinstance(raw, str):
            raw = raw.encode()
        with open(self.fixture, "wb") as f:
            f.write(raw)

    def script(self, name="deploy.sh"):
        path = os.path.join(self.work, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("#!/bin/bash\necho $1\n")

    def env(self, extra=None):
        env = {
            k: v for k, v in os.environ.items() if not k.startswith("LUNAR_VAR_")
        }
        if extra:
            for k in UNSET_FOR_LOCALE:
                env.pop(k, None)
            env.update(extra)
        env["PATH"] = self.bin + os.pathsep + env["PATH"]
        env["CAPTURE"] = self.capture
        env["SC_FIXTURE"] = self.fixture
        return env

    def run_collector(self, extra_env=None):
        proc = subprocess.run(
            ["bash", os.path.join(COLLECTOR, "shellcheck.sh")],
            cwd=self.work,
            env=self.env(extra_env),
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            proc.returncode, 0, f"collector exited {proc.returncode}: {proc.stderr}"
        )
        return proc

    def collected(self):
        """Map of collected path -> parsed JSON payload."""
        if not os.path.exists(self.capture):
            return {}
        out = {}
        path = None
        payload = []
        with open(self.capture, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.startswith("COLLECT "):
                    path = line[len("COLLECT "):]
                    payload = []
                elif line == "ENDCOLLECT":
                    out[path] = json.loads("\n".join(payload))
                    path = None
                elif path is not None:
                    payload.append(line)
        return out


class TestNoScripts(Base):
    def test_writes_nothing(self):
        proc = self.run_collector()
        self.assertEqual(self.collected(), {})
        self.assertIn("No shell scripts detected", proc.stderr)


class TestClean(Base):
    def test_empty_array(self):
        self.script()
        self.run_collector()
        out = self.collected()
        self.assertEqual(out[".lang.shell.lint"]["warnings"], [])
        native = out[".lang.shell.native.shellcheck"]
        self.assertTrue(native["passed"])
        self.assertEqual(native["version"], "0.11.0")
        self.assertEqual(native["files_checked"], 1)
        for level in LEVELS:
            self.assertEqual(native[f"{level}_count"], 0)

    def test_empty_output_treated_as_clean(self):
        self.script()
        self.set_findings("")
        self.run_collector()
        native = self.collected()[".lang.shell.native.shellcheck"]
        self.assertTrue(native["passed"])
        self.assertEqual(self.collected()[".lang.shell.lint"]["warnings"], [])


class TestFindings(Base):
    def test_warning_normalized(self):
        self.script()
        self.set_findings(json.dumps([finding(0, "warning")]))
        self.run_collector()
        out = self.collected()
        self.assertEqual(
            out[".lang.shell.lint"],
            {
                "warnings": [
                    {
                        "file": "scripts/s0.sh",
                        "line": 1,
                        "column": 3,
                        "message": "Double quote to prevent globbing and word splitting.",
                        "linter": "shellcheck",
                        "severity": "warning",
                        "code": "SC2086",
                    }
                ],
                "linters": ["shellcheck"],
                "source": {"tool": "shellcheck", "integration": "code"},
            },
        )
        native = out[".lang.shell.native.shellcheck"]
        self.assertFalse(native["passed"])
        self.assertEqual(native["warning_count"], 1)

    def test_output_larger_than_one_argv_string(self):
        """Findings past Linux's 128 KiB per-argument cap are still parsed."""
        self.script("a.sh")
        self.script("lib/b.bash")
        n = 1200
        findings = [finding(i, LEVELS[i % 4]) for i in range(n)]
        raw = json.dumps(findings)
        self.assertGreater(len(raw.encode()), MAX_ARG_STRLEN)
        self.set_findings(raw)

        self.run_collector()
        out = self.collected()
        warnings = out[".lang.shell.lint"]["warnings"]
        self.assertEqual(len(warnings), n)
        self.assertEqual([w["line"] for w in warnings], list(range(1, n + 1)))
        self.assertEqual(warnings[-1]["severity"], LEVELS[(n - 1) % 4])
        native = out[".lang.shell.native.shellcheck"]
        self.assertFalse(native["passed"])
        self.assertEqual(native["files_checked"], 2)
        for level in LEVELS:
            self.assertEqual(native[f"{level}_count"], n // 4)

    def test_non_utf8_file_name_under_strict_locale(self):
        """A non-UTF-8 file name is parsed under a strict UTF-8 locale."""
        probe = subprocess.run(
            ["python3", "-c", "import sys; print(sys.stdin.errors)"],
            env=self.env(STRICT_UTF8_ENV),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(probe.stdout.strip(), "strict")

        self.script()
        f = finding(0, "error")
        f["file"] = "bad-NAME.sh"
        raw = json.dumps([f, finding(1, "info")]).encode()
        self.set_findings(raw.replace(b"NAME", b"\xed\xb3\xa9"))

        self.run_collector(STRICT_UTF8_ENV)
        out = self.collected()
        warnings = out[".lang.shell.lint"]["warnings"]
        self.assertEqual(len(warnings), 2)
        # jq turns the undecodable bytes into U+FFFD.
        self.assertEqual(warnings[0]["file"], "bad-\ufffd\ufffd\ufffd.sh")
        native = out[".lang.shell.native.shellcheck"]
        self.assertEqual(native["error_count"], 1)
        self.assertEqual(native["info_count"], 1)


if __name__ == "__main__":
    unittest.main()
