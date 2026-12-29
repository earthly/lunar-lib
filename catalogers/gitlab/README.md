# GitLab Cataloger

Discovers the GitLab groups a service account maintains and catalogs their projects as Lunar components.

## Overview

This cataloger syncs GitLab projects into the Lunar catalog without being told which groups to look in: it lists every top-level group the token's account is a maintainer of, then enumerates each group's projects including subgroups. Or set `include_groups` to name the groups instead, which skips that first step. It maps project topics to Lunar tags and supports filtering by visibility, project path, and topic. Onboarding a new group is an invite on the GitLab side, with no configuration change here — which is the point on an instance with many root-level groups. It works against gitlab.com as well as self-managed and Dedicated hosts via the `gitlab_host` input.

## Synced Data

This cataloger writes to the following Catalog JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.components[*].owner` | string | Default owner (if `default_owner` is configured) |
| `.components[*].domain` | string | Domain, from the group path with `domain_from_group_path` or from `default_domain` |
| `.components[*].tags[]` | array | Project topics, normalized and prefixed (e.g. `gl-backend`), plus `gitlab-visibility-<visibility>`, `gitlab-archived` on archived projects and `gitlab-fork` on forks |
| `.components[*].meta.description` | string | Project description |
| `.components[*].meta.visibility` | string | Project visibility (`public`, `internal`, `private`) |
| `.components[*].meta.archived` | string | Whether the project is archived (`"true"`/`"false"`) |
| `.components[*].meta.default_branch` | string | Project default branch, omitted for a project with no commits |
| `.components[*].meta.project_id` | string | GitLab numeric project ID, stable across renames |
| `.components[*].meta.group` | string | Group the project was listed under |
| `.components[*].meta.fork` | string | Whether the project is a fork (`"true"`/`"false"`) |
| `.components[*].meta.namespace_kind` | string | Namespace the project lives in (`group` or `user`) |
| `.components[*].meta.forked_from` | string | Path of the project this was forked from, absent when it is not a fork |
| `.components[*].meta.topics` | string | Raw GitLab topics, comma-separated, before tag normalization |
| `.domains[*]` | object | Registers every domain the run emits, so the catalog passes the hub's domain-reference validation |

Component IDs are `<host>/<project path>`, using GitLab's canonical `path_with_namespace` — so a project in a subgroup is keyed as `gitlab.com/acme/payments/payment-api`, subgroups included. Taking the path from the API rather than from configuration is what keeps the casing canonical: Lunar's component identity is case-sensitive, so a hand-written group spelling that differs from GitLab's slug creates a second, dead identity for the same group.

<details>
<summary>Example Catalog JSON output</summary>

```json
{
  "components": {
    "gitlab.com/acme/payments/payment-api": {
      "owner": "platform-team@acme.com",
      "tags": ["gl-backend", "gl-go", "gitlab-visibility-private"],
      "meta": {
        "description": "Payment processing API service",
        "visibility": "private",
        "archived": "false",
        "default_branch": "main",
        "project_id": "4218771",
        "group": "acme",
        "topics": "backend,go"
      }
    },
    "gitlab.com/globex/web/frontend-app": {
      "tags": ["gl-react", "gitlab-visibility-internal"],
      "meta": {
        "description": "Customer-facing web application",
        "visibility": "internal",
        "archived": "false",
        "default_branch": "main",
        "project_id": "4218903",
        "group": "globex",
        "topics": "React"
      }
    }
  }
}
```

</details>

### Topics become tags, normalized

GitLab topics are free text — any ASCII bar linebreaks — unlike GitHub's, which are already slug-shaped. Passed through verbatim, three things break selection downstream:

- A tag containing a space cannot be referenced from an `on:` expression at all. The expression is tokenized on whitespace, so `on: "gl-infra-mgmt Managed"` is a parse error — and it takes the whole expression with it, not just that one term.
- Parens do the same thing: they are token delimiters in the expression grammar, so a topic like `Managed (Internal)` would yield a tag no `on:` can reference. Other punctuation (`&`, `,`, `.`) lexes fine and is left alone.
- Tag matching is case-sensitive, so the tag `gl-Canonical` is silently not matched by the natural `on: [gl-canonical]`.

So topics are normalized before they become tags: lowercased, with runs of whitespace and parens collapsed to a single `-` and any leading or trailing `-` trimmed. `Infra Managed` becomes `gl-infra-managed`; `Managed (Internal)` becomes `gl-managed-internal`. The raw topics are preserved verbatim in `meta.topics` so nothing is lost. `allowed_topics` and `disallowed_topics` normalize both sides before comparing, so you can write either spelling in your config.

### Forks and archived projects

Both states are filterable and both become tags, so they work as selectors in a policy's `on:` expression:

| State | Filter | Tag |
|---|---|---|
| Archived | `include_archived` (off by default) | `gitlab-archived` |
| Fork | `include_forks` (on by default) | `gitlab-fork` |
| Personal namespace | `include_personal_namespaces` (off by default) | `gitlab-personal-namespace` |

The tags are emitted on the projects that *are* in that state, not on both sides, because `on:` supports negation — `on: "gitlab-fork"` and `on: "NOT gitlab-fork"` both select, and a tag per project per state would double the tag count on every component for nothing. A fork also carries `meta.forked_from` naming the project it came from.

Fork detection costs no extra requests: GitLab returns `forked_from_project` in the group project listing, present only on actual forks, so there is no per-project lookup.

Personal namespaces need the extra pass because group discovery cannot see them — a personal namespace is not a group, so `/groups/:id/projects` never returns one no matter how privileged the token is. With `include_personal_namespaces` on, a second keyset sweep runs over `/projects?membership=true` and keeps only `namespace.kind: "user"`; the group projects in that listing are the ones the group sweep already has, so filtering on the namespace kind is also what stops the two passes duplicating each other.

That sweep is scoped to the account's **memberships** on purpose. An instance-admin token listing projects unscoped returns every project on the instance, every user's scratch repositories included — a blast radius nobody wants from a config flag. If the service account should see a particular personal namespace, add it to that project; blanket admin-wide discovery is out of scope here.

### Project lifecycle

Each run reports the projects that exist **now**; the catalog is not additive. The Hub replaces this cataloger's previous contribution with the latest one and retires components that no longer appear, so the catalog tracks the estate rather than accumulating everything ever seen.

| On GitLab | In the catalog |
|---|---|
| Project created | Becomes a component on the next run |
| Project deleted | Its component is retired on the next run |
| Project archived | Excluded by default, so its component is retired on the next run. With `include_archived: "true"` it stays, tagged `gitlab-archived` and with `meta.archived: "true"` |
| Project unarchived | Returns on the next run |
| Project renamed or moved between groups | Its path changes, so this is a retire plus a create: the old component is retired and a new one appears at the new path |
| Project scheduled for deletion | Excluded, so its component is retired on the next run rather than lingering for the retention window |
| Group scheduled for deletion | Its projects are excluded the same way, once GitLab renames the group. A group holding container images keeps its path, so its projects stay until it is purged |
| Group created, service account invited | Discovered on the next run, with all its projects |
| Service account removed from a group | The group's projects are retired on the next run |

A GitLab delete is delayed, and that is why scheduled-for-deletion projects are excluded outright. `DELETE` on a project returns `202`, renames it to `<path>-deletion_scheduled-<id>`, and keeps returning it from the project listing until the retention window expires — with `archived` still `false`, so the archived filter does not catch it. Cataloging those would keep a component alive under a mangled name for weeks after someone deleted the project, which is the opposite of what "deleted projects drop out on the next run" promises. `marked_for_deletion_on` comes back in the listing already, so the exclusion costs no extra requests. Scheduling a group for deletion renames it the same way, unless the group or a subgroup holds container images. The projects under it carry no flag and only their path changes, so a project below any `-deletion_scheduled-<id>` group is excluded too.

A rename does not carry component history across, because Lunar's component identity is the project path. `meta.project_id` carries GitLab's numeric project ID, which is stable across renames, so the two components can be correlated after the fact.

Because retirement follows from absence, a run that fails partway must not report a partial set. The cataloger exits non-zero on an API error rather than writing what it managed to read — a failed run leaves the previous catalog in place, which is better than mass-retiring components because of one bad response. The same reasoning applies per group: a group that fails to enumerate aborts the run rather than silently dropping its projects.

### Default branch

`meta.default_branch` is informational. The cataloger deliberately does not set the Catalog JSON `branch` field: a cataloger-declared branch is taken verbatim, so a branch read on a nightly schedule would go stale between runs, and a component pinned to a branch that no longer exists collects nothing. Leaving it unset lets the Hub resolve each component's default branch live.

## Catalogers

This plugin provides the following catalogers:

| Cataloger | Description |
|-----------|-------------|
| `groups` | Discovers every top-level group the token's account maintains and catalogs their projects, including subgroups |

## Hook Type

| Hook | Schedule | Description |
|------|----------|-------------|
| `cron` | `0 3 * * *` | Runs daily at 3am UTC |

## Installation

Add to your `lunar-config.yml`:

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
```

