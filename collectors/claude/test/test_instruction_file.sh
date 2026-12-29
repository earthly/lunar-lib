#!/usr/bin/env bash
#
# Tests for instruction-file.sh. Drives the real collector against fixture
# repos with a stub `lunar` on PATH that saves each `lunar collect -j <path> -`
# payload, then asserts on what the collector reported.
#
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$(dirname "$HERE")/instruction-file.sh"

PASS=0
FAIL=0

assert_eq() {
  local desc="$1" expected="$2" actual="$3"
  if [ "$expected" = "$actual" ]; then
    echo "PASS: $desc"
    PASS=$((PASS + 1))
  else
    echo "FAIL: $desc"
    echo "      expected: [$expected]"
    echo "      actual:   [$actual]"
    FAIL=$((FAIL + 1))
  fi
}

STUBS="$(mktemp -d)"
cat > "$STUBS/lunar" <<'STUB'
#!/usr/bin/env bash
# lunar collect -j <path> -   (array appends accumulate as a JSON array)
if [ "$3" = ".ai.instructions.all[]" ]; then
  cat >> "$OUT/all.jsonl"
else
  cat > "$OUT/$3.json"
fi
STUB
chmod +x "$STUBS/lunar"

# run_collector <repo dir> — sets OUT and EXIT in this shell.
run_collector() {
  OUT="$(mktemp -d)"
  export OUT
  (cd "$1" && PATH="$STUBS:$PATH" bash "$SCRIPT") >/dev/null 2>&1
  EXIT=$?
}

native() { jq -r "$1" "$OUT/.ai.native.claude.instruction_file.json" 2>/dev/null; }
marker() { jq -r "$1" "$OUT/.ai.native.claude.instruction_files.json" 2>/dev/null; }
all() { jq -rs "$1" "$OUT/all.jsonl" 2>/dev/null; }

# --- 1. No CLAUDE.md: only the ran-marker ------------------------------------
REPO="$(mktemp -d)"
printf '# Agents\n' > "$REPO/AGENTS.md"
run_collector "$REPO"
assert_eq "none: exit 0" "0" "$EXIT"
assert_eq "none: main file not written" "no" "$([ -f "$OUT/.ai.native.claude.instruction_file.json" ] && echo yes || echo no)"
assert_eq "none: marker counts zero files" "0" "$(marker '.file_count')"
assert_eq "none: marker source" "find" "$(marker '.source.tool')"
assert_eq "none: nothing appended" "no" "$([ -f "$OUT/all.jsonl" ] && echo yes || echo no)"

# --- 2. Symlink at the root, regular file nested ------------------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/svc"
printf '# Agent rules\n' > "$REPO/AGENTS.md"
ln -s AGENTS.md "$REPO/CLAUDE.md"
printf '# Service rules\nUse pnpm.\n' > "$REPO/svc/CLAUDE.md"
run_collector "$REPO"
assert_eq "mixed: exit 0" "0" "$EXIT"
assert_eq "mixed: native is the root file" "CLAUDE.md" "$(native '.path')"
assert_eq "mixed: root is a symlink" "true" "$(native '.is_symlink')"
assert_eq "mixed: symlink target" "AGENTS.md" "$(native '.symlink_target')"
assert_eq "mixed: symlink lines and bytes are its target's" "1 14" "$(native '"\(.lines) \(.bytes)"')"
assert_eq "mixed: marker counts both files" "2" "$(marker '.file_count')"
assert_eq "mixed: both appended" "CLAUDE.md,svc/CLAUDE.md" "$(all '[.[].path] | sort | join(",")')"

# --- 3. Every kind of file is reported, with the same fields ------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/a" "$REPO/b" "$REPO/c"
printf '# Agents\n' > "$REPO/AGENTS.md"
printf '@AGENTS.md\n' > "$REPO/CLAUDE.md"
: > "$REPO/a/CLAUDE.md"
ln -s missing.md "$REPO/b/CLAUDE.md"
ln -s CLAUDE.md "$REPO/c/CLAUDE.md"
run_collector "$REPO"
assert_eq "kinds: exit 0" "0" "$EXIT"
assert_eq "kinds: import, empty, dangling and loop all appended" "CLAUDE.md a/CLAUDE.md b/CLAUDE.md c/CLAUDE.md" \
  "$(all '[.[].path] | join(" ")')"
assert_eq "kinds: entry fields" "bytes,dir,filename,is_symlink,lines,path,symlink_target" \
  "$(all '[.[] | keys | join(",")] | unique | join(" ")')"
assert_eq "kinds: main file fields" "bytes,exists,is_symlink,lines,path,symlink_target" "$(native 'keys | join(",")')"
assert_eq "kinds: sizes (import, empty, dangling, loop)" "11 0 0 0" "$(all '[.[].bytes | tostring] | join(" ")')"
assert_eq "kinds: line counts (import, empty, dangling, loop)" "1 0 0 0" "$(all '[.[].lines | tostring] | join(" ")')"
assert_eq "kinds: dangling link target" "missing.md" "$(all '.[] | select(.path == "b/CLAUDE.md") | .symlink_target')"
assert_eq "kinds: marker counts all four" "4" "$(marker '.file_count')"

# --- 4. No root file: first in path order -----------------------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/b" "$REPO/a"
printf 'b\n' > "$REPO/b/CLAUDE.md"
printf 'a\n' > "$REPO/a/CLAUDE.md"
run_collector "$REPO"
assert_eq "no root: first in path order" "a/CLAUDE.md" "$(native '.path')"

