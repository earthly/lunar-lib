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
# `lunar collect -j .sast -` saves the payload; `lunar github-app get-token`
# logs its arguments and prints a fake token.
if [ "$1" = "collect" ]; then cat > "$LUNAR_STUB_OUT"; exit 0; fi
if [ "$1" = "github-app" ]; then echo "$*" >> "$LUNAR_STUB_OUT.app"; echo fake-token; exit 0; fi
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

# Files only text rules reach: no C++ rules, an extension Semgrep doesn't map to
# TypeScript, a Dockerfile name it doesn't target, plus a tracked symlink.
mkdir -p "$WORK/untargeted/src" "$WORK/untargeted/web" "$WORK/untargeted/bin"
git -C "$WORK/untargeted" init -q
printf 'export const x = 1; // TODO\n' > "$WORK/untargeted/src/app.ts"
printf '// TODO\nint main() { return 0; }\n' > "$WORK/untargeted/src/main.cpp"
printf 'export function run(c: string) { return eval(c); } // TODO\n' > "$WORK/untargeted/web/server.mts"
printf 'FROM alpine\nUSER root\n# TODO\n' > "$WORK/untargeted/Dockerfile.prod"
ln -s ../src/app.ts "$WORK/untargeted/bin/app.ts"
ln -s /etc/hostname "$WORK/untargeted/bin/outside.sh"
commit "$WORK/untargeted"

# An untracked .semgrepignore, like one a local run left behind.
mkdir -p "$WORK/leftover"
git -C "$WORK/leftover" init -q
printf 'def add(a, b):\n    return a + b\n' > "$WORK/leftover/util.py"
commit "$WORK/leftover"
: > "$WORK/leftover/.semgrepignore"

# A semgrep that logs each call and runs the real one.
mkdir -p "$WORK/spybin"
printf '#!/bin/bash\necho "$*" >> "%s"\nexec %s "$@"\n' "$WORK/semgrep-calls.log" "$(command -v semgrep)" > "$WORK/spybin/semgrep"
chmod +x "$WORK/spybin/semgrep"

# Semgrep's own nosemgrep cases, checked against Semgrep itself below.
mkdir -p "$WORK/nosem"
git -C "$WORK/nosem" init -q
cat > "$WORK/nosem/a.py" <<'PY'
import subprocess
def f(x):
    subprocess.call(x, shell=True)  # nosemgrep
    subprocess.call(x, shell=True)  # nosemgrep: some.other.rule-id
    subprocess.call(x, shell=True)  # nosemgrep: test.python.subprocess-shell-true
    subprocess.call(x, shell=True)  # nosemgrep: subprocess-shell-true
    subprocess.call(x, shell=True)  # NOSEM
    subprocess.call(x + "nosemantics", shell=True)
    # nosemgrep
    subprocess.call(x, shell=True)
    y = 1  # nosemgrep
    subprocess.call(x, shell=True)
    subprocess.call(x, shell=True)  # nosemgrep:test.python.subprocess-shell-true,other
PY
commit "$WORK/nosem"

# A tracked file whose name isn't UTF-8.
mkdir -p "$WORK/latin1/src"
git -C "$WORK/latin1" init -q
printf 'def add(a, b):\n    return a + b\n' > "$WORK/latin1/src/$(printf 'caf\xe9.py')"
printf 'def ok():\n    return 1\n' > "$WORK/latin1/src/ok.py"
commit "$WORK/latin1"