Then set the token at **cataloger** scope — the default scope is `collector`, and a secret in the wrong scope is invisible to this plugin:

```bash
lunar secret set GL_TOKEN --scope cataloger
```

That is the whole configuration for the common case. There is no list of groups to maintain: the token's own group memberships are the scope, so you bring a group into the catalog by inviting the service account to it.

### Self-managed and Dedicated

Point `gitlab_host` at your instance:

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      gitlab_host: "gitlab.acme.com"
```

This matches the instance service account model, where one account is a maintainer of every top-level group Lunar serves. On gitlab.com, where group service accounts are per-group, a token still discovers exactly the groups its account belongs to — several tokens means several instances of this cataloger, distinguished with `name:` on the `uses:` line.

### Narrowing the catalog

Discovery is automatic, so scoping is done with path globs rather than a group list. Both match the project's full path within the host, so the leading segment is the group:

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      include_projects: "acme/*,globex/platform/*"   # only these
      exclude_projects: "*/sandbox/*,*/deprecated-*" # never these
```

### Naming the groups instead of discovering them

`include_groups` catalogs only the groups you list and skips the `GET /groups` call, which is what a token that cannot list groups instance-wide needs. `exclude_groups` drops a group and everything beneath it, with or without `include_groups`.

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      include_groups: "acme,globex/platform"
      exclude_groups: "acme/sandbox"