# --- 5. .claude/CLAUDE.md ----------------------------------------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/.claude" "$REPO/svc"
printf '# Agents\n' > "$REPO/AGENTS.md"
printf '@../AGENTS.md\n' > "$REPO/.claude/CLAUDE.md"
printf 'svc rules\n' > "$REPO/svc/CLAUDE.md"
run_collector "$REPO"
assert_eq ".claude: preferred over nested files" ".claude/CLAUDE.md" "$(native '.path')"
assert_eq ".claude: appended with its dir" ".claude" \
  "$(all '.[] | select(.path == ".claude/CLAUDE.md") | .dir')"

printf '@AGENTS.md\n' > "$REPO/CLAUDE.md"
run_collector "$REPO"
assert_eq "root CLAUDE.md preferred over .claude/CLAUDE.md" "CLAUDE.md" "$(native '.path')"

printf 'notes\n' > "$REPO/.claude/CLAUDE.local.md"
mkdir -p "$REPO/.claude/rules"
printf 'rule\n' > "$REPO/.claude/rules/CLAUDE.local.md"
run_collector "$REPO"
assert_eq ".claude/ CLAUDE.local.md files: collected" ".claude/CLAUDE.local.md .claude/rules/CLAUDE.local.md" \
  "$(all '[.[] | select(.filename == "CLAUDE.local.md") | .path] | join(" ")')"
assert_eq ".claude/ CLAUDE.local.md files: counted" "2" "$(marker '.local_file_count')"

# --- Main file: .claude/CLAUDE.md before files earlier in path order ----------
REPO="$(mktemp -d)"
mkdir -p "$REPO/.agents" "$REPO/.claude"
printf 'a\n' > "$REPO/.agents/CLAUDE.md"
printf 'c\n' > "$REPO/.claude/CLAUDE.md"
run_collector "$REPO"
assert_eq ".claude/CLAUDE.md preferred over .agents/CLAUDE.md" ".claude/CLAUDE.md" "$(native '.path')"
rm "$REPO/.agents/CLAUDE.md"
mkdir -p "$REPO/a."
printf 'a\n' > "$REPO/a./CLAUDE.md"
run_collector "$REPO"
assert_eq "a./CLAUDE.md is not the root CLAUDE.md" ".claude/CLAUDE.md" "$(native '.path')"

# --- Names in any letter case, reported as they are on disk -------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/a" "$REPO/b/.Claude" "$REPO/c"
printf 'x\n' > "$REPO/claude.md"
printf 'x\n' > "$REPO/a/Claude.md"
printf 'x\n' > "$REPO/b/.Claude/claude.local.md"
printf 'x\n' > "$REPO/c/CLAUDE.LOCAL.MD"
run_collector "$REPO"
assert_eq "case: every variant appended as on disk" "a/Claude.md b/.Claude/claude.local.md c/CLAUDE.LOCAL.MD claude.md" \
  "$(all '[.[].path] | join(" ")')"
assert_eq "case: filename as on disk" "Claude.md claude.local.md CLAUDE.LOCAL.MD claude.md" \
  "$(all '[.[].filename] | join(" ")')"
assert_eq "case: marker counts each name" "2 2" "$(marker '"\(.file_count) \(.local_file_count)"')"
assert_eq "case: root claude.md is the main file" "claude.md" "$(native '.path')"
mkdir -p "$REPO/.claude"
rm "$REPO/claude.md"
printf 'x\n' > "$REPO/.claude/claude.md"
run_collector "$REPO"
assert_eq "case: .claude/claude.md is the main file" ".claude/claude.md" "$(native '.path')"

# --- Symlink to a directory: no stray stderr ----------------------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/dir"
ln -s dir "$REPO/CLAUDE.md"
ERR="$(cd "$REPO" && OUT="$(mktemp -d)" PATH="$STUBS:$PATH" bash "$SCRIPT" 2>&1 >/dev/null)"
assert_eq "symlink to a directory: nothing on stderr" "" "$ERR"

# --- CLAUDE.local.md: listed with its filename, never the main file ----------
REPO="$(mktemp -d)"
mkdir -p "$REPO/svc" "$REPO/node_modules/x"
printf '# Agents\n' > "$REPO/AGENTS.md"
printf 'my notes\n' > "$REPO/CLAUDE.local.md"
printf '@AGENTS.md\n' > "$REPO/svc/CLAUDE.local.md"
printf 'x\n' > "$REPO/node_modules/x/CLAUDE.local.md"
mkdir -p "$REPO/.git/x"
printf 'x\n' > "$REPO/.git/x/CLAUDE.local.md"
run_collector "$REPO"
assert_eq "local only: exit 0" "0" "$EXIT"
assert_eq "local only: main file not written" "no" "$([ -f "$OUT/.ai.native.claude.instruction_file.json" ] && echo yes || echo no)"
assert_eq "local only: marker counts no CLAUDE.md" "0" "$(marker '.file_count')"
assert_eq "local only: marker counts the CLAUDE.local.md files" "2" "$(marker '.local_file_count')"
assert_eq "local only: both appended, node_modules and .git skipped" "CLAUDE.local.md svc/CLAUDE.local.md" "$(all '[.[].path] | join(" ")')"
assert_eq "local only: filename tells them apart" "CLAUDE.local.md CLAUDE.local.md" "$(all '[.[].filename] | join(" ")')"

ln -s AGENTS.md "$REPO/svc/CLAUDE.md"
run_collector "$REPO"
assert_eq "with CLAUDE.md: main file is the CLAUDE.md" "svc/CLAUDE.md" "$(native '.path')"
assert_eq "with CLAUDE.md: marker counts it" "1" "$(marker '.file_count')"
assert_eq "with CLAUDE.md: marker still counts the CLAUDE.local.md files" "2" "$(marker '.local_file_count')"
assert_eq "with CLAUDE.md: all three appended" "3" "$(all 'length')"

echo
echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
