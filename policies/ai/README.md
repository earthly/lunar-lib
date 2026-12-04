# AI Guardrails

Enforce AI coding assistant standards across your organization.

## Overview

This policy enforces cross-tool AI standards using data from the `ai.*` namespace. It covers code review bot presence, instruction file quality, plans directories, and AI authorship annotations.

## Policies

| Policy | Severity | Description |
|--------|----------|-------------|
| `code-reviewer` | error | At least one AI code reviewer must be active (`ai.code_reviewers[]`) |
| `instruction-file-exists` | error | An agent instruction file must exist at the repo root |
| `canonical-naming` | warning | Root instruction file should use the vendor-neutral name (AGENTS.md) |
| `instruction-file-length` | warning | Every instruction file must be within the configured line and byte caps |
| `instruction-chain-length` | warning | What a coding agent loads from instruction files in a session in any one directory must fit `max_chain_bytes` (default 32 KiB), for Codex (each directory's AGENTS.md from the root down, no `@` imports), Claude Code (its Claude files at or above the session directory, or AGENTS.md where there are none, with `@` imports) and Claude Code with `claude-md-and-agents-md` (both); skips when it is 0. |
| `agent-docs-length` | warning | Every file in the agent docs directories (default `.agents/docs`) must be within `max_doc_bytes` (default 16 KiB), and `max_doc_lines` when set; skips when both are 0 |
| `agent-docs-linked` | warning | Every Markdown file (`.md`, any case) in the agent docs directories must be reachable by links or `@` imports from an AGENTS.md, directly or through other agent docs; skips when there are no agent docs or no AGENTS.md |
| `references-resolve` | warning | Local links and `@` imports in AGENTS.md files and agent docs must point at files that exist |
| `no-hidden-unicode` | error | AGENTS.md files and agent docs must not contain invisible Unicode (tag, bidi, zero-width, stray variation selectors, fillers, other invisible format characters) |
| `no-imports` | warning | Opt-in (`forbid_imports: "true"`): AGENTS.md files must not use `@path` imports, which Codex, Copilot and Zed read as plain text |
| `no-html-comments` | warning | Opt-in (`forbid_html_comments: "true"`): AGENTS.md files and agent docs must not contain HTML comments outside code, which GitHub hides but agents read |
| `instruction-file-sections` | warning | Root instruction file must contain required section headings |
| `plans-dir-exists` | warning | A dedicated AI plans directory should exist |
| `ai-authorship-annotated` | warning | Commits should include AI authorship annotations |

## Required Data

| Path | Provided By | Description |
|------|-------------|-------------|
| `.ai.code_reviewers[]` | `coderabbit`, `claude` collectors | Normalized array of detected code review tools |
| `.ai.instructions` | `ai`, `claude`, `codex`, `gemini` collectors | Instruction file metadata — `ai` writes root/AGENTS.md, tool collectors append to `all[]` via array append |
| `.ai.plans_dir` | `ai` collector | Plans directory existence and file count |
| `.ai.authorship` | `ai` collector | AI authorship annotation coverage |

## Installation

```yaml
# Enable tool-specific collectors for code review detection:
collectors:
  - uses: github://earthly/lunar-lib/collectors/ai@main
    on: ["domain:your-domain"]
    include:
      - instruction-files  # AGENTS.md files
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
      - instruction-file-sections
      - plans-dir-exists
      - ai-authorship-annotated
```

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
- **canonical-naming**: Rename to AGENTS.md (vendor-neutral) or symlink it
- **plans-dir-exists**: Create a `.agents/plans` directory for AI agent task planning
- **ai-authorship-annotated**: Enable git-ai or add AI-model trailers to commits
