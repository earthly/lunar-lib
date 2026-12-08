#!/bin/bash
# semgrep.auto against throwaway git repos: real Semgrep, stubbed `lunar`.
# Each case checks exactly what auto.sh hands to `lunar collect -j .sast -`.
# The fixture files are written with literal $-expressions on purpose.
# shellcheck disable=SC2016
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
AUTO="$HERE/../auto.sh"
RULES="file://$HERE/rules/rules.yaml"
WORK=$(mktemp -d)
FAILS=0

mkdir -p "$WORK/bin"
cat > "$WORK/bin/lunar" <<'STUB'
#!/bin/bash
# `lunar collect -j .sast -` saves the payload; anything else (github-app) fails.
if [ "$1" = "collect" ]; then cat > "$LUNAR_STUB_OUT"; exit 0; fi
exit 1
STUB
chmod +x "$WORK/bin/lunar"
export PATH="$WORK/bin:$PATH"

commit() { git -C "$1" add -A && git -C "$1" -c user.email=t@example.com -c user.name=test commit -qm fixture; }

# A clean repo: TypeScript, Python and shell with nothing for the rules to flag.
clean_repo() {
    local d=$1
    mkdir -p "$d/src" "$d/scripts"
    git -C "$d" init -q
    printf 'export const add = (a: number, b: number) => a + b;\n' > "$d/src/app.ts"
    printf 'def add(a, b):\n    return a + b\n' > "$d/src/util.py"
    printf '#!/bin/bash\nset -euo pipefail\necho "deploying $1"\n' > "$d/scripts/deploy.sh"
    commit "$d"
}

# A repo that exercises every coverage gap and a suppression.
mixed_repo() {
    local d=$1
    mkdir -p "$d/src" "$d/scripts" "$d/bin" "$d/hidden" "$d/tests" "$d/docs"
    git -C "$d" init -q
    printf 'export function run(cmd: string) {\n  return eval(cmd);\n}\n' > "$d/src/app.ts"
    printf 'import subprocess\n\ndef run(x):\n    subprocess.call(x, shell=True)\n\ndef quiet(x):\n    subprocess.call(x, shell=True)  # nosemgrep\n' > "$d/src/util.py"
    printf '#!/bin/bash\nset -euo pipefail\necho "deploying $1"\n' > "$d/scripts/deploy.sh"
    # Semgrep's bash parser can't parse ${VAR:+ (...)} inside double quotes.
    printf '#!/bin/bash\nNAME="${1:-}"\necho "done${NAME:+ (for $NAME)}"\n' > "$d/scripts/notify.sh"
    printf '#!/usr/bin/env bash\nIFS=","\necho "tool $1"\n' > "$d/bin/tool"
    chmod +x "$d/bin/tool"
    printf 'import subprocess\n\ndef job(x):\n    subprocess.call(x, shell=True)\n' > "$d/hidden/job.py"
    printf 'import subprocess\n\ndef test_it(x):\n    subprocess.call(x, shell=True)\n' > "$d/tests/test_util.py"
    printf '# docs\n' > "$d/docs/README.md"
    printf 'hidden/\n' > "$d/.semgrepignore"
    commit "$d"
}

# run_case NAME DIR [VAR=value ...]: auto.sh in DIR with the given inputs.
run_case() {
    local name=$1 dir=$2; shift 2
    rm -f "$WORK/$name.json"
    (cd "$dir" && env LUNAR_STUB_OUT="$WORK/$name.json" \
        LUNAR_COMPONENT_GIT_SHA="$(git -C "$dir" rev-parse HEAD)" "$@" "$AUTO") \
        2> "$WORK/$name.err"
    echo $? > "$WORK/$name.rc"
}

# check NAME JQ-EXPR DESCRIPTION: JQ-EXPR must be true for the collected payload.
check() {
    if [ -f "$WORK/$1.json" ] && jq -e "$2" "$WORK/$1.json" > /dev/null 2>&1; then
        echo "ok    $1: $3"
    else
        echo "FAIL  $1: $3"
        FAILS=$((FAILS + 1))
        [ -f "$WORK/$1.json" ] && jq -c '.scan | del(.ruleset.rules_by_language)' "$WORK/$1.json" | head -c 1500
        echo; tail -n 3 "$WORK/$1.err"
    fi
}

