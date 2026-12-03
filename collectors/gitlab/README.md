# GitLab Collector

Collects GitLab project settings, protected-branch rules, access permissions, CI/CD job token access, and merge-request metadata via the GitLab API.

## Overview

This collector is the GitLab equivalent of the [`github`](../github) collector. It queries the GitLab API to gather version control system (VCS) configuration — project visibility, default branch, topics, merge method, protected-branch and approval rules, and access permissions — and, in merge-request context, the metadata of the MR being evaluated. It writes to the same `.vcs.*` schema as the GitHub collector so the shared `vcs` policy and the ticket collectors (`jira`, `linear`) work on GitLab-hosted repositories. It requires the `LUNAR_SECRET_GL_TOKEN` environment variable for API authentication, and takes an optional `gitlab_host` input (default `gitlab.com`) for self-managed instances.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.vcs.provider` | string | VCS provider name (always "gitlab") |
| `.vcs.default_branch` | string | Default branch name (e.g., "main", "master") |
| `.vcs.visibility` | string | Project visibility (public, internal, private) |
| `.vcs.topics` | array | Project topics/tags |
| `.vcs.merge_strategies` | object | Allowed merge strategies, mapped from the GitLab merge method |
| `.vcs.branch_protection` | object | Protected-branch and approval rules (`source: "gitlab"`) |
| `.vcs.access` | object | Project members and shared groups |
| `.vcs.job_token_allowlist` | object | Whether the project limits which projects' CI/CD job tokens can access it (default branch only) |
| `.vcs.pr` | object | Merge-request metadata (populated only in MR context) |

### Merge-request fields (`.vcs.pr`)

| Path | Type | Description |
|------|------|-------------|
| `.vcs.pr.number` | number | Merge-request IID |
| `.vcs.pr.title` | string | MR title (source for ticket-ID extraction) |
| `.vcs.pr.description` | string | MR description |
| `.vcs.pr.url` | string | Web URL of the merge request |
| `.vcs.pr.source_branch` | string | Source branch name |
| `.vcs.pr.target_branch` | string | Target branch name |
| `.vcs.pr.author` | string | Author username |
| `.vcs.pr.labels` | array | MR label names |
| `.vcs.pr.draft` | boolean | Whether the MR is a draft |
| `.vcs.pr.state` | string | MR state, normalized to the shared vocabulary (`open`, `closed`, `merged`) |

### Job token allowlist fields (`.vcs.job_token_allowlist`)

| Path | Type | Description |
|------|------|-------------|
| `.vcs.job_token_allowlist.status` | string | `ok` when GitLab answered; `forbidden` (HTTP 403, the token's user isn't a Maintainer) or `not_found` (HTTP 404) when it didn't. Every record has it, and the newest record's wins, so read it before `enabled` |
| `.vcs.job_token_allowlist.enabled` | boolean | When `status` is `ok`. `true`: only projects and groups on the allowlist can access this project with a CI/CD job token. `false`: any project's job token can. GitLab's effective `inbound_enabled`, so also `true` when an administrator enforces the allowlist instance-wide |
| `.vcs.job_token_allowlist.projects` | number | Other projects on the allowlist, not counting this one. Only when `enabled`, and left out when the list can't be read |
| `.vcs.job_token_allowlist.groups` | number | Groups on the allowlist; each covers every project under it. Only when `enabled`, and left out when the list can't be read |
| `.vcs.job_token_allowlist.checked_at` | string | When GitLab was asked (UTC). The setting can change without a commit |

## Collectors

This integration provides the following collectors (use `include` to select a subset):

| Collector            | Description                                                                                                                                                            |
|----------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `merge-request`      | Populates `.vcs.pr.*` with the metadata of the MR being evaluated (title, description, branches, author, labels, draft, state, URL). Runs only in merge-request context. This is the GitLab source of `.vcs.pr.*` that the ticket and change-management policies consume. |
| `repository`         | Collects basic project settings including visibility, default branch, topics, and the merge method mapped onto `.vcs.merge_strategies`.                               |
| `branch-protection`  | Collects protected-branch config, MR approval rules and approval settings, external status checks, and push rules for the default branch, normalized into `.vcs.branch_protection` with `source: "gitlab"`. |
| `access-permissions` | Collects project members and shared groups (does not expand group memberships).                                                                                      |
| `job-token-allowlist` | Reads whether the project limits which projects' CI/CD job tokens can access it, and how many projects and groups its allowlist holds. Default branch only; needs a Maintainer's token (see [Job token allowlist](#job-token-allowlist)). |
| `repository-cron` | `repository` on a schedule instead of on push (see [Scheduled collection](#scheduled-collection)). |
| `branch-protection-cron` | `branch-protection` on a schedule instead of on push. |
| `access-permissions-cron` | `access-permissions` on a schedule instead of on push. |
| `job-token-allowlist-cron` | `job-token-allowlist` on a schedule instead of on push. |

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/gitlab@v1.0.0
    on: ["domain:your-domain"]  # Or use tags like [backend, kubernetes]
    include:
      - merge-request       # MR metadata
      - repository          # Project settings
      - branch-protection   # Protected branches and approval rules
      - access-permissions  # Members and shared groups
    with:
      gitlab_host: gitlab.com   # Set to your self-managed host if applicable
    secrets:
      GL_TOKEN: ${{ secrets.GL_TOKEN }}
```

