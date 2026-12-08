# PagerDuty Collector

Collect on-call schedule and escalation data from the PagerDuty API.

## Overview

This collector queries the PagerDuty REST API to gather on-call schedule,
escalation policy, and service data, writing normalized results to the
`.oncall` category in a tool-agnostic format so the same `oncall` policy works
for PagerDuty, OpsGenie, or any other provider. It runs on push (`oncall`), on a
daily cron (`oncall-cron`), or once the backstage collector's live catalog
lookup lands (`from-backstage-collector`); see Collectors below. The service ID comes from the
component's `pagerduty/service-id` meta annotation, an explicit `service_id`
input, or a Backstage annotation: in the checked-out `catalog-info.yaml`, or in
the live catalog, including one inherited from the component's System or Domain.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.oncall.source` | object | Tool and integration metadata |
| `.oncall.service` | object | PagerDuty service ID, name, status, and `discovered_via`: where the ID came from (see [Service ID discovery](#service-id-discovery)). When the service can't be read, only `id` and `discovered_via`, plus `exists: false` if PagerDuty has no such service (HTTP 404) or `error` with the reason otherwise (see [Failed service reads](#failed-service-reads)) |
| `.oncall.service_lookup` | object | Written when a sub-collector found no service ID: `searched` lists the places it looked, and `errors` any Backstage lookup that didn't complete. The `oncall` policy's `service-mapped` check fails on it, or skips when it has `errors`, unless another sub-collector wrote `.oncall.service` |
| `.oncall.schedule` | object | On-call schedule: exists flag, participant count, rotation type. A shift-based (v3) schedule counts the users on its rotation events that haven't ended, and its rotation is `unknown` |
| `.oncall.escalation` | object | Escalation policy: exists flag, level count, policy name |
| `.oncall.summary` | object | Summary flags for quick policy evaluation |
| `.oncall.native.pagerduty` | object | Raw PagerDuty API responses |
| `.oncall.cache` | object | Written when a run reused an earlier result instead of calling PagerDuty (see [Reusing recent results](#reusing-recent-results)): `fetched_at`, when that result was read, and the `git_sha` and `pr` (`null` on the default branch) it came from |

## Collectors

This integration provides the following collectors (use `include` to select a
subset). All three write the same `.oncall` data; they differ in **when** they
run and where they look for the service ID.

| Collector | Description |
|-----------|-------------|
| `oncall` | Code hook — queries PagerDuty on pushes to PRs and the default branch, so the on-call guardrail is evaluated as part of a commit/PR check |
| `oncall-cron` | Cron hook — queries PagerDuty daily (04:00 UTC, staggered off the 02:00/03:00 scheduled jobs) and refreshes `.oncall` so the data stays current as schedules rotate, independent of code changes |
| `from-backstage-collector` | After-json hook — reads the service ID from the backstage collector's live catalog lookup once it lands in the Component JSON, for components `oncall` can't map, then queries PagerDuty |

Including both `oncall` and `oncall-cron` is supported and the normalized
`.oncall` data stays correct — but be aware the raw arrays under
`.oncall.native.pagerduty` will carry duplicate entries, because Lunar
concatenates arrays written to the same path by different collectors. Guardrail
results are unaffected: the `oncall` policy reads only the normalized scalars.
On push, `oncall` collects components mapped by meta, `service_id` or the
checked-out file, and `from-backstage-collector` collects the rest.

## Installation

Add to your `lunar-config.yml` (use `include` to pick a trigger variant):

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/pagerduty@v1.0.0
    include: [oncall]          # code hook (PRs + default branch); use [oncall-cron] for the daily-cron variant
    on: ["domain:your-domain"]
    # with:
    #   service_id: "PXXXXXX"  # Optional — falls back to catalog meta annotation
```

Secrets:
- `PAGERDUTY_API_KEY` — PagerDuty REST API key (read-only, with service and oncall scopes). Required.

### Service ID discovery

The collector resolves the PagerDuty service ID in this order:

1. **Catalog meta annotation** — reads `pagerduty/service-id` from the component's lunar catalog meta. Set via `lunar catalog component --meta pagerduty/service-id <id>`, typically invoked by a company-specific cataloger that knows which components map to which PagerDuty services.
2. **Explicit `service_id` input** — set in `lunar-config.yml` for static org-wide configurations, or when importing the collector multiple times with different `on:` scopes (e.g. one import per domain, each with its own service ID).
3. **The checked-out `catalog-info.yaml` (opt-in)** — with `backstage_discovery: "true"`, the [standard PagerDuty annotation](https://support.pagerduty.com/main/docs/backstage-integration-guide) (`backstage_annotations`, default `pagerduty.com/service-id,pagerduty/service-id`) in the repo's own file. It needs no token: the `oncall` code hook clones automatically, and `oncall-cron` sets `clone-code: true`.
4. **The live catalog** — when nothing above maps the component, the `from-backstage-collector` sub-collector reads what the [backstage collector](../backstage/README.md) found in the live catalog, so a service declared once on a System or Domain reaches every Component under it. It takes the Component's own annotation first, then its System's, then that System's Domain's. Only the backstage collector calls Backstage, with its own auth (bearer or SigV4, including `aws_assume_role_arns`); the pagerduty collector needs no Backstage secret.
5. **None found** — the collector writes `.oncall.service_lookup` with the places it looked, so the `oncall` policy's `service-mapped` check can fail with that list. A Backstage lookup that failed (an outage, a rejected credential, a response that couldn't be read) goes in `.oncall.service_lookup.errors`, and the check skips instead: an outage isn't reported as a missing mapping.

`.oncall.service.discovered_via` records the source of the ID: `meta:pagerduty/service-id`, `input:service_id`, the Backstage entity it was read from (e.g. `system:default/payment-platform`), or `file:catalog-info.yaml`. When an inherited ID turns out to be wrong, it tells you which entity to fix. It is recorded even when PagerDuty rejects the ID.

### Failed service reads

curl retries a timeout, a refused connection, a 429 and a 500, 502, 503 or 504 three times, 2 seconds apart, and logs each retry. When the service read still fails, the collector records the ID with the reason and exits 0, without escalation or schedule data:

- PagerDuty has no such service (HTTP 404): `"exists": false`. The `oncall` checks fail and point at the ID's source.
- Anything else, such as a 429 that outlived the retries, a 5xx, a 401 or 403, or no response: `"error"`, e.g. `"HTTP 429"`, `"no response (curl exit 28)"`. The `oncall` checks fail with that reason instead of reporting missing configuration, or skip with the policy's `skip_when_lookup_fails`.

```json
{"oncall": {"service": {"id": "PXXXXXX", "discovered_via": "meta:pagerduty/service-id", "error": "HTTP 429"}}}
```

A failed escalation-policy or schedule read is still recorded as `exists: false`.

### Live Backstage lookup

The live lookup needs the backstage collector on the same components with `backstage_url` set, and `from-backstage-collector` in the pagerduty collector's `include`. Together with `backstage_discovery: "true"`, a component mapped in its own `catalog-info.yaml` is collected on push by `oncall`, and one that inherits its service from a System or Domain is collected by `from-backstage-collector`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/backstage@v1.0.0
    on: ["domain:your-domain"]
    include: [catalog-info]
    with:
      backstage_url: "https://backstage.example.com"
  - uses: github://earthly/lunar-lib/collectors/pagerduty@v1.0.0
    on: ["domain:your-domain"]
    include: [oncall, from-backstage-collector]
    with:
      backstage_discovery: "true"   # optional: read catalog-info.yaml first
```

- The `from-backstage-collector` sub-collector runs once the backstage collector's lookup (`.catalog.native.backstage.refs.entity`) is in the Component JSON. The JSON it reads can lag that write by several minutes, so it retries the read for up to `backstage_wait_seconds` (1800 by default), backing off up to 60s between attempts, then fails the run. The `oncall` checks wait for it.
- `oncall` writes `.oncall.service_lookup` for a component it can't map, and `from-backstage-collector` then writes `.oncall.service` if the live catalog maps it. The check reads `.oncall.service` first, so it passes. `oncall-cron` checks the same places, then the backstage collector's lookup in the default branch's Component JSON.
- The System and Domain are the ones the catalog file declares (`spec.system`, and that System's `spec.domain`), which the backstage collector also checks for referential integrity. A Component missing from the catalog still inherits from the System its file declares.
- A monorepo component whose entity is in a shared parent `catalog-info.yaml` (the backstage collector's `search_parent_dirs`) is always `from-backstage-collector`'s to collect: `oncall` reads only the component's own directory.
- A component with no catalog file at all is covered too when the backstage collector's [`catalog_api_fallback`](../backstage/README.md#repos-without-a-catalog-file) fetches its entity: the lookup lands in the same place, so `from-backstage-collector` maps it with no extra setting.

### Reusing recent results

With `cache_hours` set, `oncall` and `from-backstage-collector` first look up the component's latest PagerDuty result in the hub's SQL API, and reuse it instead of calling PagerDuty. That's one query in place of three PagerDuty calls, for accounts that run into PagerDuty's rate limit. It's off by default. It needs the hub's SQL API enabled, and the host in its connection string reachable from collector pods; otherwise every run reads PagerDuty live.

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/pagerduty@v1.0.0
    include: [oncall, oncall-cron]
    with:
      cache_hours: "24"
```

A run reuses the newest result for the same PagerDuty service on this component, from the default branch and, on a PR, that PR (`cache_from_default_branch: "false"` leaves out the default branch). It reuses it when every check of the `cache_policy` policy on that commit passed, wherever the commit was judged: on the default branch and in every PR that contains it. A skipped check doesn't count against it, and with `cache_failing: "true"` a failed one doesn't either and the result was read from PagerDuty less than `cache_hours` ago. Otherwise it reads PagerDuty live:

- A lookup error (a 429, a 5xx, a timeout, a rejected key) isn't a result; the run looks past it to the last real one.
- The newest result decides: if the latest read found a problem, an older pass isn't reused.
- If a run that reused a result then failed its checks, say after `min_participants` went up, the next run reads live.
- A reused result isn't reused again, so it expires `cache_hours` after its PagerDuty read.
- `oncall-cron` always reads live, so including it gives PRs a recent default-branch result to reuse.
- If the SQL API is off, unreachable or takes over 10 seconds, the run reads live.

A reused result is the read it came from, with `discovered_via` set by this run and `.oncall.cache` added. The run log says what was reused, or why the run read live. Checks don't change: a reused pass is a pass.

```json
{"oncall": {"cache": {"fetched_at": "2026-12-08T04:00:12Z", "git_sha": "1a2b3c4d5e6f…", "pr": null}}}
```

A passing setup that someone breaks, by deleting its schedule for example, can keep passing for up to `cache_hours`, unless a newer live read has already seen the problem. To read one component fresh, run `lunar collector run --only-cron --collector pagerduty.oncall-cron <component>`. With the default `cache_failing`, a failing component is read live on every run, so a fix shows on the next push or `/lunar rerun`.

### Inputs

| Input | Default | Description |
|-------|---------|-------------|
| `service_id` | *(empty — falls back to catalog meta)* | PagerDuty service ID (e.g. `PXXXXXX`). Optional if `pagerduty/service-id` meta annotation is set. |
| `pagerduty_base_url` | `https://api.pagerduty.com` | PagerDuty API base URL |
| `backstage_discovery` | `"false"` | When `"true"`, read the service ID from the checked-out `catalog-info.yaml` if meta and `service_id` don't give one. The live catalog needs no setting: it's the `from-backstage-collector` sub-collector. |
| `backstage_annotations` | `pagerduty.com/service-id,pagerduty/service-id` | Comma-separated annotation keys to read the service ID from, tried in order, in the checked-out file and the live catalog alike. |
| `backstage_catalog_paths` | `catalog-info.yaml,catalog-info.yml` | Comma-separated catalog-info file paths to try in the checked-out repo (first match wins). Only used when `backstage_discovery` is `"true"`. |
| `backstage_wait_seconds` | `1800` | How long the `from-backstage-collector` sub-collector retries reading the backstage collector's lookup before failing the run. |
| `cache_hours` | `"0"` (off) | Reuse the component's latest passing result for up to this many hours, counted from the PagerDuty read it came from. See [Reusing recent results](#reusing-recent-results). |
| `cache_failing` | `"false"` | Also reuse a result whose `cache_policy` checks failed. |
| `cache_from_default_branch` | `"true"` | On a PR, also reuse a result from the default branch. |
| `cache_policy` | `"oncall"` | The policy whose checks decide whether a result passed: the name the oncall policy, or your own on-call policy, is imported under. |
