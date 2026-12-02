#!/bin/bash
set -e

# After a CI `npm pack`, check that the archive it wrote holds every file its own
# package.json promises in main, bin and exports, and record the result.
# Runs native on the CI runner: bash, plus the Node.js and tar that npm itself needs.
#
# Opt-in: does nothing until the npm_pack_destination input is set.
# Handles `npm pack` of one local package. A dry run, a registry spec such as
# `npm pack lodash@4` and a workspace pack are left alone.
#
# The hook can't see npm's exit status, so a failed pack next to an older archive
# would be read as that older archive. Pack into a new, empty directory each time:
# a failed pack then leaves no archive, which is recorded as an error.

DEST_INPUT=${LUNAR_VAR_NPM_PACK_DESTINATION:-}
if [[ -z "$DEST_INPUT" ]]; then
    exit 0
fi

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
parse_command "${LUNAR_CI_COMMAND:-}"

# npm reads its command line with nopt: a flag it doesn't know to be boolean takes
# the next argument as its value.
subcommand="" flag_dest="" dry_run=false workspaces=false
specs=()
i=1 # ARGS[0] is npm itself
while ((i < ${#ARGS[@]})); do
    arg=${ARGS[i]}
    next=${ARGS[i + 1]:-}
    i=$((i + 1))
    case "$arg" in
        --pack-destination=*) flag_dest=${arg#*=} ;;
        --pack-destination) flag_dest=$next; i=$((i + 1)) ;;
        --dry-run | --dry-run=true) dry_run=true ;;
        --workspaces | --workspaces=true | -ws | --workspace=*) workspaces=true ;;
        --workspace | -w) workspaces=true; i=$((i + 1)) ;;
        --json | --ignore-scripts | --foreground-scripts | --include-workspace-root) ;;
        --silent | --quiet | --verbose | --no-* | --*=*) ;;
        --* | -C | -c | -m) if [[ -n $next && $next != -* ]]; then i=$((i + 1)); fi ;;
        -*) ;;
        *) if [[ -z $subcommand ]]; then subcommand=$arg; else specs+=("$arg"); fi ;;
    esac
done

if [[ $subcommand != pack ]]; then
    exit 0
fi
if [[ $dry_run == true ]]; then
    echo "npm pack --dry-run writes no archive, skipping" >&2
    exit 0
fi
if [[ $workspaces == true || ${#specs[@]} -gt 1 ]]; then
    echo "This npm pack writes several archives, which npm-packed-entrypoints doesn't inspect yet, skipping" >&2
    exit 0
fi
# A path packs this repository's code. Anything else names a published package or
# an existing archive.
case "${specs[0]:-.}" in
    *.tgz | *.tar.gz | *.tar) local_package=false ;;
    . | .. | ./* | ../* | /* | file:*) local_package=true ;;
    *) local_package=false ;;
esac
if [[ $local_package == false ]]; then
    echo "npm pack ${specs[0]} doesn't pack a local package directory, skipping" >&2
    exit 0
fi

json_str() {
    local v=${1//\\/\\\\}
    v=${v//\"/\\\"}
    printf '"%s"' "${v//[$'\t\r\n']/ }"
}
attempt=${LUNAR_CI_PIPELINE_RUN_ATTEMPT:-1}
[[ $attempt =~ ^[0-9]+$ ]] || attempt=1
step=${LUNAR_CI_STEP_INDEX:-0}
[[ $step =~ ^[0-9]+$ ]] || step=0

# record <archive file name, or ""> <result as a JSON object>
# Arrays concatenate across CI runs of a commit, so a pull request's pack and a
# release's pack both stay on record. run_id, job, step and attempt let the policy
# tell a re-run from a different pack.
record() {
    local fields=""
    if [[ -n "$1" ]]; then fields="\"archive\": $(json_str "$1"), "; fi
    fields+="\"source\": {\"tool\": \"npm\", \"integration\": \"ci\"}"
    fields+=", \"pipeline\": $(json_str "${LUNAR_CI_PIPELINE_NAME:-}"), \"run_id\": $(json_str "${LUNAR_CI_PIPELINE_RUN_ID:-}")"
    fields+=", \"attempt\": $attempt, \"job\": $(json_str "${LUNAR_CI_JOB_NAME:-}"), \"step\": $step"
    lunar collect -j ".lang.nodejs.packed_packages" "[{$fields, ${2#\{}]"
}
record_error() {
    echo "$2" >&2
    record "$1" "{\"error\": $(json_str "$2")}"
    exit 0
}

dest_shown=${flag_dest:-$DEST_INPUT}
dest=$dest_shown
if [[ $dest != /* ]]; then
    dest="$PWD/$dest"
fi

shopt -s nullglob
archives=("$dest"/*.tgz)
if ((${#archives[@]} > 1)) && [[ -n "${LUNAR_CI_OUTPUT:-}" ]]; then
    # npm prints the archive's name on a line of its own, or as "filename" with --json.
    output=$'\n'${LUNAR_CI_OUTPUT//$'\r'/}$'\n'
    named=()
    for candidate in "${archives[@]}"; do
        name=${candidate##*/}
        if [[ $output == *$'\n'"$name"$'\n'* || $output == *"\"$name\""* ]]; then
            named+=("$candidate")
        fi
    done
    if ((${#named[@]} == 1)); then
        archives=("${named[0]}")
    fi
fi
if ((${#archives[@]} == 0)); then
    record_error "" "No .tgz archive in $dest_shown after npm pack. npm may have failed, or it writes its archive somewhere other than npm_pack_destination."
fi
if ((${#archives[@]} > 1)); then
    record_error "" "${#archives[@]} .tgz archives in $dest_shown after npm pack, so the one it just wrote can't be told apart. Pack into a new, empty directory each time."
fi
archive=${archives[0]}
archive_name=${archive##*/}

# npm is a Node.js program, so the Node.js that ran it sits next to it.
NODE_BIN=node
if [[ -n "${LUNAR_CI_COMMAND_BIN_DIR:-}" && -x "$LUNAR_CI_COMMAND_BIN_DIR/node" ]]; then
    NODE_BIN="$LUNAR_CI_COMMAND_BIN_DIR/node"
fi
if ! command -v "$NODE_BIN" >/dev/null 2>&1; then
    record_error "$archive_name" "Node.js was not found next to npm or on PATH, so the archive could not be inspected."
fi

if ! result=$("$NODE_BIN" "$(dirname "$0")/inspect-packed-entrypoints.mjs" "$archive") || [[ $result != \{*\} ]]; then
    record_error "$archive_name" "The archive inspector failed. See the collector log."
fi
record "$archive_name" "$result"