### `GL_TOKEN`

A GitLab personal or project access token with `read_api` scope. Used for all GitLab API calls (project settings, protected branches, approval rules, members, and merge-request metadata).

On a private project, GitLab lists approval rules only to administrators and members with at least the Reporter role, so a token whose user is only an instance Auditor gets `403` there and `branch-protection` records `approval_settings.status: forbidden`, which the vcs `require-non-author-approval` check reports as an error. Internal and public projects answer any signed-in user. Reading a project's merge request approval policies, which `branch-protection` does only when a vcs check needs them (see [Approval rules and policies](#approval-rules-and-policies)), needs a user with at least the Developer role there, or an instance Auditor or administrator.

### Scheduled collection

`repository`, `branch-protection`, `access-permissions` and `job-token-allowlist` each have a `-cron` variant that runs the same collection on every component the import matches, on `cron_schedule` (a cron expression in UTC, daily at 08:00 by default). It picks up settings changed without a commit and covers projects with no recent pushes. After a configuration change, Lunar shows no scheduled data until the next run, so a short schedule keeps that gap small. Include one variant of each, not both: Lunar concatenates arrays written by two collectors, so lists such as `.vcs.access.collaborators` would repeat.

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/gitlab@v1.0.0
    on: ["domain:your-domain"]
    include: [merge-request, repository-cron, branch-protection-cron, access-permissions-cron]
    with:
      gitlab_host: gitlab.example.com
      cron_schedule: "0 */6 * * *"
```

### Job token allowlist

`job-token-allowlist` makes one read per project, `GET /projects/:id/job_token_scope` (GitLab 16.0+), and reads the two allowlists only when it's on. It addresses the project by the gitlab cataloger's `meta.project_id` when there is one, so renamed projects still resolve. Import it separately, scoped to the projects you want measured:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/gitlab@v1.0.0
    name: gitlab-job-tokens
    on: [tier-0]
    include: [job-token-allowlist]
    with:
      gitlab_host: gitlab.example.com
```

GitLab shows this setting only to Maintainers, and a `read_api` token on a Maintainer can also read the project's CI/CD variables. On GitLab 19.2+, use a fine-grained personal access token from a Maintainer with only **Job Token Scope: Read** and **Job Token Scope Allowlist: Read**, which cover these three reads, and set it as `GL_ALLOWLIST_TOKEN`; this sub-collector then uses it instead of `GL_TOKEN`. Every collector gets every collector secret, so the token's scope is what limits it, not the separate secret.

Before rolling it out, run the same read against one project with the token the collector will use (`GL_ALLOWLIST_TOKEN` if set, else `GL_TOKEN`). `HTTP 200` with `inbound_enabled` in the body means it will work; `HTTP 403` means the token's user isn't a Maintainer there:

```bash
curl -s -w '\nHTTP %{http_code}\n' -H "PRIVATE-TOKEN: $TOKEN" \
  "https://gitlab.example.com/api/v4/projects/<project-id>/job_token_scope"
```

A `403` or `404` is recorded in `.status`. A `401`, `429`, `5xx`, network failure or unreadable answer records nothing and fails the run, so a bad token or an outage never replaces an earlier result. On push, projects without recent commits need a one-off `lunar collector run --all --collector gitlab-job-tokens.job-token-allowlist --only-code`; `job-token-allowlist-cron` covers them on its schedule instead.

The allowlist says who may reach a project, not what the project depends on. Where it's off, it says nothing about which projects use job tokens against the project, and those are the projects turning it on would break; the project's job token authentication log (GitLab 17.6+) shows them. Job tokens can still read some resources of public or internal projects that aren't on the list, and other token types aren't affected by it.