check_rc0() {
    if [ "$(cat "$WORK/$1.rc")" = "0" ]; then echo "ok    $1: exits 0"
    else echo "FAIL  $1: exit $(cat "$WORK/$1.rc")"; FAILS=$((FAILS + 1)); fi
}

clean_repo "$WORK/clean"
mixed_repo "$WORK/mixed"
mkdir -p "$WORK/tests-only/tests"
git -C "$WORK/tests-only" init -q
printf 'import subprocess\n\ndef test_it(x):\n    subprocess.call(x, shell=True)\n' > "$WORK/tests-only/tests/test_util.py"
commit "$WORK/tests-only"
mkdir -p "$WORK/ignore-all/src"
git -C "$WORK/ignore-all" init -q
printf 'def add(a, b):\n    return a + b\n' > "$WORK/ignore-all/src/util.py"
printf '*\n' > "$WORK/ignore-all/.semgrepignore"
commit "$WORK/ignore-all"

echo "== turned off: an empty ruleset"
run_case not-configured "$WORK/clean" LUNAR_VAR_RULESET=""
check_rc0 not-configured
if [ ! -e "$WORK/not-configured.json" ]; then echo "ok    not-configured: writes nothing"
else echo "FAIL  not-configured: wrote a payload"; FAILS=$((FAILS + 1)); fi

echo "== default ruleset: p/default from the registry (network blocked here, so it fails)"
run_case default-ruleset "$WORK/clean" https_proxy=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
check_rc0 default-ruleset
check default-ruleset '.scan.ruleset.source == "p/default" and .scan.status == "failed" and (.scan.error | startswith("ruleset fetch failed"))' "an unset ruleset means p/default"

echo "== complete and clean"
run_case clean "$WORK/clean" LUNAR_VAR_RULESET="$RULES"
check_rc0 clean
check clean '.scan.status == "completed" and .scan.error == ""' "completed"
check clean '.scan.coverage.status == "complete" and (.scan.coverage.gaps | length) == 0' "coverage complete"
check clean '.scan.coverage.inventory.by_language == {"bash":1,"python":1,"typescript":1}' "inventory by language"
check clean '.findings.total == 0 and .summary.has_high == false' "no findings"
check clean '.scan.git_sha | test("^[0-9a-f]{40}$")' "records the scanned commit"
check clean '(.scan.ruleset.sha256 | test("^[0-9a-f]{64}$")) and .scan.ruleset.rules == 4' "records ruleset hash and rule count"
check clean '.scan.scanner.name == "semgrep" and (.scan.scanner.version | length) > 0' "records the scanner version"
check clean '.scan.limits.jobs >= 1 and .scan.limits.jobs <= 4 and .scan.limits.time_budget_sec == 1200' "records the worker cap and time budget"

echo "== partial: repo ignore hides an in-scope directory, a bash file partially parses"
run_case mixed "$WORK/mixed" LUNAR_VAR_RULESET="$RULES" LUNAR_VAR_EXCLUDE="tests"
check_rc0 mixed
check mixed '.scan.status == "completed" and .scan.coverage.status == "incomplete"' "completed, coverage incomplete"
check mixed '[.scan.coverage.gaps[] | select(.file == "hidden/job.py" and .reason == "ignored_by_repo")] | length == 1' "hidden/job.py is ignored_by_repo"
check mixed '[.scan.coverage.gaps[] | select(.file == "scripts/notify.sh" and .reason == "partial_parse" and .line == 3)] | length == 1' "notify.sh is partial_parse at line 3"
check mixed '(.scan.coverage.gaps | length) == 2' "exactly those two gaps"
check mixed '.scan.coverage.excluded == [{"pattern":"tests","files":["tests/test_util.py"]}]' "tests/ is a central exclusion, not a gap"
check mixed '.scan.coverage.inventory.by_language.bash == 3 and .scan.coverage.analyzed == 4' "extensionless bin/tool counts as bash and is analyzed"
check mixed '.scan.coverage.inventory.other == 2' "docs and .semgrepignore are out of scope"
check mixed '.scan.coverage.repo_ignore.file == ".semgrepignore" and (.scan.coverage.repo_ignore.sha256 | length) == 64' "records the repo ignore file and its hash"
check mixed '.findings == {"critical":0,"high":1,"medium":2,"low":0,"total":3}' "counts only analyzed files: 1 high, 2 medium"
check mixed '[.scan.coverage.suppressed[] | select(.file == "src/util.py" and .line == 7)] | length == 1' "the nosemgrep line is suppressed, not counted"
check mixed '[.issues[].file] | index("hidden/job.py") == null' "no finding from the ignored directory"
check mixed '[.issues[].rule, .scan.coverage.suppressed[].rule] | all(startswith("test."))' "rule IDs are the ruleset's, without Semgrep's path prefix"

