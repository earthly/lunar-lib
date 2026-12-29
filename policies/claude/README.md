# Claude Guardrails

Claude-specific CI safety and conventions guardrails.

## Overview

This policy enforces Claude-specific standards: CI safety flags, structured output, and keeping agent instructions in AGENTS.md. It validates that Claude CLI invocations do not use dangerous flags and use structured JSON output, and that the component has no committed CLAUDE.md or CLAUDE.local.md.

Claude Code reads CLAUDE.md and CLAUDE.local.md files, and reads them in place of AGENTS.md wherever they exist; other agents read only AGENTS.md. With neither in the component, Claude Code and every other agent read the same AGENTS.md files there.

## Policies

| Policy | Severity | Description |
|--------|----------|-------------|
| `cli-safe-flags` | error | Claude CLI must not use `--dangerously-skip-permissions` or similar flags |
| `cli-structured-output` | warning | Claude CLI in CI should use `--output-format json` |
| `claude-md` | warning | No committed CLAUDE.md or CLAUDE.local.md anywhere in the component, `.claude/` included |

`claude-md` fails every such file, whatever it holds: a symlink to AGENTS.md, a file containing only `@AGENTS.md`, an empty file or a dangling link all fail, since the rule is that there is no file. Files in `.claude/` and its subfolders fail too: Claude Code reads `.claude/CLAUDE.md` at launch, a CLAUDE.md or CLAUDE.local.md in `.claude/rules/` as a rule, and the others once a session reads or edits a file in that folder, or starts in it. Names are matched in any letter case (`claude.md`, `.Claude/CLAUDE.local.md`), as Claude Code reads them on a case-insensitive filesystem such as macOS's default.

## Required Data

| Path | Provided By | Description |
|------|-------------|-------------|
| `.ai.native.claude.instruction_files` | `claude` collector | Written on every run, so `claude-md` can tell "no CLAUDE.md" from "collector not enabled" |
| `.ai.instructions.all[]` | `claude` collector | Every CLAUDE.md and CLAUDE.local.md, told apart by `filename` |
| `.ai.native.claude.cicd.cmds[]` | `claude` collector | Claude CLI invocations captured in CI |

## Installation

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/claude@main
    on: ["domain:your-domain"]
    include:
      - cicd              # Claude CLI runs in CI
      - instruction-file  # CLAUDE.md files

policies:
  - uses: github://earthly/lunar-lib/policies/claude@main
    enforcement: report-pr
    include: [cli-safe-flags, cli-structured-output, claude-md]
