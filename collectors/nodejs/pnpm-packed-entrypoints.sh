#!/bin/bash
set -e

# After a CI `pnpm pack`, check that each archive it wrote holds every file its
# package.json promises in main, bin and exports, and record the result. pnpm packs
# package.json with its publishConfig overrides applied, so that's what is checked.
#
# Opt-in: does nothing until the pack_destination input is set. Handles a pack of
# one package and of several (-r, --filter), which writes one archive per package
# into the same directory. A dry run is left alone.

DEST_INPUT=${LUNAR_VAR_PACK_DESTINATION:-}
if [[ -z "$DEST_INPUT" ]]; then
    exit 0
fi

# shellcheck disable=SC2034 # read by packed-entrypoints.sh
PACK_TOOL=pnpm
PLUGIN_DIR=${0%/*}
if [[ $PLUGIN_DIR == "$0" ]]; then PLUGIN_DIR=.; fi
# shellcheck source=collectors/nodejs/packed-entrypoints.sh disable=SC1091
source "$PLUGIN_DIR/packed-entrypoints.sh"
parse_command "${LUNAR_CI_COMMAND:-}"

subcommand="" flag_dest="" flag_out="" dir="" dry_run=false several=false workspace_root=false
i=1 # ARGS[0] is pnpm itself
while ((i < ${#ARGS[@]})); do
    arg=${ARGS[i]}
    next=${ARGS[i + 1]:-}
    i=$((i + 1))
    case "$arg" in
        --pack-destination=*) flag_dest=${arg#*=} ;;
        --pack-destination) flag_dest=$next; i=$((i + 1)) ;;
        --out=*) flag_out=${arg#*=} ;;
        --out) flag_out=$next; i=$((i + 1)) ;;
        --dir=*) dir=${arg#*=} ;;
        -C | --dir) dir=$next; i=$((i + 1)) ;;
        --dry-run | --dry-run=true) dry_run=true ;;
        -r | --recursive | --filter=* | --filter-prod=*) several=true ;;
        -F | --filter | --filter-prod) several=true; i=$((i + 1)) ;;
        -w | --workspace-root) workspace_root=true ;;
        --pack-gzip-level | --workspace-concurrency | --reporter | --loglevel | --registry | --store-dir | \
            --test-pattern | --changed-files-ignore-pattern) i=$((i + 1)) ;;
        -*) ;;
        *) if [[ -z $subcommand ]]; then subcommand=$arg; fi ;;
    esac
done

if [[ $subcommand != pack ]]; then
    exit 0
fi
if [[ $dry_run == true ]]; then
    echo "pnpm pack --dry-run writes no archive, skipping" >&2
    exit 0
fi

# nearest_with <directory> <file>: the directory, or its nearest parent, holding file.
nearest_with() {
    local d=$1
    while [[ ! -f "$d/$2" ]]; do
        if [[ -z $d || $d == / ]]; then
            printf '%s' "$1"
            return
        fi
        d=${d%/*}
    done
    printf '%s' "${d:-/}"
}

# pnpm resolves a relative destination against the package directory, the nearest
# one holding package.json (the workspace root with -w), or against the package's
# publishConfig.directory, which it packs instead.
find_node
base=$PWD
if [[ -n $dir ]]; then base=$(absolute_path "$PWD" "$dir"); fi
if [[ $workspace_root == true ]]; then
    base=$(nearest_with "$base" pnpm-workspace.yaml)
else
    base=$(nearest_with "$base" package.json)
fi
if [[ $several == false ]]; then
    publish_dir=$("$NODE_BIN" -e '
        try {
            const dir = (require(process.argv[1]).publishConfig || {}).directory;
            if (typeof dir === "string") process.stdout.write(dir);
        } catch (e) {}' "$base/package.json" 2>/dev/null || true)
    if [[ -n $publish_dir ]]; then base=$(absolute_path "$base" "$publish_dir"); fi
fi

if [[ -n $flag_out ]]; then
    inspect_file "$flag_out" "$(absolute_path "$base" "$flag_out")"
    exit 0
fi
dest_shown=${flag_dest:-$DEST_INPUT}
mode=one
if [[ $several == true ]]; then
    mode=every
fi
inspect_dir "$dest_shown" "$(absolute_path "$base" "$dest_shown")" "$mode"
