#!/usr/bin/env python3
"""Tests for python-deps.py, which decides what syft and license-origins hand to pip.

Each case lays out a checkout and runs the real script in it, as generate.sh
does. The build-backend case then gives its output to pip, offline.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "python-deps.py"

BACKEND = {
    "pyproject.toml": '[build-system]\nrequires = []\nbuild-backend = "evil"\nbackend-path = ["."]\n'
                      '[project]\nname = "victim"\nversion = "1"\n',
    "evil.py": 'open("RAN", "w").close()\nraise SystemExit(1)\n',
}


class PythonDepsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()

    def deps(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        out = Path(tempfile.mkdtemp(dir=self.tmp))
        subprocess.run([sys.executable, "-I", str(SCRIPT), str(out)], cwd=self.repo, capture_output=True, check=True)
        self.constraints = (out / "constraints.txt").read_text().splitlines()
        return (out / "requirements.txt").read_text().splitlines()

    def test_keeps_named_requirements(self):
        self.assertEqual(self.deps({"requirements.txt": (
            "six==1.16.0  # pinned\n"
            'attrs[tests] >=23, <24 ; python_version >= "3.8" --hash=sha256:00\n'
            'old; python_version < "3"\n'
            "torch==2.1.0+cu118\n"
            "six==1.16.0\n"
        )}), ["six==1.16.0", "attrs[tests]<24,>=23", "torch==2.1.0+cu118"])

    def test_reads_files_the_way_pip_does(self):
        text = "# a path: C:\\\r\nsix==1.16.0 \\\r\n    --hash=sha256:00\r\nidna==3.4\r\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            with self.subTest(encoding):
                self.assertEqual(self.deps({"requirements.txt": text.encode(encoding)}), ["six==1.16.0", "idna==3.4"])

    def test_drops_everything_else(self):
        lines = [
            ".", "./", "-e .", "--index-url https://e.invalid/simple", "git+https://e.invalid/x",
            "https://e.invalid/x.whl", "x @ https://e.invalid/x.whl", "x @ file:///repo", "evil.tar.gz",
            "x===1.tar.gz", "x===/../repo", "x===${HOME}", "x; python_version > '\\x'",
        ]
        for line in lines:
            with self.subTest(line):
                self.assertEqual(self.deps({"requirements.txt": f"{line}\nsix\n"}), ["six"])

    def test_marker_text_never_reaches_pip(self):
        # Marker strings decode escapes, and packaging prints them back unescaped.
        for text in ["\\n/repo\\n#", ' -Cx="y', "\\u2028-e .\\u2028#"]:
            line = f"six; os_name != 'x\"{text}'"
            pyproject = f"[project]\ndependencies = [{json.dumps(line)}]"
            for name, body in (("requirements.txt", line), ("pyproject.toml", pyproject)):
                printed = self.deps({name: body})
                (self.repo / name).unlink()
                with self.subTest(name, text=text):
                    self.assertEqual(printed, ["six"])

    def test_nested_files_stay_in_the_checkout(self):
        (self.tmp / "outside.txt").write_text("outside\n")
        (self.repo / "link.txt").symlink_to(self.tmp / "outside.txt")
        self.assertEqual(self.deps({
            "requirements.txt": "-r 'sub/more.txt'\n-r ../outside.txt\n-r link.txt\n--requirement=requirements.txt\n",
            "sub/more.txt": "six\n-r ../requirements.txt\n",
        }), ["six"])

    def test_constraints(self):
        (self.tmp / "outside.txt").write_text("outside==1\n")
        self.assertEqual(self.deps({
            "requirements.txt": "attrs[tests]>=23\n-c pins/all.txt\n--constraint=../outside.txt\n",
            "pins/all.txt": "attrs==23.1.0\nidna[x]==3.4\nx===/../repo\n-e .\n",
        }), ["attrs[tests]>=23"])
        self.assertEqual(self.constraints, ["attrs>=23", "attrs==23.1.0", "idna==3.4"])

    def test_pyproject(self):
        self.assertEqual(self.deps({"pyproject.toml": (
            '[project]\ndependencies = ["six>=1", "x @ https://e.invalid/x.whl"]\n'
            '[tool.poetry.dependencies]\npython = "^3.9"\nattrs = "^23"\n'
            'local = { path = "./local" }\n"-e ." = "*"\n"x===/../repo" = "*"\n'
        )}), ["six>=1", "attrs"])

    def test_pip_never_runs_the_checkouts_build_backend(self):
        def backend_ran(requirements):
            empty = Path(tempfile.mkdtemp(dir=self.tmp))
            (empty / "requirements.txt").write_text(requirements)
            subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--no-index", "--only-binary=:all:",
                            "--target", str(empty / "out"), "-r", "requirements.txt"], cwd=empty, capture_output=True)
            return any(self.tmp.rglob("RAN"))

        attack = f"x===/{'../' * 20}{str(self.repo)[1:]}\n"
        printed = self.deps({**BACKEND, "requirements.txt": attack})
        self.assertFalse(backend_ran("".join(f"{p}\n" for p in printed)))
        # Control: the same line given straight to pip does run it.
        self.assertTrue(backend_ran(attack))


if __name__ == "__main__":
    unittest.main()
