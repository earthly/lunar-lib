#!/usr/bin/env bash
#
# Tests for instruction-files.sh and agent-docs.sh. Drives the real collectors
# against fixture repos with a stub `lunar` on PATH that saves each
# `lunar collect -j <path> -` payload to $OUT/<path>.json, then asserts on what
# the collectors reported.
#
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$(dirname "$HERE")/instruction-files.sh"
DOCS_SCRIPT="$(dirname "$HERE")/agent-docs.sh"
MANIFEST="$(dirname "$HERE")/lunar-collector.yml"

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
# lunar collect -j <path> -
cat > "$OUT/$3.json"
STUB
chmod +x "$STUBS/lunar"

# md_find_command's default, read from the manifest (a YAML double-quoted string).
DEFAULT_FIND="$(sed -n '/^  md_find_command:/,/default:/s/^ *default: "\(.*\)"$/\1/p' "$MANIFEST" | sed 's/\\\\/\\/g')"

# run_collector <repo dir> [agent docs dirs] — runs both scripts; sets OUT and
# EXIT (non-zero if either failed) in this shell.
run_collector() {
  OUT="$(mktemp -d)"
  export OUT
  local vars=("PATH=$STUBS:$PATH" "LUNAR_VAR_MD_FIND_COMMAND=$DEFAULT_FIND")
  if [ "$#" -ge 2 ]; then
    vars+=("LUNAR_VAR_AGENT_DOCS_DIRS=$2")
  fi
  (cd "$1" && env "${vars[@]}" bash "$SCRIPT" && env "${vars[@]}" bash "$DOCS_SCRIPT") >/dev/null 2>&1
  EXIT=$?
}

collected() { jq -r "$2" "$OUT/$1.json" 2>/dev/null; }
written() { [ -f "$OUT/$1.json" ] && echo yes || echo no; }

assert_eq "manifest find default parsed" \
  "find . \\( -type f -o -type l \\) -name AGENTS.md -not -path '*/node_modules/*' -not -path '*/.git/*'" "$DEFAULT_FIND"

# --- 1. Empty repo: an empty .ai.instructions, no .ai.agent_docs -------------
REPO="$(mktemp -d)"
run_collector "$REPO"
assert_eq "empty repo: exit 0" "0" "$EXIT"
assert_eq "empty repo: root does not exist" "false" "$(collected .ai.instructions '.root.exists')"
assert_eq "empty repo: count 0" "0" "$(collected .ai.instructions '.count')"
assert_eq "empty repo: agent_docs not written" "no" "$(written .ai.agent_docs)"

# --- 2. AGENTS.md with a nested file, an alias symlink and agent docs --------
REPO="$(mktemp -d)"
mkdir -p "$REPO/svc" "$REPO/.agents/docs/deep" "$REPO/node_modules/pkg"
printf '# Agents\n\n```sh\n# not a heading\n```\n\n## Build Commands\n\nSee [style](.agents/docs/style.md) and [gone](docs/gone.md).\n@.agents/docs/deep/imported.md\n' > "$REPO/AGENTS.md"
printf '# Service\n' > "$REPO/svc/AGENTS.md"
ln -s AGENTS.md "$REPO/svc/AGENTS.override.md"
printf '# Style\n' > "$REPO/.agents/docs/style.md"
printf 'imported\n' > "$REPO/.agents/docs/deep/imported.md"
printf 'x' > "$REPO/.agents/docs/image.png"
printf '# vendored\n' > "$REPO/node_modules/pkg/AGENTS.md"

run_collector "$REPO"
assert_eq "repo: exit 0" "0" "$EXIT"
assert_eq "repo: two AGENTS.md (node_modules skipped)" "2" "$(collected .ai.instructions '.count')"
assert_eq "repo: root sections skip fenced comments" '["Agents","Build Commands"]' \
  "$(collected .ai.instructions '.root.sections | tojson')"
assert_eq "repo: root import_bytes counts the @import" "9" \
  "$(collected .ai.instructions '.all[] | select(.path == "AGENTS.md") | .import_bytes')"
assert_eq "repo: broken link reported" "docs/gone.md" \
  "$(collected .ai.instructions '[.all[].references[] | select(.exists == false) | .path] | join(",")')"
assert_eq "repo: hidden_unicode recorded" "0" \
  "$(collected .ai.instructions '.all[] | select(.path == "AGENTS.md") | .hidden_unicode.count')"
assert_eq "repo: directories grouped" ".,svc" \
  "$(collected .ai.instructions '[.directories[].dir] | join(",")')"
assert_eq "repo: agent_docs dirs" ".agents/docs" "$(collected .ai.agent_docs '.dirs | join(",")')"
assert_eq "repo: agent_docs only markdown, recursive" ".agents/docs/deep/imported.md,.agents/docs/style.md" \
  "$(collected .ai.agent_docs '[.files[].path] | join(",")')"
assert_eq "repo: agent_docs count" "2" "$(collected .ai.agent_docs '.count')"
assert_eq "repo: agent_docs total_bytes" "17" "$(collected .ai.agent_docs '.total_bytes')"

