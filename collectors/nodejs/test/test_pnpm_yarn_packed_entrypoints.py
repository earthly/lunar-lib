#!/usr/bin/env python3
"""Tests for the nodejs collector's pnpm- and yarn-packed-entrypoints sub-collectors.

Each test packs with the real pnpm or Yarn, runs the hook script the way the Lunar
agent runs a command hook, with `lunar` stubbed, and reads back what it collected.
The tools are the ones the Earthfile's +test target installs and names in PNPM9,
PNPM10, PNPM_EXE (the standalone executable), YARN1 and YARN4.
"""

import json
import os
import shutil
import subprocess
import unittest

from test_npm_packed_entrypoints import BUTTON, BUTTON_FILES, MISSING_IMPORT, RUN, HookTest, sha256, tar_pack, write_tree

HERE = os.path.dirname(os.path.abspath(__file__))
PNPM_SCRIPT = os.path.join(HERE, "..", "pnpm-packed-entrypoints.sh")
YARN_SCRIPT = os.path.join(HERE, "..", "yarn-packed-entrypoints.sh")
TOOLS = {name: os.environ[name] for name in ("PNPM9", "PNPM10", "PNPM_EXE", "YARN1", "YARN4")}
TOOL_ENV = dict(os.environ, CI="1", YARN_ENABLE_TELEMETRY="0", npm_config_update_notifier="false")

# The button package with its public import moved by publishConfig to a file it
# doesn't pack. pnpm and Yarn 2+ pack the publishConfig values.
PUBLISHED = dict(
    BUTTON,
    exports={"./button": {"import": "./src/button.mjs", "require": "./dist/button.cjs"}},
    files=["src/button.mjs", "dist/button.cjs"],
    publishConfig={"exports": BUTTON["exports"]},
)
SOURCE_FILES = dict(BUTTON_FILES, **{"src/button.mjs": "export const button = 'src';\n"})
ICONS = dict(BUTTON, name="@acme/icons", files=["dist/button.cjs"])


class PackTest(HookTest):
    tool = "pnpm"

    def run_tool(self, name, *args, cwd=None):
        subprocess.run([TOOLS[name], *args], cwd=cwd or self.work, env=TOOL_ENV, check=True, capture_output=True)

    def package(self, directory, manifest, files=BUTTON_FILES):
        tree = {f"{directory}/{path}": content for path, content in files.items()}
        tree[f"{directory}/package.json"] = json.dumps(manifest)
        write_tree(self.work, tree)

    def workspace(self):
        """A workspace of two packages: ui ships its button, icons leaves the import file out."""
        write_tree(self.work, {
            "package.json": json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}),
            "pnpm-workspace.yaml": "packages:\n  - packages/*\n",
        })
        self.package("packages/ui", BUTTON)
        self.package("packages/icons", ICONS)

    def collect(self, command, **kwargs):
        """Run the hook as the agent would after `command`, whose first word names a tool in TOOLS."""
        script = PNPM_SCRIPT if self.tool == "pnpm" else YARN_SCRIPT
        binary = TOOLS[command[0]]
        return self.hook((binary, *command[1:]), script=script, bin_dir=os.path.dirname(binary), **kwargs)

    def assert_record(self, record, archive, missing=()):
        self.assertEqual(record["source"], {"tool": self.tool, "integration": "ci"})
        self.assertEqual({k: record[k] for k in RUN}, RUN)
        self.assertEqual((record["archive"], record["missing_targets"]), (archive, list(missing)))
        self.assertNotIn("error", record)