```

Entries are group paths and may be subgroups; subgroups are always included, so naming a parent covers its subtree. Both match literally, not as globs, so `acme/sandbox` leaves `acme/sandbox-tools` alone. A path GitLab does not return aborts the run, like any other failed group — skipping it would retire every component under it. The exception is an entry with GitLab's deletion rename, `<path>-deletion_scheduled-<id>`, which stops resolving once the group is purged or restored. The cataloger looks the group up by that ID: if it is gone or still scheduled for deletion, the entry is skipped with a warning; if it was restored, the run fails and names its current path.

### Access through an invited group

Default discovery only counts top-level groups where the account is a *direct* maintainer or owner. An account that gets its role through an invited group, a subgroup or a project share finds nothing, and the run fails. Set `discovery: "projects"` to catalog every project the account can maintain, however it got the role:

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      gitlab_host: "gitlab.acme.com"
      discovery: "projects"
```

This catalogs the maintained projects themselves rather than their whole groups, so a group shared at Developer, or a project next to one the account maintains, stays out: the Hub can register a webhook on everything cataloged. Onboarding is still done in GitLab, by sharing a group or project with the account's group at Maintainer. `exclude_groups` and the other filters still apply, and `include_groups` takes precedence when set.

### Previewing a run

`main.sh --dry-run` makes the same read-only API calls as a scheduled run, writes nothing to the catalog, and prints how many components each top-level group would contribute, with no project names. Run it from a checkout of this repository with the cataloger's token in your environment, passing inputs as `LUNAR_VAR_<INPUT>`:

