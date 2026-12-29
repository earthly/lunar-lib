# Category: `.ai`

AI coding assistant usage — code reviewers, instruction files, agent docs, plans directories, and authorship annotations.

```json
{
  "ai": {
    "code_reviewers": [
      {
        "tool": "coderabbit",
        "check_name": "coderabbitai",
        "detected": true,
        "last_seen": "2024-01-15T10:30:00Z"
      },
      {
        "tool": "claude",
        "check_name": "claude-code-review",
        "detected": false
      }
    ],
    "instructions": {
      "root": {
        "exists": true,
        "filename": "AGENTS.md",
        "lines": 85,
        "bytes": 3200,
        "sections": ["Project Overview", "Architecture", "Build Commands", "Testing"]
      },
      "all": [
        {
          "path": "AGENTS.md",
          "dir": ".",
          "filename": "AGENTS.md",
          "lines": 85,
          "bytes": 3200,
          "sections": ["Project Overview", "Architecture", "Build Commands", "Testing"],
          "is_symlink": false,
          "symlink_target": null,
          "resolved_path": "AGENTS.md",
          "references": [
            { "target": ".agents/docs/testing.md", "kind": "link", "path": ".agents/docs/testing.md", "exists": true, "resolved_path": ".agents/docs/testing.md" },
            { "target": "docs/setup.md#install", "kind": "link", "path": "docs/setup.md", "exists": false, "resolved_path": null },
            { "target": ".agents/docs/style.md", "kind": "import", "path": ".agents/docs/style.md", "exists": true, "resolved_path": ".agents/docs/style.md" }
          ],
          "imports": [{ "path": ".agents/docs/style.md", "resolved_path": ".agents/docs/style.md", "bytes": 2100 }],
          "import_bytes": 2100,
          "hidden_unicode": { "count": 0, "kinds": {}, "line_numbers": [] },
          "html_comments": { "count": 0, "line_numbers": [] }
        },
        {
          "path": "CLAUDE.md",
          "dir": ".",
          "filename": "CLAUDE.md",
          "lines": 85,
          "bytes": 3200,
          "is_symlink": true,
          "symlink_target": "AGENTS.md"
        },
        {
          "path": "src/backend/AGENTS.md",
          "dir": "src/backend",
          "filename": "AGENTS.md",
          "lines": 40,
          "bytes": 1500,
          "sections": ["Overview", "API Endpoints"],
          "is_symlink": false,
          "symlink_target": null,
          "resolved_path": "src/backend/AGENTS.md",
          "references": [],
          "imports": [],
          "import_bytes": 0,
          "hidden_unicode": { "count": 0, "kinds": {}, "line_numbers": [] },
          "html_comments": { "count": 0, "line_numbers": [] }
        }
      ],
      "count": 2,
      "total_bytes": 4700,
      "directories": [
        {
          "dir": ".",
          "files": [
            { "filename": "AGENTS.md", "is_symlink": false }
          ]
        },
        {
          "dir": "src/backend",
          "files": [
            { "filename": "AGENTS.md", "is_symlink": false }
          ]
        }
      ],
      "source": { "tool": "ai", "integration": "code" }
    },
    "agent_docs": {
      "dirs": [".agents/docs"],
      "files": [
        {
          "path": ".agents/docs/style.md",
          "dir": ".agents/docs",
          "filename": "style.md",
          "lines": 60,
          "bytes": 2100,
          "is_symlink": false,
          "symlink_target": null,
          "resolved_path": ".agents/docs/style.md",
          "references": [],
          "hidden_unicode": { "count": 0, "kinds": {}, "line_numbers": [] },
          "html_comments": { "count": 0, "line_numbers": [] }
        },
        {
          "path": ".agents/docs/testing.md",
          "dir": ".agents/docs",
          "filename": "testing.md",
          "lines": 140,
          "bytes": 5400,
          "is_symlink": false,
          "symlink_target": null,
          "resolved_path": ".agents/docs/testing.md",
          "references": [
            { "target": "style.md", "kind": "link", "path": ".agents/docs/style.md", "exists": true, "resolved_path": ".agents/docs/style.md" }
          ],
          "hidden_unicode": { "count": 0, "kinds": {}, "line_numbers": [] },
          "html_comments": { "count": 0, "line_numbers": [] }
        }
      ],
      "count": 2,
      "total_bytes": 7500,
      "source": { "tool": "ai", "integration": "code" }
    },
    "native": {
      "claude": {
        "instruction_file": {
          "exists": true,
          "path": "CLAUDE.md",
          "lines": 85,
          "bytes": 3200,
          "is_symlink": true,
          "symlink_target": "AGENTS.md"
        },
        "instruction_files": { "file_count": 1, "local_file_count": 0, "source": { "tool": "find", "integration": "code" } }
      }
    },
    "plans_dir": {
      "exists": true,
      "path": ".agents/plans",
      "file_count": 3
    },
    "authorship": {
      "provider": "git-ai",
      "total_commits": 12,
      "annotated_commits": 8,
      "git_ai": {
        "notes_ref_exists": true,
        "commits_with_notes": 8
      }
    }
  }
}
```

