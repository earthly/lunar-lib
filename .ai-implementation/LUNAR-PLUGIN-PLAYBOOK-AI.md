# Lunar Plugin PR Playbook

End-to-end playbook for AI agents creating lunar-lib **collector**,
**policy**, **cataloger**, and **probe** PRs. This is a **bot-mode**
workflow — the agent works autonomously through each phase, pausing
only at explicit review gates.

This doc is the **overview**. The phase-by-phase deep content lives in
phase-specific docs under [`phases/`](phases/) — read the one that
matches your current phase, not all four at once. Probe plugins have
their own playbook at [`PROBE-PLAYBOOK-AI.md`](PROBE-PLAYBOOK-AI.md)
covering what's different about the probe shape (no Component JSON,
no cronos test cycle, hook-based execution). Read it alongside this
doc if you're authoring under `probes/<name>/`.

---

## Overview

Every lunar-lib plugin PR follows this lifecycle on a **single PR**:

```text
Spec → Primary review & iterate → Secondary review → Implement & test → Review & iterate → Approval → Merge
```

| Stage | What you do | What you wait for |
|-------|------------|-------------------|
| **Spec** | Create YAML manifest, README, SVG icon. Push as draft PR. Assign the primary reviewer. | Primary reviewer comments. Address feedback. Iterate. |
| **Secondary review** | — | Primary reviewer assigns a secondary reviewer when satisfied. Wait for the secondary reviewer to approve. |
| **Go-ahead gate** | — | **The secondary reviewer approves the spec.** This is your signal — start implementing immediately. |
| **Implementation & testing** | Write code, deploy to cronos, test, gather evidence, post results, undeploy from cronos. Push to PR. | Reviewers comment. Address feedback. Spec changes may be requested even at this stage — make them and re-test. |
| **Approval gate** | — | **Both reviewers** approve the implementation via GitHub review. |
| **Merge** | Squash-merge. Re-add to cronos with `@main`. Clean up. | — |

**Never skip the spec stage.** The spec is cheap to iterate on. Code is expensive to throw away.

### How the review flow works

1. **Primary reviewer iterates on the spec.** This is the person who requested the work or was assigned first. They go back and forth with you — comments, change requests, discussion — until they're satisfied with the design.
2. **Primary reviewer assigns a secondary reviewer.** This signals the primary review is done. They wouldn't assign someone else unless they're happy.
3. **Secondary reviewer approves.** They may also request changes first — address them, then they approve.
4. **You start implementing immediately.** The secondary reviewer's approval is the trigger. **Do not ask permission. Do not re-propose a plan. Do not wait for further instructions.** Begin writing code and testing right away.

---

## Phase Index — read the one that matches your current phase

The `agent-session-start` probe in
[`.lunar/probes.yml`](../.lunar/probes.yml) (implemented by
[`.lunar/hooks/phase-guidance.sh`](../.lunar/hooks/phase-guidance.sh))
identifies the phase from the PR title and state and routes you to the
matching doc on every session start. You can also pick the phase
yourself from the table below.

| Signal | Phase | Phase doc |
|---|---|---|
| PR title contains `[Spec Only]` / `[Spec]`; no scripts (`*.sh`) in `collectors/<name>/`, no `*.py` in `policies/<name>/`, no `scripts/` under `probes/<name>/` | **Spec** | [`phases/spec.md`](phases/spec.md) |
| Spec approved by secondary reviewer; implementation not yet written, or just being written; test evidence not yet on the PR | **Implementation & testing** | [`phases/implementation.md`](phases/implementation.md) |
| Implementation present; test evidence posted on the PR (cronos for collectors/policies, local probe demo for probes); awaiting both approvals | **Implementation review** | [`phases/impl-review.md`](phases/impl-review.md) |
| Both reviewers approved + CI green | **Merge** | [`phases/merge.md`](phases/merge.md) |
| Plugin shape is a probe (`probes/<name>/`) | **Probe-specific deltas** | [`PROBE-PLAYBOOK-AI.md`](PROBE-PLAYBOOK-AI.md) — read alongside the matching phase doc |

You don't have to read this overview cover-to-cover up front, but you
**must** read the matching phase doc above before starting work on
that phase. Each phase doc is self-contained for its phase — checklists,
required commands, expected evidence, and "what's next" pointers.

---

## Before You Start

These prerequisites apply once at the start of any session, regardless
of phase.

### 1. Ensure latest main

From the lunar-lib repository root:

```bash
git checkout main && git pull origin main
```

### 2. Build and install the latest Lunar CLI

