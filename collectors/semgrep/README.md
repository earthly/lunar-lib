# Semgrep Collector

Runs Semgrep CE on each commit, or detects Semgrep scans from the GitHub App or the CLI.

## Overview

The `auto` sub-collector runs Semgrep CE on the commit Lunar checked out, with a ruleset you pin. It records which files it was expected to scan, which it fully analyzed, which it couldn't and why, and the findings. The other sub-collectors detect Semgrep scans that something else ran, through the Semgrep GitHub App or a `semgrep` command in CI. Code results go to `.sast`, and Supply Chain results to `.sca`.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.sast.scan` | object | `auto`'s latest attempt at this commit: `status` (`completed` or `failed`), `error`, `git_sha`, times, scanner and ruleset versions, and `coverage` |
| `.sast.scan.coverage` | object | `status` (`complete`, `complete_with_exceptions` or `incomplete`), the file inventory by language, `gaps`, `excluded`, `repo_ignore` and `suppressed` |
| `.sast.findings` | object | Finding counts by severity from `auto`'s completed attempt |
| `.sast.summary` | object | `has_critical` / `has_high` / `has_medium` / `has_low` |
| `.sast.issues` | array | Each finding: `severity`, `rule`, `file`, `line`, `message` |
| `.sast.source` | object | Source metadata for SAST scans |
| `.sast.native.semgrep` | object | Raw Semgrep Code results from the GitHub App and CLI |
| `.sca.source` | object | Source metadata for SCA scans |
| `.sca.native.semgrep` | object | Raw Semgrep Supply Chain scan results |

## Collectors

This plugin provides the following collectors (use `include` to select a subset):

| Collector | Hook Type | Description |
|-----------|-----------|-------------|
| `auto` | code | Runs Semgrep CE on each commit and records coverage and findings |
| `github-app` | code (PRs only) | Detects Semgrep GitHub App scans on pull requests |
| `running-in-prs` | code (default branch) | Proves Semgrep is running on PRs (compliance proof for default branch) |
| `cli` | ci-after-command | Detects Semgrep CLI executions in CI pipelines |

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/semgrep@v1.0.0
    on: ["domain:your-domain"]  # Or use tags like [backend, python]
    include:
      - auto            # Semgrep CE on every commit
    with:
      # A ruleset you own or are licensed to use, pinned by commit:
      ruleset: github://your-org/security-rules/semgrep/rules.yaml@<commit>
      ruleset_sha256: <sha256 of that file>
      # or, where Semgrep's license permits (internal use): ruleset: p/default
      exclude: "tests,**/testdata"
```

The `github-app` collector requires a `GH_TOKEN` secret for GitHub API access.

The `running-in-prs` collector queries the Lunar Hub database to verify PR scanning. It uses `lunar sql connection-string` to obtain database credentials. If unavailable, the collector skips silently.

**Use `auto` as the only `.sast` writer on a component.** Run it with `include: [auto]`. Don't add `running-in-prs` (it writes `.sast` from other commits' data), `cli`, or another scanner's collector that writes `.sast.findings` (for example `codeql`'s `cicd`) on the same component. When two collectors write these paths, `.sast.issues` mixes both tools and the counts come from whichever record is newer. A config that imports `semgrep` and `codeql` without `include:` does exactly that.

### Running Semgrep CE with `auto`

`auto` has no default ruleset. Until `ruleset` names one, its run fails with a message asking for it. It scans nothing, fetches nothing and writes nothing, so every Component JSON and check result stays as it was. An import with no `include:` or `exclude:` runs `auto` too, so when you upgrade one, either set `ruleset` or add `exclude: [auto]` to keep detection only, as the security-essentials starter pack does. `ruleset` takes a `github://owner/repo/path@commit` URI, an https URL, a `file://` path inside the image, or a Semgrep Registry name such as `p/default`.

Rules maintained by Semgrep are licensed for internal use only and may not be redistributed, so the image ships the engine and no rules. Use a ruleset you own or are licensed to use. A registry ruleset is fetched from semgrep.dev on every scan and changes over time, so an old scan can't be repeated exactly, although its sha256 is recorded. For reproducible evidence, keep an exact copy of the ruleset in a private repository, pin it by commit, and set `ruleset_sha256`.

**Coverage** is judged against the repo's own tracked files (`git ls-files`), not against Semgrep's file list:
- Each file's language comes from its extension, shebang or name.
- Files in `languages` must be fully analyzed, minus anything matching `exclude`.
- Only language rules count toward coverage. Generic and regex rules match text in every file, so they run in a separate pass that adds findings but never marks a file as scanned.
- Every other in-scope file is listed as a gap: `partial_parse` (with the line), `timeout`, `out_of_memory`, `too_large`, `analysis_failed`, `ignored_by_repo` (the repo's `.semgrepignore`) or `not_targeted`. `not_targeted` covers a language the ruleset has no rules for, and a file Semgrep doesn't map to its language, such as `.mts` or `Dockerfile.prod`.
- Tracked symlinks are listed under `symlinks` with their targets and are never gaps. Semgrep skips links, a tracked target is judged on its own, and a target outside the repo is marked `target_tracked: false`.
- A gap matching `accepted_gaps` stays listed but is marked accepted, which makes the status `complete_with_exceptions`.
- Semgrep's built-in ignore list is switched off so that scope comes only from `exclude`.
- Results that Semgrep's own `nosemgrep` rules would suppress are listed under `suppressed` and not counted. That means a `nosemgrep` comment on the match's line or alone on the line above, honoring any rule IDs after `nosemgrep:`.

Semgrep reports a file it could only partly parse only when a rule needed the part it couldn't parse, so the gaps you see depend on the ruleset.

**Every attempt writes `.sast.scan` and exits 0**, failures included:
- `status: failed` with an `error` covers an unreachable or mismatched ruleset, a Semgrep error, unreadable output, 0 files scanned, or an exceeded `time_budget_sec`.
- From Hub 4.15.0, the newest run of a code collector at a commit replaces its earlier runs, so a failed rerun can't leave an older result in place.
- A run that crashes before writing anything (an OOM-kill, for example) does leave the older result in place.

The `sast` policy's `scan-coverage` and `scan-findings` checks read this record.

### GitHub App

To use a token from a GitHub App instead of `GH_TOKEN`, add the App with `lunar github-app add` and set `github_app` to its name. Grant it read access to Checks (used by `github-app`) and to Contents (used by `auto` to read a `github://` ruleset). A token request for a permission the App lacks fails, and the collector falls back to the secret. The App must be installed on every repository this collector reads, since a repository outside the installation answers 404 like one that doesn't exist.
