# lunar-lib: Lunar collectors, policies, catalogers and probes (guardrails)

This repo holds Lunar plugins: collectors in `collectors/`, policies in `policies/`, catalogers in `catalogers/` and probes in `probes/`. The "Read when" list is an index: open each doc when its condition matches your task, not all up front.

## Commands

Run these from the repo root. They need Docker and Earthly 0.8.

- One plugin's tests: `earthly ./policies/<name>+test` (or `./collectors/`, `./catalogers/`, `./probes/`). Inside the plugin directory, `earthly +test` does the same. Only tests wired into a `test` target run.
- All tests: `earthly +test`. CI runs `earthly --ci +test`.
- All plugin images: `earthly +all`. CI runs it with `--push`.
- Lint: `earthly +lint`. It validates READMEs, landing-page metadata, SVG icons, image tags, manifest keys, `include:` lists in docs, shared policy modules and the Earthfile wiring.
- Against a real component: `lunar collector dev` and `lunar policy dev`, as in Step 6 of [implementation.md](.ai-implementation/phases/implementation.md).

## Done means

- Collector or policy change: the testing steps and checklist in [implementation.md](.ai-implementation/phases/implementation.md) are complete. In short: `+lint`, `+test` and `+all` are green in CI, and the `lunar collector dev` / `lunar policy dev` runs cover data present, no data and missing config for a collector, and pass, fail, skip and edge cases for a policy.
- Cataloger change: `earthly +lint`, the plugin's `+test` where it has one and `earthly +all` where it has an image target pass, and a run on cronos shows its writes in the Catalogers UI ([implementation.md](.ai-implementation/phases/implementation.md)).
- Icon change on a policy, collector or cataloger: `scripts/validate_plugin_icons.py` passes (it runs without Docker), and you have looked at the icon on the sheet ([plugin-icons.md](ai-context/plugin-icons.md)).
- Probe change: `earthly +lint` and the probe's `+test`, where it has one, pass, and a local transcript or screenshot shows the probe firing ([PROBE-PLAYBOOK-AI.md](.ai-implementation/PROBE-PLAYBOOK-AI.md)).
- Docs change: `earthly +lint` passes, and you have checked by hand that every relative link you touched resolves. `+lint` doesn't read AGENTS.md or `.ai-implementation/`, and in `ai-context/` it checks only the `include:` lists.
- Any plugin PR: the evidence is posted on the PR (Step 8 of [implementation.md](.ai-implementation/phases/implementation.md)). A probe PR posts its transcript or screenshot instead and has no cronos steps.

## Conventions

- Keep manifest descriptions, manifest comments, README and CHANGELOG additions short: say what it does and when to use it.
- Add an input only when users need to change the value, and first check whether an existing input already covers the case. Otherwise hard-code a sensible default.
- Name a plugin or sub-collector for what it does or when to use it.
- A sub-collector that covers the whole repository says in its description to run only on the monorepo root component.
- A new plugin whose approach is still unproven gets `landing_page.status: "experimental"`, in addition to the cases in the status table in [spec.md](.ai-implementation/phases/spec.md).
- Don't hardcode counts of checks, jobs or sub-collectors in docs or docstrings; say "all".
- Wire each new plugin test target, and variants such as `test-offline`, into the root `test` target: CI runs only the root `+test`.
- Never add an `image` target to a plugin Earthfile without a `BUILD --pass-args ./<dir>+image` line in the root Earthfile's `all` target.
- Never change one copy of a shared policy module (`version_minimum.py`, `rerun_hint.py`) alone. Change every copy; `earthly +lint` checks that they match.
- Use an existing top-level Component JSON category from [structure.md](ai-context/component-json/structure.md) when one fits. If you add one, document it there.

## Ask first / never