class PnpmTest(PackTest):
    def test_publish_config_is_what_gets_checked(self):
        for name in ("PNPM9", "PNPM10"):
            with self.subTest(pnpm=name):
                shutil.rmtree(self.work)
                self.package(".", PUBLISHED, SOURCE_FILES)
                self.run_tool(name, "pack", "--pack-destination", "out")
                (record,) = self.collect((name, "pack", "--pack-destination", "out"))
                self.assert_record(record, "acme-ui-1.0.0.tgz", [MISSING_IMPORT])
                self.assertEqual(record["digest"], sha256(os.path.join(self.out, "acme-ui-1.0.0.tgz")))

    def test_recursive_pack_records_every_archive_and_names_the_broken_package(self):
        self.workspace()
        for command in [("-r", "pack"), ("--recursive", "pack"), ("--filter", "./packages/*", "pack")]:
            with self.subTest(command=command):
                shutil.rmtree(self.out, ignore_errors=True)
                self.run_tool("PNPM10", *command, "--pack-destination", "out")
                records = {r["name"]: r for r in self.collect(("PNPM10", *command, "--pack-destination", "out"))}
                self.assertEqual(sorted(records), ["@acme/icons", "@acme/ui"])
                self.assert_record(records["@acme/ui"], "acme-ui-1.0.0.tgz")
                self.assert_record(records["@acme/icons"], "acme-icons-1.0.0.tgz", [MISSING_IMPORT])

    def test_filter_of_one_package(self):
        self.workspace()
        self.run_tool("PNPM10", "--filter", "@acme/icons", "pack", "--pack-destination", "out")
        (record,) = self.collect(("PNPM10", "--filter", "@acme/icons", "pack", "--pack-destination", "out"))
        self.assert_record(record, "acme-icons-1.0.0.tgz", [MISSING_IMPORT])

    def test_out_names_the_file_with_placeholders(self):
        self.package(".", BUTTON)
        self.run_tool("PNPM10", "pack", "--out", "out/%s-%v.tgz")
        (record,) = self.collect(("PNPM10", "pack", "--out", "out/%s-%v.tgz"), destination="unused")
        self.assert_record(record, "acme-ui-1.0.0.tgz")

    def test_destination_resolves_against_the_package_directory(self):
        self.package("pkg", BUTTON)
        os.makedirs(os.path.join(self.work, "pkg", "src", "deep"))
        # -C points pnpm at the package; a subdirectory of it packs the same package.
        for cwd, command in [(self.work, ("PNPM9", "-C", "pkg", "pack")), (os.path.join(self.work, "pkg", "src", "deep"), ("PNPM10", "pack"))]:
            with self.subTest(command=command):
                shutil.rmtree(os.path.join(self.work, "pkg", "out"), ignore_errors=True)
                self.run_tool(*command, "--pack-destination", "out", cwd=cwd)
                (record,) = self.collect((*command, "--pack-destination", "out"), cwd=cwd)
                self.assert_record(record, "acme-ui-1.0.0.tgz")

    def test_publish_config_directory(self):
        # pnpm packs lib/ instead, and resolves a relative destination inside it.
        self.package(".", {"name": "@acme/ui", "version": "1.0.0", "publishConfig": {"directory": "lib"}}, {})
        self.package("lib", BUTTON)
        self.run_tool("PNPM10", "pack", "--pack-destination", "out")
        self.assertEqual(os.listdir(os.path.join(self.work, "lib", "out")), ["acme-ui-1.0.0.tgz"])
        (record,) = self.collect(("PNPM10", "pack", "--pack-destination", "out"))
        self.assert_record(record, "acme-ui-1.0.0.tgz")

    def test_commands_that_write_no_archive_are_left_alone(self):
        tar_pack(self.out, {"name": "pkg", "version": "1.0.0"})
        for command in [
            ("PNPM10", "pack", "--dry-run"),
            ("PNPM10", "add", "pack"),
            ("PNPM10", "run", "pack"),
            ("PNPM10", "--filter", "pack", "install"),
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.collect(command), [])

    def test_no_archive_is_an_error(self):
        os.makedirs(self.out)
        (record,) = self.collect(("PNPM10", "-r", "pack", "--pack-destination", "out"))
        self.assertIn("No .tgz archive in out after pnpm pack", record["error"])

    def test_standalone_pnpm_without_node_asks_for_a_node_setup_step(self):
        self.package(".", BUTTON)
        no_node = os.path.join(self.tmp, "no-node")
        os.makedirs(no_node)
        for tool in ("bash", "dirname"):
            os.symlink(shutil.which(tool), os.path.join(no_node, tool))
        env = dict(TOOL_ENV, PATH=os.pathsep.join([no_node, "/usr/bin", "/bin"]))
        self.assertIsNone(shutil.which("node", path=env["PATH"]))
        # It packs without Node.js on PATH, so there's an archive the hook can't read.
        subprocess.run([TOOLS["PNPM_EXE"], "pack", "--pack-destination", "out"], cwd=self.work, env=env, check=True, capture_output=True)
        (record,) = self.collect(("PNPM_EXE", "pack", "--pack-destination", "out"), path=no_node)
        self.assertIn("Node.js was not found next to pnpm or on PATH", record["error"])
        self.assertIn("Add a Node.js setup step, such as actions/setup-node, before the pack.", record["error"])