# --- 2b. Each script writes only its own path --------------------------------
OUT="$(mktemp -d)"
export OUT
(cd "$REPO" && env "PATH=$STUBS:$PATH" "LUNAR_VAR_MD_FIND_COMMAND=$DEFAULT_FIND" bash "$SCRIPT") >/dev/null 2>&1
assert_eq "instruction-files alone: no agent_docs" "no" "$(written .ai.agent_docs)"
OUT="$(mktemp -d)"
export OUT
(cd "$REPO" && env "PATH=$STUBS:$PATH" bash "$DOCS_SCRIPT") >/dev/null 2>&1
assert_eq "agent-docs alone: default dir scanned" "2" "$(collected .ai.agent_docs '.count')"
assert_eq "agent-docs alone: no instructions" "no" "$(written .ai.instructions)"

# --- 2c. all[] is sorted by path -----------------------------------------------
run_collector "$REPO"
assert_eq "all[] sorted by path" "AGENTS.md,svc/AGENTS.md" "$(collected .ai.instructions '[.all[].path] | join(",")')"

# --- 3. Custom docs dirs, including one that doesn't exist -------------------
run_collector "$REPO" "missing,.agents/docs/deep"
assert_eq "custom dirs: exit 0" "0" "$EXIT"
assert_eq "custom dirs: only existing dirs listed" ".agents/docs/deep" "$(collected .ai.agent_docs '.dirs | join(",")')"

# --- 4. Docs scanning turned off with an empty value -------------------------
run_collector "$REPO" ""
assert_eq "docs off: exit 0" "0" "$EXIT"
assert_eq "docs off: agent_docs not written" "no" "$(written .ai.agent_docs)"

# --- 5. Agent docs without any AGENTS.md -------------------------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/.agents/docs"
printf 'doc\n' > "$REPO/.agents/docs/a.md"
run_collector "$REPO"
assert_eq "docs only: exit 0" "0" "$EXIT"
assert_eq "docs only: root does not exist" "false" "$(collected .ai.instructions '.root.exists')"
assert_eq "docs only: agent_docs written" "1" "$(collected .ai.agent_docs '.count')"

# --- 6. Docs dirs outside the component are ignored ---------------------------
REPO="$(mktemp -d)"
mkdir -p "$REPO/inner"
printf '# A\n' > "$REPO/inner/AGENTS.md"
run_collector "$REPO/inner" "../,/etc"
assert_eq "escaping docs dirs: exit 0" "0" "$EXIT"
assert_eq "escaping docs dirs: agent_docs not written" "no" "$(written .ai.agent_docs)"

# --- 7. Monorepo: hundreds of linked AGENTS.md files fit (no argv limits) ----
REPO="$(mktemp -d)"
printf '# Root\n' > "$REPO/AGENTS.md"
for i in $(seq -w 1 300); do
  mkdir -p "$REPO/services/svc$i"
  printf '# Service %s\n\nSee [a](../../README.md), [b](./docs/x.md) and [c](https://example.com/%s).\n' \
    "$i" "$i" > "$REPO/services/svc$i/AGENTS.md"
done
run_collector "$REPO"
assert_eq "monorepo: exit 0" "0" "$EXIT"
assert_eq "monorepo: all files collected" "301" "$(collected .ai.instructions '.count')"
assert_eq "monorepo: all[] populated" "301" "$(collected .ai.instructions '.all | length')"

# --- 7b. AGENTS.md that is a symlink to a directory is listed, not read -------
REPO="$(mktemp -d)"
mkdir -p "$REPO/.git" "$REPO/somedir"
printf '# d\n' > "$REPO/somedir/x.md"
ln -s somedir/ "$REPO/AGENTS.md"
run_collector "$REPO"
assert_eq "dir link: exit 0" "0" "$EXIT"
assert_eq "dir link: listed as not-a-file" "AGENTS.md:not-a-file:0:true:somedir/" \
  "$(collected .ai.instructions '.all[] | "\(.path):\(.read_error):\(.bytes):\(.is_symlink):\(.symlink_target)"')"

# --- 8. A failing scan fails the collector ------------------------------------
REPO="$(mktemp -d)"
printf '# A\n' > "$REPO/AGENTS.md"
OUT="$(mktemp -d)"
export OUT
mkdir -p "$OUT/py"
printf '#!/bin/sh\nexit 3\n' > "$OUT/py/python3"
chmod +x "$OUT/py/python3"
(cd "$REPO" && env "PATH=$OUT/py:$STUBS:$PATH" "LUNAR_VAR_MD_FIND_COMMAND=$DEFAULT_FIND" bash "$SCRIPT") >/dev/null 2>&1
EXIT=$?
assert_eq "scan failure: non-zero exit" "yes" "$([ "$EXIT" -ne 0 ] && echo yes || echo no)"
assert_eq "scan failure: nothing collected" "no" "$(written .ai.instructions)"
mkdir -p "$REPO/.agents/docs"
printf 'doc\n' > "$REPO/.agents/docs/a.md"
(cd "$REPO" && env "PATH=$OUT/py:$STUBS:$PATH" bash "$DOCS_SCRIPT") >/dev/null 2>&1
EXIT=$?
assert_eq "docs scan failure: non-zero exit" "yes" "$([ "$EXIT" -ne 0 ] && echo yes || echo no)"
assert_eq "docs scan failure: nothing collected" "no" "$(written .ai.agent_docs)"

echo
echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
