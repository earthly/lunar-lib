# Node.js Project Guardrails

Enforce Node.js project standards: lockfile presence, TypeScript configuration, engine version pinning, minimum Node.js versions, and npm packages that ship every file they promise.

## Overview

This policy validates Node.js projects against best practices for package management and project structure. It ensures projects have lockfiles for reproducible builds, TypeScript for type safety, pinned engine versions, and meet minimum Node.js version requirements in both code and CI environments.

## Policies

This plugin provides the following policies (use `include` to select a subset):

| Policy | Description |
|--------|-------------|
| `lockfile-exists` | Validates a lockfile exists (package-lock.json, yarn.lock, or pnpm-lock.yaml) |
| `typescript-configured` | Validates tsconfig.json exists |
| `engines-pinned` | Ensures engines.node is set in package.json |
| `min-node-version` | Ensures minimum Node.js version |
| `min-node-version-cicd` | Ensures minimum Node.js version in CI/CD |
| `packed-entrypoints-exist` | Ensures packed npm packages hold the files named by main, bin and exports |

### Version comparison

`min-node-version` and `min-node-version-cicd` compare full versions. Earlier releases compared only the major, so a patch-level minimum such as `20.15.1` passed `20.0.0`; it now fails. A major-only minimum such as `20` gives the same results as before, except that a pre-release sorts before its release: `22.0.0-rc.1` fails a `22` minimum.

`min-node-version` reads `.lang.nodejs.version`, which the `nodejs` collector takes from the Node.js installed where it runs, not from the project. Use `min-node-version-cicd` to check the Node.js your CI runs.

### Minimum per major release

A single minimum is one floor for every major: `20.19.5` passes any 22, including a vulnerable `22.12.0`. To hold each major to its own patched release, list one minimum per major, separated by commas, spaces or newlines:

```yaml
with:
  min_node_version_cicd: "20.19.5, 22.20.0, 24.10.0"
```

| Version | Result |
|---------|--------|
| `20.19.5`, `22.21.1` | Passes: meets its major's minimum |
| `20.18.0`, `22.12.0` | Fails: below its major's minimum |
| `18.20.8`, `16.20.2` | Fails: older than every listed major |
| `21.7.3`, `23.11.1` | Fails: no minimum is listed for its major, and a newer major is listed |
| `25.1.0`, `26.0.0` | Passes: newer than every listed major, as with a single minimum |

### Packed entry points

`packed-entrypoints-exist` reads what the `nodejs` collector's `npm-packed-entrypoints` sub-collector found inside each archive a CI `npm pack` wrote. That sub-collector is off until its `npm_pack_destination` input is set; see [Inspecting packed packages](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs#inspecting-packed-packages).

| What CI recorded | Result |
|------------------|--------|
| At least one file was checked and every checked file is in the archive | Passes. Entries that can't be evaluated yet stay listed in `unsupported_targets` |
| A file named by `main`, `bin` or `exports` is not in the archive | Fails, naming the import, the file and the run |
| The archive could not be inspected, or `npm pack` left none | Fails with the reason |
| The package names no file the check can verify | Skips |
| No archive was inspected | Skips, or fails with `require_packed_entrypoints: "true"` |

Records from every CI run Lunar collects at a commit are kept, so two packs of the same commit are judged separately and either one can fail the check. A re-run replaces its own earlier attempt (same run, job and step): a re-run that fixes the package passes, and one that breaks it fails. A new, separate run never clears an earlier run's failure at the same commit. To clear one, re-run the run that failed or push a new commit.

**Requiring an inspection.** By default the check skips when CI inspected no archive, so a project that never packs is not failed. With `require_packed_entrypoints: "true"`, a Node.js project (one with a root `package.json`, recorded by the `project` sub-collector) fails once collection has finished, and is pending until then. Use `on:` to scope that to the packages you publish.

**As a release gate.** Run the policy at `block-pr-and-release`, then order the release so the gate runs after the pack has been recorded and before anything is published. Run the release workflow on the component's branch, for example on a push to `main`. Lunar does not collect from a run triggered by a tag or a `release` event, so a pack there is never inspected:

```yaml
jobs:
  pack:
    runs-on: your-lunar-traced-runner
    steps:
      - uses: actions/checkout@v4
      - run: npm ci && npm run build
      - run: |
          rm -rf packed && mkdir packed
          npm pack --pack-destination packed   # a failed pack stops the job
      - uses: actions/upload-artifact@v4
        with: { name: package, path: packed/*.tgz }

  publish:
    needs: pack
    runs-on: ubuntu-latest
    steps:
      - uses: actions/download-artifact@v4
        with: { name: package, path: packed }
      - run: lunar policy ok-release github.com/acme/ui "$GITHUB_SHA" --timeout 20m
      - name: Publish the archive that was inspected
        run: |
          digest="sha256:$(sha256sum packed/*.tgz | cut -d' ' -f1)"
          lunar component get-json github.com/acme/ui --git-sha "$GITHUB_SHA" \
            | jq -e --arg digest "$digest" '.lang.nodejs.packed_packages | any(.digest == $digest and .missing_targets == [])'
          npm publish packed/*.tgz
```

