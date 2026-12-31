#!/bin/bash
set -e
export LC_ALL=C

# Count the tests in `go test -json` output when the command exits. Runs native on
# the CI runner, so it sticks to bash, awk and basic file tools.
#
# `go test` can't be told where to save its JSON, and a hook can't see what a command
# printed. But the agent holds the command until this script returns, so its stdout is
# still open and leads to the report: a file (`> report.json`) or a pipe into
# `tee report.json`. gotestsum runs `go test -json` itself, again for every rerun, so
# its --jsonfile is read when gotestsum exits and the commands under it are skipped.

skip() {
    echo "$1, skipping test results collection" >&2
    exit 0
}

# LUNAR_CI_COMMAND is a JSON array of strings. They stay JSON-escaped, so $command can
# go back into JSON as it is.
args=()
while IFS= read -r arg; do
    arg=${arg#\"}
    args+=("${arg%\"}")
done < <(grep -oE '"([^"\\]|\\.)*"' <<< "${LUNAR_CI_COMMAND:-}")

# The hook matches `test` anywhere in the command, so check it's the subcommand.
tool=${args[0]##*/}
case $tool in
    gotestsum)
        [[ ${args[1]} == tool || ${args[1]} == help ]] && exit 0 ;;
    go)
        sub=1
        [[ ${args[1]} == -C ]] && sub=3
        [[ ${args[1]} == -C=* ]] && sub=2
        [[ ${args[sub]} == test ]] || exit 0 ;;
    *)
        exit 0 ;;
esac

