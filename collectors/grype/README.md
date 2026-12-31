# Grype Vulnerability Scanner Collector

Scans source code dependencies for known vulnerabilities using Grype.

## Overview

This collector runs [Grype](https://github.com/anchore/grype) — Anchore's open-source vulnerability scanner — against the repository to detect known CVEs in dependencies. It supports the ecosystems Grype covers (Go, Node.js, Python, Java, Rust, Ruby, PHP, .NET, and more) and writes normalized vulnerability data to `.sca` in the Component JSON, making results immediately consumable by the existing SCA policy. No secrets or vendor accounts are required. By default it scans against the vulnerability database baked into the collector image, so freshness tracks the image rebuild cadence; set `db_auto_update: true` — on a Hub that honors the size profiles these collectors declare — to fetch the latest database at scan time and pick up CVEs published since the image was built.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.sca.source` | object | Source metadata (tool name, version, integration method, and `collected_at` scan timestamp) |
| `.sca.vulnerabilities` | object | Severity counts (critical, high, medium, low, total) |
| `.sca.findings[]` | array | Individual vulnerability findings with CVE, package, fix info, and `aliases` (other ids for the same advisory, such as the CVE when grype reports the GHSA id) when there are any, plus `fix_dates` (`version`, `date`, `kind`) and `cvss` (`id`, `source`, `type`, `version`, `score`) when grype reports them |
| `.sca.summary` | object | Summary booleans (has_critical, has_high, all_fixable) |
| `.sca.history[]` | array | *(opt-in)* Bounded list of prior scan snapshots (source, counts, summary) for point-in-time audit; oldest first. `[0]` is the oldest retained scan — the release-time (`integration="code"`) scan when history is enabled from the first scan. Absent unless `scan_history_size > 0` |
| `.sca.rescan_count` | number | *(opt-in)* Monotonic tally of completed re-scans, used to enforce `max_rescans` independently of the (capped) `.sca.history[]` length. Present when scan history or `max_rescans` is enabled |
| `.sca.native.grype` | object | Raw Grype match output and CI command detection data |
| `.container_scan.source` | object | Source metadata for the container image scan: `tool`, `version`, `integration`, `collected_at` (when the scan ran), `collected_sha` (the commit the run was bound to) and, when that commit pushed no image, `pushed_sha` (the earlier commit whose images were re-scanned) |
| `.container_scan.image` | string | The primary (most recently pushed) scanned image reference (e.g. `registry/app:tag`) |
| `.container_scan.digest` | string | Registry digest of the primary image, resolved at scan time. Absent when the registry reports none |
| `.container_scan.vulnerabilities` | object | Severity counts across every scanned image (critical, high, medium, low, total) |
| `.container_scan.findings[]` | array | Individual image findings (OS and application packages), each with the `image` it was found in and any `aliases`, `fix_dates` and `cvss` |
| `.container_scan.images[]` | array | Per-image breakdown: `image`, `digest`, `tool`, `os`, `vulnerabilities`, `summary` |
| `.container_scan.errors[]` | array | Pushed images that could not be pulled or scanned (`image`, `error`) |
| `.container_scan.os` | object | Detected base-image OS family and version of the primary image |
| `.container_scan.summary` | object | Summary booleans across every scanned image (has_critical, has_high, all_fixable) |
| `.container_scan.history[]` | array | *(opt-in)* Bounded list of prior container scans (`source`, `image`, `digest`, counts, summary), oldest first. Absent unless `container_scan_history_size > 0` |
| `.container_scan.native.grype` | object | Raw Grype match output for the primary image |

## Collectors

This integration provides the following collectors (use `include` to select a subset):

| Collector | Hook Type | Description |
|-----------|-----------|-------------|
| `auto` | code | Auto-scans the repository filesystem for dependency vulnerabilities → `.sca` |
| `cicd` | ci-after-command | Detects Grype executions in CI; routes image scans (`grype <image>`) to `.container_scan` and dir/SBOM scans to `.sca` |
| `rescan` | cron | Re-runs the `auto` scan on a schedule (daily by default) and overwrites `.sca` so the SCA policy re-evaluates against newly-published CVEs; optionally snapshots prior scans into `.sca.history[]` (opt-in via `scan_history_size` — see [Scan history](#scan-history-point-in-time-audit)) |
| `container-scan` | after-json | Automatically scans every image the docker collector records as **pushed** (`.containers.native.docker.cicd.cmds[]`) as soon as they're published; writes `.container_scan` |
| `container-rescan` | cron | Re-scans every **pushed** image on a schedule, catching CVEs disclosed since they were built; optionally snapshots prior scans into `.container_scan.history[]` (opt-in via `container_scan_history_size`) |

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/grype@main
    on: ["domain:your-domain"]
    include:
      - auto              # Scans the repo's dependencies
      - rescan            # Daily rescan for new CVEs
      - cicd              # Grype runs in CI
      - container-scan    # Scans each pushed image
      - container-rescan  # Daily rescan of pushed images
```

Zero configuration required. Works with any language Grype supports.

The `rescan` cron sub-collector re-runs the scan daily on each component's
default branch and overwrites `.sca`. To keep the on-push (`auto`) and
CI-detection (`cicd`) scans but turn the scheduled re-scan off, leave it out of
`include`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/grype@main
    on: ["domain:your-domain"]
    include: [auto, cicd, container-scan, container-rescan]
```

### Scan history (point-in-time audit)

By default the `rescan` cron **overwrites** `.sca` each run — the SCA policy
always sees the latest scan and the previous result is discarded. Because an
**unchanged** artifact accrues newly-disclosed CVEs over time, you may want to
keep each scan as a point-in-time record (e.g. "here's what the scan looked
like when we shipped this release"). Opt in by keeping a bounded history:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/grype@main
    on: ["domain:your-domain"]
    include: [auto, rescan, cicd, container-scan, container-rescan]
    with:
      scan_history_size: "30"   # keep up to 30 prior scans in .sca.history[]
      max_rescans: "0"          # 0 = keep re-scanning forever (default)
```

With `scan_history_size > 0`, each re-scan snapshots the current `.sca`
(source + counts + summary, including the `collected_at` timestamp) into
`.sca.history[]` **before** overwriting `.sca`:

- `.sca` (unchanged) — the **current** scan the SCA policy evaluates.
- `.sca.history[0]` — the **oldest retained** scan, preserved even once the cap
  is reached. When history is enabled from the component's first scan (the
  intended setup) this is the **release-time** scan; each entry carries its own
  `source` (`integration` + `collected_at`), so the release-time scan is the
  `integration: "code"` entry — not an assumption about position.
- `.sca.history[1..]` — successive prior re-scans, oldest first.

> **Enabling history on an already-scanned component:** if a component has
> already been re-scanning (overwriting `.sca`) before you turn on
> `scan_history_size`, its release-time scan is already gone, so `.sca.history[0]`
> will be the current `.sca` at enable time (an `integration: "cron"` entry), not
> the original `code` scan. For guaranteed release-time capture, enable history
> from the component's first scan.

The SCA policy never reads `.sca.history`, so enabling this changes nothing for
policy evaluation — `.sca` behaves identically whether history is on or off.

| Input | Default | Effect |
|-------|---------|--------|
| `scan_history_size` | `0` | Max entries kept in `.sca.history[]`. `0` disables history (today's overwrite-only behavior). At the cap the oldest entry (`[0]`) is kept and the second-oldest is dropped. |
| `max_rescans` | `0` | Stop re-scanning a component after this many re-scans (`0` = unlimited). Counted independently via `.sca.rescan_count`, so it stands alone — no dependency on `scan_history_size`. |
| `container_scan_history_size` | `0` | Max entries kept in `.container_scan.history[]` by the `container-rescan` cron. `0` disables it. Independent of `scan_history_size`, which covers `.sca`. |

Both default to off, so existing installs are unchanged. Only the `rescan` cron
maintains history — the on-push `auto` scan ignores these inputs.

**Container image scanning.** Beyond source dependencies, this collector scans **built container images** into the normalized `.container_scan` path (consumed by the [`container-scan`](../../policies/container-scan) policy). Three sub-collectors feed it, **none installing Grype (or its ~2.3GB DB) in your pipeline**:

- **`cicd`** *(detect)* — if your pipeline already runs `grype <image>` itself, that scan is captured to `.container_scan` automatically. A `grype dir:`/`sbom:` scan still routes to `.sca`. No install, no extra config.
- **`container-scan`** *(on-push)* — automatically scans every image as soon as it's published. Filters `.containers.native.docker.cicd.cmds[]` for a recorded `docker push` / `docker image push`, or a build with `--push`, `--push=true` or a registry `--output` (`type=registry`, or `push=true`). Incidental commands such as `docker info` and `docker ps`, and builds that don't push, do not dispatch a scan. `docker compose push` isn't scanned: its image refs live in the compose file, not the command. Matching is reconsidered when later collection records arrive, so a push recorded after those commands still triggers the scan. A pipeline that pushes several images (an app and its migrator, say) gets them all scanned into one `.container_scan`: `image` / `os` describe the most recently pushed one, `images[]` breaks the counts down per image and every `findings[]` entry names its `image`. On a pull request it scans the images *that* commit pushed, so PR-time scanning needs your pipeline to push on PR builds; otherwise there is nothing to scan until the merge. Because the scan is dispatched the instant the push is recorded, it can briefly run ahead of that record becoming readable; it retries for a few minutes rather than reporting "nothing was pushed", and fails the run if the record never arrives — the on-push scan fires once per commit, so a silent skip would leave that commit unscanned.
- **`container-rescan`** *(scheduled re-scan)* — a daily cron that re-scans those images, catching CVEs **disclosed after they were built**. When the latest default-branch commit pushed no image, such as a `[skip ci]` version bump, it re-scans the images from the last commit that did. That lookup uses the hub's SQL API, so the host in its connection string must be reachable from collector pods; otherwise the commit is skipped.

All three scan the shipped image *itself* in the Grype collector image — no install on your side. Enable the [`docker`](../docker) collector alongside this one so its `docker push` commands are recorded:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/docker@main
    on: ["domain:your-domain"]
    include: [cicd]
  - uses: github://earthly/lunar-lib/collectors/grype@main
    on: ["domain:your-domain"]
    include: [cicd, container-scan, container-rescan]
```

> **`container-scan` needs a Hub with the `after-json` hook.** Without it, leave `container-scan` out of `include` and rely on the `container-rescan` cron (the other sub-collectors work on any Hub).

**Scan provenance.** A container scan records what it scanned and when: `source.collected_at`, `source.collected_sha` (the commit the run was bound to) and the registry `digest` of each image, resolved from the scanner's own output. The digest is the field that matters — the recorded reference is usually a floating tag like `registry/app:main`, so counts alone cannot tell you whether a scan covers the artifact you are about to promote. Compare `digest` against the digest you are promoting; if they differ, the numbers describe different bytes. A digest the registry does not report is left absent rather than guessed.

`collected_sha` is provenance, not identity: on a cron re-scan it is the latest ingested default-branch commit, which need not be the commit that built the image.

**Container scan history.** Set `container_scan_history_size` above `0` and each cron re-scan snapshots the current `.container_scan` into a bounded `.container_scan.history[]` before overwriting it, so the scan a release shipped with stays readable after later re-scans replace the live counts:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/grype@main
    on: ["domain:your-domain"]
    include: [auto, rescan, cicd, container-scan, container-rescan]
    with:
      container_scan_history_size: "30"
```

Entries hold `source`, `image`, `digest`, `vulnerabilities` and `summary` only — `findings[]`, `images[]` and `native` are concatenated across collectors by the Hub, so snapshotting them would double them. At the cap the oldest entry is kept and the second-oldest dropped. Only the `container-rescan` cron maintains history; the on-push `container-scan` ignores the input. If the re-scan cannot read the current Component JSON, or look up the last pushed image, it fails that run rather than write a record without history. Running two scanners' crons on one component concatenates their histories, as it does `images[]` and `findings[]` — tell them apart by `source.tool`.

**Private registries:** the `container-rescan` cron pulls the images, so a private registry needs the `REGISTRY_USERNAME` (or `REGISTRY_USER`) / `REGISTRY_PASSWORD` secrets.

**Resources:** `container-scan` and `container-rescan` declare `size: xlarge`, because they pull and unpack the shipped image inside the collector pod, plus the ~2.3GB database with `db_auto_update: true`. A large image and the database together peak around 6.5GB, over the `large` profile's 4Gi ephemeral-storage limit. The `cicd` sub-collector runs natively on your CI runner, so no pod size applies to it.

> **Note:** The `grype` collector writes to the same `.sca` paths as the `snyk` and `trivy` collectors. Use one SCA scanner per component, not several, or they will overwrite each other's `.sca` data.

> **Re-scan freshness:** By default (`db_auto_update: false`), each cron re-scan uses the DB baked into the collector image, so freshness is tied to the image rebuild cadence — bumping the pinned `grype` collector version (a newer image ships a newer DB) is what picks up new CVE data. Set `db_auto_update: true` (on a Hub that honors collector size) to have every scan, on-push and re-scan, fetch the latest vulnerability database first, so CVEs published since the image was built surface on the next scan. An image scan whose download fails exits non-zero rather than scan against the stale baked DB.

### Fresh database images

Every night the latest release's image is rebuilt with that day's database and pushed as `earthly/lunar-lib:grype-vX.Y.Z-<YYYYMMDDHHMM>`. It is the release image plus one database layer, so the scripts and the grype binary stay the release's, and `grype-vX.Y.Z` itself never changes. Pin it with `image_replace` (Hub 3.6.0 or later), keeping `db_auto_update` off:

```yaml
image_replace:
  - from_pattern: '^earthly/lunar-lib:grype-v1\.22\.0$'
    to: 'earthly/lunar-lib:grype-v1.22.0-202610280730@sha256:<digest>'
```

To keep the pin current, Renovate can move it to the newest timestamp of the same release. The timestamp is the major version, so each nightly is a major jump of thousands, and Renovate silently skips jumps over `maxMajorIncrement` (500 by default). The package rule turns that limit off for these images:

```json
{
  "customManagers": [
    {
      "customType": "regex",
      "managerFilePatterns": ["/(^|/)lunar-config\\.ya?ml$/"],
      "matchStrings": ["to:\\s*['\"]?(?<depName>earthly/lunar-lib):(?<currentValue>(?:grype|trivy)-v\\d+\\.\\d+\\.\\d+(?:-\\d{12})?)@(?<currentDigest>sha256:[a-f0-9]{64})"],
      "datasourceTemplate": "docker",
      "versioningTemplate": "regex:^(?<compatibility>(?:grype|trivy)-v\\d+\\.\\d+\\.\\d+)(?:-(?<major>\\d{12}))?$"
    }
  ],
  "packageRules": [
    { "matchPackageNames": ["earthly/lunar-lib"], "maxMajorIncrement": 0 }
  ]
}
```

Only the latest release gets new images, so the pin stops moving once a newer release ships. Move the rule to the new release when you upgrade the collector.