```

`claude-md` needs the `claude` collector's `instruction-file`, at the release that adds `claude-md`. While collection runs it is pending; if that sub-collector still hasn't reported once collection finishes, it fails, since it can't confirm there is no CLAUDE.md. A collector that predates `claude-md` reports every file named exactly CLAUDE.md but no CLAUDE.local.md and no other letter case: `claude-md` fails on those files and asks to upgrade the collector to see the rest.

Limitation: only files in the component are seen. A CLAUDE.md above it, such as one at a monorepo's root, and an untracked, gitignored CLAUDE.local.md on someone's machine are read by Claude Code sessions too, but no check can report them.

### Breaking changes

`symlinked-aliases` is removed, and `claude-md` replaces it with the opposite rule. In earlier releases, `symlinked-aliases` checked only the main CLAUDE.md: it passed any symlink, and failed a regular file (one containing only `@AGENTS.md` included) with "CLAUDE.md exists but is not a symlink to AGENTS.md — replace with: ln -sf AGENTS.md CLAUDE.md". `claude-md` fails every CLAUDE.md and CLAUDE.local.md, symlinks included. Replace `symlinked-aliases` with `claude-md` in `include`. Then fix the files it reports as its message says: "CLAUDE.md files are not allowed: …. Agent instructions belong in AGENTS.md, which every agent reads. Matching CLAUDE.md, CLAUDE.local.md and .claude/ in any letter case, first find each symlink that points to or into a CLAUDE.md or CLAUDE.local.md in this component (the folder the paths in this message are relative to), directly, through other symlinks, or through a folder symlink in the path it points to. Look anywhere in the repository, since a link from outside this component would break too. Replace each symlink found that leads to a file with a copy of that file, and each one that leads to a folder with a relative symlink straight to that folder (delete the old link first); only then delete the rest, which lead to nothing. Then delete each CLAUDE.md or CLAUDE.local.md that is a symlink to an AGENTS.md in its folder or a folder above it in this component (for a file in .claude/ or a subfolder of it, the folder holding .claude/ instead; an AGENTS.md inside .claude/ doesn't count), and replace each other one that is a symlink with a copy of the file it leads to, or delete it if it doesn't lead to a file. Finally, move each file's instructions that the AGENTS.md shown lacks into it, and delete the file (if that AGENTS.md doesn't exist yet, just rename the file to it):", followed by each reported file → the AGENTS.md it belongs in, separated by semicolons, and then "Instead of the last step, a file that isn't agent instructions can be renamed to a name that isn't CLAUDE.md or CLAUDE.local.md in any letter case (for example claude-notes.md)." Where the quote has …, the message names the files. It says "CLAUDE.local.md files" or "CLAUDE.md and CLAUDE.local.md files" when those are what it reports, offers each file in a subfolder of `.claude/` the option to stay a Claude Code rule under another name in that `.claude/rules/`, and ends by listing the names it matched in another letter case.

A component with no claude data used to be skipped by `symlinked-aliases` ("No Claude instruction file data collected — enable the claude collector"). `claude-md` now fails it once collection finishes, with "Can't confirm there is no CLAUDE.md: enable or upgrade the claude collector's instruction-file sub-collector." That covers a component with no CLAUDE.md scanned by a `claude` collector that predates `claude-md`, which writes nothing then, and a policy run without the `instruction-file` sub-collector. Upgrade the `claude` collector and this policy together, with `instruction-file` included.

The `claude` collector now also appends every committed CLAUDE.local.md, in any directory, `.claude/` included, and names in any letter case, to `ai.instructions.all[]`, so the `ai` policy's `instruction-file-length` caps them too. The `ai` policy's `instruction-file-exists` counts them as well, except a CLAUDE.local.md: a component whose only instruction file is a CLAUDE.md in another letter case (`claude.md`), which failed in earlier releases, now passes.

## Examples

### Passing

Claude CLI using safe flags and structured output:

```json
{
  "ai": {
    "native": {
      "claude": {
        "cicd": {
          "cmds": [
            {
              "cmd": "claude -p --output-format json --allowedTools Read 'review this PR'",
              "tool": "claude"
            }
          ]
        }
      }
    }
  }
}
```

### Failing

Claude CLI using dangerous permission-bypassing flag:

```json
{
  "ai": {
    "native": {
      "claude": {
        "cicd": {
          "cmds": [
            {
              "cmd": "claude --dangerously-skip-permissions -p 'deploy to prod'",
              "tool": "claude"
            }
          ]
        }
      }
    }
  }
}
```

## Remediation

- **cli-safe-flags**: Remove `--dangerously-skip-permissions` from Claude CI invocations. Use `--allowedTools` to grant specific tool access instead.
- **cli-structured-output**: Add `--output-format json` to Claude CLI invocations in CI.
- **claude-md**: Matching CLAUDE.md, CLAUDE.local.md and `.claude/` in any letter case, first find each symlink that points to or into a CLAUDE.md or CLAUDE.local.md in this component (the folder the paths in the message are relative to), directly, through other symlinks, or through a folder symlink in the path it points to. Look anywhere in the repository, since a link from outside this component would break too. Replace each symlink found that leads to a file with a copy of that file, and each one that leads to a folder with a relative symlink straight to that folder (delete the old link first); only then delete the rest, which lead to nothing. Then delete each CLAUDE.md or CLAUDE.local.md that is a symlink to an AGENTS.md in its folder or a folder above it in this component (for a file in `.claude/` or a subfolder of it, the folder holding `.claude/` instead; an AGENTS.md inside `.claude/` doesn't count), and replace each other one that is a symlink with a copy of the file it leads to, or delete it if it doesn't lead to a file. Finally, move each reported file's instructions that the AGENTS.md the message names lacks into that AGENTS.md, and delete the file; where that AGENTS.md doesn't exist yet, rename the file to it. For a file in `.claude/` or a subfolder of it, that is the AGENTS.md beside `.claude/`. Instead of the last step, a file in a subfolder of `.claude/` (such as `.claude/rules/CLAUDE.md`) can stay a Claude Code rule under another name in `.claude/rules/`, and a file that isn't agent instructions can be renamed to a name that isn't CLAUDE.md or CLAUDE.local.md in any letter case (for example `claude-notes.md`).