### Why `.vcs.pr.*` matters

The `jira` and `linear` ticket collectors extract a ticket ID from the merge/pull-request title to populate `.vcs.pr.ticket.*`, which the `ticket` and change-management (e.g. change→ticket) policies enforce. The `github` and `gitlab` collectors are the source of `.vcs.pr.*`: on GitLab, this collector's `merge-request` sub-collector supplies it; on GitHub, the `github` collector's `pull-request` sub-collector does. The ticket collectors' after-json variant (e.g. jira's `ticket-from-json`) then reads `.vcs.pr.title` from Component JSON — no SCM API call, provider-agnostic.

### Self-managed instances and nested namespaces

Set the `gitlab_host` input to your instance host; the API base is derived from the host prefix of the component ID. GitLab projects can live under nested groups (`group/subgroup/project`), so the full project path is URL-encoded for the API and multi-segment namespaces are handled.

### Merge-method mapping

GitLab exposes a single `merge_method` (`merge`, `rebase_merge`, `ff`) plus squash options rather than GitHub's three independent booleans. These are normalized onto `.vcs.merge_strategies.allow_merge_commit` / `allow_rebase_merge` / `allow_squash_merge` so the shared `vcs` policy applies unchanged.

### Approval rules and policies

`branch-protection` (and `branch-protection-cron`) feed two vcs checks, `require-non-author-approval` and `minimum-approvals`. It reads the project's own rules and settings first, and the project's merge request approval policies only when those fall short.

**Which approval rules count for `require-non-author-approval`.** A rule counts when it applies to the default branch (all protected branches, all branches, or a listed protected branch matching it) and actually requires an approval:

- `any_approver` rules ("All eligible users") with at least one required approval always count. GitLab never approves them automatically.
- `regular` rules count only while GitLab can't approve them automatically. It does that for a rule with more required approvals than eligible approvers, counted after it removes the author when author approval is prevented. So the rule needs more eligible approvers than it requires when author approval is prevented, and at least as many otherwise. A positive count on a rule nobody can satisfy proves nothing.
- `report_approver` rules apply only when a report triggers them, so they don't count. Neither does Lunar's own merge-gate rule (`Lunar guardrails`), which only Lunar's account can approve.

The largest count among those rules goes in `approval_settings.enforced_rule_approvals`, which `require-non-author-approval` reads. `minimum-approvals` keeps reading `required_approvals`, computed exactly as before: the sum over the rules that apply to the default branch, or the deprecated `approvals_before_merge` when there are none. Keeping the sum means no project that passes `minimum-approvals` today starts failing. A sum can overstate, because one reviewer can satisfy several rules at once, which is why policy counts are never added to it.

**When policies are read.** Approval policies are a GitLab Ultimate feature, usually set once for a whole group. The collector reads them, once, only when a check that needs evidence isn't satisfied by the rules and settings. Both checks then reuse that read. Projects that manage approvals centrally pass without repeating their configuration in every project, and projects that pass through their own settings keep the same API calls and token access. A Lunar collector only gets its own import's inputs, never the vcs policy's, so the collector has three inputs that mirror the policy's. Set them to the same values on the gitlab collector import:

- `require_non_author_approval: "true"`: read policies when the rules and settings don't require an approval from someone other than the author.
- `committers_count_as_authors: "true"`: also read them when the settings still let people who add commits approve. Otherwise Lunar would fail a project whose policy already blocks committers.
- `min_approvals`: read them when `required_approvals`, the sum, is below it. Empty, the default, keeps `minimum-approvals` on the rules alone.

Both `branch-protection` and `branch-protection-cron` read these inputs from the import that includes them. A `-cron` variant imported on its own entry needs the same `with:` there.

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/gitlab@v1.0.0
    on: ["domain:your-domain"]
    include: [branch-protection-cron]
    with:
      gitlab_host: gitlab.example.com
      require_non_author_approval: "true"  # same values as the vcs policy import
      committers_count_as_authors: "true"
      min_approvals: "1"
