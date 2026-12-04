#!/bin/bash
#
# Offline test for the GitLab cataloger. Stubs curl and lunar on PATH and runs
# main.sh against canned GitLab API responses, so no GitLab or Hub is needed.
#
# Run it in the image the cataloger ships in (`earthly ./catalogers/gitlab+test`):
# main.sh runs on BusyBox there, and a GNU dev host can hide a dialect bug.
#
# Covers what GitLab does to a group scheduled for deletion: it renames the
# group <path>-deletion_scheduled-<id>, leaves the projects under it unflagged,
# and the renamed path 404s once the group is purged or restored.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/fx"

API_BASE="http://gitlab.test/api/v4"
FX="$T/fx"
ROUTES="$T/routes"
REQUESTS="$T/requests"
WRITES="$T/writes"
FAILED=0

# --- Mock curl ----------------------------------------------------------------
# Takes the flags main.sh passes (-sS -o -D -w -H). Each line of the routes file
# is "<status> <regex> <fixture>", and the first regex matching the request path
# wins. An unrouted request gets a 418, which aborts main.sh, so a missing route
# fails a test instead of passing for a 404.
cat > "$T/bin/curl" << 'EOF'
#!/bin/bash
set -euo pipefail
out="" hdr="" fmt="" url=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) out="$2"; shift 2 ;;
        -D) hdr="$2"; shift 2 ;;
        -w) fmt="$2"; shift 2 ;;
        -H) shift 2 ;;
        -*) shift ;;
        *) url="$1"; shift ;;
    esac
done
path="${url#"$MOCK_API_BASE"}"
printf '%s\n' "$path" >> "$MOCK_REQUESTS"
status=418 body=/dev/null
while read -r s re f; do
    [ -n "$re" ] || continue
    if [[ "$path" =~ $re ]]; then status="$s"; body="$MOCK_FX/$f"; break; fi
done < "$MOCK_ROUTES"
[ "$status" = 418 ] && echo "mock curl: no route for $path" >&2
[ -n "$hdr" ] && printf 'HTTP/1.1 %s\r\nX-Request-Id: mock\r\n\r\n' "$status" > "$hdr"
if [ -n "$out" ]; then cat "$body" > "$out"; else cat "$body"; fi
[ -n "$fmt" ] && printf '%s' "$status"
exit 0
EOF

# --- Mock lunar ---------------------------------------------------------------
# Records each `lunar catalog raw --json <path> -` write as "<path><TAB><json>".
cat > "$T/bin/lunar" << 'EOF'
#!/bin/bash
set -euo pipefail
if [ "$#" -eq 5 ] && [ "$1 $2 $3 $5" = "catalog raw --json -" ]; then
    printf '%s\t%s\n' "$4" "$(jq -c .)" >> "$MOCK_WRITES"
    exit 0
fi
echo "mock lunar: unhandled command: $*" >&2
exit 1
EOF
chmod +x "$T/bin/curl" "$T/bin/lunar"

# --- Fixtures -----------------------------------------------------------------

# page <fixture> <id>:<path>... writes a project listing page, newest first as
# GitLab returns it.
page() {
    local f="$FX/$1"; shift
    printf '%s\n' "$@" | jq -R -s 'split("\n") | map(select(length > 0) | split(":") | {
        id: (.[0] | tonumber), path_with_namespace: .[1], description: "", topics: [],
        archived: false, visibility: "private", default_branch: "main",
        namespace: {kind: "group", full_path: (.[1] | split("/") | .[:-1] | join("/"))},
        marked_for_deletion_on: null})' > "$f"
}

echo '[]' > "$FX/empty.json"
echo '{"message":"404 Group Not Found"}' > "$FX/not-found.json"
echo '{"message":"403 Forbidden"}' > "$FX/forbidden.json"
echo '{"id":55,"full_path":"old-deletion_scheduled-55","marked_for_deletion_on":"2026-12-20"}' > "$FX/group-55-pending.json"
echo '{"id":55,"full_path":"old","marked_for_deletion_on":null}' > "$FX/group-55-restored.json"
echo '[{"id":1,"full_path":"acme"},{"id":55,"full_path":"old-deletion_scheduled-55"}]' > "$FX/top-groups.json"
page acme.json 101:acme/api
page acme-mixed.json \
    106:acme/gone-deletion_scheduled-106 \
    105:acme/z-to-deleted-1 \
    104:acme/tools-deleted-3/cli \
    103:acme/team-deletion_scheduled-77/deep/job \
    102:acme/team-deletion_scheduled-77/svc \
    101:acme/api
