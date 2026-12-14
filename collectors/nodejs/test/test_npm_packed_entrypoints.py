#!/usr/bin/env python3
"""Tests for the nodejs collector's npm-packed-entrypoints sub-collector.

Each test packs a small package, runs npm-packed-entrypoints.sh the way the Lunar
agent runs a command hook, with `lunar` stubbed, and reads back what it collected.
The end-to-end tests pack with the real npm and load the result with the real
Node.js. The others build the archive with tarfile, laid out as npm lays it out,
which is much faster.
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "npm-packed-entrypoints.sh")
BASH = shutil.which("bash")
NPM_DIR = os.path.dirname(shutil.which("npm"))

# The CI context the Lunar agent exports to a command hook on GitHub Actions.
CI_CONTEXT = {
    "LUNAR_CI_PIPELINE_NAME": "CI",
    "LUNAR_CI_PIPELINE_RUN_ID": "36909154652",
    "LUNAR_CI_PIPELINE_RUN_ATTEMPT": "2",
    "LUNAR_CI_JOB_NAME": "pack",
    "LUNAR_CI_STEP_INDEX": "5",
}
RUN = {"pipeline": "CI", "run_id": "36909154652", "attempt": 2, "job": "pack", "step": 5}
SOURCE = {"tool": "npm", "integration": "ci"}


def agent_status(code, signal=None):
    """CI_CONTEXT from an agent that reports how the command ended. Older agents don't."""
    status = {"LUNAR_CI_COMMAND_EXIT_CODE": code}
    if signal is not None:
        status["LUNAR_CI_COMMAND_EXIT_SIGNAL"] = signal
    return dict(CI_CONTEXT, **status)

# A library with one public import, loadable with import and with require.
BUTTON = {
    "name": "@acme/ui",
    "version": "1.0.0",
    "files": ["dist/button.mjs", "dist/button.cjs"],
    "exports": {"./button": {"import": "./dist/button.mjs", "require": "./dist/button.cjs"}},
}
BUTTON_FILES = {
    "dist/button.mjs": "export const button = 'esm';\n",
    "dist/button.cjs": "exports.button = 'cjs';\n",
}
MISSING_IMPORT = {"field": "exports", "key": "./button", "condition": "import", "target": "./dist/button.mjs"}


def write_tree(root, files):
    for path, content in files.items():
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(content)


def tar_pack(dest, manifest, files=(), name="pkg-1.0.0.tgz"):
    """Write <dest>/<name> holding package/package.json and package/<file> for each file."""
    os.makedirs(dest, exist_ok=True)
    members = {"package.json": manifest if isinstance(manifest, str) else json.dumps(manifest)}
    members.update({path: "" for path in files})
    with tarfile.open(os.path.join(dest, name), "w:gz") as tar:
        for path, content in members.items():
            data = content.encode()
            info = tarfile.TarInfo("package/" + path)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return os.path.join(dest, name)


def sha256(path):
    with open(path, "rb") as f:
        return "sha256:" + hashlib.sha256(f.read()).hexdigest()


class HookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="npm-packed-entrypoints-")
        self.work = os.path.join(self.tmp, "work")
        self.out = os.path.join(self.work, "out")
        self.bin = os.path.join(self.tmp, "bin")
        self.capture = os.path.join(self.tmp, "collected")
        os.makedirs(self.work)
        os.makedirs(self.bin)
        stub = os.path.join(self.bin, "lunar")
        with open(stub, "w") as f:
            # Called as: lunar collect -j <path> <json>
            f.write('#!/bin/bash\nprintf \'%s\\t%s\\n\' "$3" "$4" >> "$CAPTURE"\n')
        os.chmod(stub, 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def hook(self, command=("npm", "pack"), destination="out", path=None, bin_dir=NPM_DIR, ci=CI_CONTEXT, script=SCRIPT, cwd=None):
        """Run the hook for `command` and return the records it collected."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("LUNAR_CI_", "LUNAR_VAR_"))}
        env["PATH"] = self.bin + os.pathsep + (env["PATH"] if path is None else path)
        env["CAPTURE"] = self.capture
        env["LUNAR_CI_COMMAND"] = json.dumps(list(command))
        env["LUNAR_CI_COMMAND_BIN_DIR"] = bin_dir
        env.update(ci)
        if destination is not None:
            env["LUNAR_VAR_PACK_DESTINATION"] = destination
        proc = subprocess.run([BASH, script], cwd=cwd or self.work, env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        if not os.path.exists(self.capture):
            return []
        records = []
        with open(self.capture) as f:
            for line in f:
                path_written, value = line.rstrip("\n").split("\t", 1)
                self.assertEqual(path_written, ".lang.nodejs.packed_packages")
                records.extend(json.loads(value))
        os.remove(self.capture)
        return records

    def inspect(self, manifest, files=()):
        """Pack manifest and files with tarfile and return the one record the hook collects."""
        shutil.rmtree(self.out, ignore_errors=True)
        tar_pack(self.out, manifest, files)
        (record,) = self.hook()
        return record

    def error(self, **kwargs):
        (record,) = self.hook(**kwargs)
        return record.get("error", "")


class RealNpmPackTest(HookTest):
    """Packed by npm, then loaded by Node.js the way a consumer would."""

    def pack(self, manifest, files):
        write_tree(self.work, dict(files, **{"package.json": json.dumps(manifest)}))
        os.makedirs(self.out)
        subprocess.run(["npm", "pack", "--pack-destination", "out"], cwd=self.work, check=True, capture_output=True)
        (name,) = os.listdir(self.out)
        return os.path.join(self.out, name)

    def loads(self, archive):
        """Unpack the archive as an installed dependency; report whether import and require load it."""
        installed = os.path.join(self.tmp, "consumer", "node_modules", "@acme", "ui")
        os.makedirs(installed)
        subprocess.run(["tar", "-xzf", archive, "-C", installed, "--strip-components=1"], check=True)
        consumer = os.path.join(self.tmp, "consumer")
        scripts = {"import": ["--input-type=module", "-e", "import '@acme/ui/button'"], "require": ["-e", "require('@acme/ui/button')"]}
        return {how: subprocess.run(["node", *args], cwd=consumer, capture_output=True).returncode == 0 for how, args in scripts.items()}

    def test_complete_package_records_nothing_missing(self):
        archive = self.pack(BUTTON, BUTTON_FILES)
        self.assertEqual(
            self.hook(("npm", "pack", "--pack-destination", "out")),
            [
                {
                    "archive": "acme-ui-1.0.0.tgz",
                    "source": SOURCE,
                    **RUN,
                    "digest": sha256(archive),
                    "name": "@acme/ui",
                    "version": "1.0.0",
                    "checked_target_count": 2,
                    "missing_targets": [],
                    "unsupported_targets": [],
                }
            ],
        )
        self.assertEqual(self.loads(archive), {"import": True, "require": True})

    def test_file_left_out_of_files_is_missing_and_breaks_that_import_only(self):
        archive = self.pack(dict(BUTTON, files=["dist/button.cjs"]), BUTTON_FILES)
        (record,) = self.hook()
        self.assertEqual(record["checked_target_count"], 2)
        self.assertEqual(record["missing_targets"], [MISSING_IMPORT])
        self.assertEqual(self.loads(archive), {"import": False, "require": True})

    def test_main_and_bin_the_build_never_created_are_missing(self):
        # npm packs a file that main or bin names even when `files` leaves it out,
        # so these go missing only when the build doesn't produce them.
        manifest = dict(BUTTON, main="./dist/index.cjs", bin={"acme-ui": "./dist/cli.cjs"})
        self.pack(manifest, BUTTON_FILES)
        (record,) = self.hook()
        self.assertEqual(record["checked_target_count"], 4)
        self.assertEqual(
            record["missing_targets"],
            [{"field": "main", "target": "./dist/index.cjs"}, {"field": "bin", "key": "acme-ui", "target": "./dist/cli.cjs"}],
        )

    def test_reported_success_is_inspected_as_before(self):
        archive = self.pack(BUTTON, BUTTON_FILES)
        command = ("npm", "pack", "--pack-destination", "out")
        (unknown,) = self.hook(command)
        (record,) = self.hook(command, ci=agent_status("0"))
        self.assertEqual(record, unknown)
        self.assertEqual((record["digest"], record["missing_targets"]), (sha256(archive), []))

    def test_failed_pack_next_to_a_leftover_archive(self):
        # A complete archive from an earlier pack, then a pack whose prepack script fails.
        leftover = tar_pack(self.out, BUTTON, BUTTON_FILES, name="acme-ui-1.0.0.tgz")
        manifest = dict(BUTTON, scripts={"prepack": "exit 3"})
        write_tree(self.work, dict(BUTTON_FILES, **{"package.json": json.dumps(manifest)}))
        command = ("npm", "pack", "--pack-destination", "out")
        npm = subprocess.run(command, cwd=self.work, capture_output=True)
        self.assertNotEqual(npm.returncode, 0)
        self.assertEqual(os.listdir(self.out), ["acme-ui-1.0.0.tgz"])
        # An agent that doesn't report the exit status can only read the leftover.
        (unknown,) = self.hook(command)
        self.assertEqual((unknown["digest"], unknown["missing_targets"]), (sha256(leftover), []))
        (record,) = self.hook(command, ci=agent_status(str(npm.returncode)))
        self.assertEqual(record, {"source": SOURCE, **RUN, "error": f"npm pack failed (exit {npm.returncode})"})


class RealNpmWorkspacePackTest(HookTest):
    def test_every_workspace_archive_is_checked_and_the_broken_one_is_named(self):
        icons = dict(BUTTON, name="@acme/icons", files=["dist/button.cjs"])
        tree = {"package.json": json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]})}
        for directory, manifest in [("packages/ui", BUTTON), ("packages/icons", icons)]:
            tree[f"{directory}/package.json"] = json.dumps(manifest)
            tree.update({f"{directory}/{path}": content for path, content in BUTTON_FILES.items()})
        write_tree(self.work, tree)
        os.makedirs(self.out)
        command = ("npm", "pack", "--workspaces", "--pack-destination", "out")
        subprocess.run(command, cwd=self.work, check=True, capture_output=True)
        self.assertEqual(sorted(os.listdir(self.out)), ["acme-icons-1.0.0.tgz", "acme-ui-1.0.0.tgz"])
        records = {r["name"]: r for r in self.hook(command)}
        self.assertEqual(sorted(records), ["@acme/icons", "@acme/ui"])
        self.assertEqual(records["@acme/ui"]["missing_targets"], [])
        self.assertEqual(records["@acme/icons"]["missing_targets"], [MISSING_IMPORT])
        for name, record in records.items():
            self.assertEqual(record["archive"], name[1:].replace("/", "-") + "-1.0.0.tgz")
            self.assertEqual(({k: record[k] for k in RUN}, record["source"]), (RUN, SOURCE))


class ManifestShapeTest(HookTest):
    def assert_inspection(self, manifest, files, checked, missing=(), unsupported=()):
        record = self.inspect(dict({"name": "pkg", "version": "1.0.0"}, **manifest), files)
        self.assertNotIn("error", record)
        self.assertEqual(
            (record["checked_target_count"], record["missing_targets"], record["unsupported_targets"]),
            (checked, list(missing), list(unsupported)),
        )

    def test_main_resolves_the_way_require_does(self):
        for main, files in [
            ("./lib/index.js", ["lib/index.js"]),
            ("lib/index.js", ["lib/index.js"]),
            ("./lib/index", ["lib/index.js"]),
            ("./lib/data", ["lib/data.json"]),
            ("./build/addon", ["build/addon.node"]),
            ("./lib", ["lib/index.js"]),
            ("lib/", ["lib/index.js"]),
            (".", ["index.js"]),
        ]:
            with self.subTest(main=main):
                self.assert_inspection({"main": main}, files, checked=1)

    def test_main_that_resolves_to_nothing_is_missing(self):
        for main, files in [("./lib/index.js", ["lib/other.js"]), ("./lib", ["lib/main.js"]), ("./Index.js", ["index.js"])]:
            with self.subTest(main=main):
                self.assert_inspection({"main": main}, files, checked=1, missing=[{"field": "main", "target": main}])

    def test_bin_as_one_path_is_a_command_named_after_the_package(self):
        self.assert_inspection({"name": "@acme/cli", "bin": "./cli.js"}, ["cli.js"], checked=1)
        self.assert_inspection(
            {"name": "@acme/cli", "bin": "./cli.js"}, [], checked=1, missing=[{"field": "bin", "key": "cli", "target": "./cli.js"}]
        )

    def test_each_bin_command_is_checked(self):
        self.assert_inspection(
            {"bin": {"serve": "bin/serve.js", "build": "./bin/build.js"}},
            ["bin/serve.js"],
            checked=2,
            missing=[{"field": "bin", "key": "build", "target": "./bin/build.js"}],
        )

    def test_exports_shorthand_forms_describe_the_package_root(self):
        self.assert_inspection({"exports": "./index.js"}, ["index.js"], checked=1)
        self.assert_inspection({"exports": "./index.js"}, [], checked=1, missing=[{"field": "exports", "key": ".", "target": "./index.js"}])
        self.assert_inspection(
            {"exports": {"import": "./index.mjs", "default": "./index.js"}},
            ["index.js"],
            checked=2,
            missing=[{"field": "exports", "key": ".", "condition": "import", "target": "./index.mjs"}],
        )

    def test_nested_conditions_name_the_path_to_the_missing_file(self):
        self.assert_inspection(
            {"exports": {".": {"node": {"import": "./node.mjs", "require": "./node.cjs"}, "default": "./index.js"}}},
            ["node.cjs", "index.js"],
            checked=3,
            missing=[{"field": "exports", "key": ".", "condition": "node.import", "target": "./node.mjs"}],
        )

    def test_null_target_closes_a_subpath_and_is_not_a_failure(self):
        self.assert_inspection({"exports": {".": "./index.js", "./internal": None, "./x": {"node": None}}}, ["index.js"], checked=1)

    def test_entries_that_cannot_be_evaluated_are_listed_not_failed(self):
        self.assert_inspection(
            {
                "exports": {
                    ".": {"types": "./index.d.ts", "default": "./index.js"},
                    "./features/*": "./features/*.js",
                    "./icons": "./icons/*.js",
                    "./legacy/": "./legacy/",
                    "./fallback": ["./a.js", "./b.js"],
                    "./outside": "../outside.js",
                }
            },
            ["index.js"],
            checked=1,
            unsupported=[
                {"field": "exports", "key": ".", "condition": "types", "target": "./index.d.ts", "reason": "TypeScript type declaration"},
                {"field": "exports", "key": "./features/*", "reason": "subpath pattern"},
                {"field": "exports", "key": "./icons", "target": "./icons/*.js", "reason": "subpath pattern"},
                {"field": "exports", "key": "./legacy/", "reason": "subpath pattern"},
                {"field": "exports", "key": "./fallback", "reason": "list of fallback targets"},
                {"field": "exports", "key": "./outside", "target": "../outside.js", "reason": "not a file path starting with ./"},
            ],
        )

    def test_malformed_fields_are_listed_not_failed(self):
        self.assert_inspection(
            {"main": 7, "bin": ["cli.js"], "exports": {".": "./index.js", "import": "./index.mjs"}},
            [],
            checked=0,
            unsupported=[
                {"field": "main", "reason": "not a file path"},
                {"field": "bin", "reason": "not a path or a map of command names to paths"},
                {"field": "exports", "reason": "mixes subpaths and conditions"},
            ],
        )

    def test_package_that_declares_no_entry_points_checks_nothing(self):
        self.assert_inspection({}, ["index.js"], checked=0)

    def test_file_names_outside_ascii_are_matched(self):
        self.assert_inspection({"main": "./café/entrée.js"}, ["café/entrée.js"], checked=1)

    def test_name_and_version_come_from_the_packed_manifest(self):
        record = self.inspect({"name": "left-pad", "version": "2.0.0-rc.1"})
        self.assertEqual((record["name"], record["version"], record["archive"]), ("left-pad", "2.0.0-rc.1", "pkg-1.0.0.tgz"))


class CommandTest(HookTest):
    def setUp(self):
        super().setUp()
        tar_pack(self.out, {"name": "pkg", "version": "1.0.0"})

    def test_does_nothing_until_a_destination_is_configured(self):
        self.assertEqual(self.hook(destination=None), [])
        self.assertEqual(self.hook(destination=""), [])

    def test_commands_that_pack_no_local_package_are_left_alone(self):
        for command in [
            ("npm", "pack", "--dry-run"),
            ("npm", "pack", "--dry-run=true", "--json"),
            ("npm", "pack", "lodash@4.17.21"),
            ("npm", "pack", "@acme/ui"),
            ("npm", "pack", "./vendor/pkg-1.0.0.tgz"),
            ("npm", "pack", "./a", "./b"),
            ("npm", "install"),
            ("npm", "run", "pack"),
            ("npm", "--prefix", "pack", "install"),
            ("npm", "publish", "out/pkg-1.0.0.tgz"),
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.hook(command), [])

    def test_a_pack_of_one_local_package_is_inspected(self):
        for command in [
            ("npm", "pack"),
            ("npm", "pack", "."),
            ("npm", "pack", "./packages/ui"),
            ("/usr/local/bin/npm", "pack", "--json", "--ignore-scripts"),
            ("npm", "--loglevel", "error", "pack", "--dry-run=false"),
            ("npm", "pack", "--registry", "https://registry.example.com", "--no-dry-run"),
        ]:
            with self.subTest(command=command):
                (record,) = self.hook(command)
                self.assertEqual((record["archive"], record["checked_target_count"]), ("pkg-1.0.0.tgz", 0))

    def test_pack_destination_flag_wins_over_the_configured_destination(self):
        tar_pack(os.path.join(self.work, "release dir"), {"name": "flagged", "version": "1.0.0"})
        for command in [("npm", "pack", "--pack-destination", "release dir"), ("npm", "pack", "--pack-destination=release dir")]:
            with self.subTest(command=command):
                (record,) = self.hook(command)
                self.assertEqual(record["name"], "flagged")

    def test_workspace_packs_record_every_archive(self):
        tar_pack(self.out, {"name": "icons", "version": "1.0.0"}, name="icons-1.0.0.tgz")
        for command in [
            ("npm", "pack", "--workspaces"),
            ("npm", "pack", "-ws", "--include-workspace-root"),
            ("npm", "pack", "-w", "packages/ui", "-w", "packages/icons"),
            ("npm", "pack", "--workspace=packages/ui", "--pack-destination", "out"),
        ]:
            with self.subTest(command=command):
                self.assertEqual(sorted(r["name"] for r in self.hook(command)), ["icons", "pkg"])

    def test_absolute_destination(self):
        (record,) = self.hook(destination=self.out)
        self.assertEqual(record["name"], "pkg")

    def test_run_context_falls_back_when_the_agent_exports_none(self):
        (record,) = self.hook(ci={"LUNAR_CI_PIPELINE_RUN_ATTEMPT": "first"})
        self.assertEqual({k: record[k] for k in RUN}, {"pipeline": "", "run_id": "", "attempt": 1, "job": "", "step": 0})


class ArchiveTest(HookTest):
    def test_no_archive_is_an_error(self):
        # A failed npm pack into a new, empty directory looks like this.
        os.makedirs(self.out)
        for destination in ["out", "never-created"]:
            with self.subTest(destination=destination):
                (record,) = self.hook(destination=destination)
                self.assertIn(f"No .tgz archive in {destination} after npm pack", record["error"])
                self.assertNotIn("archive", record)
                self.assertEqual({k: record[k] for k in RUN}, RUN)

    def test_several_archives_are_an_error(self):
        # Nothing tells the hook which archive npm just wrote, so it doesn't guess.
        tar_pack(self.out, {"name": "old", "version": "1.0.0"}, name="pkg-1.0.0.tgz")
        tar_pack(self.out, {"name": "new", "version": "1.0.1"}, name="pkg-1.0.1.tgz")
        (record,) = self.hook()
        self.assertIn("2 .tgz archives in out after npm pack", record["error"])
        self.assertNotIn("archive", record)

    def test_unreadable_archive_is_an_error(self):
        os.makedirs(self.out)
        archive = os.path.join(self.out, "pkg-1.0.0.tgz")
        with open(archive, "w") as f:
            f.write("not a gzip stream")
        (record,) = self.hook()
        self.assertIn("tar could not read the archive", record["error"])
        self.assertEqual((record["archive"], record["digest"]), ("pkg-1.0.0.tgz", sha256(archive)))
        self.assertNotIn("checked_target_count", record)

    def test_archive_without_a_usable_manifest_is_an_error(self):
        os.makedirs(self.out)
        with tarfile.open(os.path.join(self.out, "pkg-1.0.0.tgz"), "w:gz") as tar:
            tar.addfile(tarfile.TarInfo("README.md"), io.BytesIO(b""))
        self.assertIn("no package/package.json", self.error())
        for manifest, message in [("{not json", "package.json could not be parsed"), ("[]", "package.json is not a JSON object")]:
            with self.subTest(manifest=manifest):
                tar_pack(self.out, manifest)
                self.assertIn(message, self.error())

    def test_missing_node_or_tar_is_an_error(self):
        tar_pack(self.out, {"name": "pkg", "version": "1.0.0"})
        empty = os.path.join(self.tmp, "empty")
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(empty)
        os.makedirs(tools)
        self.assertIn("Node.js was not found", self.error(path="", bin_dir=empty))
        for tool in ["node", "dirname"]:
            os.symlink(shutil.which(tool), os.path.join(tools, tool))
        self.assertIn("tar was not found on the runner", self.error(path=tools, bin_dir=empty))


class ExitStatusTest(HookTest):
    """How npm pack ended, as an agent that reports it sets it. Older agents leave it unset."""

    FAILED = {"source": SOURCE, **RUN, "error": "npm pack failed (exit 1)"}

    def leave_archive(self, name="acme-ui-1.0.0.tgz"):
        """An archive from an earlier pack, complete, so reading it would pass."""
        return tar_pack(self.out, BUTTON, BUTTON_FILES, name=name)

    def test_success_with_an_archive_is_inspected(self):
        archive = self.leave_archive()
        (record,) = self.hook(ci=agent_status("0"))
        self.assertNotIn("error", record)
        self.assertEqual((record["digest"], record["checked_target_count"], record["missing_targets"]), (sha256(archive), 2, []))

    def test_success_without_an_archive_is_not_reported_as_a_failed_pack(self):
        os.makedirs(self.out)
        for destination in ["out", "never-created"]:
            with self.subTest(destination=destination):
                (record,) = self.hook(destination=destination, ci=agent_status("0"))
                self.assertEqual(
                    record["error"],
                    f"npm pack succeeded but left no .tgz archive in {destination}. Point pack_destination at the directory npm packs into.",
                )

    def test_failure_is_reported_whether_or_not_an_archive_is_left(self):
        for leftover in [False, True]:
            with self.subTest(leftover=leftover):
                shutil.rmtree(self.out, ignore_errors=True)
                if leftover:
                    self.leave_archive()
                self.assertEqual(self.hook(ci=agent_status("1")), [self.FAILED])

    def test_failed_workspace_pack_reads_none_of_the_archives(self):
        self.leave_archive()
        tar_pack(self.out, dict(BUTTON, name="@acme/icons"), BUTTON_FILES, name="acme-icons-1.0.0.tgz")
        self.assertEqual(self.hook(("npm", "pack", "--workspaces"), ci=agent_status("1")), [self.FAILED])

    def test_failure_names_the_signal_that_killed_npm(self):
        self.leave_archive()
        for code, signal, message in [
            ("137", "9", "npm pack failed (exit 137, killed by signal 9)"),
            ("143", "15", "npm pack failed (exit 143, killed by signal 15)"),
            ("143", None, "npm pack failed (exit 143)"),
            ("1", "9", "npm pack failed (exit 1)"),
            ("137", "SIGKILL", "npm pack failed (exit 137)"),
        ]:
            with self.subTest(code=code, signal=signal):
                (record,) = self.hook(ci=agent_status(code, signal))
                self.assertEqual(record["error"], message)

    def test_success_does_not_loosen_which_archive_is_read(self):
        self.leave_archive()
        self.leave_archive("acme-ui-0.9.0.tgz")
        (record,) = self.hook(ci=agent_status("0"))
        self.assertIn("2 .tgz archives in out after npm pack", record["error"])

    def test_older_agent_keeps_the_fresh_directory_rule(self):
        # No status: an empty directory catches a failed pack, a leftover archive doesn't.
        os.makedirs(self.out)
        (record,) = self.hook()
        self.assertIn("No .tgz archive in out after npm pack. npm may have failed", record["error"])
        archive = self.leave_archive()
        (record,) = self.hook()
        self.assertEqual((record["digest"], record["missing_targets"]), (sha256(archive), []))

    def test_unusable_status_is_read_as_unknown(self):
        archive = self.leave_archive()
        for code in ["", "abc", "-1", "256", "01", "1.0", " 1", "1\n", "٣", "３"]:
            with self.subTest(code=code):
                (record,) = self.hook(ci=agent_status(code))
                self.assertNotIn("error", record)
                self.assertEqual(record["digest"], sha256(archive))

    def test_failure_of_a_command_it_does_not_inspect_records_nothing(self):
        self.leave_archive()
        for command in [("npm", "pack", "--dry-run"), ("npm", "pack", "lodash@4.17.21"), ("npm", "pack", "./a", "./b"), ("npm", "install")]:
            with self.subTest(command=command):
                self.assertEqual(self.hook(command, ci=agent_status("1")), [])
        self.assertEqual(self.hook(destination=None, ci=agent_status("1")), [])


if __name__ == "__main__":
    unittest.main()
