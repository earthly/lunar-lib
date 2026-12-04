#!/bin/bash
set -e

# Discover CLAUDE.md and CLAUDE.local.md instruction files in the component,
# in any directory (.claude/ included) and with names in any letter case, as
# Claude Code reads claude.md on a case-insensitive filesystem. Paths are
# reported as they are on disk.
# Writes the main CLAUDE.md to ai.native.claude.instruction_file (only when
# one exists; never a CLAUDE.local.md), appends every file of either name to
# ai.instructions.all[] (told apart by filename), and always writes
# ai.native.claude.instruction_files so policies can tell "no CLAUDE.md"
# from "collector not enabled".

FILES=$(find . \( -type f -o -type l \) \( -iname CLAUDE.md -o -iname CLAUDE.local.md \) \
  -not -path '*/node_modules/*' -not -path '*/.git/*' 2>/dev/null \
  | LC_ALL=C sort || true)
NAMED=$(printf '%s\n' "$FILES" | grep -i '/CLAUDE\.md$' || true)

# write_marker <CLAUDE.md count> <CLAUDE.local.md count>
write_marker() {
  jq -n --argjson count "$1" --argjson local "$2" \
    '{ file_count: $count, local_file_count: $local, source: { tool: "find", integration: "code" } }' \
    | lunar collect -j ".ai.native.claude.instruction_files" -
}

count() { printf '%s\n' "$1" | grep -c . || true; }

if [ -z "$FILES" ]; then
  write_marker 0 0
  exit 0
fi

# describe <file>: JSON for one CLAUDE.md or CLAUDE.local.md
describe() {
  local file="$1" filepath dirpath lines=0 bytes=0 is_symlink=false symlink_target=null
  filepath="${file#./}"
  dirpath=$(dirname "$filepath")
  if [ -f "$file" ] && [ -r "$file" ]; then
    lines=$(wc -l < "$file" | tr -d ' ')
    bytes=$(wc -c < "$file" | tr -d ' ')
  fi
  if [ -L "$file" ]; then
    is_symlink=true
    symlink_target=$(jq -n --arg t "$(readlink "$file")" '$t')
  fi
  jq -n \
    --arg path "$filepath" \
    --arg dir "$dirpath" \
    --arg filename "$(basename "$filepath")" \
    --argjson lines "$lines" \
    --argjson bytes "$bytes" \
    --argjson is_symlink "$is_symlink" \
    --argjson symlink_target "$symlink_target" \
    '{
      path: $path,
      dir: $dir,
      filename: $filename,
      lines: $lines,
      bytes: $bytes,
      is_symlink: $is_symlink,
      symlink_target: $symlink_target
    }'
}

# Main file: the root CLAUDE.md, then .claude/CLAUDE.md (each matched in any letter case), then the
# first CLAUDE.md by path in byte order (LC_ALL=C).
if [ -n "$NAMED" ]; then
  FILE=""
  for candidate in ./CLAUDE.md ./.claude/CLAUDE.md; do
    FILE=$(printf '%s\n' "$NAMED" | grep -ixF "$candidate" | head -n 1 || true)
    [ -n "$FILE" ] && break
  done
  FILE="${FILE:-$(printf '%s\n' "$NAMED" | head -n 1)}"
  describe "$FILE" | jq '{
    exists: true, path, lines, bytes, is_symlink, symlink_target
  }' | lunar collect -j ".ai.native.claude.instruction_file" -
fi

# Also append to normalized array for cross-tool access
while IFS= read -r file; do
  [ -z "$file" ] && continue
  describe "$file" | lunar collect -j ".ai.instructions.all[]" -
done <<< "$FILES"

write_marker "$(count "$NAMED")" "$(($(count "$FILES") - $(count "$NAMED")))"