Clone the `earthly/lunar` repo locally (the remote earthly target syntax `earthly github.com/earthly/lunar+build-cli` requires GitHub auth in buildkit, which cloud agents typically don't have):

```bash
# Clone once (skip if already cloned)
git clone https://github.com/earthly/lunar.git /path/to/lunar

# Build from the local clone
cd /path/to/lunar && git pull origin main
earthly +build-cli
sudo cp dist/lunar-linux-amd64 /usr/local/bin/lunar
```

### 3. Read the docs

Read the Lunar docs at https://docs-lunar.earthly.dev — this covers core concepts, CLI usage, and plugin SDKs.

Then read these files in `ai-context/` (relative to lunar-lib root):

| File | Why |
|------|-----|
| `about-lunar.md` | What Lunar is |
| `core-concepts.md` | Architecture |
| `collector-reference.md` | How collectors work (if building a collector) |
| `policy-reference.md` | How policies work (if building a policy) |
| `component-json/conventions.md` | **Schema design rules — critical.** Read the "Presence Detection" and "Anti-Pattern: Boolean Fields" sections carefully. *(Collectors / policies / catalogers only — probes don't write Component JSON.)* |
| `component-json/structure.md` | All existing Component JSON paths *(collectors / policies / catalogers only)* |

For probe plugins, skip the Component JSON docs and read
[`PROBE-PLAYBOOK-AI.md`](PROBE-PLAYBOOK-AI.md) plus
[`earthly/lunar-probe/docs/probes-yml-syntax.md`](https://github.com/earthly/lunar-probe/blob/main/docs/probes-yml-syntax.md)
instead.

### 4. Study the closest existing plugin

Find the most similar existing collector, policy, or probe and read every file. Understand the pattern before writing anything. Examples:

| If building... | Study this |
|----------------|-----------|
| Issue tracker collector | `collectors/jira/` |
| Security scanner collector | `collectors/semgrep/` or `collectors/snyk/` |
| Language collector | `collectors/golang/` or `collectors/java/` |
| Cross-component / out-of-band collector (writes onto *another* component's JSON) | `collectors/argocd/` (`link_push.sh`) — **read [`cross-component-collection.md`](cross-component-collection.md) first; it's a sharp tool with non-obvious failure modes** |
| Repo/file check policy | `policies/repo/` |
| Security policy | `policies/sast/` or `policies/sca/` |
| Probe plugin | `probes/shell/` *(per-language probe bundle — see [`PROBE-PLAYBOOK-AI.md`](PROBE-PLAYBOOK-AI.md))* |

---

## Common Mistakes

These are the most frequent mistakes AI agents make on lunar-lib PRs.
They cut across phases, so they live here in the overview rather than
in the phase docs. Read this section before writing any code, and
revisit it if a reviewer flags something you don't recognize.

### Component JSON schema

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| Adding boolean fields (e.g. `.ci.artifacts.sbom_generated = true`) | Object presence IS the signal. If `.sbom.cicd` exists, that means SBOM was generated. A separate boolean is redundant. | Only use explicit booleans when the same collector writes both `true` and `false`. |
| Putting normalized data under `.native` | `.native.<tool>` is for raw tool-specific output. Normalized, tool-agnostic data belongs at the category level (e.g. `.sca`, `.sast`). | Move normalized fields up to the category. Keep only raw output in `.native`. |
| Inventing new top-level categories | Data may fit an existing category. | Check `component-json/structure.md` for existing categories first. |
| Naming categories after tools | Categories describe WHAT, not HOW. | `.sca`, not `.snyk`. `.sast`, not `.semgrep`. |

### Policy code

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| `return c` after `c.skip()` | `c.skip()` raises `SkippedError` which exits the `with` block immediately. `return c` is dead code and will never execute. | Remove `return c` after `c.skip()`. |
| Using `c.exists()` for skip logic | `c.exists()` raises `NoDataError` if missing — your `c.skip()` after it is unreachable. | Use `c.get_node(path).exists()` which returns `True`/`False`. |
| Calling `get_value()` without checking `exists()` | Crashes with `ValueError` if the path doesn't exist. | Always call `node.exists()` before `node.get_value()`. |
| Skipping when a sibling check already fails | Inflates the compliance score. If the guardrail IS relevant but upstream data is missing because a sibling requirement isn't met, the component should be penalized. | Let it fail (don't skip). See `ai-context/policy-reference.md` for skip vs fail guidance. |

### Collector code

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| Writing empty data when nothing is found | Pollutes Component JSON. Policies evaluate against empty arrays instead of skipping. | If there's nothing to collect, write nothing. Absence of a key = feature doesn't apply. |
| Using GNU grep extensions (`-P`, `--include`) | `base-main` image is Alpine/BusyBox. GNU extensions don't exist. | Use `sed`, `find`, BusyBox-compatible patterns. |
| Using `jq` in CI collectors | CI collectors run `native` on user CI runners. `jq` may not be installed. | Use `lunar collect` with multiple key-value pairs. See existing CI collectors for patterns. |
| Exiting with `exit 1` on missing config | Fails the collector run. Users see errors for optional features. | `exit 0` with a stderr message explaining what's missing. |
| Adding cleanup code (`trap`, `rm`, temp file management) | Code collectors run in disposable Docker containers. The filesystem is thrown away when the collector finishes. | Don't bother. Use fixed paths like `/tmp/output.json`. No `mktemp` needed either. |
| Putting a Go template (`{{.X}}`) inside a bash `${VAR:-default}` expansion | Brace-matching eats one `}`, so the tool receives a malformed template (kubeconform fails registry init with `bad character U+007D`). | Build the default with a separate `if [ -z "$VAR" ]`, not a `:-` default. |
| Pointing kubeconform at `-schema-location default` | That's a **remote** fetch; the collector runtime is network-restricted, so it hangs/fails. | Bake schemas into the image; point only at the local path. |

### Cross-component / out-of-band writes

Building a collector that writes onto **another** component's JSON
(`lunar collect --component <other> --sha <sha>`, the `link-push` pattern)?
**Read [`cross-component-collection.md`](cross-component-collection.md) first** —
it's a sharp tool. The headline traps:

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| Calling `lunar collect --component …` as-is in a collector | The runtime sets `LUNAR_COLLECT_STDOUT`, so `--component` is ignored and the write lands on the *current* component. | `env -u LUNAR_COLLECT_STDOUT -u LUNAR_LOG_PREFIX lunar collect --component …` |
| Churning the cronos manifest while testing | `component_id = StableUUID(manifest_version, name)` — every manifest bump reassigns ids, splitting a component's code data and your external write across different ids (looks like the target's other data vanished). | Pin the manifest, let sources re-collect under it, *then* write. |
| Assuming the write is idempotent | `CollectExternal` appends a new record each call and the hub re-runs collectors → arrays accumulate duplicates. | Skip the push if the target already carries your data — read it via `lunar component get-json <id> --git-sha <sha>` at the sha you write (an unpinned read and the `components_latest` SQL view both lag the write). |
| Writing at a fabricated SHA | The hub skips a SHA it hasn't VCS-ingested — the write silently no-ops. | Resolve the source's default-branch HEAD SHA and confirm it's ingested. |

### SVG icons

Policies, collectors and catalogers have icons in color: [plugin-icons.md](../ai-context/plugin-icons.md) explains how to make one. Probe icons are one color: see [PROBE-PLAYBOOK-AI.md](PROBE-PLAYBOOK-AI.md).

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| Using `fill="black"`, or no fill, on a policy, collector or cataloger | Black can't be seen on the website's dark cards. | Use the brand's color for a logo, and the palette for a picture. |
| Drawing a new icon for a plugin that has a namesake | The terraform policy and the terraform collector would look like two different things. | Copy the namesake's icon file. |
| Solid background rectangles | Appears as a flat rectangle on the website's dark background. | Use transparent background (no `<rect>` filling the viewBox). |
| Leaving `<title>` tags and `role="img"` | Unnecessary metadata that bloats the SVG. | Strip them. |

### PR workflow

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| Starting implementation before secondary reviewer approves | The spec may change significantly during review. Implementation effort is wasted. | Wait for the secondary reviewer's approval. |
| Using `git add .` or `git add -A` | Stages unintended files (test configs, temp files, etc.). | Always `git add` specific directories: `git add collectors/<name>/` or `git add policies/<name>/`. |
| Merging with only one approval | Both reviewers need to approve unless one explicitly waives. | Wait for both. |
| Not posting test results on the PR | Reviewers need evidence, not trust. | Always post test results with JSON output, screenshots, and the test matrix template. See [`phases/implementation.md`](phases/implementation.md) Step 8. |
| Running `gh pr ready` from the worker | The draft→ready flip is a human-driven signal that implementation is ready for review. A worker flipping it short-circuits that handoff. | Leave the draft→ready flip to a human (the requester). |
| Leaving branch refs in cronos config | The branch gets deleted on merge, breaking all manifest syncs. | Undeploy from cronos before merge (see [`phases/merge.md`](phases/merge.md) pre-merge checklist). |

### Docker images

| Mistake | Why it's wrong | Fix |
|---------|---------------|-----|
| Using `earthly/lunar-scripts:1.0.0` | Legacy image. | Use `earthly/lunar-lib:base-main` or `earthly/lunar-lib:<name>-main`. |
| Using `native` for code collectors | Code collectors must run in a container. | Use `earthly/lunar-lib:base-main` or a custom image. |
| Committing a temporary image tag | The tag won't exist after your test branch is cleaned up. | Always use `-main` tag in committed code. |

---

## Quick Reference: Conventions

### Component JSON paths

- **Categories describe WHAT, not HOW** — `.sca`, not `.snyk`
- **Object presence = signal** for conditional collectors (no redundant booleans)
- **Explicit booleans** only when the same collector writes both `true` and `false`
- **`.native.<tool>`** for raw tool output; normalized data at category level
- **`.source`** metadata: `{tool, version, integration}`

### PR titles

- `[Spec Only] Add <name> collector` — when the PR contains only the spec (YAML, README, icon)
- `[Implementation] Add <name> collector` — update the title once implementation is added
- No Linear ticket prefix needed for lunar-lib PRs (unlike lunar core)

---

## Improving This Document

If you encounter something unclear, make a mistake that wasn't covered
here, or discover a workaround that a future agent would benefit from
— **open a separate PR to update the relevant doc**. Don't just fix it
in your head and move on. If you think a future agent would make the
same mistake:

- Cross-cutting issues → add to [Common Mistakes](#common-mistakes) here.
- Phase-specific gotchas → add to the matching `phases/<phase>.md` doc.
- Hook gaps (something a `.lunar/probes.yml` probe could have caught) → add a probe too.

This is how the playbook stays useful over time.
