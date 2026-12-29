#!/bin/bash
set -eo pipefail

# Scan the agent docs directories (the detail AGENTS.md links out to) for
# Markdown files: size, links and @imports with whether each target exists,
# hidden Unicode, HTML comments, and the resolved_path each file finally
# points at. Nothing is written when none of the directories exist, so the
# agent docs checks skip.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DOCS_DIRS="${LUNAR_VAR_AGENT_DOCS_DIRS-.agents/docs}"

DOCS="$(python3 "$SCRIPT_DIR/scan_markdown.py" --mode agent-docs --docs-dirs "$DOCS_DIRS")"
if [ -z "$DOCS" ]; then
  exit 0
fi

printf '%s\n' "$DOCS" | lunar collect -j ".ai.agent_docs" -
