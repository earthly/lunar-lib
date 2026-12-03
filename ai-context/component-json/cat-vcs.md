# Category: `.vcs`

Version control settings (GitHub, GitLab, Bitbucket, etc.).

```json
{
  "vcs": {
    "provider": "github",
    "default_branch": "main",
    "branch_protection": {
      "enabled": true,
      "source": "ruleset",
      "branch": "main",
      "require_pr": true,
      "required_approvals": 2,
      "require_codeowner_review": true,
      "require_status_checks": true,
      "required_checks": ["ci/build", "ci/test"],
      "allow_force_push": false,
      "rulesets": [
        {
          "id": 1234567,
          "name": "main",
          "source_type": "Repository",
          "source": "acme/payments",
          "bypass_actors": [{"actor_type": "OrganizationAdmin", "bypass_mode": "always"}]
        }
      ]
    },
    "job_token_allowlist": {
      "status": "ok",
      "enabled": true,
      "projects": 2,
      "groups": 1,
      "checked_at": "2026-11-23T14:02:11Z"
    },
    "pr": {
      "number": 123,
      "title": "[ABC-456] Add payment validation",
      "description": "This PR adds validation logic for payment amounts...",
      "author": "jdoe",
      "labels": ["enhancement", "payments"],
      "head_sha": "9f1c2e7d...",
      "reviews": [
        {"reviewer": "alice", "state": "APPROVED", "submitted_at": "2024-05-02T15:40:51Z", "commit_sha": "9f1c2e7d..."}
      ],
      "commits": [
        {"sha": "9f1c2e7d...", "author": "jdoe", "signature": {"verified": true, "reason": "valid"}}
      ],
      "ticket": {
        "id": "ABC-456",
        "source": "jira",
        "url": "https://acme.atlassian.net/browse/ABC-456"
      }
    },
    "release_range": {
      "tag_pattern": "^v[0-9]+\\.[0-9]+\\.[0-9]+$",
      "head_sha": "c3e8a1f6...",
      "default_branch": "main",
      "base": {"tag": "v2.3.0", "sha": "e1d4b7a0..."},
      "total_commits": 1,
      "truncated": false,
      "commits": [
        {
          "sha": "c3e8a1f6...",
          "author": "jdoe",
          "signature": {"verified": true, "reason": "valid"},
          "pull_request": {"number": 123, "base_branch": "main", "head_branch": "abc-456-payment-validation", "merged_at": "2024-05-02T16:02:13Z",
                           "merged_by": "jdoe", "head_sha": "9f1c2e7d...",
                           "approvals": [{"reviewer": "alice", "submitted_at": "2024-05-02T15:40:51Z", "commit_sha": "9f1c2e7d..."}]}
        }
      ]
    }
  }
}
```

**Note:** The `.vcs.pr` object is only present when in PR context. Check `c.exists(".vcs.pr")` before accessing. `.vcs.release_range` is only present on the default branch, and only when the github collector's opt-in `release-range` sub-collector is configured. A commit without a `pull_request` belongs to no merged PR. `pull_request.base_branch` / `head_branch` say where that PR merged from and into: a gitflow feature commit is linked only to its PR into `develop`, and reached the default branch through the later PR whose `head_branch` is `develop`.

A ruleset's `bypass_actors` is omitted when the collector's token can't see it (GitHub shows it only to callers with write access to the ruleset); `[]` means nobody can bypass.

`.vcs.branch_protection.approval_settings` is GitLab-only: `status` is `ok` when GitLab answered the approval rule and approval setting reads, else `forbidden` (GitLab answered `403`), `unsupported` (Free or CE confirmed) or `unverified` (a `404` that Free or CE doesn't explain). When `ok`, `allow_author_approval`, `allow_committer_approval` and `allow_rule_overrides` are GitLab's effective merge request approval settings (instance, then top-level group, then project), and `required_approvals` is written only then. As with the job token allowlist, read `status` first. `.vcs.branch_protection.approval_policies` appears only when the collector read GitLab Ultimate approval policies, which it does once, when the rules and settings don't satisfy what its inputs ask for: `status` (`ok`, `forbidden`, `unverified`), and when `ok`, `approvals_required` (the largest single qualifying policy's count), `requires_non_author_approval`, `requires_non_committer_approval`, and the policy names. `required_approvals` keeps its sum of the default branch's rules; `approval_settings.enforced_rule_approvals` is the largest single rule GitLab can't approve automatically.

`.vcs.job_token_allowlist` is GitLab-only and default-branch only. `status` is `ok` when GitLab answered, else `forbidden` (403) or `not_found` (404): unknown, never on or off. GitLab shows the setting only to Maintainers. When `ok`, `enabled` is GitLab's `inbound_enabled`, and `projects` (excluding the project itself) and `groups` count the allowlist when it's on. Every record writes `status`, and the push and `-cron` records merge newest last, so read `status` first: an older read's `enabled` can linger after a newer denied read.

## Key Policy Paths

- `.vcs.default_branch` — Default branch name
- `.vcs.branch_protection.enabled` — Protection active
- `.vcs.branch_protection.source` — How protection was detected: `"classic"` (legacy branch protection), `"ruleset"` (GitHub rulesets), or `"none"` (neither configured) on GitHub; `"gitlab"` on GitLab
- `.vcs.branch_protection.required_approvals` — Min approvals
- `.vcs.branch_protection.approval_settings.status` — GitLab: `ok`, or why GitLab didn't say (`forbidden`, `unsupported`, `unverified`); read it before the flags
- `.vcs.branch_protection.approval_settings.enforced_rule_approvals` — GitLab: the largest single approval rule GitLab can't approve automatically, for `require-non-author-approval`
- `.vcs.branch_protection.approval_policies.requires_non_author_approval` — GitLab Ultimate: one enforced approval policy requires a non-author approval on every merge request into the default branch (when `status` is `ok`)
- `.vcs.branch_protection.approval_policies.approvals_required` — GitLab Ultimate: the largest single qualifying policy's approval count, for `minimum-approvals`
- `.vcs.branch_protection.approval_settings.allow_author_approval` — GitLab: merge request authors can approve their own merge requests (when `status` is `ok`)
- `.vcs.branch_protection.approval_settings.allow_rule_overrides` — GitLab: authors can edit or remove approval rules on their own merge request (when `status` is `ok`)
- `.vcs.branch_protection.require_codeowner_review` — CODEOWNER approval
- `.vcs.branch_protection.rulesets[].bypass_actors` — Who can bypass each ruleset (absent when not visible to the token)
- `.vcs.branch_protection.enforce_admins` — Classic protection applies to administrators
- `.vcs.pr.ticket.id` — Extracted ticket reference (only in PR context)
- `.vcs.pr.reviews[]` — Reviews submitted before the last push (only in PR context)
- `.vcs.pr.commits[].signature.verified` — GitHub verified the commit's signature (only in PR context)
- `.vcs.release_range.commits[].pull_request` — The merged PR that brought a released commit in (default branch only)
- `.vcs.job_token_allowlist.status` — `ok`, or why GitLab didn't say (`forbidden`, `not_found`); read it before `enabled`
- `.vcs.job_token_allowlist.enabled` — GitLab project accepts CI/CD job tokens only from its allowlist (when `status` is `ok`)