# A semgrep that writes JSON of the wrong shape, to hit an unexpected exception.
mkdir -p "$WORK/fakebin"
cat > "$WORK/fakebin/semgrep" <<'FAKE'
#!/bin/bash
if [ "$1" = "--version" ]; then echo 1.188.0; exit 0; fi
while [ $# -gt 0 ]; do [ "$1" = "--json-output" ] && out=$2; shift; done
echo '{"paths": "oops", "results": [], "errors": []}' > "$out"
FAKE
chmod +x "$WORK/fakebin/semgrep"

echo "== an existing import with no ruleset: the run fails visibly, with no scan, fetch or record"
MANIFEST="$HERE/../lunar-collector.yml"
if [ -f "$MANIFEST" ] && [ "$(yq -o=json '.inputs.ruleset.default' "$MANIFEST")" = '""' ]; then
    echo "ok    manifest: ruleset defaults to an empty string"
else echo "FAIL  manifest: ruleset default is $(yq -o=json '.inputs.ruleset.default' "$MANIFEST" 2>&1)"; FAILS=$((FAILS + 1)); fi
# "unset": no input at all (collector dev, older hubs); "empty": the hub applying the manifest default.
for variant in unset empty; do
    name="existing-$variant"
    rm -f "$WORK/semgrep-calls.log" "$WORK/net-$name.log"
    if [ "$variant" = unset ]; then
        run_case "$name" "$WORK/clean" PATH="$WORK/spybin:$PATH" PYTHONPATH="$HERE/netguard" NETGUARD_LOG="$WORK/net-$name.log"
    else
        run_case "$name" "$WORK/clean" LUNAR_VAR_RULESET="" PATH="$WORK/spybin:$PATH" PYTHONPATH="$HERE/netguard" NETGUARD_LOG="$WORK/net-$name.log"
    fi
    if [ "$(cat "$WORK/$name.rc")" = "1" ] && grep -q "no ruleset configured" "$WORK/$name.err"; then
        echo "ok    $name: exits 1 and says to set ruleset"
    else echo "FAIL  $name: exit $(cat "$WORK/$name.rc"), stderr: $(tail -1 "$WORK/$name.err")"; FAILS=$((FAILS + 1)); fi
    if [ ! -e "$WORK/$name.json" ] && [ ! -e "$WORK/$name.json.app" ]; then echo "ok    $name: no record and no lunar call"
    else echo "FAIL  $name: called lunar"; FAILS=$((FAILS + 1)); fi
    if [ ! -s "$WORK/semgrep-calls.log" ]; then echo "ok    $name: semgrep never ran"
    else echo "FAIL  $name: semgrep ran: $(head -1 "$WORK/semgrep-calls.log")"; FAILS=$((FAILS + 1)); fi
    if [ ! -s "$WORK/net-$name.log" ]; then echo "ok    $name: no network connection"
    else echo "FAIL  $name: connected: $(head -1 "$WORK/net-$name.log")"; FAILS=$((FAILS + 1)); fi
done

echo "== controls for those checks: a configured ruleset does run semgrep and fetch"
rm -f "$WORK/semgrep-calls.log"
run_case spy-control "$WORK/clean" LUNAR_VAR_RULESET="$RULES" PATH="$WORK/spybin:$PATH"
if [ -s "$WORK/semgrep-calls.log" ]; then echo "ok    spy-control: the semgrep spy records a configured scan"
else echo "FAIL  spy-control: the spy saw nothing"; FAILS=$((FAILS + 1)); fi
run_case registry "$WORK/clean" LUNAR_VAR_RULESET=p/default PYTHONPATH="$HERE/netguard" NETGUARD_LOG="$WORK/net-registry.log" \
    https_proxy=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
check registry '.scan.ruleset.source == "p/default" and .scan.status == "failed" and (.scan.error | startswith("ruleset fetch failed"))' "a registry ruleset is fetched when named (offline here, so recorded as failed)"
if [ -s "$WORK/net-registry.log" ]; then echo "ok    registry: the network guard records the fetch attempt"
else echo "FAIL  registry: the network guard saw nothing"; FAILS=$((FAILS + 1)); fi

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

# Semgrep opens ~/.semgrep/settings.yml on every start and exits 2 when it can't, as
# when a non-root pod meets the root-owned one an image build left. A directory in
# its place reproduces that even as root.
mkdir -p "$WORK/badhome/.semgrep/settings.yml"
run_case unreadable-settings "$WORK/clean" LUNAR_VAR_RULESET="$RULES" HOME="$WORK/badhome"
check unreadable-settings '.scan.status == "completed" and .scan.scanner.version != "unknown"' "completes when ~/.semgrep/settings.yml can't be opened"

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

echo "== coverage counts language rules only (text rules reach every file)"
run_case untargeted "$WORK/untargeted" LUNAR_VAR_RULESET="file://$HERE/rules/with-text-rules.yaml"
check untargeted '.scan.coverage.status == "incomplete"' "coverage incomplete"
check untargeted '[.scan.coverage.gaps[] | select(.reason == "not_targeted") | .file] | sort == ["Dockerfile.prod","src/main.cpp","web/server.mts"]' "C++, .mts and Dockerfile.prod are not_targeted"
check untargeted '.scan.coverage.analyzed == 1 and .scan.coverage.inventory.in_scope == 4' "only src/app.ts counts as analyzed"
check untargeted '[.issues[] | select(.rule == "test.generic.todo-marker") | .file] | sort == ["Dockerfile.prod","src/app.ts","src/main.cpp","web/server.mts"]' "text-rule findings still count, on every file"
check untargeted '.scan.coverage.symlinks == [{"link":"bin/app.ts","target":"src/app.ts","target_tracked":true},{"link":"bin/outside.sh","target":"/etc/hostname","target_tracked":false}]' "symlinks are listed with their targets"
check untargeted '([.scan.coverage.gaps[].file] | (index("bin/app.ts") == null and index("bin/outside.sh") == null and index("src/app.ts") == null))' "a link to an analyzed tracked target is not a gap, and neither is its target"

echo "== a generic-only ruleset never counts as language coverage"
run_case generic-only "$WORK/untargeted" LUNAR_VAR_RULESET="file://$HERE/rules/generic-only.yaml"
check generic-only '.scan.status == "completed" and .scan.coverage.status == "incomplete" and .scan.coverage.analyzed == 0' "completed, 0 files analyzed, coverage incomplete"
check generic-only '[.scan.coverage.gaps[] | select(.reason == "not_targeted") | .file] | sort == ["Dockerfile.prod","src/app.ts","src/main.cpp","web/server.mts"]' "every in-scope file is not_targeted"
check generic-only '.findings.low == 4' "its TODO findings still count"

echo "== nosemgrep matches Semgrep's own suppression"
run_case nosem "$WORK/nosem" LUNAR_VAR_RULESET="$RULES"
native=$(cd "$WORK/nosem" && semgrep scan --config "$HERE/rules/rules.yaml" --json --metrics=off --disable-version-check --quiet . 2>/dev/null | jq -c '[.results[].start.line] | sort')
check nosem "([.issues[].line] | sort) == $native and $native == [4,8,12]" "counted lines equal Semgrep's own report ($native)"
check nosem '([.scan.coverage.suppressed[].line] | sort) == [3,5,6,7,10,13]' "the rest are listed as suppressed"

echo "== a non-UTF-8 file name"
run_case latin1 "$WORK/latin1" LUNAR_VAR_RULESET="$RULES"
check_rc0 latin1
check latin1 '.scan.status == "completed" and .scan.coverage.inventory.in_scope == 2' "completes with both files in scope"

echo "== the scratch .semgrepignore doesn't outlive the run"
if [ ! -e "$WORK/clean/.semgrepignore" ]; then echo "ok    clean: no .semgrepignore left behind"
else echo "FAIL  clean: left a .semgrepignore behind"; FAILS=$((FAILS + 1)); fi

echo "== an untracked .semgrepignore is recorded as untracked, and left alone"
run_case leftover "$WORK/leftover" LUNAR_VAR_RULESET="$RULES"
check leftover '.scan.coverage.repo_ignore.tracked == false' "repo_ignore says tracked: false"
if [ -e "$WORK/leftover/.semgrepignore" ]; then echo "ok    leftover: the existing file is not deleted"
else echo "FAIL  leftover: deleted a file it didn't create"; FAILS=$((FAILS + 1)); fi

echo "== a GitHub App token is scoped to the ruleset's repo"
run_case app-token "$WORK/clean" LUNAR_VAR_RULESET="github://acme/security-rules/semgrep/rules.yaml@0123abc" \
    LUNAR_VAR_GITHUB_APP=lunar-lib https_proxy=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
check app-token '.scan.status == "failed"' "the fetch fails offline, as recorded"
if grep -q -- "--owner acme --repo security-rules" "$WORK/app-token.json.app" 2>/dev/null; then echo "ok    app-token: minted with --owner acme --repo security-rules"
else echo "FAIL  app-token: get-token args were: $(cat "$WORK/app-token.json.app" 2>/dev/null)"; FAILS=$((FAILS + 1)); fi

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
run_case unexpected "$WORK/clean" LUNAR_VAR_RULESET="$RULES" PATH="$WORK/fakebin:$PATH"
check_rc0 unexpected
check unexpected '.scan.status == "failed" and (.scan.error | startswith("AttributeError"))' "an unexpected exception still records a failed attempt"
run_case unknown-source "$WORK/clean" LUNAR_VAR_RULESET="ftp://example.com/rules.yaml"
check unknown-source '.scan.status == "failed"' "an unsupported ruleset source fails the attempt"

echo
if [ "$FAILS" -eq 0 ]; then echo "all semgrep.auto cases passed"; else echo "$FAILS check(s) failed"; exit 1; fi