## Sources

The `.ai` namespace is populated by multiple collectors working together:

- **[`ai`](../../collectors/ai)** collector — tool-agnostic data: `instructions` (`instruction-files`: AGENTS.md files), `agent_docs` (`agent-docs`), `plans_dir`, `authorship`
- **[`claude`](../../collectors/claude)** collector — appends to `code_reviewers[]` and `instructions.all[]` (CLAUDE.md and CLAUDE.local.md, names in any letter case), adds Claude-specific CI detection
- **[`coderabbit`](../../collectors/coderabbit)** collector — appends to `code_reviewers[]`, adds CodeRabbit config
- **[`codex`](../../collectors/codex)** / **[`gemini`](../../collectors/gemini)** collectors — append their own instruction files and CI invocations

## Key Policy Paths

- `.ai.code_reviewers[]` — Active AI code reviewers (tool, check_name, detected)
- `.ai.code_reviewers[].detected` — Whether this reviewer is currently active on the component
- `.ai.instructions.root.exists` — Any instruction file at repo root
- `.ai.instructions.root.filename` — Which file (AGENTS.md, CLAUDE.md, etc.)
- `.ai.instructions.root.lines` — Line count for length checks
- `.ai.instructions.root.sections` — Section headings for content requirements
- `.ai.instructions.all[]` CLAUDE.md and CLAUDE.local.md entries — Appended by the claude collector (`filename` tells them apart). Files in `.claude/` and its subfolders are included, and names match in any letter case (`claude.md`), with `path` and `filename` as they are on disk. Policies that read every entry, such as the ai policy's length caps, also see committed CLAUDE.local.md files. The claude policy's `claude-md` fails any such entry: in this example, Claude Code reads the root CLAUDE.md instead of AGENTS.md, and never reads `src/backend/AGENTS.md`
- `.ai.native.claude.instruction_files` — Written on every claude collector run (`file_count` for CLAUDE.md, `local_file_count` for CLAUDE.local.md, `source`), so policies can tell "no CLAUDE.md" from "collector not enabled"
- `.ai.instructions.count`, `.ai.instructions.total_bytes` — AGENTS.md files found by the ai collector, and their combined size for the context window budget: each distinct file it read, once, at its resolved path (entries other collectors append to `all[]` are not counted)
- `.ai.instructions.directories[]` — Per-directory AGENTS.md files with symlink status

Only the `ai` collector writes `.ai.instructions.root` and the scanned fields below (`references`, `imports`, `import_bytes`, `hidden_unicode`, `html_comments`, `read_error`, `resolved_path`), so they cover AGENTS.md files and anything symlinked to or from them, plus agent docs. Entries other collectors append to `all[]` (such as a standalone CLAUDE.md) carry only the basic size and symlink fields.