```

**Which policies qualify.** The collector reads `project.approvalPolicies(relationship: INHERITED)` over GraphQL, so group policies count. A policy qualifies only if all of these hold, because otherwise some merge requests can merge without it:

- it's enabled and enforced: not in warn mode, with no bypass settings, and not failing open;
- it has an `any_merge_request` rule for all commits that covers the default branch without excepting it.

From the qualifying policies, the collector records:

- the largest single approval count, whether or not authors can approve, for `minimum-approvals`;
- whether one policy requires an approval and prevents approval by the author, for `require-non-author-approval`;
- whether that policy also prevents approval by people who add commits.

**Reading an empty answer.** GitLab answers a policy read with an empty list, not an error, when the token can't read policies, so an empty answer alone doesn't prove there are none. A non-empty answer proves access. Only an empty answer gets the role precheck: `GET /user`, then `GET /projects/:id/members/all/<user id>`, which includes inherited membership.

- If the user is an administrator, or at least a Developer on the project, the empty answer means no qualifying policy (`status: ok`).
- On GitLab.com, which has no Auditor users, a user below Developer is a confirmed denial (`forbidden`).
- Anywhere else, GitLab doesn't tell a non-admin token whether its user is an instance Auditor, who can read policies. So the answer is inconclusive (`unverified`). v1 has no input to declare an Auditor token.

### Branch-protection field mapping

`.vcs.branch_protection` is normalized so the shared `vcs` policy checks evaluate GitLab the same as GitHub:

| `.vcs.branch_protection` field | GitLab source |
|---|---|
| `required_approvals` | unchanged: the sum of `approval_rules[].approvals_required` for the rules that apply to the default branch, or the deprecated `approvals_before_merge` when there are none. Written only when `approval_settings.status` is `ok` |
| `approval_settings.status` | `ok` when GitLab answered both `GET /projects/:id/approval_rules` and `GET /projects/:id/approvals`. `forbidden`: GitLab answered `403`, usually a user below Reporter on a private project. `unsupported`: Free or CE is confirmed, because `GET /metadata` reports `enterprise: false` or (GitLab 19.6+) `plan: free`, or on GitLab.com the top-level namespace's `plan` is `free`; this wins over a `403` or `404`. `unverified`: a `404` that isn't confirmed Free or CE. Every record has it, and the newest record's wins, so read it before the other fields |
| `approval_settings.allow_author_approval` | `merge_requests_author_approval`: the effective value after the instance and top-level group settings |
| `approval_settings.allow_committer_approval` | the inverse of `merge_requests_disable_committers_approval` |
| `approval_settings.allow_rule_overrides` | the inverse of `disable_overriding_approvers_per_merge_request`: `true` lets authors edit or remove the approval rules of their own merge request |
| `approval_settings.enforced_rule_approvals` | the largest `approvals_required` of a single rule that applies to the default branch and that GitLab can't approve automatically (see [Approval rules and policies](#approval-rules-and-policies)) |
| `approval_policies.status` | Written only when the collector read policies. `ok`: a non-empty answer, or an empty one with access confirmed (administrator, or Developer or higher on the project). `forbidden`: denial confirmed (GitLab.com, user below Developer). `unverified`: an empty answer whose access couldn't be confirmed, or an answer the collector couldn't read |
| `approval_policies.approvals_required` | the largest approval count of a single qualifying policy, 0 when none qualifies |
| `approval_policies.requires_non_author_approval` | one qualifying policy requires an approval and prevents approval by the author |
| `approval_policies.requires_non_committer_approval` | that policy also prevents approval by people who add commits |
| `approval_policies.approvals_policy` / `non_author_policy` | the names of the policies behind the two values above |
| `require_status_checks` / `required_checks` | `only_allow_merge_if_pipeline_succeeds`, **and** configured **External Status Checks** (their names populate `required_checks`) |
| `require_codeowner_review` | protected branch `code_owner_approval_required` |
| `dismiss_stale_reviews` | MR approval setting `reset_approvals_on_push` |
| `require_signed_commits` | push rule `reject_unsigned_commits` |
| `require_linear_history` | `merge_method == "ff"` (fast-forward merges enforce linear history) |

Approval rules and settings, external status checks, and push rules are GitLab **premium/Ultimate** features. On the approval rule and setting reads, a `403` is recorded as `forbidden` and a `404` as `unverified`, unless Free or CE is confirmed (`unsupported`), and `required_approvals` is left out unless `status` is `ok`. Bad credentials (`401`), rate limits (`429`), `5xx` and network failures record nothing and fail the run, which Lunar shows as a collector error, so an earlier result stands. External status checks and push rules still degrade to their safe defaults (`false`) on CE/unlicensed instances. GitHub's `require_branches_up_to_date` has no GitLab equivalent and is left unset (the `require-branches-up-to-date` check is GitHub-specific).