command=$tool    # what ran, without the arguments it passed on to the tests
selection=""     # what says which tests ran: no -skip, and no absolute paths (output files)
json=""
jsonfile=${GOTESTSUM_JSONFILE:-}
for ((i = 1; i < ${#args[@]}; i++)); do
    arg=${args[i]}
    case $arg in
        -args | --args) break ;;
        -json | --json | -json=[1tT]* | --json=[1tT]*) json=1 ;;
        --jsonfile) jsonfile=${args[i + 1]} ;;
        --jsonfile=*) jsonfile=${arg#*=} ;;
    esac
    # A long package list is already in .lang.go.cicd; don't repeat all of it.
    if [[ ${#command} -lt 1000 ]]; then command+=" $arg"; elif [[ $command != *... ]]; then command+=" ..."; fi
    [[ $arg == ?(-)-skip* || ${args[i - 1]} == ?(-)-skip || $arg == /* || $arg == *=/* ]] || selection+=" $arg"
done

# Print the pids of the processes that have a pipe open, given as "pipe:[<inode>]".
pipe_users() {
    find -L /proc/[0-9]*/fd -maxdepth 1 -type p -inum "${1//[!0-9]/}" 2>/dev/null | cut -d/ -f3
}

# Wait until tee (pid $1) has written all it was sent to the given files. go can't write
# any more, but its last output may still be in the pipe, for longer if tee's own stdout
# is read slowly. tee has caught up when it's back waiting for input. Where the kernel
# doesn't say, take files that stopped growing for a second.
wait_for_tee() {
    local waiting size last="" same=0 i
    for ((i = 0; i < 100; i++)); do
        waiting=""
        { read -r waiting < "/proc/$1/wchan"; } 2>/dev/null || true
        case $waiting in
            *pipe_read*) return 0 ;;
            *pipe_write*) same=0 ;;
            *)
                size=$(stat -L -c %s "${@:2}" 2>/dev/null) || true
                if [[ $size == "$last" ]]; then ((same += 1)); else same=0 last=$size; fi
                [[ $same -ge 20 ]] && return 0 ;;
        esac
        sleep 0.05
    done
    return 1
}

pid=$LUNAR_CI_COMMAND_PID
report=""
if [[ $tool == gotestsum ]]; then
    [[ -n $jsonfile ]] || skip "gotestsum ran without --jsonfile"
    [[ -f $jsonfile ]] || skip "gotestsum didn't write $jsonfile"
    report=$jsonfile
else
    [[ -n $json ]] || exit 0
    if [[ -f /proc/$pid/fd/1 ]]; then
        report=/proc/$pid/fd/1
    else
        stdout=$(readlink "/proc/$pid/fd/1") || true
        for user in $([[ $stdout == pipe:* ]] && pipe_users "$stdout"); do
            { read -r name < "/proc/$user/comm"; } 2>/dev/null || continue
            [[ $name == gotestsum ]] && exit 0
            [[ $name == tee ]] || continue
            files=()
            for fd in "/proc/$user/fd/"*; do
                [[ -f $fd ]] && files+=("$fd")
            done
            [[ ${#files[@]} -gt 0 ]] || continue
            if ! wait_for_tee "$user" "${files[@]}"; then
                echo "tee is still writing the go test -json output, not recording test results" >&2
                exit 1
            fi
            # tee can have inherited other open files, so look for the one with events.
            report=${files[0]}
            for fd in "${files[@]}"; do
                if grep -q '"Action":"' "$fd"; then report=$fd; break; fi
            done
            break
        done
    fi
    [[ -n $report ]] || skip "The go test -json output wasn't saved with '> file' or '| tee file'"
fi

# When the command started, in the report's own time format: now, less how much older it is
# than a process started now. Both start times are in hundredths of a second since boot.
# Reading the clock first and rounding down can make this a little early but never late,
# which would drop this command's own events.
since=""
now=$EPOCHREALTIME
if { new=$(cat /proc/self/stat) && old=$(cat "/proc/$pid/stat"); } 2>/dev/null; then
    read -ra new <<< "${new##*) }"
    read -ra old <<< "${old##*) }"
    started=$((${now/./} / 10000 - (new[19] - old[19]) - 1))
    printf -v since '%(%Y-%m-%dT%H:%M:%S)T.%02d' $((started / 100)) $((started % 100))
    # A command that failed before running any tests leaves an earlier one's report alone.
    modified=$(stat -L -c %Y "$report") || modified=$now
    if [[ ${modified%.*} -lt $((started / 100)) ]]; then
        echo "$(readlink -f "$report") is from an earlier command, not counting it" >&2
        report=/dev/null
    fi
fi

# Older agents don't report the exit code; unset means unknown, not success.
exit_code=${LUNAR_CI_COMMAND_EXIT_CODE:-}
[[ $exit_code =~ ^[0-9]+$ ]] || exit_code=""

# Go writes an event's keys in a fixed order: Time, Action, Package, Test, then the rest.
# Split on quotes, those are fields 2, 6, 10 and 14, with their values two further on.
# "Output" can hold any text but comes last. Events about builds have no Time, and the
# package that failed to build gets its own event as well.
# shellcheck disable=SC2016  # $0 etc. belong to the awk program
count_tests='
    # A package runs again when gotestsum reruns its failed tests.
    function package_starts(p) { if (!running[p]) { running[p] = 1; open++; runs[p]++ } }
    function package_ends(p, r) { package_starts(p); running[p] = 0; open--; outcome[p, runs[p]] = r }

    # Go before 1.24 has no event for a package that did not build, only a plain line. With
    # no time on it, an earlier command in the same file could have written it, and must
    # have if this one exited 0.
    function add_unbuilt() { for (; unbuilt > 0; unbuilt--) package_ends(line[unbuilt], "fail") }

    # The regex is a string because busybox takes the backslash in [^\/] literally.
    function parent(t) { return sub("/[^/ ]*$", "", t) ? t : "" }

    BEGIN { FS = "\""; rank["skip"] = 1; rank["pass"] = 2; rank["fail"] = 3 }

    { cut = substr($0, 1, 1) == "{" && substr($0, length($0)) != "}" }
    /^FAIL\t.* \[(build|setup) failed\]$/ && exit_code != "0" {
        sub(/^FAIL\t/, ""); sub(/ .*/, "")
        line[++unbuilt] = $0
        next
    }
    cut || $6 != "Action" || $10 != "Package" { next }
    $8 == "output" && $12 == package { next }
    {
        # Several commands can write to one file. Forget what was there before this one.
        if (!mine && $4 >= since) {
            mine = 1
            if (!open) { split("", runs); split("", outcome); split("", ran); split("", result); split("", busy); split("", subtests) }
        }
        add_unbuilt()
        package = $12
        package_starts(package)
        final = $8 in rank
        if ($14 != "Test") { if (final) { package_ends(package, $8); package = "" }; next }

        test = package " " $16
        for (i = 17; test ~ /(^|[^\\])(\\\\)*\\$/; i++) test = test "\"" $i    # an escaped quote
        if ($16 ~ /^Benchmark/) next
        if ($8 == "pause") busy[test] = "paused"
        if ($8 == "cont") busy[test] = 1
        if (!final && $8 != "run") next
        if (ran[test] != runs[package]) { ran[test] = runs[package]; result[test] = "" }
        busy[test] = !final
        # The tests running around a new one are its parents. The name alone cannot tell:
        # "users/1" can be a test next to "users".
        if (!final) for (p = test; p = parent(p);) if (busy[p] == 1) subtests[p] = 1
        # -count and -cpu repeat a test within one run; it fails if any repeat fails.
        if (final && rank[$8] > rank[result[test]]) result[test] = $8
    }

    END {
        add_unbuilt()

        # A test without a result. Go before 1.20 loses a passing one if the test printed
        # an unfinished line; a panic or a timeout fails the package and leaves it out.
        for (t in busy) if (busy[t]) {
            split(t, id, " ")
            r = outcome[id[1], ran[t]]
            if (rank[r] > rank[result[t]]) result[t] = r
        }
        # A rerun can pass the parent of a failed subtest without that subtest, if its
        # name is generated.
        for (t in result) if (result[t] == "fail")
            for (p = t; p = parent(p);) if ((p in subtests) && ran[p] > ran[t] && result[p] == "pass") result[t] = "pass"

        for (t in result) if (result[t] == "fail") {
            split(t, id, " "); explained[id[1]] = 1
            for (p = t; p = parent(p);) blamed[p] = 1
        }
        # Subtests count, not the test around them, unless that failed on its own.
        for (t in result) if (!(t in subtests) || (result[t] == "fail" && !(t in blamed))) n[result[t]]++

        for (p in runs) if (outcome[p, runs[p]] == "fail" && !(p in explained)) errors++

        printf "%d %d %d %d %d\n", n["pass"], n["fail"], n["skip"], errors, (open > 0 || cut)
    }
'

if ! counts=$(awk -v since="$since" -v exit_code="$exit_code" "$count_tests" "$report"); then
    echo "Could not read the go test -json output, not recording test results" >&2
    exit 1
fi
read -r passed failed skipped package_errors incomplete <<< "$counts"
total=$((passed + failed + skipped))

echo "Read $(readlink -f "$report"): $total tests, $failed failed, $skipped skipped, $package_errors package errors, incomplete=$incomplete, exit code ${exit_code:-unknown}" >&2

all_passing=false
if ((failed + package_errors + incomplete + ${exit_code:-0} == 0)); then
    all_passing=true
    [[ $total -gt 0 ]] || skip "No tests ran"
fi

suite=unit
shopt -s nocasematch
pattern=${LUNAR_VAR_INTEGRATION_PATTERN-'integration([^s]|$)|e2e|acceptance'}
[[ -n $pattern && $selection =~ $pattern ]] && suite=integration
shopt -u nocasematch

[[ $tool == go ]] && tool="go test"
counts_json="\"total\": $total, \"passed\": $passed, \"failed\": $failed, \"skipped\": $skipped"

json_str() {
    local v=${1//\\/\\\\}
    v=${v//\"/\\\"}
    printf '"%s"' "${v//[$'\t\r\n']/ }"
}
attempt=${LUNAR_CI_PIPELINE_RUN_ATTEMPT:-1}
[[ $attempt =~ ^[0-9]+$ ]] || attempt=1
step=${LUNAR_CI_STEP_INDEX:-0}
[[ $step =~ ^[0-9]+$ ]] || step=0

# The scalars hold the last command to finish at this commit. Arrays concatenate, so
# .testing.runs keeps every command for testing.passing to check.
run="{\"pipeline\": $(json_str "${LUNAR_CI_PIPELINE_NAME:-}"), \"run_id\": $(json_str "${LUNAR_CI_PIPELINE_RUN_ID:-}"),"
run+=" \"attempt\": $attempt, \"job\": $(json_str "${LUNAR_CI_JOB_NAME:-}"), \"step\": $step,"
run+=" \"tool\": \"$tool\", \"suite\": \"$suite\", \"command\": \"$command\","
[[ -n $exit_code ]] && run+=" \"exit_code\": $exit_code,"
run+=" $counts_json, \"package_errors\": $package_errors,"
[[ $incomplete -eq 1 ]] && run+=" \"incomplete\": true,"
run+=" \"all_passing\": $all_passing}"

# .lang.go.tests.results (language-specific) and .testing.results (normalized,
# dual-write). .testing.source belongs to the test-scope sub-collector.
lunar collect -j \
    ".lang.go.tests.results" "{$counts_json, \"package_errors\": $package_errors, \"source\": {\"tool\": \"$tool\", \"integration\": \"ci\"}}" \
    ".testing.results" "{$counts_json}" \
    ".testing.all_passing" "$all_passing" \
    ".testing.runs" "[$run]"
