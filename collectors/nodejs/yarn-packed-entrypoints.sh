#!/bin/bash
set -e

# After a CI `yarn pack` (Yarn 1 or Yarn 2+), check that the archive it wrote holds
# every file its package.json promises in main, bin and exports, and record the
# result. Yarn 2+ packs package.json with its publishConfig overrides applied, so
# that's what is checked.
#
# Opt-in: does nothing until the pack_destination input is set. Handles a pack of
# the workspace Yarn runs in. A dry run, `yarn workspace <name> pack` and
# `yarn workspaces foreach pack` are left alone.

DEST_INPUT=${LUNAR_VAR_PACK_DESTINATION:-}
if [[ -z "$DEST_INPUT" ]]; then
    exit 0
fi

# shellcheck disable=SC2034 # read by packed-entrypoints.sh
PACK_TOOL=yarn
PLUGIN_DIR=${0%/*}
if [[ $PLUGIN_DIR == "$0" ]]; then PLUGIN_DIR=.; fi
# shellcheck source=collectors/nodejs/packed-entrypoints.sh disable=SC1091
source "$PLUGIN_DIR/packed-entrypoints.sh"
parse_command "${LUNAR_CI_COMMAND:-}"

subcommand="" flag_out="" flag_file="" cwd_flag="" dry_run=false
i=1 # ARGS[0] is yarn itself
while ((i < ${#ARGS[@]})); do
    arg=${ARGS[i]}
    next=${ARGS[i + 1]:-}
    i=$((i + 1))
    case "$arg" in
        --out=*) flag_out=${arg#*=} ;;
        -o | --out) flag_out=$next; i=$((i + 1)) ;;
        --filename=*) flag_file=${arg#*=} ;;
        -f | --filename) flag_file=$next; i=$((i + 1)) ;;
        --cwd=*) cwd_flag=${arg#*=} ;;
        --cwd) cwd_flag=$next; i=$((i + 1)) ;;
        -n | --dry-run) dry_run=true ;;
        --use-yarnrc | --cache-folder | --modules-folder | --global-folder | --link-folder | \
            --preferred-cache-folder | --mutex | --network-concurrency | --network-timeout | --registry) i=$((i + 1)) ;;
        -*) ;;
        *) if [[ -z $subcommand ]]; then subcommand=$arg; fi ;;
    esac
done

case "$subcommand" in
    pack) ;;
    workspace | workspaces)
        echo "yarn $subcommand runs pack in other workspaces, which yarn-packed-entrypoints doesn't follow yet, skipping" >&2
        exit 0 ;;
    *) exit 0 ;;
esac
if [[ $dry_run == true ]]; then
    echo "yarn pack --dry-run writes no archive, skipping" >&2
    exit 0
fi

# Yarn 2+ resolves --out against --cwd when it's given; Yarn 1 resolves --filename
# against the directory it was started in either way.
run_dir=$PWD
if [[ -n $cwd_flag ]]; then run_dir=$(absolute_path "$PWD" "$cwd_flag"); fi
find_node
if [[ -n $flag_out ]]; then
    inspect_file "$flag_out" "$(absolute_path "$run_dir" "$flag_out")"
elif [[ -n $flag_file ]]; then
    inspect_file "$flag_file" "$(absolute_path "$PWD" "$flag_file")"
else
    inspect_dir "$DEST_INPUT" "$(absolute_path "$run_dir" "$DEST_INPUT")" one
fi
