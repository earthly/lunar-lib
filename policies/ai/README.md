# AI Guardrails

Enforce AI coding assistant standards across your organization.

## Overview

This policy enforces cross-tool AI standards using data from the `ai.*` namespace. It covers code review bot presence, instruction file quality (including the agent docs that instruction files link to), plans directories, and AI authorship annotations.

## Policies

| Policy | Severity | Description |
|--------|----------|-------------|
| `code-reviewer` | error | At least one AI code reviewer must be active (`ai.code_reviewers[]`) |
| `instruction-file-exists` | error | An agent instruction file must exist at the repo root; a CLAUDE.local.md doesn't count, since it is personal by convention |
| `canonical-naming` | warning | Root instruction file should use the vendor-neutral name (AGENTS.md) |
| `instruction-file-length` | warning | Every instruction file must be within `max_lines` (default 300) and `max_bytes` (default 16 KiB), a committed CLAUDE.local.md included; the combined AGENTS.md files must be within `max_total_bytes` when it isn't 0 |
| `instruction-chain-length` | warning | What a coding agent loads from instruction files in a session in any one directory must fit `max_chain_bytes` (default 32 KiB), for Codex (each directory's AGENTS.md from the component root down, no `@` imports), Claude Code (its Claude files at or above the session directory, or AGENTS.md where there are none, with `@` imports) and Claude Code with `claude-md-and-agents-md` (both); skips when it is 0. |
| `agent-docs-length` | warning | Every Markdown file (`.md`, any case) in the agent docs directories (default `.agents/docs`) must be within `max_doc_bytes` (default 16 KiB), and `max_doc_lines` when set; skips when both are 0 |
| `agent-docs-linked` | warning | Every Markdown file (`.md`, any case) in the agent docs directories must be reachable by links or `@` imports from an AGENTS.md, directly or through other agent docs; skips when there are no agent docs or no AGENTS.md |
| `references-resolve` | warning | Local links and `@` imports in AGENTS.md files and agent docs must point at files or directories that exist |
| `no-hidden-unicode` | error | AGENTS.md files and agent docs must not contain invisible Unicode (tag, bidi, zero-width, stray variation selectors, fillers, other invisible format characters) |
| `no-imports` | warning | Opt-in (`forbid_imports: "true"`): AGENTS.md files must not use `@path` imports, which Codex, Copilot and Zed read as plain text |
| `no-html-comments` | warning | Opt-in (`forbid_html_comments: "true"`): AGENTS.md files and agent docs must not contain HTML comments outside code, which GitHub hides but agents read |
| `instruction-file-sections` | warning | Root instruction file must contain required section headings |
| `plans-dir-exists` | warning | A dedicated AI plans directory should exist |
| `ai-authorship-annotated` | warning | Commits should include AI authorship annotations |

`instruction-chain-length` works out, for each directory, what each of three tools loads in a session there, and fails on the largest:

- **Codex** reads one file per directory from the component root down to the session directory: AGENTS.md. It doesn't expand `@` imports, and reads a symlinked AGENTS.md again.
- **Claude Code**, in its default mode, reads every CLAUDE.md, `.claude/CLAUDE.md` and CLAUDE.local.md at or above the directory it starts in, and no AGENTS.md; when there is none of them, it reads the AGENTS.md files there instead. The check treats an empty or dangling Claude file as absent, so it counts the AGENTS.md files there too, which errs toward failing. Working in a directory below that, it adds the directory's Claude files, and its AGENTS.md only when the session found no Claude files at launch and the directory has none of its own. `.claude/CLAUDE.md` belongs to the directory above `.claude`. Claude file names and `.claude` match in any letter case, as the `claude` collector reports them, and `.claude` does for AGENTS.md too (`svc/.CLAUDE/AGENTS.md` counts for `svc`).
- **Claude Code with Project instructions set to `claude-md-and-agents-md`** reads both kinds in every directory. That is the `instructionFiles` option of Claude Code's built-in AGENTS.md plugin, `pluginConfigs["cc-plugin-agents-md@builtin"].options.instructionFiles` (from v2.1.285; v2.1.281 to v2.1.284 read it under `agents-md@builtin`) in user or managed settings or a `--settings` file, also set from `/config`.

Claude Code expands `@` imports and reads each file once, by the file it resolves to. Not modelled: AGENTS.override.md, which Codex reads instead of AGENTS.md (the collectors don't record it); `@` imports in a standalone CLAUDE.md (only the `ai` collector records imports); `.claude/rules/**/*.md`, which Claude Code loads at or above the session directory without dropping AGENTS.md (no collector records it); other tools such as Gemini CLI; and files above the component, such as AGENTS.md files between a monorepo's root and the component, or `~/.claude/CLAUDE.md`.

The `claude` collector records only a symlink's immediate target, so a CLAUDE.md that reaches a file through more than one link, or through a link that isn't an instruction file, isn't matched to that file: it is usually counted twice, which errs toward failing, and in rare cases it misses the @imports of an AGENTS.md it shares a file with.

## Required Data

| Path | Provided By | Description |
|------|-------------|-------------|
| `.ai.code_reviewers[]` | `coderabbit`, `claude` collectors | Normalized array of detected code review tools |
| `.ai.instructions` | `ai`, `claude`, `codex`, `gemini` collectors | Instruction file metadata — `ai` writes root/AGENTS.md, tool collectors append to `all[]` via array append |
| `.ai.agent_docs` | `ai` collector (`agent-docs`) | Agent docs directory files with size, references, hidden Unicode and HTML comments |
| `.ai.plans_dir` | `ai` collector | Plans directory existence and file count |
| `.ai.authorship` | `ai` collector | AI authorship annotation coverage |

`instruction-chain-length`, `agent-docs-length`, `agent-docs-linked`, `references-resolve`, `no-hidden-unicode`, `no-imports` and `no-html-comments` need the `ai` collector's `instruction-files` sub-collector; `agent-docs-length` and `agent-docs-linked` also need `agent-docs`. The links, `@` imports, hidden Unicode and HTML comments they check are recorded only for AGENTS.md files (and files symlinked to or from them) and agent docs, not for a standalone CLAUDE.md: `references-resolve` and `no-hidden-unicode` skip when there are no such files they could read, `instruction-chain-length` counts a standalone CLAUDE.md by its own size only, and `agent-docs-linked` follows links from AGENTS.md files only. An AGENTS.md inside a docs directory, or a doc symlinked to one, is reached by being an AGENTS.md. A link to a directory reaches no doc in it, not even a README.md: an agent that opens a directory gets a listing. Without any AGENTS.md, `agent-docs-linked` skips and leaves it to `instruction-file-exists` and `canonical-naming`. A symlinked agent doc is measured once, at its target.

## Installation

```yaml
# Enable tool-specific collectors for code review detection:
collectors:
  - uses: github://earthly/lunar-lib/collectors/ai@main
    on: ["domain:your-domain"]
    include:
      - instruction-files  # AGENTS.md files
      - agent-docs         # Agent docs directories
      - plans-dir          # AI plans directory
      - ai-authorship      # AI authorship from commits
  - uses: github://earthly/lunar-lib/collectors/coderabbit@main
    on: ["domain:your-domain"]
    include: [code-reviewer]
    secrets:
      GH_TOKEN: "${{ secrets.GH_TOKEN }}"
  - uses: github://earthly/lunar-lib/collectors/claude@main
    on: ["domain:your-domain"]
    include:
      - code-reviewer     # Claude Code Review check-runs on PRs
      - cicd              # Claude CLI runs in CI
      - instruction-file  # CLAUDE.md files
    secrets:
      GH_TOKEN: "${{ secrets.GH_TOKEN }}"

# Enable the policy:
policies:
  - uses: github://earthly/lunar-lib/policies/ai@main
    enforcement: report-pr
    include:
      - code-reviewer
      - instruction-file-exists
      - canonical-naming
      - instruction-file-length
      - instruction-chain-length
      - instruction-file-sections
      - agent-docs-length
      - agent-docs-linked
      - references-resolve
      - no-hidden-unicode
      - no-imports
      - no-html-comments
      - plans-dir-exists
      - ai-authorship-annotated
    # with:
    #   # Defaults: min_lines 10, max_lines 300, max_bytes 16384, max_total_bytes 0 (off),
    #   # max_chain_bytes 32768, max_doc_bytes 16384 and max_doc_lines 0 (off). Example of
    #   # tightening them:
    #   # Byte inputs take a whole number of bytes with no sign, 0 to disable, with an
    #   # optional unit: KiB, MiB, GiB, TiB, PiB or EiB (powers of 1024: 16KiB = 16384),
    #   # or kB/KB, MB, GB, TB, PB or EB (powers of 1000: 16KB = 16000). Kubernetes-style
    #   # Ki, Mi, Gi, Ti, Pi, Ei and k, M, G, T, P, E also work: 16Ki and 16k mean the
    #   # same as 16KiB and 16KB. A lowercase b (bits), a bare K and 16B are rejected.
    #   # The most is 9223372036854775807 (2**63-1). Line inputs take a whole number with
    #   # no sign. ASCII spaces, tabs, CRs and LFs around any value are trimmed.
    #   max_bytes: "12KiB"        # per instruction file
    #   max_total_bytes: "64KiB"  # all AGENTS.md files together
    #   max_chain_bytes: "24KiB"  # root-to-directory load, counting @imports
    #   max_doc_bytes: "12KiB"    # per file in .agents/docs
    #   max_doc_lines: "400"      # per file in .agents/docs
    #   forbid_imports: "true"    # run no-imports (off by default)
    #   forbid_html_comments: "true"  # run no-html-comments (off by default)
```

### Upgrading

Upgrading from an earlier release changes these results.

**Changed defaults.** Two inputs of `instruction-file-length` have new defaults:

| Input | Before | Now | Why |
|-------|---------|-----|-----|
| `max_bytes` | 32768 | 16384 (16 KiB) | Devin injects only the first 16 KiB of each AGENTS.md |
| `max_total_bytes` | 32768 | 0 (off) | No agent loads every AGENTS.md in a repo at once; `instruction-chain-length` measures what one session loads |

An instruction file of 16385 to 32768 bytes now fails `instruction-file-length`. `max_total_bytes` going to 0 only loosens the check.

**New checks.** A policy entry without `include:` runs every check, so these start running:

| Check | Fails on |
|-------|----------|
| `instruction-chain-length` | A coding agent loading more than `max_chain_bytes` (default 32 KiB) of instruction files in a session in one directory |
| `agent-docs-length` | An agent doc over `max_doc_bytes` (default 16 KiB) |
| `agent-docs-linked` | An agent doc that no chain of links from an AGENTS.md reaches |
| `references-resolve` | A local link or `@` import in an AGENTS.md or agent doc whose target doesn't exist |
| `no-hidden-unicode` | Invisible Unicode in an AGENTS.md or agent doc |

Each of them also fails where the `ai` collector doesn't report, as `instruction-file-length` does. `no-imports` and `no-html-comments` are new too, but skip until turned on. To keep a check off, name it under the policy's `exclude:`, or list the checks you want with `include:`.

`max_doc_bytes` defaults to 16 KiB because a doc pulled in with `@` loads whole into the chain: a 16 KiB doc plus a 16 KiB AGENTS.md fits the 32 KiB chain budget.

With an `ai` collector that predates these checks, which records no `@` imports, links or hidden Unicode:

- On a component with an AGENTS.md, `instruction-chain-length`, `references-resolve` and `no-hidden-unicode` skip and ask for a collector upgrade.
- On a component with only CLAUDE.md files, `instruction-chain-length` measures each by its own size and can fail. `references-resolve` and `no-hidden-unicode` skip with "No instruction files or agent docs to check".

`agent-docs-length` and `agent-docs-linked` need the `ai` collector's `agent-docs` sub-collector, which earlier releases don't have, and which the `include: [instruction-files, plans-dir, ai-authorship]` the README used to suggest leaves out. Without it they skip as if there were no agent docs directory, and the skip message names the sub-collector. Add `agent-docs` to the collector's `include:`.

To keep the earlier limits, and turn off the new size checks, set these in the policy's `with:`. `agent-docs-length` skips when `max_doc_bytes` and `max_doc_lines` are both 0, and `max_doc_lines` is 0 by default. `agent-docs-linked`, `references-resolve` and `no-hidden-unicode` have no limit to set: use `exclude:` for them.

```yaml
with:
  max_bytes: "32768"
  max_total_bytes: "32768"
  max_chain_bytes: "0"
  max_doc_bytes: "0"
```

**Results that differ with the same limits.** With the current `ai` collector some results change even with the earlier limits, for example:

- `instruction-file-length` measures a symlinked AGENTS.md whose target isn't one of the listed files, since the collector records where each symlink resolves. Earlier releases' per-file caps skipped symlinked files, except that when every file was a symlink they measured the root file through its link.
- With the `claude` collector at this release, `instruction-file-length` also measures the committed CLAUDE.local.md files and the Claude files named in any letter case that it appends to `.ai.instructions.all[]`, and `instruction-file-exists` counts them, except a CLAUDE.local.md in any letter case: a component whose only instruction file is a `claude.md`, which failed in earlier releases, now passes.
- `total_bytes`, which `max_total_bytes` caps, counts each distinct file once, at the file it resolves to, where earlier releases summed the AGENTS.md files that aren't symlinks.
- `instruction-file-sections` reads only CommonMark ATX headings outside code blocks, HTML comments and HTML blocks. A `#` line in a fenced block or a comment no longer counts as a section, nor does `##` followed by a vertical tab or form feed, which earlier releases' `grep -E '^#{1,6}\s+'` accepted, nor a heading on the line right after an HTML block line such as `<div>x</div>`, nor one after an unclosed fence or `<!--`. A heading indented one to three spaces, in a block quote or in a list item (`- ## Build Commands`) now counts, and so does a first heading after a byte order mark.
- An AGENTS.md symlinked outside the repository is recorded with 0 lines, 0 bytes and no sections. Earlier releases read through the link when its target existed where the collector ran; in Lunar's checkout such a link usually dangles, and they recorded 0 lines then too. As the root file it fails `instruction-file-length` (through `min_lines`) and `instruction-file-sections`. To keep the old result, replace the link with a copy of its target, or set `min_lines: "0"` and exclude `instruction-file-sections`. This describes runs in Lunar: under `lunar collector dev` and Lunar's local agent hooks (`.lunar/hooks.yml`), only the component is mounted, so links above it read as `outside-repo` there too.

Upgrading only the `ai` collector changes three of these results under an earlier release of the policy too, since they come from the collector's data: `total_bytes`, an AGENTS.md symlinked outside the repository recorded with 0 lines, and the `instruction-file-sections` heading changes. Measuring symlinked files is a policy change, so it needs the new policy too. Upgrade the collector and the policy together.

**Changed messages.** "Combined instruction files" is now "Combined AGENTS.md files", and the `instruction-file-exists`, `instruction-file-length` and `canonical-naming` texts are new. Update anything that matches on the old texts.

**Stricter inputs.**

- `min_lines`, `max_lines`, `max_bytes` and `max_total_bytes` take a whole number in ASCII digits only, with no sign or separators. In earlier releases `"-1"` turned off any of these caps and `"+300"` meant 300; both now stop the check with an error. Use `"0"` to turn a cap off. Byte inputs now also take a unit, such as `"16KiB"`.
- `canonical_filename` must be a bare file name. An empty value, `.`, `..`, a path with `/` or `\` such as `docs/AGENTS.md`, or `CLAUDE.md` or `CLAUDE.local.md` (in any letter case) now stops `canonical-naming` with a misconfiguration error, where earlier releases compared the root file's name with it. Whitespace around the value is now trimmed, so `" AGENTS.md "`, which failed in earlier releases, now passes.

## Examples

### Passing

Component has an active code reviewer and proper instruction files:

```json
{
  "ai": {
    "code_reviewers": [
      { "tool": "coderabbit", "check_name": "coderabbitai", "detected": true }
    ],
    "instructions": {
      "root": { "exists": true, "filename": "AGENTS.md", "lines": 85 }
    }
  }
}
```

### Failing

No code reviewer detected, no instruction file:

```json
{
  "ai": {
    "code_reviewers": [],
    "instructions": { "root": { "exists": false } }
  }
}
```

## Remediation

- **code-reviewer**: Enable a code review bot (CodeRabbit, Claude) and configure its collector
- **instruction-file-exists**: Create an AGENTS.md file at the repo root
- **canonical-naming**: Rename to AGENTS.md and keep no CLAUDE.md. Claude Code v2.1.281 and later reads AGENTS.md when no CLAUDE.md, `.claude/CLAUDE.md` or CLAUDE.local.md is in the working directory or above it
- **agent-docs-length**: Split the doc into smaller topic files in the agent docs directory and link each from AGENTS.md
- **agent-docs-linked**: Link each named doc from the AGENTS.md index (or from a doc it links to), or delete it if it is stale
- **references-resolve**: Fix or remove the broken link or `@` import; a link resolves from the directory the file is listed in, and an `@` import from the directory of the file it really is. A target that is a directory passes
- **no-hidden-unicode**: Remove the invisible characters on the reported lines, then review the diff to confirm nothing else changed
- **no-imports**: Inline what every agent needs into AGENTS.md, or link to the file and say when to read it
- **no-html-comments**: Delete the comments, or move maintainer notes into a file agents don't read
- **instruction-file-length**: Move an AGENTS.md's reference material into the agent docs folder and link each doc from AGENTS.md, saying when to read it; rules for one part of the repo can go in an AGENTS.md in that part's directory. Fold a CLAUDE.md or CLAUDE.local.md (its name in any letter case) into its AGENTS.md as the claude policy's `claude-md` check describes: the AGENTS.md in its directory, or for one under `.claude/` (any letter case) the AGENTS.md beside `.claude/`. For another file, such as GEMINI.md or CODEX.md, move reference material into the agent docs folder and link each doc from that file. A symlinked AGENTS.md is measured once: as the listed file it resolves to, or as itself when that file isn't listed. Other symlinked files aren't measured. The message names the first agent docs folder the ai collector scanned (`agent_docs_dirs`), `./` when that is `.`, or `.agents/docs/` when it recorded none
- **instruction-chain-length**: Move reference material out of the chain into the agent docs folder, named as for `instruction-file-length`, and link each doc from AGENTS.md instead of `@`-importing it, saying when to read it. When the chain reads a CLAUDE.md or CLAUDE.local.md, the message first says to fold it into its AGENTS.md as `claude-md` describes, naming one that is the same file as that AGENTS.md as such. The message names the five largest files the chain loads, `@`-imported ones included
- **plans-dir-exists**: Create a `.agents/plans` directory for AI agent task planning
- **ai-authorship-annotated**: Enable git-ai or add AI-model trailers to commits
