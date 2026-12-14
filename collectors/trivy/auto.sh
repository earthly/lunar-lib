#!/bin/bash
set -eo pipefail

echo "Running Trivy vulnerability scan" >&2

# --- Scan-history preamble (opt-in; rescan/cron path only) -------------------
# This script is shared by the `auto` (code hook) and `rescan` (cron hook)
# sub-collectors (the cron one's name ends in "rescan", e.g. "trivy.rescan").
# INTEGRATION stamps .sca.source so it's clear whether the data came from an
# on-push scan ("code") or a scheduled re-scan ("cron").
#
# With scan_history_size > 0 the rescan snapshots the current .sca into a
# bounded .sca.history[] before overwriting it (point-in-time audit), and
# max_rescans optionally caps the total number of re-scans. Both default 0 =
# today's overwrite-only behavior. Only the rescan path participates.
case "${LUNAR_COLLECTOR_NAME:-}" in
  *rescan) INTEGRATION="cron"; IS_RESCAN=true ;;
  *)       INTEGRATION="code"; IS_RESCAN=false ;;
esac

HIST_SIZE="${LUNAR_VAR_SCAN_HISTORY_SIZE:-0}"
MAX_RESCANS="${LUNAR_VAR_MAX_RESCANS:-0}"
case "$HIST_SIZE" in ''|*[!0-9]*) HIST_SIZE=0 ;; esac
case "$MAX_RESCANS" in ''|*[!0-9]*) MAX_RESCANS=0 ;; esac

# Read the current merged .sca once (feeds both history and max_rescans). If the
# read fails while history/max_rescans is enabled, SKIP the re-scan (exit 0)
# rather than overwrite .sca: latest-cron-per-collector replaces the prior cron
# record wholesale, so a new record missing history/rescan_count would wipe the
# accumulated audit trail this feature exists to preserve. Skipping keeps the
# last good record; the next tick retries. (The default path — both inputs 0 —
# never reads and never skips, so today's overwrite-only behavior is unchanged.)
CUR_SCA="{}"
if [ "$IS_RESCAN" = true ] && { [ "$HIST_SIZE" -gt 0 ] || [ "$MAX_RESCANS" -gt 0 ]; }; then
  RAW_JSON=""
  if [ -n "${LUNAR_COMPONENT_ID:-}" ] \
     && RAW_JSON=$(lunar component get-json "$LUNAR_COMPONENT_ID" 2>/dev/null) \
     && [ -n "$RAW_JSON" ] \
     && printf '%s' "$RAW_JSON" | jq -e . >/dev/null 2>&1; then
    CUR_SCA=$(printf '%s' "$RAW_JSON" | jq -c '.sca // {}')
  else
    echo "Scan history: could not read current component JSON (LUNAR_COMPONENT_ID unset or get-json failed) — skipping this re-scan to preserve existing .sca.history / rescan_count" >&2
    exit 0
  fi
  # max_rescans: stop re-scanning once the monotonic tally reaches the cap.
  if [ "$MAX_RESCANS" -gt 0 ]; then
    CUR_COUNT=$(printf '%s' "$CUR_SCA" | jq -r '.rescan_count // 0' 2>/dev/null || echo 0)
    case "$CUR_COUNT" in ''|*[!0-9]*) CUR_COUNT=0 ;; esac
    if [ "$CUR_COUNT" -ge "$MAX_RESCANS" ]; then
      echo "Scan history: max_rescans ($MAX_RESCANS) reached (rescan_count=$CUR_COUNT) — skipping re-scan" >&2
      exit 0
    fi
  fi
fi
# ---------------------------------------------------------------------------