```bash
export LUNAR_SECRET_GL_TOKEN=...   # the cataloger's token, from your secret store
docker run --rm -e LUNAR_SECRET_GL_TOKEN \
  -e LUNAR_VAR_GITLAB_HOST=gitlab.acme.com -e LUNAR_VAR_DISCOVERY=projects \
  -v "$PWD/catalogers/gitlab:/cataloger:ro" --entrypoint bash \
  earthly/lunar-lib:base-main /cataloger/main.sh --dry-run
```

### Advanced configuration

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      gitlab_host: "gitlab.acme.com"
      include_public: "true"
      include_internal: "true"
      include_private: "true"
      include_archived: "false"
      exclude_projects: "*/sandbox/*"
      tag_prefix: "gl-"
      default_owner: "platform-team@acme.com"
      default_domain: "platform"
```

When `default_domain` is set, every discovered component gets that domain on its `.domain` field, and the domain is registered under `.domains` so the catalog passes the Hub's domain-reference validation. A domain definition in `lunar-config.yml` (or a later cataloger) takes precedence on merge, so you can set a richer description and owner there without this cataloger clobbering it.

### Domains from the group hierarchy

GitLab groups already encode a hierarchy, and Lunar domains are dotted paths, so the two map onto each other directly. Set `domain_from_group_path: "true"` and each component lands in a domain named after the group path that contains it:

```
acme/payments/payment-api   ->  domain  acme.payments
acme/web/frontend-app       ->  domain  acme.web
globex/checkout             ->  domain  globex
```

`default_domain` then becomes the root the hierarchy hangs under rather than a flat value — with `default_domain: "eng"` those become `eng.acme.payments`, `eng.acme.web`, `eng.globex`. That is how you keep a whole GitLab estate beneath one top-level domain.

Two details worth knowing. Every domain the run derives is registered under `.domains` in the same run, before the components that reference it — the Hub drops a component whose domain it cannot resolve, so for derived domains this is load-bearing rather than a formality. And a `.` inside a group path segment is folded to `-` (`acme/v1.2/svc` → `acme.v1-2`), because the dot is the domain separator and would otherwise invent a hierarchy level that does not exist in GitLab.

Leave it off (the default) and nothing changes: domains come only from `default_domain`, and with that empty the cataloger writes no domain at all, so components fall into the Hub's reserved `other`.

### Filter by topic (allowlist / blocklist)

You can opt projects into the catalog by **GitLab topic**. Tag the projects you want cataloged and set `allowed_topics`:

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      allowed_topics: "lunar"          # only projects carrying the `lunar` topic
      disallowed_topics: "no-catalog"  # …but never projects carrying `no-catalog`
```

- **`allowed_topics`** — when set, a project is cataloged only if it carries **at least one** of the listed topics. Empty (default) means no allowlist: every project passes.
- **`disallowed_topics`** — a project carrying **any** of the listed topics is excluded. Block wins over allow.

Both lists compose with the visibility and path-pattern filters — a project must pass all of them.

### Debugging specific projects

Use `debug_projects` when the Hub reports a project as `insufficient_role` or `repo_not_found`. It takes glob patterns like `include_projects` and logs what GitLab returns for each listed project that matches:

```yaml
catalogers:
  - uses: github://earthly/lunar-lib/catalogers/gitlab@v1.0.0
    include: [groups]
    with:
      debug_projects: "acme/payments/payment-api,acme/legacy/*"
```

