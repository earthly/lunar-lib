# SAST Guardrails

Enforces Static Application Security Testing (SAST) scanning standards for code security.

## Overview

This policy validates that SAST scanning is configured and enforces finding thresholds for code security. `executed`, `max-severity` and `max-total` work with any scanner that writes the normalized `.sast` path (Semgrep, CodeQL, Snyk Code, SonarQube, etc.). `scan-coverage` and `scan-findings` read `.sast.scan`, the per-commit record of the semgrep collector's `auto`, and answer two separate questions: did the latest scan of this commit cover every in-scope file, and did it find anything at or above the threshold.

## Policies

This plugin provides the following policies (use `include` to select a subset):

| Policy | Description | Failure Meaning |
|--------|-------------|-----------------|
| `executed` | Verifies SAST scanning ran | No scanner has written to `.sast`, or the latest scan attempt failed |
| `scan-coverage` | The latest scan of this commit completed and covered every in-scope file | No scan record, a failed attempt, or a coverage gap (accepted gaps are listed as exceptions) |
| `scan-findings` | No findings at or above `min_severity` in the files that scan analyzed | A finding at or above the threshold, or no result because the latest attempt failed |
| `max-severity` | No findings at or above severity threshold | Findings found at configured severity or higher |
| `max-total` | Total findings under threshold | Total count exceeds configured limit |

## Required Data

This policy reads from the following Component JSON paths:

| Path | Type | Provided By |
|------|------|-------------|
| `.sast` | object | Any SAST collector (Semgrep, CodeQL, etc.) |
| `.sast.scan` | object | The semgrep collector's `auto` (`status`, `git_sha`, `coverage`) |
| `.sast.issues` | array | SAST collector (`scan-findings` lists them) |
| `.sast.findings.critical` | number | SAST collector |
| `.sast.findings.high` | number | SAST collector |
| `.sast.findings.medium` | number | SAST collector |
| `.sast.findings.low` | number | SAST collector |
| `.sast.findings.total` | number | SAST collector |
| `.sast.summary.has_critical` | boolean | SAST collector (preferred) |
| `.sast.summary.has_high` | boolean | SAST collector (preferred) |
| `.sast.summary.has_medium` | boolean | SAST collector (preferred) |
| `.sast.summary.has_low` | boolean | SAST collector (preferred) |

**Note:** If collectors don't yet write finding counts, the `max-severity` and `max-total` checks will fail. Use `include: [executed]` to only verify the scanner ran until collectors are enhanced.

## Installation

To check that every commit has a complete scan, use the two scan checks with `require_scan`. A commit is verified clean only when both pass. A clean `scan-findings` next to a failing `scan-coverage` means nothing was found in a partial scan.

```yaml
policies:
  - uses: github://earthly/lunar-lib/policies/sast@main
    on: ["domain:your-domain"]   # the same on: as the semgrep collector's auto
    enforcement: report-pr
    include: [scan-coverage, scan-findings]
    with:
      min_severity: "high"
      require_scan: "true"
```

For scanners that only report that they ran:

Add to your `lunar-config.yml`:

```yaml
policies:
  - uses: github://earthly/lunar-lib/policies/sast@main
    on: ["domain:your-domain"]
    enforcement: report-pr
    include: [executed, max-severity, max-total]
    with:
      min_severity: "high"        # Fail on critical and high findings
      max_total_threshold: "10"   # Fail if more than 10 total findings
```

## Examples

### Passing Example

```json
{
  "sast": {
    "source": { "tool": "semgrep", "integration": "github_app" },
    "findings": { "critical": 0, "high": 0, "medium": 3, "total": 8 },
    "summary": { "has_critical": false, "has_high": false }
  }
}
```

### Failing Example

```json
{
  "sast": {
    "source": { "tool": "semgrep", "integration": "github_app" },
    "findings": { "critical": 1, "high": 3, "medium": 12, "total": 20 },
    "summary": { "has_critical": true, "has_high": true }
  }
}
```

**Failure messages:**
- `executed`: "No SAST scanning data found. Ensure a scanner (Semgrep, CodeQL, etc.) is configured."
- `max-severity`: "Critical SAST findings detected (1 found)"
- `max-total`: "Total code findings (20) exceeds threshold (10)"

## Remediation

When this policy fails, you can resolve it by:

1. **`executed` failure:** Configure a SAST scanner (Semgrep, CodeQL, SonarQube) in your CI pipeline or as a GitHub App integration.
2. **`max-severity` failure:** Review and remediate flagged code issues by applying the recommended fixes or marking as false positives in your scanner's configuration.
3. **`max-total` failure:** Reduce total finding count by addressing code issues.