# Get Trivy version for source metadata
TRIVY_VERSION=$(trivy version -f json 2>/dev/null | jq -r '.Version // empty' || trivy version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?' || echo "")

# Run Trivy filesystem scan (vuln scanner only, JSON output)
RESULTS_FILE="/tmp/trivy-results.json"
SCAN_OK=false

if trivy fs --scanners vuln --format json . > "$RESULTS_FILE" 2>/tmp/trivy-stderr.log; then
  SCAN_OK=true
else
  echo "Full repo scan failed — falling back to individual manifest scanning" >&2

  # Find dependency manifests and scan each individually, merging results.
  # This handles multi-module repos where one bad pom.xml would kill the whole scan.
  MANIFESTS=$(find . -maxdepth 4 -type f \( \
    -name "go.sum" -o -name "package-lock.json" -o -name "yarn.lock" -o -name "pnpm-lock.yaml" \
    -o -name "requirements.txt" -o -name "Pipfile.lock" -o -name "poetry.lock" \
    -o -name "Gemfile.lock" -o -name "Cargo.lock" \
    -o -name "pom.xml" -o -name "build.gradle" -o -name "build.gradle.kts" \
    -o -name "composer.lock" -o -name "packages.lock.json" \
  \) ! -path "*/vendor/*" ! -path "*/node_modules/*" 2>/dev/null)

  if [ -z "$MANIFESTS" ]; then
    echo "No dependency manifests found — nothing to scan" >&2
    exit 0
  fi

  # Scan each manifest, collect all results
  echo '{"Results":[]}' > "$RESULTS_FILE"
  SCANNED=0
  while IFS= read -r manifest; do
    echo "  Scanning $manifest..." >&2
    if trivy fs --scanners vuln --format json "$manifest" > /tmp/trivy-single.json 2>/dev/null; then
      # Merge Results arrays
      jq -s '.[0].Results += (.[1].Results // []) | .[0]' "$RESULTS_FILE" /tmp/trivy-single.json > /tmp/trivy-merged.json
      mv /tmp/trivy-merged.json "$RESULTS_FILE"
      SCANNED=$((SCANNED + 1))
    fi
  done <<< "$MANIFESTS"

  if [ "$SCANNED" -gt 0 ]; then
    SCAN_OK=true
    echo "Scanned $SCANNED manifests individually" >&2
  else
    echo "No manifests could be scanned — skipping vulnerability collection" >&2
    exit 0
  fi
fi

if [ "$SCAN_OK" != "true" ]; then
  exit 0
fi

# Preserve the raw Trivy JSON so policies can read fields we don't normalize
# (CVSS scores, References, Description, CweIDs, DataSource, etc.).
lunar collect -j ".sca.native.trivy.results" - < "$RESULTS_FILE"

# Build source metadata JSON. collected_at dates each scan so a snapshot pushed
# into .sca.history[] is self-describing — integration + timestamp identify the
# release-time "code" scan vs a scheduled "cron" re-scan.
COLLECTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SOURCE_JSON=$(jq -n --arg version "$TRIVY_VERSION" --arg integration "$INTEGRATION" --arg collected_at "$COLLECTED_AT" '{
  tool: "trivy",
  integration: $integration,
  collected_at: $collected_at
} + (if $version != "" then {version: $version} else {} end)')

# Build the .sca.history + rescan_count fragment, merged into the .sca write
# below via `+ $extra`. rescan_count is bumped whenever EITHER input is set, so
# max_rescans works standalone (no dependency on scan_history_size). The history
# array is maintained only when scan_history_size > 0. The prior scan is
# snapshotted as a compact {source, vulnerabilities, summary} entry — no
# findings/native (those arrays concatenate across the code+cron records, so
# snapshotting them would double and bloat) and no nested history. Only appended
# when there's a real prior scan ($snap != {}). latest-cron-per-collector keeps
# only this run's cron record, so .sca.history never self-concatenates.
HISTORY_JSON="{}"
if [ "$IS_RESCAN" = true ] && { [ "$HIST_SIZE" -gt 0 ] || [ "$MAX_RESCANS" -gt 0 ]; }; then
  HISTORY_JSON=$(printf '%s' "$CUR_SCA" | jq -c --argjson size "$HIST_SIZE" '
    (.history // []) as $hist
    | (.rescan_count // 0) as $count
    | ({source, vulnerabilities, summary} | with_entries(select(.value != null))) as $snap
    | (if ($size > 0 and $snap != {}) then ($hist + [$snap]) else $hist end) as $all
    | ($all | length) as $len
    | ({rescan_count: ($count + 1)}
       + (if $size > 0
          then {history: (if $len > $size then ([$all[0]] + $all[($len - ($size - 1)):]) else $all end)}
          else {} end))' 2>/dev/null || echo "{}")
  [ -n "$HISTORY_JSON" ] || HISTORY_JSON="{}"
fi

# Check if any vulnerabilities found
VULN_COUNT=$(jq '[.Results[]? | .Vulnerabilities[]?] | length' "$RESULTS_FILE")
if [ "$VULN_COUNT" = "0" ] || [ -z "$VULN_COUNT" ]; then
  echo "No vulnerabilities found" >&2
  # Write everything in a single collect call to avoid merge fragmentation
  jq -n --argjson source "$SOURCE_JSON" --argjson extra "$HISTORY_JSON" '{
    source: $source,
    vulnerabilities: {critical: 0, high: 0, medium: 0, low: 0, total: 0},
    summary: {has_critical: false, has_high: false, all_fixable: true}
  } + $extra' | lunar collect -j ".sca" -
  exit 0
fi

# Build normalized findings, counts, and source in a single JSON blob
jq -c --argjson source "$SOURCE_JSON" --argjson extra "$HISTORY_JSON" '
  # Other ids for the same advisory (trivy reports the CVE and lists the GHSA here),
  # so an exemption written against either id matches. Absent when none.
  def aliases: ([.VendorIDs[]? | strings] - [.VulnerabilityID] | unique)
    | if length > 0 then {aliases: .} else {} end;
  # V3/V4 base scores per source, the version read off the vector prefix. Absent when none.
  def cvss: .VulnerabilityID as $id
    | [.CVSS | objects | to_entries[] | .key as $src | .value
       | ((.V3Score | numbers) as $s
          | {id: $id, source: $src, version: ((.V3Vector // "" | capture("^CVSS:(?<v>3\\.[0-9]+)/").v) // "3"), score: $s}),
         ((.V40Score | numbers) as $s | {id: $id, source: $src, version: "4.0", score: $s})]
    | if length > 0 then {cvss: .} else {} end;
{
  source: $source,
  vulnerabilities: {
    critical: [.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL")] | length,
    high:     [.Results[]?.Vulnerabilities[]? | select(.Severity == "HIGH")]     | length,
    medium:   [.Results[]?.Vulnerabilities[]? | select(.Severity == "MEDIUM")]   | length,
    low:      [.Results[]?.Vulnerabilities[]? | select(.Severity == "LOW")]      | length,
    total:    [.Results[]?.Vulnerabilities[]?] | length
  },
  findings: [.Results[] as $r | $r.Vulnerabilities[]? | {
    severity:    (.Severity | ascii_downcase),
    package:     .PkgName,
    version:     .InstalledVersion,
    ecosystem:   $r.Type,
    cve:         .VulnerabilityID,
    title:       .Title,
    fix_version: (.FixedVersion // null),
    fixable:     (.FixedVersion != null and .FixedVersion != "")
  } + aliases + cvss],
  summary: {
    has_critical: ([.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL")] | length > 0),
    has_high:     ([.Results[]?.Vulnerabilities[]? | select(.Severity == "HIGH")] | length > 0),
    all_fixable:  ([.Results[]?.Vulnerabilities[]? | select(.FixedVersion == null or .FixedVersion == "")] | length == 0)
  }
} + $extra' "$RESULTS_FILE" | lunar collect -j ".sca" -

echo "Found $VULN_COUNT vulnerabilities" >&2
