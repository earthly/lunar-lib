#!/bin/bash
set -eo pipefail

# Discover AGENTS.md instruction files across the repo. scan_markdown.py builds
# the complete .ai.instructions value (per-file size, headings, links and
# @imports with whether each target exists, imported files, hidden Unicode,
# HTML comments, and the resolved_path each file finally points at);
# this script only hands it to lunar collect. Tool-specific files (CLAUDE.md,
# CODEX.md, GEMINI.md) are handled by their respective tool collectors.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Capture the scan first so a failed scan collects nothing.
INSTRUCTIONS="$({ eval "$LUNAR_VAR_MD_FIND_COMMAND" 2>/dev/null || true; } |
  python3 "$SCRIPT_DIR/scan_markdown.py" --mode instructions)"

printf '%s\n' "$INSTRUCTIONS" | lunar collect -j ".ai.instructions" -