page old.json 301:old-deletion_scheduled-55/p
page maintained.json \
    203:lab-deletion_scheduled-9/sub/x \
    202:lab-deletion_scheduled-9/old \
    201:lab/app

# Routes every scenario shares; later lines are tried after a scenario's own.
cat > "$FX/routes-acme" << 'EOF'
200 ^/groups/acme/projects\?.*id_before= empty.json
200 ^/groups/acme/projects\? acme.json
EOF

# routes <route>... replaces the routes file: the given lines, then the shared ones.
routes() {
    printf '%s\n' "$@" > "$ROUTES"
    cat "$FX/routes-acme" >> "$ROUTES"
}

# --- Runner and assertions ----------------------------------------------------

# run [VAR=value...] [-- main.sh args]: a clean env, so nothing leaks in from
# the caller's LUNAR_VAR_*.
run() {
    local -a envs=() args=()
    while [ $# -gt 0 ]; do
        if [ "$1" = "--" ]; then shift; args=("$@"); break; fi
        envs+=("$1"); shift
    done
    : > "$REQUESTS"; : > "$WRITES"
    set +e
    env -i PATH="$T/bin:$PATH" HOME="$T" \
        MOCK_API_BASE="$API_BASE" MOCK_FX="$FX" MOCK_ROUTES="$ROUTES" \
        MOCK_REQUESTS="$REQUESTS" MOCK_WRITES="$WRITES" \
        LUNAR_SECRET_GL_TOKEN=test-token LUNAR_VAR_GITLAB_HOST=gitlab.test \
        LUNAR_VAR_API_BASE_URL="$API_BASE" "${envs[@]}" \
        bash "$SCRIPT_DIR/main.sh" "${args[@]}" > "$T/stdout" 2> "$T/stderr"
    RC=$?
    set -e
}

pass() { echo "  ok: $1"; }
fail() {
    echo "  FAIL: $1"
    echo "    stderr tail:"; tail -5 "$T/stderr" | sed 's/^/      /'
    FAILED=$((FAILED + 1))
}

written() { awk -F '\t' -v p="$1" '$1 == p { print $2 }' "$WRITES" | jq -s -c 'add // {}'; }

expect_rc() { if [ "$RC" -eq "$1" ]; then pass "exit $1"; else fail "exit $1, got $RC"; fi; }

expect_components() {
    local got
    got=$(written .components | jq -c 'keys')
    if [ "$got" = "$1" ]; then pass "components $1"; else fail "components $1, got $got"; fi
}

expect_domains() {
    local got
    got=$(written .domains | jq -c 'keys')
    if [ "$got" = "$1" ]; then pass "domains $1"; else fail "domains $1, got $got"; fi
}

expect_no_writes() {
    if [ -s "$WRITES" ]; then fail "no catalog writes, got $(wc -l < "$WRITES")"; else pass "no catalog writes"; fi
}

# expect_line <stdout|stderr> <exact line>
expect_line() {
    if grep -qxF -- "$2" "$T/$1"; then pass "$1: $2"; else fail "$1 has the line: $2"; fi
}

# expect_text <stdout|stderr> <substring>
expect_text() {
    if grep -qF -- "$2" "$T/$1"; then pass "$1 mentions: $2"; else fail "$1 mentions: $2"; fi
}

expect_no_request() {
    if grep -qE -- "$1" "$REQUESTS"; then fail "no request matching $1"; else pass "no request matching $1"; fi
}

# --- Projects under a group scheduled for deletion ----------------------------

echo "== include_groups: projects under a renamed group are not cataloged"
routes '200 ^/groups/acme/projects\?.*id_before= empty.json' '200 ^/groups/acme/projects\? acme-mixed.json'
run LUNAR_VAR_INCLUDE_GROUPS=acme LUNAR_VAR_DOMAIN_FROM_GROUP_PATH=true
expect_rc 0
# A project renamed for deletion is matched only on its own ID, and a group
# only on the -deletion_scheduled- form, so the -deleted- names stay.
expect_components '["gitlab.test/acme/api","gitlab.test/acme/tools-deleted-3/cli","gitlab.test/acme/z-to-deleted-1"]'
expect_domains '["acme","acme.tools-deleted-3"]'
got=$(written .components | jq -c '.["gitlab.test/acme/api"]')
want='{"tags":["gitlab-visibility-private"],"meta":{"visibility":"private","archived":"false","project_id":"101","group":"acme","fork":"false","namespace_kind":"group","default_branch":"main"},"domain":"acme"}'
if [ "$got" = "$want" ]; then pass "component entry unchanged"; else fail "component entry $want, got $got"; fi

echo "== discovery: groups: a top-level group renamed for deletion contributes nothing"
routes '200 ^/groups\?top_level_only=true top-groups.json' \
    '200 ^/groups/old-deletion_scheduled-55/projects\?.*id_before= empty.json' \
    '200 ^/groups/old-deletion_scheduled-55/projects\? old.json'
run
expect_rc 0
expect_components '["gitlab.test/acme/api"]'

echo "== discovery: projects: a renamed group is neither cataloged nor counted"
routes '200 ^/projects\?min_access_level=40.*id_before= empty.json' '200 ^/projects\?min_access_level=40 maintained.json'
run LUNAR_VAR_DISCOVERY=projects LUNAR_VAR_DOMAIN_FROM_GROUP_PATH=true
expect_rc 0
expect_components '["gitlab.test/lab/app"]'
expect_domains '["lab"]'
expect_line stdout "Cataloged 1 component(s) from 1 group(s) on gitlab.test"
run LUNAR_VAR_DISCOVERY=projects -- --dry-run
expect_rc 0
expect_no_writes
expect_line stdout "  3 maintained project(s) over 1 page(s), in 1 top-level group(s) after exclusions: lab "
expect_line stdout "Top-level groups: lab"

# --- include_groups entries that 404 ------------------------------------------

LOOKUP='with_projects=false'
INCLUDE=LUNAR_VAR_INCLUDE_GROUPS=acme,old-deletion_scheduled-55
RENAMED_404='404 ^/groups/old-deletion_scheduled-55/projects\? not-found.json'

echo "== renamed entry 404s and its ID 404s: purged, skipped with a warning"
routes "$RENAMED_404" '404 ^/groups/55\? not-found.json'
run "$INCLUDE"
expect_rc 0
expect_components '["gitlab.test/acme/api"]'
expect_text stderr "Warning: skipping include_groups entry old-deletion_scheduled-55: group 55 no longer exists."
expect_line stdout "Cataloged 1 component(s) from 1 group(s) on gitlab.test"

echo "== renamed entry 404s, ID still scheduled for deletion: skipped with a warning"
routes "$RENAMED_404" '200 ^/groups/55\? group-55-pending.json'
run "$INCLUDE"
expect_rc 0
expect_components '["gitlab.test/acme/api"]'
expect_text stderr "Warning: skipping include_groups entry old-deletion_scheduled-55: group 55 (old-deletion_scheduled-55) is scheduled for deletion on 2026-12-20."

echo "== renamed entry 404s, ID no longer scheduled: restored, so the run fails"
routes "$RENAMED_404" '200 ^/groups/55\? group-55-restored.json'
run "$INCLUDE"
expect_rc 1
expect_no_writes
expect_text stderr "is not scheduled for deletion and is now at old, so it was probably restored."

echo "== renamed entry 404s, ID lookup refused: ambiguous, so the run fails"
routes "$RENAMED_404" '403 ^/groups/55\? forbidden.json'
run "$INCLUDE"
expect_rc 1
expect_no_writes
expect_text stderr "Error: HTTP 403 on /groups/55?with_projects=false"

echo "== renamed entry purged mid-walk: the pages already read are dropped too"
routes '404 ^/groups/old-deletion_scheduled-55/projects\?.*id_before=301 not-found.json' \
    '200 ^/groups/old-deletion_scheduled-55/projects\? old.json' \
    '404 ^/groups/55\? not-found.json'
run "$INCLUDE"
expect_rc 0
expect_components '["gitlab.test/acme/api"]'
expect_line stdout "Total projects fetched: 1"

echo "== entry without the rename 404s: a typo, transfer or lost access, so the run fails"
# Even a lookup that would 404 must not be made.
routes '404 ^/groups/typo/projects\? not-found.json' '404 ^/groups/typo\? not-found.json'
run LUNAR_VAR_INCLUDE_GROUPS=acme,typo
expect_rc 1
expect_no_writes
expect_text stderr "Error: HTTP 404 on /groups/typo/projects"
expect_no_request "$LOOKUP"

echo "== discovered group 404s: only include_groups entries are confirmed, so the run fails"
routes '200 ^/groups\?top_level_only=true top-groups.json' "$RENAMED_404"
run
expect_rc 1
expect_no_writes
expect_no_request "$LOOKUP"

echo ""
if [ "$FAILED" -gt 0 ]; then
    echo "$FAILED assertion(s) failed"
    exit 1
fi
echo "All assertions passed"
