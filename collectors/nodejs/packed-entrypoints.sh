#!/bin/bash
# Shared by npm-, pnpm- and yarn-packed-entrypoints.sh, which source it after parsing
# their own command line: finds the archives a CI pack wrote, inspects each one with
# inspect-packed-entrypoints.mjs and records the results.
# Runs native on the CI runner, so it uses only bash, plus the Node.js and tar the
# package manager runs with.

PLUGIN_DIR=${PLUGIN_DIR:-.}

# Split LUNAR_CI_COMMAND, a JSON array of strings, into ARGS. Pure bash, since a
# native hook can't count on jq and a path may hold spaces.
ARGS=()
parse_command() {
    local s=$1 i c cur="" in_string=false
    for ((i = 0; i < ${#s}; i++)); do
        c=${s:i:1}
        if [[ $in_string == false ]]; then
            if [[ $c == '"' ]]; then in_string=true; fi
        elif [[ $c == '"' ]]; then
            ARGS+=("$cur")
            cur=""
            in_string=false
        elif [[ $c == "\\" ]]; then
            i=$((i + 1))
            c=${s:i:1}
            case "$c" in
                n) cur+=$'\n' ;;
                t) cur+=$'\t' ;;
                u)  # \u00XX is how JSON encoders write &, < and >
                    if [[ ${s:i+1:2} == 00 ]]; then cur+=$(printf '%b' "\\x${s:i+3:2}"); else cur+="?"; fi
                    i=$((i + 4)) ;;
                *) cur+=$c ;;
            esac
        else
            cur+=$c
        fi
    done
}