- Never hand-edit `CHANGELOG.md`. The release generates it from PR titles, so write the PR title as the entry.
- Never merge a branch or personal image tag. Revert `default_image` to `earthly/lunar-lib:base-main` or `earthly/lunar-lib:<name>-main` before merge; `scripts/validate_image_tags.py` checks it.
- Never `git add -A` or `git add .`. Add the paths you changed by name.
- Don't run `gh pr ready` unless asked.
- Never merge with a branch ref left in the cronos config. Undeploy first, as in [merge.md](.ai-implementation/phases/merge.md).
- Ask before renaming or removing a sub-collector, check, input or Component JSON path.

## Traps

- When a collector needs data another collector already writes, such as `.vcs.pr`, read it with an `after-json` hook instead of calling the same API again. Add an `after-json` sub-collector (beta) next to the code-hook one rather than replacing it. `ticket-from-json` in [collectors/jira](collectors/jira/lunar-collector.yml) is the example.
- Writes to the same array path concatenate, and a cron collector's latest run is merged into every commit that is on the default branch or isn't part of a pull request. A cron collector with `prs` in `runs_on` also runs on each tick against every open pull request's head commit and records that run there. Keep cron output to scalars and objects, or give it its own path.
- In a policy, when the check applies, fail if what it requires is missing. Skip only when the check doesn't apply, for example when CI recorded none of the tool's commands for a check of the version CI ran. The Decision Rules table in [policy-reference.md](ai-context/policy-reference.md) has the cases.

## Read when

- New to Lunar: read [about-lunar.md](ai-context/about-lunar.md), then [core-concepts.md](ai-context/core-concepts.md).
- Before starting or picking up a plugin PR: read [LUNAR-PLUGIN-PLAYBOOK-AI.md](.ai-implementation/LUNAR-PLUGIN-PLAYBOOK-AI.md), including its Common Mistakes, then the doc in [phases/](.ai-implementation/phases/) for your current phase (`spec.md`, `implementation.md`, `impl-review.md` or `merge.md`). Where the lunar-probe hooks are installed, the `phase-guidance` probe in [.lunar/probes.yml](.lunar/probes.yml) points you to it.
- Before writing or changing a collector: read [collector-reference.md](ai-context/collector-reference.md).
- Before writing or changing a policy: read [policy-reference.md](ai-context/policy-reference.md).
- Before adding or changing the icon of a policy, collector or cataloger: read [plugin-icons.md](ai-context/plugin-icons.md). These icons are in color; probe icons are one color.
- Before writing or changing a cataloger: read [cataloger-reference.md](ai-context/cataloger-reference.md). When it syncs from an external API, a database, a central catalog repo or a GitHub org, augments components, aggregates sources or classifies from Component JSON, also read [cataloger-patterns.md](ai-context/cataloger-patterns.md).
- Before authoring under `probes/<name>/`: read [PROBE-PLAYBOOK-AI.md](.ai-implementation/PROBE-PLAYBOOK-AI.md) together with the main playbook.
- Before deciding what a collector writes or where a policy reads it: read [conventions.md](ai-context/component-json/conventions.md).
- Before using or adding a Component JSON path: look it up in [structure.md](ai-context/component-json/structure.md) and the per-category docs it links.
- Before writing onto another component's Component JSON: read [cross-component-collection.md](.ai-implementation/cross-component-collection.md).
- Before designing a new collector and policy pair: read [strategies.md](ai-context/strategies.md).
- Before writing a plugin's README.md: start from the [collector](ai-context/collector-README-template.md), [cataloger](ai-context/cataloger-README-template.md) or [policy](ai-context/policy-README-template.md) template.
- When picking a guardrail to build: grep [guardrail-specs](ai-context/guardrail-specs) for its identifier.
- When asked for the next P1 (or any priority): read [growth-roadmap.md](.ai-implementation/growth-roadmap.md).
- When a human asks for a release: read [releasing.md](.ai-implementation/releasing.md).
- Before building a plugin: study the closest existing plugin, using the "Study the closest existing plugin" table in [LUNAR-PLUGIN-PLAYBOOK-AI.md](.ai-implementation/LUNAR-PLUGIN-PLAYBOOK-AI.md). For a GitHub-org sync, model on [catalogers/github-org](catalogers/github-org).
