# VCS Guardrails

Version control system (VCS) best practices and security policies for repositories

## Overview

This policy plugin enforces version control system security standards, focusing on branch protection rules that prevent unauthorized or risky changes to critical branches. Branch protection is a fundamental security control that ensures code review, testing, and approval processes are followed before changes reach production. Development teams using any supported version control system (such as GitHub or GitLab) should use this policy to enforce consistent protection rules across repositories.

## Policies

This plugin provides the following policies (use `include` to select a subset):

### Branch Protection Policies

These policies enforce specific branch protection requirements. Use `include` to select which policies to enforce.

| Policy | Description |
|--------|-------------|
| `branch-protection-enabled` | Branch protection must be enabled |
| `require-pull-request` | Pull requests must be required before merging |
| `minimum-approvals` | Pull requests must have minimum number of approvals (configurable via `min_approvals` input) |
| `require-non-author-approval` | Merging into the default branch must need an approval from someone other than the author. Errors when Lunar's GitLab token can't read the approval rules or policies (opt-in via the `require_non_author_approval` input; default branch only; see [Non-author approval](#non-author-approval)) |
| `require-codeowner-review` | Code owner review must be required |
| `dismiss-stale-reviews` | Stale reviews must be dismissed on new commits |
| `require-status-checks` | Status checks must be required to pass |
| `require-branches-up-to-date` | Branches must be up to date before merging |
| `disallow-force-push` | Force pushes must be disallowed |
| `disallow-branch-deletion` | Branch deletions must be disallowed |
| `require-linear-history` | Linear history must be required |
| `require-signed-commits` | Signed commits must be required |
| `disallow-bypass-actors` | Nobody can bypass protection: no ruleset bypass actors, admins enforced and no bypass allowances under classic protection (configurable via `allowed_bypass_actors`) |

### Non-author approval

`require-non-author-approval` is the GitLab counterpart of a GitHub branch protection rule that requires one approval. It's off until `require_non_author_approval` is `"true"`, on GitHub and GitLab alike. GitLab lets authors edit approval rules on their own merge requests by default, so turning it on everywhere at once would fail most GitLab projects.

On GitHub it passes when the default branch requires at least one approval. GitHub never lets an author approve their own pull request, so the github collector's existing data is enough, and GitHub users who don't turn the check on see no change. People who can bypass protection stay `disallow-bypass-actors`' job. `committers_count_as_authors` is GitLab-only because the github collector reads no matching GitHub setting.

On GitLab the project's own approval rules and settings come first. Set on the project or inherited from its top-level group or the instance, they pass when:

- an approval rule applies to the default branch and actually requires an approval. A rule GitLab approves automatically, because it has too few eligible approvers once the author is left out, doesn't count;
- **Prevent approval by merge request creator** is on (the default);
- **Prevent editing approval rules in merge requests** is on, because while it's off an author can remove the rules from their own merge request;
- with `committers_count_as_authors: "true"`, **Prevent approvals by users who add commits** is on too.

When they fall short, the gitlab collector reads the project's merge request approval policies once, and `minimum-approvals` reuses that read. Approval policies are a GitLab Ultimate feature, usually set centrally for a whole group, so projects that manage approvals that way pass without repeating the configuration in every project. Projects that pass through their own settings keep the same API calls and token access.

The check passes on one enforced policy that:

- covers every merge request into the default branch;
- requires an approval;
- blocks the author, and also people who add commits when that input is on.

A policy in warn mode, with bypass settings, or failing open doesn't count, because some merge requests can merge without it.

A collector only gets its own inputs, never the vcs policy's. Set `require_non_author_approval`, `committers_count_as_authors` and `min_approvals` to the same values on the gitlab collector; that's how `branch-protection` and `branch-protection-cron` know when to read policies ([details](../../collectors/gitlab/README.md#approval-rules-and-policies)).

| Collected data | Result |
|---|---|
| `require_non_author_approval` isn't `"true"` | Skip, before any data is read |
| Default branch not protected | Fail: the default branch isn't protected |
| GitHub, at least one required approval | Pass |
| GitHub, no required approval | Fail: no approval is required |
| GitLab, rules and settings pass | Pass, without reading policies |
| GitLab, a qualifying approval policy passes | Pass, naming the policy |
| GitLab, policies read with access confirmed, none passes | Fail: no qualifying approval policy found, plus each setting that falls short |
| GitLab, the token was denied the approval rules or settings (`403`), or confirmed unable to read policies | Error |
| GitLab, policy access couldn't be confirmed | Fail: could not verify |
| GitLab, rules and settings fall short and the collector didn't read policies (its inputs don't match) | Fail: could not verify, naming the gitlab collector input to set |
| GitLab Free or CE, confirmed | Fail: required approvals unsupported |
| Collection finished without enough evidence, including a `404` that Free or CE doesn't explain | Fail: could not verify |

GitLab answers a policy read with an empty list, not an error, when the token can't read policies, so an empty answer alone doesn't prove there are none. A non-empty answer proves access. For an empty one, the collector checks the token's role:

- An administrator, or someone with at least the Developer role on the project, makes it a confirmed "none".
- On GitLab.com, which has no Auditor users, a role below Developer is a confirmed denial.
- Elsewhere GitLab doesn't tell a non-admin token whether its user is an instance Auditor, who can read policies. So the answer is "could not verify"; v1 has no input to declare an Auditor token.

While collection is running, the check is pending. A bad or expired token, or an unreachable GitLab, fails the gitlab collector's run, which Lunar shows as a collector error. The check then keeps reading the last evidence, or reports "could not verify" if there is none. The check reads settings and policies, not merged merge requests, so it can't show that an approval happened.

On GitLab, `minimum-approvals` keeps counting the project's approval rules exactly as before, adding up their required approvals, so every project that passes today still passes without a policy read. When the sum falls short, it uses the same policy read and passes only if one qualifying policy requires at least `min_approvals` on its own. Policy counts are never added to the sum or to each other, because the same reviewer can satisfy them all. If the gitlab collector didn't read policies because its `min_approvals` is unset or lower, the check fails with the count it found and the fix, for example: "Found 1 required approval; central approval policies weren't checked against 2. Set the GitLab collector's `min_approvals` to `2`." Its errors, "required approvals unsupported" and "could not verify" work as they do for `require-non-author-approval`.

### Change Evidence Policies

These read what happened on each change rather than the settings: the commits of a pull request, and the commits a release ships.

| Policy | Description |
|--------|-------------|
| `pr-commits-signed` | Every commit in a pull request must carry a signature GitHub verified (PRs only) |
| `release-commits-merged-via-pr` | Every commit since the previous release tag must have reached the default branch through merged pull requests (default branch only; needs the github collector's opt-in `release-range`) |

A commit reached the default branch through merged pull requests when its own pull request merged into it, or merged into a branch that a later pull request carried on into it. Gitflow needs the second route, because GitHub links a feature commit to its pull request into `develop` and not to the release pull request from `develop` into the default branch. A branch that was merged by pull request and then pushed straight to the default branch fails. In a range GitHub couldn't list in full, a commit that can't be traced is unknown, so the check skips rather than fails.

### Repository Settings Policies

| Policy | Description |
|--------|-------------|
| `require-private` | Repository visibility must be private |
| `require-default-branch` | Default branch must match required name (configurable via `required_default_branch` input, defaults to "main") |
| `allowed-merge-strategies` | Merge strategies must match allowed list (configurable via `allowed_merge_strategies` input) |
| `require-job-token-allowlist` | GitLab only: only projects and groups on the project's CI/CD job token allowlist can access it with a job token. Skips when GitLab didn't say (opt-in via the `require_job_token_allowlist` input; default branch only; needs the gitlab collector's `job-token-allowlist`) |

`require-job-token-allowlist` is off until `require_job_token_allowlist` is `"true"`, so importing the whole policy, at any enforcement level, doesn't start failing GitLab projects after an upgrade. Until then it skips on every component.

## Required Data

This policy reads from the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.vcs.branch_protection.enabled` | boolean | Whether branch protection is enabled |
| `.vcs.branch_protection.require_pr` | boolean | Whether pull requests are required |
| `.vcs.branch_protection.required_approvals` | integer | Number of required approvals |
| `.vcs.branch_protection.source` | string | `gitlab`, or how GitHub protection was found (`classic`, `ruleset`, `none`) |
| `.vcs.branch_protection.approval_settings` | object | GitLab's merge request approval settings: `status`, and `allow_author_approval`, `allow_committer_approval`, `allow_rule_overrides` when `status` is `ok` |
| `.vcs.branch_protection.approval_policies` | object | GitLab Ultimate approval policies, read only when the rules and settings fall short: `status`, and `approvals_required`, `requires_non_author_approval`, `requires_non_committer_approval` and the policy names when `status` is `ok` |
| `.vcs.branch_protection.require_codeowner_review` | boolean | Whether code owner review is required |
| `.vcs.branch_protection.dismiss_stale_reviews` | boolean | Whether stale reviews are dismissed |
| `.vcs.branch_protection.require_status_checks` | boolean | Whether status checks are required |
| `.vcs.branch_protection.require_branches_up_to_date` | boolean | Whether branches must be up to date |
| `.vcs.branch_protection.allow_force_push` | boolean | Whether force pushes are allowed |
| `.vcs.branch_protection.allow_deletions` | boolean | Whether branch deletions are allowed |
| `.vcs.branch_protection.require_linear_history` | boolean | Whether linear history is required |
| `.vcs.branch_protection.require_signed_commits` | boolean | Whether signed commits are required |
| `.vcs.visibility` | string | Repository visibility |
| `.vcs.default_branch` | string | Default branch name |
| `.vcs.merge_strategies.allow_merge_commit` | boolean | Whether merge commits are allowed |
| `.vcs.merge_strategies.allow_squash_merge` | boolean | Whether squash merges are allowed |
| `.vcs.merge_strategies.allow_rebase_merge` | boolean | Whether rebase merges are allowed |
| `.vcs.branch_protection.rulesets[]` | array | Rulesets on the default branch; `bypass_actors[]` when the token can see them |
| `.vcs.branch_protection.enforce_admins` | boolean | Classic protection applies to administrators |
| `.vcs.branch_protection.bypass_pull_request_allowances` | object | Classic `users`, `teams`, `apps` allowed to skip the pull-request requirement |
| `.vcs.pr.commits[]` | array | The PR's commits with `signature.verified` and `signature.reason` |
| `.vcs.release_range` | object | Commits since the previous release tag, each with its merged `pull_request` when there is one |
| `.vcs.provider` | string | `github` or `gitlab`, read only to name the collector in a rerun hint |
| `.vcs.job_token_allowlist` | object | GitLab's CI/CD job token allowlist: `status`, and `enabled` when `status` is `ok` |

**Note:** This policy requires a VCS collector (such as `github` or `gitlab`) that populates the `.vcs` data.

## Installation

Add to your `lunar-config.yml`:

```yaml
policies:
  # Every check: branch protection and repository settings
  - uses: github://earthly/lunar-lib/policies/vcs@v1.0.0
    on: "domain:your-domain"  # Or use tags like production, critical
    enforcement: report-pr    # Options: draft, score, report-pr, block-pr, block-release, block-pr-and-release
    include:
      - branch-protection-enabled
      - require-pull-request
      - minimum-approvals
      - require-non-author-approval
      - require-codeowner-review
      - dismiss-stale-reviews
      - require-status-checks
      - require-branches-up-to-date
      - disallow-force-push
      - disallow-branch-deletion
      - require-linear-history
      - require-signed-commits
      - disallow-bypass-actors
      - pr-commits-signed
      - release-commits-merged-via-pr
      - require-private
      - require-default-branch
      - allowed-merge-strategies
      - require-job-token-allowlist
    with:
      min_approvals: 2
      allowed_merge_strategies: "squash"
      # required_default_branch: "main"
      require_non_author_approval: "true"  # opt-in
      require_job_token_allowlist: "true"  # opt-in, GitLab only

  # Use include to run only specific policies
  - uses: github://earthly/lunar-lib/policies/vcs@v1.0.0
    include:
      - branch-protection-enabled
      - require-pull-request
      - minimum-approvals
      - disallow-force-push
      - require-signed-commits
      - require-private
    on: "domain:your-domain"
    enforcement: block-pr
    with:
      min_approvals: 2

  # Gate releases (`lunar policy ok-release`) on every commit arriving by merged PR.
  # Needs release_tag_pattern set on the github collector.
  - uses: github://earthly/lunar-lib/policies/vcs@v1.0.0
    include:
      - release-commits-merged-via-pr
    on: "domain:your-domain"
    enforcement: block-release

  # Measure non-author approval on critical projects without blocking anything
  - uses: github://earthly/lunar-lib/policies/vcs@v1.0.0
    include:
      - require-non-author-approval
    on: [tier-0]
    enforcement: score
    with:
      require_non_author_approval: "true"
      # committers_count_as_authors: "true"

  # GitLab: measure CI/CD job token allowlist use on the dashboard without blocking anything
  - uses: github://earthly/lunar-lib/policies/vcs@v1.0.0
    include:
      - require-job-token-allowlist
    on: "domain:your-domain"
    enforcement: score
    with:
      require_job_token_allowlist: "true"

  # Run only repository settings policies
  - uses: github://earthly/lunar-lib/policies/vcs@v1.0.0
    include:
      - require-private
      - require-default-branch
      - allowed-merge-strategies
    on: "domain:your-domain"
    enforcement: report-pr
    with:
      allowed_merge_strategies: "squash,rebase"
```

### Re-checking with `/lunar rerun`

A repository admin fixes the branch-protection and repository-settings checks in the repository's settings, not in code. On a pull request, their failure messages end with the comment that re-checks it once that's done:

> Branch protection does not require pull requests before merging. Once a repository admin changes it, comment `/lunar rerun github.branch-protection`.

`rerun_collectors` names the collectors to rerun, as your configuration imports them. The default, `auto`, picks `<provider>.branch-protection` or `<provider>.repository` from `.vcs.provider`, so GitLab repositories get `gitlab.*`. Set it for a renamed import (`rerun_collectors: "github-ghes"`), or to `""` until your Hub accepts the comment: Lunar accepts it from 4.15.0 when comment reruns are enabled, which they are by default from 5.2.0.

## Examples

### Passing Example - Production Repository

A production repository with strict security controls:

```json
{
  "vcs": {
    "provider": "github",
    "visibility": "private",
    "default_branch": "main",
    "branch_protection": {
      "enabled": true,
      "branch": "main",
      "require_pr": true,
      "required_approvals": 2,
      "require_codeowner_review": true,
      "dismiss_stale_reviews": true,
      "require_status_checks": true,
      "require_branches_up_to_date": true,
      "allow_force_push": false,
      "allow_deletions": false,
      "require_linear_history": false,
      "require_signed_commits": true
    },
    "merge_strategies": {
      "allow_merge_commit": false,
      "allow_squash_merge": true,
      "allow_rebase_merge": false
    }
  }
}
```

With policy configuration using `include` to select desired checks:
```yaml
include:
  - branch-protection-enabled
  - require-pull-request
  - minimum-approvals
  - require-codeowner-review
  - dismiss-stale-reviews
  - require-status-checks
  - require-branches-up-to-date
  - disallow-force-push
  - disallow-branch-deletion
  - require-signed-commits
  - require-private
  - require-default-branch
  - allowed-merge-strategies
with:
  min_approvals: 2
  allowed_merge_strategies: "squash"
```

**This passes** because all security controls match policy requirements.

### Failing Example - Branch Protection Not Enabled

```json
{
  "vcs": {
    "branch_protection": {
      "enabled": false,
      "branch": "main"
    }
  }
}
```

With policy configuration:
```yaml
include:
  - branch-protection-enabled
  - minimum-approvals
with:
  min_approvals: 1
```

**Failure messages:**
- `branch-protection-enabled`: `"Branch protection is not enabled on main"`
- `minimum-approvals`: `"Branch protection is not enabled"`

### Failing Example - Wrong Settings

```json
{
  "vcs": {
    "visibility": "public",
    "default_branch": "master",
    "merge_strategies": {
      "allow_merge_commit": true,
      "allow_squash_merge": true,
      "allow_rebase_merge": false
    }
  }
}
```

With policy configuration:
```yaml
include:
  - require-private
  - require-default-branch
  - allowed-merge-strategies
with:
  allowed_merge_strategies: "squash"
  # required_default_branch defaults to "main"
```

**Failure messages:**
- `"Repository visibility is 'public', but policy requires 'private'"`
- `"Default branch is 'master', but policy requires 'main'"`
- `"Merge commits are enabled, but policy does not allow them (should be disabled)"`

## Remediation

### Branch Protection Policies

When branch protection policies fail, configure branch protection rules in your repository settings:

1. In your VCS provider, open the repository's branch protection settings (e.g. GitHub: Settings → Branches → Branch protection rules; GitLab: Settings → Repository → Protected branches and Merge request approvals)
2. Select your default branch (typically `main` or `master`) or create a new rule
3. Enable the required protection settings based on the policy failures (setting names vary by provider):
   - **Require pull request reviews before merging** - Set the number of required approvals
   - **Require review from Code Owners** - Enable if codeowner review is required
   - **Dismiss stale pull request approvals when new commits are pushed** - Enable if required
   - **Require status checks to pass before merging** - Enable and select required checks
   - **Require branches to be up to date before merging** - Enable if required
   - **Do not allow bypassing the above settings** - Disable "Allow force pushes" and "Allow deletions"
   - **Require linear history** - Enable if required by policy
   - **Require signed commits** - Enable if required by policy
4. Save the branch protection rule
5. On an open pull request, comment the `/lunar rerun` command from the failure message to re-check it

**`require-non-author-approval`**: on GitHub, require at least one approval in the branch protection rule or ruleset. On GitLab, in Settings → Merge requests → Merge request approvals, add an approval rule for the default branch (for example **All eligible users**, one approval), then under **Approval settings** select **Prevent approval by merge request creator** and **Prevent editing approval rules in merge requests**, plus **Prevent approvals by users who add commits** when `committers_count_as_authors` is on. Set on the top-level group, or for the instance, they lock every project below. On GitLab Ultimate, an approval policy that requires an approval on every merge request into the default branch and prevents the author approving passes the check too. A skip means the check isn't turned on. An error means Lunar's GitLab token can't read the project's approval rules, or its approval policies when the settings fall short; the gitlab collector README says which role each needs. "Could not verify" means Lunar has no usable evidence: look at the gitlab collector's runs, and check that its `require_non_author_approval`, `committers_count_as_authors` and `min_approvals` inputs match this policy's.

### Bypass and Change Evidence Policies

- **`disallow-bypass-actors`**: remove the listed bypass actors from each ruleset (Settings → Rules → Rulesets), or under classic protection turn on "Do not allow bypassing the above settings" and clear "Allow specified actors to bypass required pull requests". An actor you accept goes in `allowed_bypass_actors`. A skip means the token can't see a ruleset's bypass list; GitHub shows it only to callers with write access to the ruleset.
- **`pr-commits-signed`**: sign commits with a GPG, SSH or S/MIME key registered to your GitHub account, then re-sign the listed commits (e.g. `git rebase --exec 'git commit --amend --no-edit -S' <base>`) and force-push the branch.
- **`release-commits-merged-via-pr`**: the listed commits reached the default branch without a pull request into it. Either they were pushed there directly, or they were merged into another branch that was then pushed straight to the default branch. Land them through a pull request (revert and re-land), or record an exception with a Lunar release bypass. Require pull requests on the default branch so it can't recur.

### Repository Settings Policies

When repository settings policies fail, update repository settings:

1. In your VCS provider, open the repository's settings (e.g. GitHub: Settings → General; GitLab: Settings → General and Repository)
2. Update the relevant settings based on the policy failures:
   - **Repository visibility** (General section):
     - Change visibility to match policy requirements (Private or Public)
     - Note: Changing visibility may have security implications - consult your security team
   - **Default branch** (General section):
     - Rename your default branch if required (e.g., from `master` to `main`)
     - Most providers offer a default-branch rename control (e.g. GitHub's "Rename branch" button)
     - Update local clones and CI/CD configurations after renaming
   - **Merge button** (Pull Requests section):
     - Enable only the merge strategies listed in `allowed_merge_strategies`
     - Disable any strategies not in the allowed list
     - Example: If policy specifies `"squash,rebase"`, enable those two and disable merge commits
3. Save the changes
4. Re-run the Lunar collector and policy to verify compliance

**`require-job-token-allowlist`** (GitLab): in Settings → CI/CD → Job token permissions, add the groups and projects whose pipelines use this project (artifacts, packages, registry, API) to the CI/CD job token allowlist, then select **Only this project and any groups and projects in the allowlist**. Projects that aren't listed lose job token access; the authentication log on the same page (GitLab 17.6+) shows which projects have used one. A skip means the check isn't turned on (`require_job_token_allowlist`) or the collector couldn't read the setting; the gitlab collector README says which token it needs.