For each match the run logs whether it was cataloged, the project's state in the listing, the Hub's own reads of the project (`GET /projects/:path`) and of its webhooks (`GET /projects/:path/hooks`), the token's membership (`GET /projects/:path/members/all/:user`) and every group above the project (`GET /groups/:path`). Each probe line includes GitLab's request ID. Only identity and state fields are logged, never tokens or URLs. A project that returns `200`, is not archived and refuses the hooks call is what the Hub records as `insufficient_role`. The membership and group lines show whether that comes from the token's role or the project's state.

Each match costs a few requests, so name the projects you are investigating rather than `*`. The catalog is the same with or without it.

## Source System

This cataloger reads the GitLab REST API (`/api/v4`) with `curl`, authenticating with the `GL_TOKEN` secret sent as a `PRIVATE-TOKEN` header. The token needs the `api` scope and belongs to a service account that is a maintainer of each top-level group Lunar should serve — the same account and token the Hub itself uses for GitLab. Its group memberships are the cataloger's scope, so no group list is configured anywhere. The same token works for gitlab.com, self-managed and Dedicated instances; only `gitlab_host` changes.

### Discovery and scale

Two steps per run. First, `/groups?top_level_only=true&min_access_level=40` lists the top-level groups where the account holds at least the maintainer role — only groups it is a member of, not every group on the instance. That level is fixed rather than configurable on purpose: maintainer is what the Hub itself requires of the GitLab service account, and group membership at that level is how the Hub decides what to serve, so the cataloger discovers exactly the groups the Hub can work with. Cataloging a group below it would create components whose webhooks can never be registered, which show up and then sit at zero checks forever. Then each group's projects are listed from `/groups/:id/projects?include_subgroups=true`, which covers the whole subtree in one pass, so subgroups are never enumerated separately. `include_groups` skips straight to that second step — GitLab takes a URL-encoded path wherever it takes a group ID. With `discovery: "projects"` there is one step instead: a keyset walk of `/projects?min_access_level=40`, which counts effective access rather than direct membership, and those projects are the ones cataloged.

Project listing uses **keyset pagination** (`order_by=id&sort=desc` plus `id_before`), walking newest-first until a page comes back empty. Descending is the endpoint's default order; ascending has timed out server-side (HTTP 500) even on small groups. There is no configured ceiling on the number of projects or groups: a cap that silences itself is worse than a long run, so the cataloger pages until GitLab says there are no more.

A listing page that fails with HTTP 500 is retried with `simple=true`, GitLab's lighter project entity. Before GitLab 18.2 that entity has no visibility, so the cataloger keeps retrying with full details instead. Projects from a simple page are cataloged as non-forks, and as unarchived when `include_archived` is on.

Two pagination details are worth knowing, because both look like they work and don't:

- The `pagination=keyset` query parameter is **not** honoured on `/groups/:id/projects`. GitLab accepts it and still returns offset-paginated `Link` headers, including a `rel="last"`. Passing `id_before` explicitly is what makes the paging genuinely keyset, and is why the cataloger does not follow `Link: rel="next"`.
- On `/groups`, `id_after` is ignored entirely — that endpoint is offset-only. Group discovery therefore pages by `page=N` to the last page. It is bounded by the number of groups rather than projects, so offset paging is cheap there.

Projects **shared into** a group but owned elsewhere are excluded (`with_shared=false`). GitLab includes them by default, which would otherwise catalog projects outside the account's groups and duplicate any project shared into more than one of them.

### Rate limits

GitLab returns `RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset` on every API response. The cataloger reads them to pace itself as the remaining budget runs low, and retries `429` and `5xx` responses with exponential backoff, honouring `Retry-After` when GitLab sends it. Requests that fail for a non-transient reason (`401`, `403`, `404`) abort the run rather than shrinking the reported project set, apart from the deletion-renamed `include_groups` entries above. Every failed attempt logs the response headers and body, including the `X-Request-Id` GitLab support asks for.
