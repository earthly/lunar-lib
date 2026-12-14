#!/bin/bash
set -e

# After a CI `npm pack`, check that each archive it wrote holds every file its own
# package.json promises in main, bin and exports, and record the result.
# Runs native on the CI runner: bash, plus the Node.js and tar that npm itself needs.
#
# Opt-in: does nothing until the pack_destination input is set.
# Handles `npm pack` of one local package, and of workspaces (--workspaces, -w),
# which write one archive per package into the same directory. A dry run, a
# registry spec such as `npm pack lodash@4` and a pack of several specs are left alone.
#
# A pack the agent saw fail (LUNAR_CI_COMMAND_EXIT_CODE) is recorded as failed, and
# no archive is read. Older agents don't report the exit status, so a failed pack
# next to an older archive would be read as that older archive. Pack into a new,
# empty directory each time: a failed pack then leaves no archive, which is
# recorded as an error.

DEST_INPUT=${LUNAR_VAR_PACK_DESTINATION:-}
if [[ -z "$DEST_INPUT" ]]; then
    exit 0
fi

# shellcheck disable=SC2034 # read by packed-entrypoints.sh
PACK_TOOL=npm
PLUGIN_DIR=${0%/*}
if [[ $PLUGIN_DIR == "$0" ]]; then PLUGIN_DIR=.; fi
# shellcheck source=collectors/nodejs/packed-entrypoints.sh disable=SC1091
source "$PLUGIN_DIR/packed-entrypoints.sh"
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
if ((${#specs[@]} > 1)); then
    echo "This npm pack names several packages, which npm-packed-entrypoints doesn't inspect yet, skipping" >&2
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

dest_shown=${flag_dest:-$DEST_INPUT}
mode=one
if [[ $workspaces == true ]]; then
    mode=every
fi
stop_if_pack_failed
find_node
inspect_dir "$dest_shown" "$(absolute_path "$PWD" "$dest_shown")" "$mode"
