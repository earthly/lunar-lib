# Node.js Collector

Collects Node.js project information, CI/CD commands, test coverage, and dependencies.

## Overview

This collector gathers metadata about Node.js projects including package manager detection, dependency graphs, TypeScript and linter configuration, monorepo setup, and test coverage metrics. It runs on both code changes (for static analysis) and CI hooks (to capture runtime metrics like test coverage and command tracking).

**Note:** The CI-hook collectors (`test-coverage`, `cicd`, `npm-cicd`, `yarn-cicd`, `pnpm-cicd`, `npm-packed-entrypoints`, `pnpm-packed-entrypoints`, `yarn-packed-entrypoints`) don't run tests or pack anything—they observe and collect data from commands that your CI pipeline already runs.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.lang.nodejs` | object | Node.js project metadata (version, build systems) |
| `.lang.nodejs.dependencies` | object | Direct and dev dependencies from package.json |
| `.lang.nodejs.cicd` | object | Node.js runtime CI/CD command tracking with version |
| `.lang.nodejs.npm.cicd` | object | npm CI/CD command tracking with version |
| `.lang.nodejs.yarn.cicd` | object | Yarn CI/CD command tracking with version |
| `.lang.nodejs.pnpm.cicd` | object | pnpm CI/CD command tracking with version |
| `.lang.nodejs.tests.coverage` | object | Test coverage percentage and source |
| `.testing.coverage` | object | Normalized cross-language coverage (dual-write) |
| `.lang.nodejs.packed_packages[]` | array | One record per `npm pack`, `pnpm pack` or `yarn pack` archive inspected in CI: files checked, promised files missing, entries not evaluated |

## Collectors

This plugin provides the following collectors (use `include` to select a subset):

| Collector | Hook Type | Description |
|-----------|-----------|-------------|
| `project` | code | Collects project structure (package.json, lockfiles, TypeScript, ESLint, monorepo) |
| `dependencies` | code | Collects dependencies from package.json |
| `cicd` | ci-before-command | Tracks node commands run in CI with Node.js runtime version |
| `npm-cicd` | ci-before-command | Tracks npm/npx commands run in CI with npm version |
| `yarn-cicd` | ci-before-command | Tracks Yarn commands run in CI with Yarn version |
| `pnpm-cicd` | ci-before-command | Tracks pnpm commands run in CI with pnpm version |
| `test-coverage` | ci-after-command | Extracts coverage from existing test output |
| `npm-packed-entrypoints` | ci-after-command | Checks that the archive `npm pack` wrote holds the files its package.json promises |
| `pnpm-packed-entrypoints` | ci-after-command | Checks that the archive `pnpm pack` wrote holds the files its package.json promises |
| `yarn-packed-entrypoints` | ci-after-command | Checks that the archive `yarn pack` wrote holds the files its package.json promises |

### Inspecting packed packages

`npm-packed-entrypoints`, `pnpm-packed-entrypoints` and `yarn-packed-entrypoints` catch a package that promises a file it doesn't ship. Tests pass because the file exists in the repository, but the published package leaves it out and the import fails for whoever installs it. After a CI `npm pack`, `pnpm pack` or `yarn pack`, the collector reads the `package.json` inside the archive and checks that the same archive holds each file named in:

- **`main`**: the named file. As `require()` does, it also accepts the path with `.js`, `.json` or `.node` added, and a directory with an index file.
- **`bin`**: the file behind each command, whether `bin` is one path or a map of commands.
- **`exports`**: each file path, through nested conditions such as `import`, `require` and `default`. The shorthand forms count as the `.` subpath. A `null` target closes a subpath on purpose and is not a missing file.

Because it reads the packed `package.json`, it checks what consumers install, including any `publishConfig` values the package manager swaps into these fields when it packs.

Entries it can't evaluate yet are listed in `unsupported_targets` with a reason and never count as missing: subpath patterns (`./features/*`), lists of fallback targets, and `types` conditions.

They do nothing until you set `pack_destination` to the directory your CI packs into, so importing every sub-collector changes nothing for existing users. A destination flag on the command takes precedence over the input:

| Sub-collector | Flags it reads |
|---------------|----------------|
| `npm-packed-entrypoints` | `--pack-destination` |
| `pnpm-packed-entrypoints` | `--pack-destination`, `--out` (pnpm 10) |
| `yarn-packed-entrypoints` | `--out`/`-o` (Yarn 2+), `--filename`/`-f` (Yarn 1) |

When the flag names the archive file (`--out`, `--filename`), the collector reads that file, and `%s` and `%v` in it match any package name and version. Otherwise it reads the only archive in the directory.

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/nodejs@v1.0.0
    on: ["domain:your-domain"]  # replace with your own domain or tags
    include: [project, npm-packed-entrypoints]
    with:
      pack_destination: "packed"  # relative to the directory the pack runs in