A passing check covers only the archives recorded so far. A pull request's good archive says nothing about the one a release builds, which is why the release packs again and the gate sits in a later job than the pack. The digest comparison then refuses to publish unless Lunar holds a record with no missing files for this exact archive, so a release whose record has not arrived yet is not published either. It is also what protects a tag-triggered release: its own pack is not collected, so it publishes only when its archive is byte-for-byte the one already inspected on the component's branch. Prove the ordering on your own pipeline before relying on it: break the release package for a commit whose pull request passed and confirm that the publish step never runs.

## Required Data

This policy reads from the following Component JSON paths:

| Path | Type | Provided By |
|------|------|-------------|
| `.lang.nodejs` | object | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.package_lock_exists` | boolean | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.yarn_lock_exists` | boolean | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.pnpm_lock_exists` | boolean | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.tsconfig_exists` | boolean | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.engines_node` | string | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.version` | string | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.cicd.cmds` | array | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |
| `.lang.nodejs.packed_packages` | array | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector (`npm-packed-entrypoints`, opt-in) |
| `.lang.nodejs.project_exists` | boolean | [`nodejs`](https://github.com/earthly/lunar-lib/tree/main/collectors/nodejs) collector |

**Note:** Ensure the corresponding collector(s) are configured before enabling this policy.

## Installation

Add to your `lunar-config.yml`:

```yaml
policies:
  - uses: github://earthly/lunar-lib/policies/nodejs@v1.0.0
    on: ["domain:your-domain"]  # replace with your own domain or tags
    enforcement: report-pr
    include:
      - lockfile-exists
      - typescript-configured
      - engines-pinned
      - min-node-version
      - min-node-version-cicd
      - packed-entrypoints-exist
    with:
      min_node_version: "18"       # Minimum Node.js version, or one per major (default: "18")
      min_node_version_cicd: "18"  # Minimum Node.js version for CI/CD commands (default: "18")
      require_packed_entrypoints: "false"  # "true" fails a Node.js project whose CI inspected no packed package (default: "false")
```

## Examples

### Passing Example

```json
{
  "lang": {
    "nodejs": {
      "version": "20.11.0",
      "package_lock_exists": true,
      "tsconfig_exists": true,
      "engines_node": ">=18",
      "packed_packages": [
        {
          "name": "@acme/ui",
          "archive": "acme-ui-1.0.0.tgz",
          "checked_target_count": 2,
          "missing_targets": [],
          "unsupported_targets": []
        }
      ]
    }
  }
}
```

### Failing Example

```json
{
  "lang": {
    "nodejs": {
      "version": "16.20.0",
      "package_lock_exists": false,
      "yarn_lock_exists": false,
      "pnpm_lock_exists": false,
      "tsconfig_exists": false,
      "packed_packages": [
        {
          "name": "@acme/ui",
          "archive": "acme-ui-1.0.0.tgz",
          "pipeline": "CI",
          "run_id": "36909154652",
          "attempt": 1,
          "job": "pack",
          "step": 5,
          "checked_target_count": 2,
          "missing_targets": [
            { "field": "exports", "key": "./button", "condition": "import", "target": "./dist/button.mjs" }
          ],
          "unsupported_targets": []
        }
      ]
    }
  }
}
```

**Failure messages:**
- `"No lockfile found. Run 'npm install', 'yarn install', or 'pnpm install' to generate a lockfile and commit it to version control."`
- `"TypeScript is not configured. Add a tsconfig.json to enable type checking."`
- `"engines.node is not set in package.json."`
- `"Node.js version 16.20.0 is below minimum 18."`
- ``"`@acme/ui/button` points to `./dist/button.mjs` for `import`, but that file is missing from the package (acme-ui-1.0.0.tgz, packed in CI / pack). Check the build output and the package's `files` list."``

## Remediation

When this policy fails, you can resolve it by:

1. **lockfile-exists**: Run `npm install`, `yarn install`, or `pnpm install` to generate a lockfile and commit it to version control.
2. **typescript-configured**: Run `npx tsc --init` to generate a tsconfig.json and configure compiler options.
3. **engines-pinned**: Add `"engines": { "node": ">=18" }` to package.json to communicate the required version.
4. **min-node-version**: Update your project's Node.js version and `.nvmrc`, `.node-version`, or `engines.node`.
5. **min-node-version-cicd**: Update your CI/CD pipeline (GitHub Actions `node-version` or Docker base image).
6. **packed-entrypoints-exist**: Run `npm pack --dry-run` and compare the files it lists with the path in the message. If the file is never built, fix the build or the path in `package.json`. If it is built but not packed, add it to the `files` list or remove it from `.npmignore`. For an archive that could not be inspected, pack into a new, empty directory and make sure the job stops when `npm pack` fails.