class YarnTest(PackTest):
    tool = "yarn"

    def test_yarn1_filename(self):
        self.package(".", dict(BUTTON, files=["dist/button.cjs"]))
        os.makedirs(self.out)  # Yarn 1 doesn't create it
        self.run_tool("YARN1", "pack", "--filename", "out/package.tgz")
        (record,) = self.collect(("YARN1", "pack", "--filename", "out/package.tgz"), destination="unused")
        self.assert_record(record, "package.tgz", [MISSING_IMPORT])

    def test_yarn1_directory_entries_are_not_files(self):
        # Yarn 1 writes package/dist as an entry of its own; main must not match it.
        self.package(".", {"name": "@acme/ui", "version": "1.0.0", "main": "./dist", "files": ["dist"]}, {"dist/other.js": ""})
        self.run_tool("YARN1", "pack")
        (record,) = self.collect(("YARN1", "pack"), destination=".")
        self.assert_record(record, "acme-ui-v1.0.0.tgz", [{"field": "main", "target": "./dist"}])

    def test_yarn4_out_with_publish_config(self):
        self.package(".", PUBLISHED, SOURCE_FILES)
        write_tree(self.work, {"yarn.lock": ""})
        self.run_tool("YARN4", "pack", "--out", "out/%s-%v.tgz")
        (record,) = self.collect(("YARN4", "pack", "--out", "out/%s-%v.tgz"), destination="unused")
        self.assert_record(record, "@acme-ui-1.0.0.tgz", [MISSING_IMPORT])

    def test_yarn4_out_resolves_against_cwd(self):
        self.package("pkg", BUTTON)
        write_tree(self.work, {"pkg/yarn.lock": ""})
        self.run_tool("YARN4", "--cwd", "pkg", "pack", "--out", "o/x.tgz")
        (record,) = self.collect(("YARN4", "--cwd", "pkg", "pack", "--out", "o/x.tgz"), destination="unused")
        self.assert_record(record, "x.tgz")

    def test_commands_that_write_no_archive_here_are_left_alone(self):
        tar_pack(self.out, {"name": "pkg", "version": "1.0.0"})
        for command in [
            ("YARN4", "pack", "--dry-run"),
            ("YARN4", "pack", "-n"),
            ("YARN4", "workspace", "@acme/ui", "pack"),
            ("YARN4", "workspaces", "foreach", "-A", "pack"),
            ("YARN1", "add", "pack"),
            ("YARN1", "run", "pack"),
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.collect(command), [])

    def test_no_archive_is_an_error(self):
        (record,) = self.collect(("YARN4", "pack", "--out", "out/%s-%v.tgz"))
        self.assertIn("No archive at out/%s-%v.tgz after yarn pack", record["error"])


if __name__ == "__main__":
    unittest.main()