```

```yaml
# In your CI workflow, on a runner with the Lunar CI/CD Tracer
- run: |
    mkdir -p packed
    npm pack --pack-destination packed
    # pnpm:    pnpm pack --pack-destination packed
    # npm, every workspace:  npm pack --workspaces --pack-destination packed
    # pnpm, every workspace package: pnpm -r pack --pack-destination packed
    # Yarn 2+: yarn pack --out packed/%s-%v.tgz
    # Yarn 1:  yarn pack --filename packed/package.tgz
```

**The directory must not hold an archive from an earlier pack.** When a pack of one package leaves several archives in the directory, the collector can't tell which one was just written, and records an error. How a failed pack is caught depends on the Lunar agent:

- **The agent reports the exit status** (it sets `LUNAR_CI_COMMAND_EXIT_CODE` for `ci-after-command` hooks; Lunar v5.4.0 and earlier don't). `npm-packed-entrypoints` records a failed `npm pack` as `npm pack failed (exit N)` and reads no archive, so an archive left from an earlier pack is never read as this pack's. A pack that succeeds but leaves no archive in the directory is recorded as a different error.
- **Otherwise**, and for `pnpm-packed-entrypoints` and `yarn-packed-entrypoints`, only the empty directory catches it: a failed pack leaves no archive, which is recorded as an error. Next to an older archive, a failed pack would be read as that older archive.

A fresh CI checkout already gives you an empty directory: GitHub-hosted runners start clean, and `actions/checkout` removes leftover files by default. Empty it yourself, with `rm -rf packed` before the pack, only on a runner that keeps its workspace without cleaning it, or when one job packs more than once.

**Every package in a workspace.** `npm pack --workspaces` (or `-w <workspace>`), `pnpm -r pack` and `pnpm --filter <selector> pack` write one archive per package into the same directory, and the collector records every archive it finds there, so a failure names the package it belongs to. Start each invocation with an empty directory: sequential invocations can reuse the path, and parallel ones need a directory each. pnpm 9 has no `pnpm -r pack`.

Each record carries the `pipeline`, `run_id`, `attempt`, `job` and `step` it came from, so a re-run can be told from a different pack of the same commit, and `source.tool` names the package manager that packed it: `npm`, `pnpm` or `yarn`. `digest` is `sha256:` followed by what `sha256sum` prints for the archive, so a later job can confirm that the file it publishes is the one that was inspected. A record with `error` in place of the counts means the archive could not be inspected: a failed `npm pack`, no archive, several archives, an unreadable archive, or no Node.js or `tar` on the runner. The pnpm and Yarn sub-collectors look for Node.js next to the package manager, then on `PATH`. Without one, for example with the standalone pnpm executable, the record's error asks you to add a Node.js setup step, such as `actions/setup-node`, before the pack.

**Which CI runs are inspected:** Lunar collects from a run only when its base branch is the component's branch, by default the repository's default branch. A pull request into that branch and a push to it are collected. A push to another branch, a tag push and a `release` event are not, so a pack in a tag-triggered release workflow leaves no record. Run the pack on pull requests and on the component's branch.

**Scope:** a pack of one local package, run in its directory, or of a workspace as above.

- **npm:** not inspected: a dry run, a pack of a published package (`npm pack lodash@4`), a pack naming several packages (`npm pack ./a ./b`), and `npm publish` without an earlier `npm pack`.
- **pnpm:** `-C`/`--dir` pointing at the package is followed. Not inspected: `--dry-run` and `pnpm publish` without an earlier `pnpm pack`. With `publishConfig.directory`, pnpm resolves a relative destination inside that directory, and so does the collector.
- **Yarn:** `--cwd` is followed. Not inspected: `--dry-run`, `yarn workspace <name> pack`, `yarn workspaces foreach pack`, and `yarn npm publish` or `yarn publish` without an earlier `yarn pack`.

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/nodejs@v1.0.0
    on: ["domain:your-domain"]  # replace with your own domain or tags
    include:
      - project        # package.json, lockfiles and TypeScript
      - dependencies   # Dependencies from package.json
      - cicd           # node commands in CI
      - npm-cicd       # npm commands in CI
      - yarn-cicd      # Yarn commands in CI
      - pnpm-cicd      # pnpm commands in CI
      - test-coverage  # Test coverage
      - npm-packed-entrypoints   # Files promised by the npm pack archive (needs pack_destination)
      - pnpm-packed-entrypoints  # Files promised by the pnpm pack archive (needs pack_destination)
      - yarn-packed-entrypoints  # Files promised by the yarn pack archive (needs pack_destination)
    # with:
    #   pack_destination: "packed"  # Directory your CI's npm, pnpm or yarn pack writes to (default: "", disabled)
```