- `.ai.instructions.all[].references[]` — Local links and `@` imports outside code (`kind`: `link` or `import`; `path` is null when the target is outside the repo or can't name a file, otherwise `exists` says whether it resolves, and is false when the scanner can't follow its path inside the repo). `resolved_path` is the component-relative file or directory the target finally points at, with every symlink followed, and null when it doesn't exist or leaves the repo. `path` and `resolved_path` are relative to the component; a link resolves from the directory the file is listed in, and an `@` import from the directory of the file it really is (a symlink's target). Older `ai` collector versions don't record it. Agent docs' `references[]` have the same fields
- `.ai.instructions.all[].references[]` with `kind: import` — The `@` imports written in the file, which the opt-in `no-imports` policy check fails on (Codex, Copilot and Zed read `@path` as plain text)
- `.ai.instructions.all[].imports[]` — Files the file's `@` imports pull in (`path`, the import's component-relative path, whose as-written form is the matching `references[].target`; `resolved_path`; `bytes`; nested, up to four hops, each file once by `resolved_path`, so an import of the file itself through a symlink is not counted)
- `.ai.instructions.all[].import_bytes` — Total bytes of `imports[]`
- `.ai.instructions.all[].is_symlink` / `symlink_target` — Whether the path is a symlink, and its target as written (null otherwise)
- `.ai.instructions.all[].resolved_path` — The component-relative file the path finally resolves to, with every symlink on the way followed (a link chain, or a symlinked directory above a regular file), each part spelled as on disk; equals `path` when nothing is symlinked, and is null when the file is outside the repo. Entries that share it share content
- `.ai.instructions.all[].read_error` — Present when the content was not read: `missing` (including a path the kernel can't search or resolve), `outside-repo` (the path leads outside the repository), `not-a-file` or `unreadable` (the file couldn't be read, or its path inside the repository couldn't be followed, such as one longer than `PATH_MAX`). The repository is the nearest directory at or above the component with a `.git` entry, or the component when there is none (if the component directory, or a directory above it, is a symlink, it is found from the component's resolved location: the nearest `.git` at or above it, else that directory itself, `/` when the component is a symlink to `/`). The component is also treated as its own repository, which narrows the repository and never reads outside it, when its absolute path can't be resolved (on Alpine/musl when that path reaches `PATH_MAX`; on glibc when it reaches `PATH_MAX` and a directory above the component can't be listed; on macOS when a directory above it can't be searched) or a directory between it and the top can't be searched, or the top is more than about a third of `PATH_MAX` directories above it; links then resolve within the component; a path whose symlinks pass through anything outside the repository other than the directories above it is `outside-repo`, even if it would come back in, and a symlink loop or a chain of more than 40 links is `missing`; for a component in a subdirectory, paths above it start with `../` (such as `../shared/AGENTS.md`)
- `.ai.instructions.all[].hidden_unicode` — Invisible characters (`count`, `kinds` by tag/bidi/zero_width/variation_selector/filler/format, first `line_numbers`)
- `.ai.instructions.all[].html_comments` — HTML comments outside code (`count`, first `line_numbers`): those in HTML blocks and inline ones in paragraphs and headings, inside block quotes and list items too, not those in code spans or fenced and indented code. GitHub's rendered view hides them, but agents other than Claude Code read them. The opt-in `no-html-comments` policy check fails on them.
- `.ai.agent_docs` — Markdown files under the agent docs directories (default `.agents/docs`); absent when no such directory exists
- `.ai.agent_docs.files[]` — Each doc's `bytes`, `lines`, `references[]`, `hidden_unicode` and `html_comments`, plus `is_symlink`, `symlink_target`, `resolved_path` and `read_error` as for `all[]`. A `.md` symlink to a directory is listed too, with `read_error` `not-a-file`, or `outside-repo` when the directory is outside the repository
- `.ai.agent_docs.total_bytes` — Combined size of the distinct docs read, each once at its resolved path
- `.ai.plans_dir.exists` — Dedicated plans directory present
- `.ai.authorship.total_commits` — Commits in scope
- `.ai.authorship.annotated_commits` — Commits with AI annotations
- `.ai.authorship.provider` — Detection method (`git-ai` or `trailers`)
