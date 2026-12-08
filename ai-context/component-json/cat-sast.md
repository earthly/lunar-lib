# Category: `.sast`

Static Application Security Testing. **Normalized across Semgrep, SonarQube, CodeQL, etc.**

```json
{
  "sast": {
    "source": {
      "tool": "semgrep",
      "version": "1.50.0",
      "integration": "ci"
    },
    "findings": {
      "critical": 0,
      "high": 2,
      "medium": 5,
      "low": 12,
      "total": 19
    },
    "issues": [
      {
        "severity": "high",
        "rule": "use-of-weak-crypto",
        "file": "crypto/hash.go",
        "line": 42,
        "message": "Use of weak cryptographic algorithm MD5",
        "category": "security"
      }
    ],
    "summary": {
      "has_critical": false,
      "has_high": true
    }
  }
}
```

## Scan record (`.sast.scan`)

The semgrep collector's `auto` writes one record per attempt at each commit. The hub keeps only a code collector's newest run at a commit, so the record is always the latest attempt, including a failed one:

```json
{
  "sast": {
    "scan": {
      "status": "completed",
      "error": "",
      "git_sha": "c42040ab4c979d0b9e6b25aef49cbac1b5488ea3",
      "started_at": "2026-12-08T19:44:48Z",
      "finished_at": "2026-12-08T19:44:51Z",
      "duration_ms": 2605,
      "scanner": {"name": "semgrep", "version": "1.188.0"},
      "ruleset": {"source": "github://acme/security-rules/semgrep/rules.yaml@<commit>", "sha256": "<sha256>", "rules": 4, "rules_by_language": {"bash": 2, "python": 1, "typescript": 1}},
      "coverage": {
        "status": "incomplete",
        "inventory": {"files": 6, "in_scope": 4, "excluded": 1, "other": 1, "by_language": {"bash": 1, "python": 2, "typescript": 1}},
        "analyzed": 2,
        "gaps": [
          {"file": "hidden/job.py", "language": "python", "reason": "ignored_by_repo"},
          {"file": "scripts/notify.sh", "language": "bash", "reason": "partial_parse", "line": 3}
        ],
        "excluded": [{"pattern": "tests", "files": ["tests/test_util.py"]}],
        "repo_ignore": {"file": ".semgrepignore", "sha256": "<sha256>"},
        "suppressed": []
      }
    }
  }
}
```

- `status` is `completed` or `failed`. A failed attempt carries `error` and has no `coverage`, and the collector writes no `findings`, `summary` or `issues` for it.
- `coverage.status` is `complete` (every in-scope file analyzed), `complete_with_exceptions` (every gap is centrally accepted) or `incomplete`.
- A gap's `reason` is one of `partial_parse`, `timeout`, `out_of_memory`, `too_large`, `analysis_failed`, `ignored_by_repo` or `not_targeted`. An accepted gap also has `accepted: true` and `accepted_reason`.
- `suppressed` lists results hidden by `nosemgrep` comments, which aren't counted in `findings`.

## Key Policy Paths

- `.sast` — SAST scan executed (use `assert_exists(".sast")`)
- `.sast.findings.critical` — Critical findings
- `.sast.summary.has_critical` — Any criticals
- `.sast.scan.status`, `.sast.scan.coverage.status` — The latest attempt at this commit, and whether it covered every in-scope file (`sast.scan-coverage`)