json_str() {
    local v=${1//\\/\\\\}
    v=${v//\"/\\\"}
    printf '"%s"' "${v//[$'\t\r\n']/ }"
}

# absolute_path <base directory> <path>
absolute_path() {
    if [[ $2 == /* ]]; then printf '%s' "$2"; else printf '%s/%s' "$1" "$2"; fi
}

PACK_TOOL=${PACK_TOOL:-npm}
attempt=${LUNAR_CI_PIPELINE_RUN_ATTEMPT:-1}
[[ $attempt =~ ^[0-9]+$ ]] || attempt=1
step=${LUNAR_CI_STEP_INDEX:-0}
[[ $step =~ ^[0-9]+$ ]] || step=0

# add_record <archive file name, or ""> <result as a JSON object>
# Arrays concatenate across CI runs of a commit, so a pull request's pack and a
# release's pack both stay on record. run_id, job, step and attempt let the policy
# tell a re-run from a different pack.
RECORDS=""
add_record() {
    local fields=""
    if [[ -n "$1" ]]; then fields="\"archive\": $(json_str "$1"), "; fi
    fields+="\"source\": {\"tool\": \"$PACK_TOOL\", \"integration\": \"ci\"}"
    fields+=", \"pipeline\": $(json_str "${LUNAR_CI_PIPELINE_NAME:-}"), \"run_id\": $(json_str "${LUNAR_CI_PIPELINE_RUN_ID:-}")"
    fields+=", \"attempt\": $attempt, \"job\": $(json_str "${LUNAR_CI_JOB_NAME:-}"), \"step\": $step"
    RECORDS+="${RECORDS:+, }{$fields, ${2#\{}"
}

# Every record of one pack goes out in a single write.
flush_records() {
    if [[ -n "$RECORDS" ]]; then lunar collect -j ".lang.nodejs.packed_packages" "[$RECORDS]"; fi
}

# record_error <archive file name, or ""> <message>: record the error and stop.
record_error() {
    echo "$2" >&2
    add_record "$1" "{\"error\": $(json_str "$2")}"
    flush_records
    exit 0
}

# How the pack ended, from an agent that sets LUNAR_CI_COMMAND_EXIT_CODE (Lunar
# v5.4.0 and earlier don't). PACK_EXIT_CODE stays empty when it is unset or not an
# exit status, and the fresh-directory rule is then all that catches a failed pack.
PACK_EXIT_CODE="" PACK_EXIT_SIGNAL=""
read_exit_status() {
    # Digits spelled out: in some locales [0-9] also matches other scripts' digits.
    local code=${LUNAR_CI_COMMAND_EXIT_CODE:-} signal=${LUNAR_CI_COMMAND_EXIT_SIGNAL:-}
    if [[ $code =~ ^(0|[123456789][0123456789]{0,2})$ ]] && ((code <= 255)); then
        PACK_EXIT_CODE=$code
        if [[ $signal =~ ^[123456789][0123456789]?$ ]] && ((code == 128 + signal)); then PACK_EXIT_SIGNAL=$signal; fi
    elif [[ -n $code ]]; then
        echo "LUNAR_CI_COMMAND_EXIT_CODE is not an exit status, so the pack's result is unknown: $(json_str "$code")" >&2
    fi
}

# stop_if_pack_failed: when the agent saw the pack fail, record that and stop
# without reading the directory, where an archive from an earlier pack may remain.
stop_if_pack_failed() {
    read_exit_status
    if [[ -n $PACK_EXIT_CODE && $PACK_EXIT_CODE != 0 ]]; then
        record_error "" "$PACK_TOOL pack failed (exit $PACK_EXIT_CODE${PACK_EXIT_SIGNAL:+, killed by signal $PACK_EXIT_SIGNAL})"
    fi
}

# The package manager runs on Node.js, which then usually sits next to it. The
# standalone pnpm executable brings its own and leaves none on PATH.
find_node() {
    if [[ -n "${LUNAR_CI_COMMAND_BIN_DIR:-}" && -x "$LUNAR_CI_COMMAND_BIN_DIR/node" ]]; then
        NODE_BIN="$LUNAR_CI_COMMAND_BIN_DIR/node"
    elif command -v node >/dev/null 2>&1; then
        NODE_BIN=node
    else
        record_error "" "Node.js was not found next to $PACK_TOOL or on PATH, so the archive could not be inspected. Add a Node.js setup step, such as actions/setup-node, before the pack."
    fi
}

# inspect_dir <directory as the user wrote it> <absolute directory> <one|every>
# A pack of one package must leave exactly one archive in the directory; a pack of
# several packages (workspaces, pnpm -r) leaves one per package, and each is recorded.
inspect_dir() {
    local shown=$1 dir=$2 mode=$3 archives
    shopt -s nullglob
    archives=("$dir"/*.tgz)
    shopt -u nullglob
    if ((${#archives[@]} == 0)) && [[ $PACK_EXIT_CODE == 0 ]]; then
        record_error "" "$PACK_TOOL pack succeeded but left no .tgz archive in $shown. Point pack_destination at the directory $PACK_TOOL packs into."
    fi
    if ((${#archives[@]} == 0)); then
        record_error "" "No .tgz archive in $shown after $PACK_TOOL pack. $PACK_TOOL may have failed, or it writes its archive somewhere other than pack_destination."
    fi
    if [[ $mode == one ]] && ((${#archives[@]} > 1)); then
        record_error "" "${#archives[@]} .tgz archives in $shown after $PACK_TOOL pack, so the one it just wrote can't be told apart. Pack into a new, empty directory each time."
    fi
    inspect_archives "${archives[@]}"
}

# inspect_file <path as the user wrote it> <absolute path>
# The path an --out or --filename flag names, where %s and %v stand for the package
# name and version.
inspect_file() {
    local shown=$1 path=$2 matches=() found=() match pattern
    if [[ $path != *%[sv]* ]]; then
        matches=("$path")
    else
        pattern=${path//\\/\\\\}
        pattern=${pattern//\*/\\*}
        pattern=${pattern//\?/\\?}
        pattern=${pattern//\[/\\[}
        pattern=${pattern//%s/*}
        pattern=${pattern//%v/*}
        local IFS=
        shopt -s nullglob
        # Unquoted on purpose: expand the glob. The empty IFS stops word splitting.
        # shellcheck disable=SC2206
        matches=($pattern)
        shopt -u nullglob
    fi
    for match in "${matches[@]}"; do
        if [[ -f "$match" ]]; then found+=("$match"); fi
    done
    matches=("${found[@]}")
    if ((${#matches[@]} == 0)); then
        record_error "" "No archive at $shown after $PACK_TOOL pack. $PACK_TOOL may have failed."
    fi
    if ((${#matches[@]} > 1)); then
        record_error "" "${#matches[@]} archives match $shown after $PACK_TOOL pack, so the one it just wrote can't be told apart. Pack into a new, empty directory each time."
    fi
    inspect_archives "${matches[@]}"
}

inspect_archives() {
    local archive name result
    for archive in "$@"; do
        name=${archive##*/}
        if ! result=$("$NODE_BIN" "$PLUGIN_DIR/inspect-packed-entrypoints.mjs" "$archive") || [[ $result != \{*\} ]]; then
            echo "The archive inspector failed on $name" >&2
            result="{\"error\": \"The archive inspector failed. See the collector log.\"}"
        fi
        add_record "$name" "$result"
    done
    flush_records
}