echo "== accepted gaps"
run_case accepted "$WORK/mixed" LUNAR_VAR_RULESET="$RULES" LUNAR_VAR_EXCLUDE="tests" \
    LUNAR_VAR_ACCEPTED_GAPS=$'hidden/: vendored job runner\nscripts/notify.sh: bash parser limit'
check accepted '.scan.coverage.status == "complete_with_exceptions"' "complete_with_exceptions"
check accepted '[.scan.coverage.gaps[] | select(.accepted == true)] | length == 2' "both gaps stay listed, marked accepted"
check accepted '[.scan.coverage.gaps[] | select(.file == "scripts/notify.sh") | .accepted_reason] == ["bash parser limit"]' "keeps the acceptance reason"

echo "== not targeted: the ruleset has no bash rules"
run_case no-bash "$WORK/clean" LUNAR_VAR_RULESET="file://$HERE/rules/no-bash.yaml"
check no-bash '.scan.coverage.status == "incomplete"' "coverage incomplete"
check no-bash '[.scan.coverage.gaps[] | select(.file == "scripts/deploy.sh" and .reason == "not_targeted")] | length == 1' "deploy.sh is not_targeted"
check no-bash '.scan.ruleset.rules_by_language.bash == null' "rule counts show no bash rules"

echo "== built-in ignore list is off: tests/ is scanned unless excluded centrally"
run_case tests-in-scope "$WORK/tests-only" LUNAR_VAR_RULESET="$RULES"
check tests-in-scope '.scan.coverage.status == "complete" and .findings.high == 1' "tests/test_util.py is analyzed and its finding counts"
check tests-in-scope '.scan.coverage.repo_ignore == null' "no repo ignore file recorded"

echo "== failures: each writes only a failed record and exits 0"
run_case sha-mismatch "$WORK/clean" LUNAR_VAR_RULESET="$RULES" LUNAR_VAR_RULESET_SHA256="0000"
check_rc0 sha-mismatch
check sha-mismatch '.scan.status == "failed" and (.scan.error | startswith("ruleset sha256 mismatch"))' "sha256 mismatch fails the attempt"
check sha-mismatch 'has("findings") | not' "writes no findings"
check sha-mismatch '.scan | has("coverage") | not' "writes no coverage"
run_case missing-rules "$WORK/clean" LUNAR_VAR_RULESET="file://$HERE/rules/nope.yaml"
check missing-rules '.scan.status == "failed" and (.scan.error | contains("can'"'"'t be read"))' "unreadable ruleset fails the attempt"
run_case bad-url "$WORK/clean" LUNAR_VAR_RULESET="https://127.0.0.1:9/rules.yaml"
check bad-url '.scan.status == "failed" and (.scan.error | startswith("ruleset fetch failed"))' "unreachable ruleset URL fails the attempt"
run_case invalid-rules "$WORK/clean" LUNAR_VAR_RULESET="file://$HERE/rules/invalid.yaml"
check invalid-rules '.scan.status == "failed"' "invalid ruleset fails the attempt"
run_case ignore-all "$WORK/ignore-all" LUNAR_VAR_RULESET="$RULES"
check ignore-all '.scan.status == "failed" and .scan.error == "semgrep scanned 0 files"' "a repo ignore of * fails instead of looking clean"
run_case budget "$WORK/clean" LUNAR_VAR_RULESET="$RULES" LUNAR_VAR_TIME_BUDGET_SEC=1
check budget '.scan.status == "failed" and (.scan.error | startswith("time budget"))' "an exceeded time budget fails the attempt"
run_case unknown-source "$WORK/clean" LUNAR_VAR_RULESET="ftp://example.com/rules.yaml"
check unknown-source '.scan.status == "failed"' "an unsupported ruleset source fails the attempt"

echo
if [ "$FAILS" -eq 0 ]; then echo "all semgrep.auto cases passed"; else echo "$FAILS check(s) failed"; exit 1; fi
