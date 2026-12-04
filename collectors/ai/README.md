# AI Collector

Collect tool-agnostic AI coding assistant usage data from repositories.

## Overview

This collector tracks tool-agnostic AI coding assistant usage across your repositories. It discovers the vendor-neutral AGENTS.md instruction file, scans the agent docs directories AGENTS.md links out to, checks for dedicated planning directories, and collects AI authorship annotations from commits. Tool-specific instruction files (CLAUDE.md, CODEX.md, GEMINI.md) are discovered by their respective tool collectors.

This is the tool-agnostic portion of the `ai.*` namespace. Tool-specific collectors (`claude`, `coderabbit`, `codex`, `gemini`) handle detection of individual tools.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.ai.instructions` | object | AGENTS.md files: root file info, all files (sorted by path) with sections/symlink status, links and `@` imports (with whether each resolves, and the file each finally points at), the files `@` imports pull in, hidden Unicode, HTML comments, per-directory grouping, total byte count |
| `.ai.agent_docs` | object | Markdown files under the agent docs directories (default `.agents/docs`) with size, references, hidden Unicode and HTML comments; written only when such a directory exists |
| `.ai.plans_dir` | object | Plans directory existence, path, and file count |
| `.ai.authorship` | object | AI authorship annotation coverage across commits (Git AI notes or git trailers) |

Each entry of `.ai.instructions.all[]` and `.ai.agent_docs.files[]` also records:

- `is_symlink` and `symlink_target`: whether the path is a symlink, and its target as written (null otherwise).
- `resolved_path`: the component-relative file the path finally resolves to, following every symlink on the way (a chain of links, or a symlinked directory above a regular file). Each part is spelled as on disk, so on a case-insensitive filesystem a link to `agents.md` resolves to `AGENTS.md` when that is the file's name. It equals `path` when nothing is symlinked and is null when the file is outside the repository. Entries with the same `resolved_path` have the same content.
- `read_error`: present when the content was not read: `missing` (including a path the kernel can't search or resolve), `outside-repo` (the path leads outside the repository), `not-a-file` or `unreadable` (the file couldn't be read, or the scanner couldn't follow its path inside the repository). In agent docs, a `.md` symlink to a directory is listed, as `not-a-file`, or `outside-repo` when the directory is outside the repository.
- `references[]`: each link and `@` import, with `resolved_path` the file or directory its target finally points at (symlinks followed; null when it doesn't exist or leaves the repository). A target whose path inside the repository the scanner can't follow keeps its `path`, with `exists` false. A missing, non-directory or symlinked directory part followed by `..` (`missing/../docs/a.md`) is resolved lexically, so such a target can be recorded as existing, with a `resolved_path`, though the kernel can't open it or opens another file.

`total_bytes` counts each distinct file that was read once, at its `resolved_path`. Only the first 4 MiB of each file is parsed for headings, links, `@` imports, hidden Unicode and HTML comments; `lines` and `bytes` count the whole file.

The repository is the nearest directory at or above the component with a `.git` entry (a directory, or the `.git` file of a worktree or submodule), or the component itself when there is none. Git, its configuration and `GIT_*` variables aren't consulted. Files are read anywhere in the repository, and nothing outside it is read or followed: a path whose symlinks pass through anything outside the repository other than the directories above it is `outside-repo`, even if it would come back in. Each path in the repository is resolved relative to a descriptor for its top: a path that goes up past the top and comes back in is read where it resolved inside, not looked up again through the directories above. The files it reads, and the agent docs directories it lists, are opened one directory at a time through that descriptor without following a symlink, even one that appears after the check. Lookups (whether a path exists, and where it resolves) are safe on a checkout nobody changes during the scan; a concurrent writer could make a lookup follow a symlink it swaps in mid-scan. Above the top, `scan_markdown.py`, run from the component with its default `--root .`, only looks for `.git` entries (strace on Alpine shows nothing else; this doesn't cover the shell wrapper, whose `bash` looks at the working directory's ancestors when it starts, or glibc's `getcwd`, which lists the directories above a component whose absolute path reaches `PATH_MAX` to resolve it). What lies outside the repository doesn't change the output, with one exception: finding the top needs the component's absolute path, and when that can't be resolved the component is treated as its own repository, which narrows the repository but never reads outside it. Links then resolve within the component, and a `/docs/x.md` link names a path in the component. That happens on Alpine (musl) when the component's absolute path reaches `PATH_MAX` (4,096 bytes), so a top whose own path is close to that limit puts a component below it in this case; on glibc when that path reaches `PATH_MAX` and a directory above the component can't be listed; on macOS, which resolves longer paths, when a directory above the component can't be searched; and anywhere when a directory between the component and the top can't be searched, or the top is more than about a third of `PATH_MAX` directories above the component. A path whose resolved form inside the repository is longer than `PATH_MAX` can't be followed and is `unreadable`. A symlink loop, or a chain of more than 40 links, is `missing`; a chain of up to 40 is followed on macOS too, though its kernel stops at 32. Paths stay relative to the component, so for a component in a subdirectory a file above it is `../shared/AGENTS.md`, and a `/docs/x.md` link resolves from the repository's top. Agent docs directories must be inside the component: one given as an absolute path or above the component, or a symlink that leads outside the component (a `.agents/docs` linked to a shared folder elsewhere in the repository, say), is skipped.

If the component directory, or a directory above it, is a symlink, the boundary is found from the component's resolved location: the nearest `.git` at or above it, else that directory itself (`/` when the component is a symlink to `/`).

When `lunar collector dev` or Lunar's local agent hooks (`.lunar/hooks.yml`) run the collector in a container, the container mounts only the component, at `/app/work`, so a component in a subdirectory sees no `.git` there, and a symlink to a file above it is `outside-repo`, unlike in production.

## Collectors

This integration provides the following collectors (use `include` to select a subset):

| Collector | Hook | Description |
|-----------|------|-------------|
| `instruction-files` | `code` | Discovers AGENTS.md files: size, headings, links and `@` imports, hidden Unicode, HTML comments |
| `agent-docs` | `code` | Scans the agent docs directories for Markdown files: size, links and `@` imports, hidden Unicode, HTML comments |
| `plans-dir` | `code` | Checks for a dedicated AI plans directory |
| `ai-authorship` | `code` | Collects AI authorship annotations from commits via Git AI standard or git trailers |

`instruction-files` and `agent-docs` follow CommonMark's block structure (block quotes, list items, fenced and indented code, HTML blocks, paragraphs and headings) to find headings, links, `@` imports and HTML comments outside code:

- Code spans are stripped line by line when looking for links and `@` imports, so one that spans lines can leave a link or `@` token behind.
- Links and `@` tokens are read in HTML blocks too, as agents read the raw text.
- HTML comments are counted where CommonMark puts them, inside block quotes and list items too: in HTML blocks (raw HTML, where backticks and fences mean nothing, and a block opening with `<!--` runs to the first `-->`, across blank lines, or to the end of its container), and inline in paragraphs and headings, where one may span lines. An unclosed `<!--` that opens a block counts, since it hides the rest of its container. Comments in code spans and fenced or indented code are not counted. Where cmark 0.31.2 departs from the spec it is followed: a backtick string opens no code span when an earlier search for a closer ran to the end and found no later string of its length; a second blank line in a list right after another is skipped, keeping an empty list item open; and an inline comment, processing instruction or CDATA section ends where cmark ends it, so `<!-- a --->` is not a comment. `<![CDATA[` is matched in any letter case, and whitespace in a tag, and after the tag name that starts an HTML block, is a space, tab, line break, `\v`, `\f` or `\r`, as cmark reads them; only spaces, tabs and `\f` may follow a tag that starts an HTML block on its own line (type 7). A list marker (`-`, `*`, `+`, or an ordered one such as `1.`) followed by `\f` or `\v` starts a list item in cmark but not in cmark-gfm, and there the scanner follows cmark-gfm. A NUL is read as U+FFFD, as cmark reads it. Link reference definitions at the start of a paragraph are read as cmark reads them, over the paragraph rather than line by line: the label and title may span lines, the destination and title may each start on the next line, a closer on a later line can extend a title, a label holds at most 1000 UTF-8 bytes, and, as in cmark, a lazy continuation line that keeps leading whitespace starts no definition. Definitions above a setext underline are dropped first; when nothing else is above it, the underline makes no heading and continues the paragraph. Nothing in an inline link's destination or title, or in an autolink, opens a code span, raw HTML or a comment; a title ends where cmark's longest match ends it, so a quote after a backslash can still close it. A line ends at a line feed, a CR LF or a lone carriage return, as in CommonMark; reported line numbers count line feeds only, as the `lines` count does.
- Some text counts as comments that a CommonMark parser may not: a tag or declaration longer than 4096 characters is not read as one, so a comment inside it counts; a footnote definition (`[^1]:`), which cmark reads as a link reference definition and GitHub as a footnote, is read as prose, and so is an empty `[^]:`, which both read as a link reference definition; and a list item holding only link reference definitions stays open over two blank lines, where cmark and cmark-gfm, finding it empty, close it, so a comment indented under it after them counts (`- [a]: u`, a blank line, a line of one space, then a tab and `<!-- c -->`; when that line has two or more spaces, both parsers count the comment too). The same open item can hide a comment from the scanner that both parsers count: after `1. [a]: u`, a blank line and a line of one space, a `[b]: u` indented four spaces and a next line ` "<!-- c -->"` are a definition and its title to the scanner, but to cmark and cmark-gfm the item has closed, so the comment is in a paragraph and counts. GitHub's parser (cmark-gfm) follows CommonMark 0.29 and reads a few constructs differently, where the scanner can miss a comment GitHub hides: a `<source` tag starts an HTML block; an HTML tag on its own line after a lazy quote or list item starts an HTML block (type 7) instead of continuing the paragraph; a declaration such as `<!X` needs whitespace after its name; some reference definitions; and, as the scanner reads a footnote definition as prose, a referenced footnote's indented continuation (`a[^1]`, a blank line, `[^1]: x`, a blank line, then `    <!-- c -->`, which GitHub reads as part of the footnote and the scanner as indented code; GitHub drops a footnote that nothing references).
- An `@` token with a directory and an extension (`@types/lodash.debounce`) is reported as an import even in prose, so a missing one shows as broken.
- Link targets are percent-decoded; `@` imports are read literally.
- Links resolve from the directory of the file as listed. `@` imports resolve from where the file really is, as Claude Code resolves them: a symlinked file's from its target's directory, and an imported file's own imports from that file's.
- Hidden Unicode is judged by position: an invisible character is allowed only where a script or an emoji sequence needs it, and, with two exceptions, only right after a visible character; a byte order mark at the start of the file is allowed too. The exceptions are a joiner after an emoji's presentation selector (U+2764 U+FE0F U+200D U+1F525, a heart on fire) and the tag characters of the England, Scotland and Wales flags. The allowed places are a presentation selector after an emoji base (a symbol, or one of a few emoji punctuation marks) or in a keycap (`#`, `*` or `0`–`9`, the selector, then U+20E3; a selector after one of these without U+20E3 shows nothing and is reported), a joiner after a letter or mark of a script that uses joiners (Arabic, Syriac, Thaana, N'Ko, the Indic scripts from Devanagari to Sinhala, U+0900–0DFF, Myanmar, Mongolian; other Brahmic scripts such as Tibetan and Khmer aren't included, so a joiner there is reported), a Persian non-joiner before an Arabic-script letter, a Malayalam chillu's joiner, a joiner between emoji, a word-break space after Thai, Lao, Khmer or Myanmar text (also before a space or at a line end), and a Mongolian selector or vowel separator in Mongolian words. Ideographic variation selectors (U+E0100–E01EF) and the standardized variation selectors U+FE00–FE0D are always reported, so the rare CJK or math text that uses them shows up too, as do the line and paragraph separators, the object replacement character and the blank fillers (the Braille pattern, the Khitan small script filler and the musical null notehead).
- Without a table of every emoji sequence, the scan can't tell a real emoji sequence from an invented one: a presentation selector after any symbol (general category So or Sm, so arrows, box drawing, ©, ° and math signs as well as emoji), and a joiner to another symbol after an So symbol, a skin tone or such a selector, are allowed whether or not the result is a real emoji, so each symbol can still carry about two hidden bits. A joiner right after an Sm symbol is reported (U+2192 U+200D U+2192, arrow, joiner, arrow, counts one). Unassigned code points in the emoji blocks are taken as emoji from a newer Unicode version.

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/ai@main
    on: ["domain:your-domain"]
    include:
      - instruction-files  # AGENTS.md files
      - agent-docs         # Agent docs directories
      - plans-dir          # AI plans directory
      - ai-authorship      # AI authorship from commits
    # with:
    #   md_find_command: "find . \\( -type f -o -type l \\) -name AGENTS.md -not -path '*/node_modules/*' -not -path '*/.git/*'"
    #   agent_docs_dirs: ".agents/docs"
    #   plans_dir_paths: ".agents/plans,.ai/plans"
    #   annotation_prefix: "AI-"
    #   default_branch_window: "50"
```

