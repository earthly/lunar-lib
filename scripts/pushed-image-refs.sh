#!/usr/bin/env bash
# Print every image ref `earthly --push +all` publishes for a given tag, one per
# line, sorted.
#
# Read out of the Earthfiles rather than reconstructed from directory names: the
# tag is not the plugin directory (policies/dependencies publishes
# earthly/lunar-lib:policy-dependencies-$VERSION), so a name-derived list is
# wrong for at least one plugin and silently drifts as plugins are added.
# `+lint`'s validate_earthfile_wiring.py guarantees every plugin image target is
# wired into +all, so every SAVE IMAGE --push line found here is a ref CI pushes.
#
# Used by CI to tell the Hub which images to CVE-scan, and by hand to check a
# release published everything:
#   scripts/pushed-image-refs.sh v1.15.1 | while read -r r; do docker manifest inspect "$r" >/dev/null || echo "MISSING $r"; done
set -euo pipefail

tag="${1:-}"
if [ -z "$tag" ]; then
  echo "usage: $(basename "$0") <tag>   # e.g. main, v1.15.1, a git sha" >&2
  exit 2
fi

cd "$(dirname "$0")/.."

# One awk pass over whole instructions, read as Earthly reads them: blank and
# comment lines are skipped, a line ending in an odd number of `\` continues
# onto the next, and whitespace is collapsed. Every SAVE IMAGE must be exactly
# `SAVE IMAGE --push earthly/lunar-lib:<name>-$VERSION`, or `SAVE IMAGE <name>`
# with no flags for an image that isn't pushed. Any other SAVE IMAGE, one inside
# another instruction, a carriage return mid-line, or a `\` at the end of a file
# is reported as "bad", so no image drops out of the list unnoticed. BusyBox awk
# and find (the base plugin image) both handle this.
# shellcheck disable=SC2016  # $VERSION is literal Earthfile text, not an expansion
scan=$(find . -name Earthfile -type f -exec awk '
  function flush() {
    if (buf != "") print "bad " file ":" start ": instruction continued past the end of the file"
    buf = ""; hidden = 0
  }
  FNR == 1 { flush(); file = FILENAME }
  {
    line = $0
    sub(/\r$/, "", line)
    if (line ~ /\r/) { print "bad " FILENAME ":" FNR ": carriage return inside the line"; next }
    if (line ~ /^[ \t]*(#|$)/) next
    if (buf == "") start = FNR
    else if (line ~ /^[ \t]*SAVE[ \t]*IMAGE/) hidden = FNR
    t = line
    sub(/[ \t]+$/, "", t)
    if (match(t, /\\+$/) && RLENGTH % 2) { sub(/\\[ \t]*$/, "", line); buf = buf line; next }
    s = buf line
    h = hidden
    buf = ""; hidden = 0
    gsub(/[ \t]+/, " ", s)
    sub(/^ /, "", s)
    sub(/ $/, "", s)
    if (h) print "bad " FILENAME ":" h ": SAVE IMAGE inside the instruction continued from line " start ": " s
    else if (s !~ /^SAVE ?IMAGE/) next
    else if (s ~ /^SAVE IMAGE --push earthly\/lunar-lib:[a-z0-9-]+-\$VERSION$/) print "ref " substr(s, 19)
    else if (s !~ /^SAVE IMAGE [^ -][^ ]*$/) print "bad " FILENAME ":" start ": " s
  }
  END { flush() }' {} +)

bad=$(printf '%s\n' "$scan" | sed -n 's/^bad //p')
if [ -n "$bad" ]; then
  printf "Earthfile instructions this script can't read (each SAVE IMAGE must be 'SAVE IMAGE --push earthly/lunar-lib:<name>-\$VERSION', or 'SAVE IMAGE <name>' with no flags):\n%s\n" "$bad" >&2
  exit 1
fi

refs=$(printf '%s\n' "$scan" | sed -n 's/^ref //p' | sort -u)
if [ -z "$refs" ]; then
  echo "no 'SAVE IMAGE --push earthly/lunar-lib:<name>-\$VERSION' lines in any Earthfile — has the format changed?" >&2
  exit 1
fi

echo "${refs//\$VERSION/$tag}"
