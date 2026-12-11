#!/bin/bash
#
# Local offline test for the backstage-catalog-info-monorepo cataloger.
#
# Exercises the `discover` (cron) entrypoint against a fake repository. `curl`
# is mocked to stand in for the three GitHub API calls the cataloger makes:
#   - GET /repos/<slug>                    -> {"default_branch": "main"}
#   - GET /repos/<slug>/git/trees/<ref>    -> a tree built from the fake repo dir
#   - GET /repos/<slug>/contents/<path>    -> the file at that path in the dir
# `lunar catalog raw` is mocked to capture writes to per-path .out files.
# A repo with its own directory under MOCK_REPOS_ROOT/<owner>/<repo> is served
# from there; every other repo is served from MOCK_REPO_DIR. Each request's URL
# and Authorization header go to curl.log; MOCK_FAIL_REPOS / MOCK_FAIL_ORGS
# (comma-separated) answer 404 for those repos / orgs.
#
# Each scenario lays out catalog-info files at chosen paths in a fresh fake
# repo, runs main.sh, and asserts the created components / domains. Any failure
# is logged and the script exits non-zero at the end.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TEST_DIR=$(mktemp -d)
FIXTURES_DIR="$SCRIPT_DIR/test/fixtures"
REPO_DIR="$TEST_DIR/repo"

trap 'rm -rf "$TEST_DIR"' EXIT

echo "Test directory: $TEST_DIR"
echo ""

# --- Mock curl ------------------------------------------------------------
cat > "$TEST_DIR/curl" << 'EOF'
#!/bin/bash
set -euo pipefail
REPO_DIR_ENV="${MOCK_REPO_DIR:?MOCK_REPO_DIR must be set}"
OUT=""
URL=""
AUTH=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) OUT="$2"; shift 2 ;;
        -H) case "$2" in Authorization:*) AUTH="$2" ;; esac; shift 2 ;;
        -w) shift 2 ;;
        -sS|-s|-S|-L|-sSL) shift ;;
        http*|https*) URL="$1"; shift ;;
        *) shift ;;
    esac
done
[ -z "$OUT" ] && { echo "mock curl: -o required" >&2; exit 1; }
printf '%s\t%s\n' "$URL" "$AUTH" >> "$MOCK_LUNAR_TEST_DIR/curl.log"
not_found() { printf '{"message":"Not Found"}' > "$OUT"; printf '404'; exit 0; }
if [[ "$URL" == *"/orgs/"* ]]; then
    org="${URL#*/orgs/}"; org="${org%%/*}"
    [[ ",${MOCK_FAIL_ORGS:-}," == *",$org,"* ]] && not_found
elif [[ "$URL" == *"/repos/"* ]]; then
    rest="${URL#*/repos/}"; slug="${rest%%/*}/"; rest="${rest#*/}"; slug="$slug${rest%%[/?]*}"
    [[ ",${MOCK_FAIL_REPOS:-}," == *",$slug,"* ]] && not_found
fi
# repo_dir — the fake checkout for the <owner>/<repo> in $URL.
repo_dir() {
    local rest="${URL#*/repos/}" owner repo
    owner="${rest%%/*}"; rest="${rest#*/}"; repo="${rest%%/*}"; repo="${repo%%\?*}"
    if [ -n "${MOCK_REPOS_ROOT:-}" ] && [ -d "$MOCK_REPOS_ROOT/$owner/$repo" ]; then
        echo "$MOCK_REPOS_ROOT/$owner/$repo"
    else
        echo "$REPO_DIR_ENV"
    fi
}
case "$URL" in
    *"/orgs/"*"/repos"*)
        # Org discovery: emit the fake repo list (with topics) on page 1, an
        # empty page afterwards so pagination terminates. MOCK_ORG_REPOS is a
        # JSON array of {full_name, archived, topics}.
        case "$URL" in
            *"page=1&"*) printf '%s' "${MOCK_ORG_REPOS:-[]}" > "$OUT"; printf '200' ;;
            *)           printf '[]' > "$OUT"; printf '200' ;;
        esac
        ;;
    *"/git/trees/"*)
        # Sorted, like the Trees API (git tree order), so "last read" is stable.
        ( cd "$(repo_dir)" && find . -type f | sed 's|^\./||' | LC_ALL=C sort ) \
            | jq -R -s 'split("\n") | map(select(length > 0))
                        | {tree: map({path: ., type: "blob"}), truncated: false}' > "$OUT"
        printf '200'
        ;;
    *"/contents/"*)
        p="${URL#*/contents/}"; p="${p%%\?*}"; d="$(repo_dir)"
        if [ -f "$d/$p" ]; then
            cat "$d/$p" > "$OUT"; printf '200'
        else
            printf '{"message":"Not Found"}' > "$OUT"; printf '404'
        fi
        ;;
    *"/repos/"*)
        printf '{"default_branch":"main"}' > "$OUT"; printf '200'
        ;;
    *)
        printf '{"message":"unhandled"}' > "$OUT"; printf '404'
        ;;
esac
exit 0
EOF
chmod +x "$TEST_DIR/curl"

# --- Mock lunar -----------------------------------------------------------
cat > "$TEST_DIR/lunar" << 'EOF'
#!/bin/bash
set -euo pipefail
TEST_DIR_ENV="${MOCK_LUNAR_TEST_DIR:?MOCK_LUNAR_TEST_DIR must be set}"
# Simulate a hard hub write failure (e.g. transient blip) when asked.
[ "${MOCK_LUNAR_FAIL:-}" = "1" ] && exit 1
if [ "${1:-}" = "catalog" ] && [ "${2:-}" = "raw" ] && [ "${3:-}" = "--json" ]; then
    case "${4:-}" in
        .components) cat >> "$TEST_DIR_ENV/components.out"; echo "" >> "$TEST_DIR_ENV/components.out"; exit 0 ;;
        .domains)    cat >> "$TEST_DIR_ENV/domains.out";    echo "" >> "$TEST_DIR_ENV/domains.out";    exit 0 ;;
    esac
fi
echo "mock lunar: unhandled: $*" >&2
exit 1
EOF
chmod +x "$TEST_DIR/lunar"

export PATH="$TEST_DIR:$PATH"
export MOCK_REPO_DIR="$REPO_DIR"
export MOCK_REPOS_ROOT="$TEST_DIR/repos"
export MOCK_LUNAR_TEST_DIR="$TEST_DIR"

FAILED=0
PASSED=0

indent() { sed 's/^/    /'; }

reset_env() {
    unset LUNAR_VAR_REPOS LUNAR_VAR_ORGS LUNAR_VAR_ALLOWED_TOPICS \
          LUNAR_VAR_DISALLOWED_TOPICS LUNAR_VAR_INCLUDE_ARCHIVED \
          LUNAR_VAR_FILENAMES LUNAR_VAR_BRANCH \
          LUNAR_VAR_EXCLUDE_PATHS LUNAR_VAR_COMPONENT_ID_PREFIX \
          LUNAR_VAR_DOMAIN_ANNOTATION LUNAR_VAR_TAG_PREFIX \
          LUNAR_VAR_INCLUDE_DERIVED_TAGS LUNAR_VAR_OWNER_FORMAT \
          LUNAR_VAR_DEFAULT_OWNER LUNAR_VAR_DEFAULT_DOMAIN \
          LUNAR_VAR_ALLOW_IGNORE_ANNOTATION LUNAR_VAR_IGNORE_ANNOTATION \
          LUNAR_VAR_HIERARCHY_REPOS LUNAR_VAR_HIERARCHY_PATHS \
          LUNAR_VAR_GITHUB_HOST LUNAR_SECRET_GH_ENTERPRISE_TOKEN GH_ENTERPRISE_TOKEN \
          MOCK_LUNAR_FAIL MOCK_ORG_REPOS MOCK_FAIL_REPOS MOCK_FAIL_ORGS 2>/dev/null || true
    export LUNAR_VAR_REPOS="acme/monorepo"
    export LUNAR_SECRET_GH_TOKEN="stub-token"
}

# place <fixture-basename> <path-in-repo>
place() {
    local dest="$REPO_DIR/$2"
    mkdir -p "$(dirname "$dest")"
    cp "$FIXTURES_DIR/$1" "$dest"
}

# place_in <owner/repo> <fixture-basename> <path-in-repo> — a file in a repo
# other than the default one (served from MOCK_REPOS_ROOT).
place_in() {
    local dest="$MOCK_REPOS_ROOT/$1/$3"
    mkdir -p "$(dirname "$dest")"
    cp "$FIXTURES_DIR/$2" "$dest"
}

fresh_repo() { rm -rf "$REPO_DIR" "$MOCK_REPOS_ROOT"; mkdir -p "$REPO_DIR"; }
reset_out()  { : > "$TEST_DIR/components.out"; : > "$TEST_DIR/domains.out"; : > "$TEST_DIR/curl.log"; }

merged_components() {
    if [ -s "$TEST_DIR/components.out" ]; then jq -s 'add // {}' "$TEST_DIR/components.out" 2>/dev/null || echo '{}'; else echo '{}'; fi
}
merged_domains() {
    if [ -s "$TEST_DIR/domains.out" ]; then jq -s 'add // {}' "$TEST_DIR/domains.out" 2>/dev/null || echo '{}'; else echo '{}'; fi
}

# assert <label> <components-jq> <domains-jq-or-empty>
assert() {
    local label="$1" cjq="$2" djq="$3"
    local c d ok=1
    c=$(merged_components); d=$(merged_domains)
    if [ -z "$cjq" ]; then
        [ "$c" = "{}" ] || { echo "  [$label] FAIL — expected no component writes, got:"; echo "$c" | jq . | indent; ok=0; }
    else
        [ "$(echo "$c" | jq -r "$cjq" 2>&1)" = "true" ] || { echo "  [$label] FAIL — component assertion false ($cjq)"; echo "$c" | jq . | indent; ok=0; }
    fi
    if [ -n "$djq" ]; then
        [ "$(echo "$d" | jq -r "$djq" 2>&1)" = "true" ] || { echo "  [$label] FAIL — domain assertion false ($djq)"; echo "$d" | jq . | indent; ok=0; }
    fi
    if [ "$ok" = "1" ]; then echo "  [$label] OK"; PASSED=$((PASSED+1)); else FAILED=$((FAILED+1)); fi
}

run_main() {
    local log
    if log=$("$SCRIPT_DIR/main.sh" 2>&1); then :; else
        echo "  main.sh exited non-zero:"; echo "$log" | indent; FAILED=$((FAILED+1)); return 1
    fi
    printf '%s\n' "$log" > "$TEST_DIR/main.log"
}

# assert_curl <label> <URL prefix> <Authorization header> — every request the
# last run made used that API base and that token.
assert_curl() {
    local bad
    bad=$(awk -F'\t' -v p="$2" -v a="$3" 'index($1, p) != 1 || $2 != a' "$TEST_DIR/curl.log")
    if [ -s "$TEST_DIR/curl.log" ] && [ -z "$bad" ]; then
        echo "  [$1] OK"; PASSED=$((PASSED+1))
    else
        echo "  [$1] FAIL — not every request was $2 with '$3':"; indent < "$TEST_DIR/curl.log"; FAILED=$((FAILED+1))
    fi
}

# assert_log <label> <grep -E pattern> — the last successful run logged it.
assert_log() {
    if grep -qE "$2" "$TEST_DIR/main.log"; then
        echo "  [$1] OK"; PASSED=$((PASSED+1))
    else
        echo "  [$1] FAIL — log has no match for: $2"; indent < "$TEST_DIR/main.log"; FAILED=$((FAILED+1))
    fi
}

# assert_main_fails <label> — main.sh MUST exit non-zero (failure propagation).
assert_main_fails() {
    if "$SCRIPT_DIR/main.sh" >/dev/null 2>&1; then
        echo "  [$1] FAIL — main.sh exited 0, expected non-zero"; FAILED=$((FAILED+1))
    else
        echo "  [$1] OK"; PASSED=$((PASSED+1))
    fi
}

# ── Scenario: monorepo, two service dirs, default exclude_paths (root out) ─
echo "── monorepo_two_services (default exclude root) ──"
fresh_repo; reset_out; reset_env
place payments.yaml "services/payments/catalog-info.yaml"
place web.yaml      "services/web/catalog-info.yaml"
place payments.yaml "catalog-info.yaml"   # root — excluded by default exclude_paths
run_main
assert "two subcomponents, root excluded" \
    '(.["github.com/acme/monorepo/services/payments"].owner == "group:default/team-payments")
     and (.["github.com/acme/monorepo/services/payments"].domain == "platform.payments")
     and (.["github.com/acme/monorepo/services/web"].owner == "group:default/team-web")
     and (.["github.com/acme/monorepo/services/web"].domain == "storefront")
     and (has("github.com/acme/monorepo") | not)' \
    '(.["platform.payments"] == {}) and (.["storefront"] == {})'

# ── Scenario: empty exclude_paths → root file also becomes repo-level ─────
echo "── exclude_paths_empty (process root) ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_EXCLUDE_PATHS=""
place payments.yaml "catalog-info.yaml"
place web.yaml      "services/web/catalog-info.yaml"
run_main
assert "root maps to repo-level id + subdir subcomponent" \
    '(.["github.com/acme/monorepo"].owner == "group:default/team-payments")
     and (.["github.com/acme/monorepo/services/web"].owner == "group:default/team-web")' \
    ''

# ── Scenario: exclude_paths glob fences off a subdirectory ────────────────
echo "── exclude_paths_glob ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_EXCLUDE_PATHS="catalog-info.yaml,catalog-info.yml,services/web/*"
place payments.yaml "services/payments/catalog-info.yaml"
place web.yaml      "services/web/catalog-info.yaml"
run_main
assert "glob excludes services/web, keeps payments" \
    '(.["github.com/acme/monorepo/services/payments"].owner == "group:default/team-payments")
     and (has("github.com/acme/monorepo/services/web") | not)' ''

# ── Scenario: lunar.io/ignore annotation, gate OFF (default) → still created
echo "── ignore_annotation_gate_off ──"
fresh_repo; reset_out; reset_env
place ignored.yaml "services/ignored/catalog-info.yaml"
run_main
assert "annotation ignored when gate off → component created" \
    '.["github.com/acme/monorepo/services/ignored"].owner == "group:default/team-x"' ''

# ── Scenario: lunar.io/ignore annotation, gate ON → skipped ───────────────
echo "── ignore_annotation_gate_on ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_ALLOW_IGNORE_ANNOTATION="true"
place ignored.yaml   "services/ignored/catalog-info.yaml"
place payments.yaml  "services/payments/catalog-info.yaml"
run_main
assert "gate on → annotated component skipped, others created" \
    '(has("github.com/acme/monorepo/services/ignored") | not)
     and (.["github.com/acme/monorepo/services/payments"].owner == "group:default/team-payments")' ''

# ── Scenario: deeply nested dir + .yml extension ─────────────────────────
echo "── nested_and_yml ──"
fresh_repo; reset_out; reset_env
place payments.yaml "a/b/c/catalog-info.yml"
run_main
assert "deep path keyed correctly, .yml recognized" \
    '.["github.com/acme/monorepo/a/b/c"].owner == "group:default/team-payments"' ''

# ── Scenario: Component + Domain entity in one file → enriched stub ───────
echo "── domain_entity_enriched ──"
fresh_repo; reset_out; reset_env
place with_domain.yaml "services/payments/catalog-info.yaml"
run_main
assert "domain stub enriched from Domain entity" \
    '.["github.com/acme/monorepo/services/payments"].domain == "platform.payments"' \
    '.["platform.payments"] | (.description == "Payments platform — billing, ledger, settlement" and .owner == "group:default/team-payments")'

# ── Scenario: file with multiple Components → skipped (ambiguous) ─────────
echo "── multi_component_skipped ──"
fresh_repo; reset_out; reset_env
place multi_component.yaml "services/multi/catalog-info.yaml"
run_main
assert "ambiguous multi-Component file skipped" "" ""

# ── Scenario: file with no Component (only System) → skipped ─────────────
echo "── only_system_skipped ──"
fresh_repo; reset_out; reset_env
place only_system.yaml "services/sys/catalog-info.yaml"
run_main
assert "file with no Component skipped" "" ""

# ── Scenario: repo has no catalog-info files → no writes ─────────────────
echo "── no_descriptors ──"
fresh_repo; reset_out; reset_env
mkdir -p "$REPO_DIR/src"; echo "package main" > "$REPO_DIR/src/main.go"
run_main
assert "no catalog-info files → no writes" "" ""

# ── Scenario: owner_format=bare-name ─────────────────────────────────────
echo "── owner_format_bare ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_OWNER_FORMAT="bare-name"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "bare-name strips kind:namespace/" \
    '.["github.com/acme/monorepo/services/payments"].owner == "team-payments"' ''

# ── Scenario: tag_prefix="" disables prefixing ───────────────────────────
echo "── tag_prefix_disabled ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_TAG_PREFIX=""
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "empty tag_prefix leaves tags unprefixed" \
    '.["github.com/acme/monorepo/services/payments"].tags | sort == (["payments","type-service","lifecycle-production"] | sort)' ''

# ── Scenario: include_derived_tags=false drops type-*/lifecycle-* ─────────
echo "── no_derived_tags ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_INCLUDE_DERIVED_TAGS="false"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "derived tags dropped" \
    '.["github.com/acme/monorepo/services/payments"].tags == ["bs-payments"]' ''

# ── Scenario: default_owner fallback + default_domain fallback ───────────
echo "── default_owner_and_domain ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_DEFAULT_OWNER="fallback-team"
export LUNAR_VAR_DEFAULT_DOMAIN="unassigned"
place no_owner.yaml "services/orphan/catalog-info.yaml"
run_main
assert "default owner + domain applied" \
    '(.["github.com/acme/monorepo/services/orphan"].owner == "fallback-team")
     and (.["github.com/acme/monorepo/services/orphan"].domain == "unassigned")' \
    '.["unassigned"] == {}'

# ── Scenario: component_id_prefix override ───────────────────────────────
echo "── component_id_prefix ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_COMPONENT_ID_PREFIX="ghe.acme.com/"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "custom prefix used in id" \
    '.["ghe.acme.com/acme/monorepo/services/payments"].owner == "group:default/team-payments"' ''

# ── Scenario: no GH_TOKEN → graceful no-op ───────────────────────────────
echo "── no_token ──"
fresh_repo; reset_out; reset_env
unset LUNAR_SECRET_GH_TOKEN
unset GH_TOKEN 2>/dev/null || true
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "missing token → no writes, exit 0" "" ""

# ── Scenario: neither repos nor orgs → graceful no-op ────────────────────
echo "── empty_repos_and_orgs ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS=""
run_main
assert "no repos and no orgs → no writes, exit 0" "" ""

# Fake org repo list reused by the org-discovery scenarios below. Four repos:
# svc-a (topic, active), svc-b (no topic), svc-c (topic, ARCHIVED), svc-d
# (topic + a blocklist topic). The mock curl serves the same fake repo tree
# (services/payments/catalog-info.yaml) for every slug, so each SCANNED repo
# `acme/X` yields the component `github.com/acme/X/services/payments`.
ORG_REPOS_JSON='[
  {"full_name":"acme/svc-a","archived":false,"topics":["lunar-monorepo"]},
  {"full_name":"acme/svc-b","archived":false,"topics":["other"]},
  {"full_name":"acme/svc-c","archived":true,"topics":["lunar-monorepo"]},
  {"full_name":"acme/svc-d","archived":false,"topics":["lunar-monorepo","no-catalog"]}
]'

# ── Scenario: org discovery + allowed_topics (opt in by topic) ───────────
echo "── org_discovery_allow_topic ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="" LUNAR_VAR_ORGS="acme" LUNAR_VAR_ALLOWED_TOPICS="lunar-monorepo"
export MOCK_ORG_REPOS="$ORG_REPOS_JSON"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "only topic-tagged, non-archived repos scanned" \
    '(has("github.com/acme/svc-a/services/payments"))
     and (has("github.com/acme/svc-d/services/payments"))
     and (has("github.com/acme/svc-b/services/payments") | not)
     and (has("github.com/acme/svc-c/services/payments") | not)' ''

# ── Scenario: org discovery + disallowed_topics (block wins) ─────────────
echo "── org_discovery_disallow_topic ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="" LUNAR_VAR_ORGS="acme" \
       LUNAR_VAR_ALLOWED_TOPICS="lunar-monorepo" LUNAR_VAR_DISALLOWED_TOPICS="no-catalog"
export MOCK_ORG_REPOS="$ORG_REPOS_JSON"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "disallowed topic excludes svc-d even though it is allow-tagged" \
    '(has("github.com/acme/svc-a/services/payments"))
     and (has("github.com/acme/svc-d/services/payments") | not)' ''

# ── Scenario: include_archived brings archived repos into discovery ──────
echo "── org_discovery_include_archived ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="" LUNAR_VAR_ORGS="acme" \
       LUNAR_VAR_ALLOWED_TOPICS="lunar-monorepo" LUNAR_VAR_INCLUDE_ARCHIVED="true"
export MOCK_ORG_REPOS="$ORG_REPOS_JSON"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "archived svc-c included when include_archived=true" \
    '(has("github.com/acme/svc-c/services/payments"))
     and (has("github.com/acme/svc-a/services/payments"))' ''

# ── Scenario: explicit repos ∪ org discovery (explicit always scanned) ───
echo "── repos_and_orgs_union ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="acme/explicit" LUNAR_VAR_ORGS="acme" \
       LUNAR_VAR_ALLOWED_TOPICS="lunar-monorepo"
export MOCK_ORG_REPOS="$ORG_REPOS_JSON"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "explicit repo scanned regardless of topic; discovery still topic-gated" \
    '(has("github.com/acme/explicit/services/payments"))
     and (has("github.com/acme/svc-a/services/payments"))
     and (has("github.com/acme/svc-b/services/payments") | not)' ''

# ── Hierarchy: Component → System (spec.domain) → Domain (subdomainOf) ────
# The hierarchy is collected from every file in the scan set before any
# component is created, so a chain declared outside the Component's file still
# resolves to one dotted domain path.
SD='github.com/acme/monorepo/services/build-api'
FULL='engineering.developer-platform.build-tools'

echo "── hierarchy_separate_file ──"
fresh_repo; reset_out; reset_env
place hier_component.yaml "services/build-api/catalog-info.yaml"
place hier_chain.yaml     "catalog/catalog-info.yaml"      # no Component: skipped as a component, read for the chain
run_main
assert "chain in another file resolves to the full dotted path" \
    "(.[\"$SD\"].domain == \"$FULL\")
     and (has(\"github.com/acme/monorepo/catalog\") | not)" \
    "(.[\"engineering\"] == {description: \"All engineering\", owner: \"group:default/platform\"})
     and (.[\"engineering.developer-platform\"] == {owner: \"group:default/platform\"})
     and (.[\"$FULL\"] == {description: \"Build and release tooling\", owner: \"group:default/team-build\"})
     and (keys | length == 3)"

echo "── hierarchy_in_excluded_root ──"
fresh_repo; reset_out; reset_env
place hier_colocated.yaml "catalog-info.yaml"               # root: excluded from component creation by default
place hier_component.yaml "services/build-api/catalog-info.yaml"
run_main
assert "excluded root still supplies the chain; root is not a component" \
    "(.[\"$SD\"].domain == \"$FULL\") and (has(\"github.com/acme/monorepo\") | not)" \
    "has(\"$FULL\")"

echo "── hierarchy_colocated ──"
fresh_repo; reset_out; reset_env
place hier_colocated.yaml "services/build-api/catalog-info.yaml"
run_main
assert "chain in the Component's own file resolves" \
    ".[\"$SD\"].domain == \"$FULL\"" "has(\"engineering\") and has(\"engineering.developer-platform\")"

echo "── hierarchy_repos_with_paths ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_HIERARCHY_REPOS="acme/catalog" LUNAR_VAR_HIERARCHY_PATHS="domains/*.yaml,systems/*.yaml"
place hier_component.yaml "services/build-api/catalog-info.yaml"
place_in acme/catalog hier_domain_engineering.yaml "domains/engineering.yaml"
place_in acme/catalog hier_domain_platform.yaml  "domains/developer-platform.yaml"
place_in acme/catalog hier_system.yaml             "systems/build-tools.yaml"
place_in acme/catalog payments.yaml                "services/payments/catalog-info.yaml"   # never a component here
run_main
assert "central repo supplies the chain (full refs normalized); it creates no components" \
    "(.[\"$SD\"].domain == \"$FULL\")
     and ([keys[] | select(startswith(\"github.com/acme/catalog\"))] | length == 0)" \
    "(.[\"$FULL\"].description == \"Build and release tooling\") and has(\"engineering.developer-platform\")"

echo "── hierarchy_repos_ignore_branch ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_BRANCH="develop" LUNAR_VAR_HIERARCHY_REPOS="acme/catalog" LUNAR_VAR_HIERARCHY_PATHS="domains/*.yaml,systems/*.yaml"
place hier_component.yaml "services/build-api/catalog-info.yaml"
place_in acme/catalog hier_domain_engineering.yaml "domains/engineering.yaml"
place_in acme/catalog hier_domain_platform.yaml    "domains/developer-platform.yaml"
place_in acme/catalog hier_system.yaml             "systems/build-tools.yaml"
run_main
assert "branch applies to scanned repos only; the chain still resolves" \
    ".[\"$SD\"].domain == \"$FULL\"" ''
assert_log_file() {
    if grep -qE "$2" "$TEST_DIR/curl.log"; then echo "  [$1] OK"; PASSED=$((PASSED+1))
    else echo "  [$1] FAIL — curl.log has no match for: $2"; indent < "$TEST_DIR/curl.log"; FAILED=$((FAILED+1)); fi
}
assert_log_file "scanned repo is read at the branch input" '/repos/acme/monorepo/git/trees/develop\?'
assert_log_file "hierarchy repo is read at its default branch" '/repos/acme/catalog/git/trees/main\?'

echo "── hierarchy_repos_without_paths (control) ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_HIERARCHY_REPOS="acme/catalog"
place hier_component.yaml "services/build-api/catalog-info.yaml"
place_in acme/catalog hier_domain_engineering.yaml "domains/engineering.yaml"
place_in acme/catalog hier_domain_platform.yaml  "domains/developer-platform.yaml"
place_in acme/catalog hier_system.yaml             "systems/build-tools.yaml"
run_main
assert "without hierarchy_paths the non-catalog-info files are not read" \
    ".[\"$SD\"].domain == \"build-tools\"" '.["build-tools"] == {}'

echo "── hierarchy_partial_chain ──"
fresh_repo; reset_out; reset_env
place hier_component.yaml   "services/build-api/catalog-info.yaml"
place hier_system_only.yaml "catalog/catalog-info.yaml"
run_main
assert "a parent declared nowhere contributes its bare name and stops the walk" \
    ".[\"$SD\"].domain == \"developer-platform.build-tools\"" \
    '(.["developer-platform.build-tools"].owner == "group:default/team-build") and (keys | length == 1)'

echo "── hierarchy_cycle ──"
fresh_repo; reset_out; reset_env
place hier_cycle.yaml "services/loop/catalog-info.yaml"
run_main
assert "a subdomainOf cycle is broken, not looped" \
    '.["github.com/acme/monorepo/services/loop"].domain == "beta.alpha.loop"' ''

echo "── hierarchy_conflict ──"
fresh_repo; reset_out; reset_env
place hier_component.yaml        "services/build-api/catalog-info.yaml"
place hier_chain.yaml            "catalog/catalog-info.yaml"
place hier_conflict_system.yaml  "zz-other/catalog-info.yaml"     # read after catalog/: the last one wins
run_main
assert "conflicting System definitions: the last read wins" \
    ".[\"$SD\"].domain == \"data-platform.build-tools\"" ''
assert_log "conflict is logged with both sources" \
    'System build-tools has different parents: .*catalog/catalog-info.yaml.*zz-other/catalog-info.yaml'

echo "── hierarchy_malformed_entity ──"
fresh_repo; reset_out; reset_env
place hier_component.yaml "services/build-api/catalog-info.yaml"
place hier_chain.yaml     "catalog/catalog-info.yaml"
place hier_malformed.yaml "broken/catalog-info.yaml"
run_main
assert "a malformed System is dropped; the rest still resolves" \
    ".[\"$SD\"].domain == \"$FULL\"" '(has("broken") | not) and (keys | length == 3)'

echo "── non_entity_document ──"
fresh_repo; reset_out; reset_env
place not_an_entity.yaml "services/notes/catalog-info.yaml"
place payments.yaml      "services/payments/catalog-info.yaml"
run_main
assert "a catalog-info file that isn't an entity is skipped, not fatal" \
    '(has("github.com/acme/monorepo/services/payments")) and (has("github.com/acme/monorepo/services/notes") | not)' ''

echo "── hierarchy_annotation_wins ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_DOMAIN_ANNOTATION="acme.com/lunar-domain"
place hier_annotated.yaml "services/build-api/catalog-info.yaml"
place hier_chain.yaml     "catalog/catalog-info.yaml"
run_main
assert "domain_annotation is used as-is even when the chain resolves" \
    ".[\"$SD\"].domain == \"platform.builds\"" \
    "(.[\"platform.builds\"] == {}) and has(\"$FULL\")"

# ── GitHub Enterprise Server (github_host) ───────────────────────────────
echo "── ghes_host ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_GITHUB_HOST="ghes.example.com" LUNAR_VAR_COMPONENT_ID_PREFIX="" \
       LUNAR_SECRET_GH_ENTERPRISE_TOKEN="ent-token"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "component ids default to the GHES host" \
    '(.["ghes.example.com/acme/monorepo/services/payments"].owner == "group:default/team-payments") and (keys | length == 1)' ''
assert_curl "every request goes to the GHES API with the enterprise token" \
    "https://ghes.example.com/api/v3/" "Authorization: Bearer ent-token"

echo "── ghes_host_url_and_token_fallback ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_GITHUB_HOST="https://ghes.example.com/" LUNAR_VAR_COMPONENT_ID_PREFIX=""
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "a URL github_host is reduced to the host" \
    'has("ghes.example.com/acme/monorepo/services/payments")' ''
assert_curl "without GH_ENTERPRISE_TOKEN the GHES calls use GH_TOKEN" \
    "https://ghes.example.com/api/v3/" "Authorization: Bearer stub-token"

echo "── github_com_default_host ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_COMPONENT_ID_PREFIX="" LUNAR_SECRET_GH_ENTERPRISE_TOKEN="ent-token"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "github.com ids are unchanged" \
    'has("github.com/acme/monorepo/services/payments")' ''
assert_curl "github.com stays on api.github.com with GH_TOKEN" \
    "https://api.github.com/" "Authorization: Bearer stub-token"

echo "── ghes_explicit_prefix ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_GITHUB_HOST="ghes.example.com" LUNAR_VAR_COMPONENT_ID_PREFIX="git.acme.internal/"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "an explicit component_id_prefix wins over the host" \
    'has("git.acme.internal/acme/monorepo/services/payments")' ''

echo "── ghes_hierarchy_repo ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_GITHUB_HOST="ghes.example.com" LUNAR_VAR_COMPONENT_ID_PREFIX="" \
       LUNAR_SECRET_GH_ENTERPRISE_TOKEN="ent-token" \
       LUNAR_VAR_HIERARCHY_REPOS="acme/catalog" LUNAR_VAR_HIERARCHY_PATHS="domains/*.yaml,systems/*.yaml"
place hier_component.yaml "services/build-api/catalog-info.yaml"
place_in acme/catalog hier_domain_engineering.yaml "domains/engineering.yaml"
place_in acme/catalog hier_domain_platform.yaml    "domains/developer-platform.yaml"
place_in acme/catalog hier_system.yaml             "systems/build-tools.yaml"
run_main
assert "hierarchy_repos are read from the same GHES host" \
    ".[\"ghes.example.com/acme/monorepo/services/build-api\"].domain == \"$FULL\"" ''
assert_curl "hierarchy repo calls use the GHES API too" \
    "https://ghes.example.com/api/v3/" "Authorization: Bearer ent-token"

echo "── large_hierarchy ──"
# 48 Domains + 3000 Systems: the resolved map is past the 128 KiB limit on a
# single argv string, so it must reach jq some other way.
fresh_repo; reset_out; reset_env
mkdir -p "$REPO_DIR/services/big"
{
    printf 'kind: Component\nmetadata: {name: big-svc}\nspec: {owner: team-big, system: sys-0001}\n'
    printf -- '---\nkind: Domain\nmetadata: {name: domain-root}\nspec: {}\n'
    for d in $(seq -w 1 48); do
        printf -- '---\nkind: Domain\nmetadata: {name: domain-%s}\nspec: {subdomainOf: domain-root}\n' "$d"
    done
    for n in $(seq -w 1 3000); do
        printf -- '---\nkind: System\nmetadata: {name: sys-%s, description: payments ledger system %s}\nspec: {domain: domain-%02d}\n' "$n" "$n" $(( (10#${n} % 48) + 1 ))
    done
} > "$REPO_DIR/services/big/catalog-info.yaml"
run_main
assert "a 3000-System hierarchy resolves" \
    '.["github.com/acme/monorepo/services/big"].domain == "domain-root.domain-02.sys-0001"' \
    'length == 3049'

# ── A run that can read nothing fails instead of writing an empty catalog ─
echo "── all_repos_unreadable_fails ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="acme/gone" MOCK_FAIL_REPOS="acme/gone"
assert_main_fails "no readable repo in the scan set → non-zero exit"
assert "…and nothing is written" "" ""

echo "── unreadable_scan_set_with_hierarchy_repo ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="acme/gone" MOCK_FAIL_REPOS="acme/gone" \
       LUNAR_VAR_HIERARCHY_REPOS="acme/catalog" LUNAR_VAR_HIERARCHY_PATHS="domains/*.yaml,systems/*.yaml"
place_in acme/catalog hier_domain_engineering.yaml "domains/engineering.yaml"
place_in acme/catalog hier_system.yaml             "systems/build-tools.yaml"
assert_main_fails "a readable hierarchy repo doesn't count as reading the scan set"
assert "…and nothing is written" "" ""

echo "── partial_repo_failure_still_runs ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="acme/monorepo,acme/gone" MOCK_FAIL_REPOS="acme/gone"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "one unreadable repo is skipped; the rest are cataloged" \
    '(has("github.com/acme/monorepo/services/payments")) and (keys | length == 1)' ''

echo "── hierarchy_repo_unreadable_fails ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_HIERARCHY_REPOS="acme/gone" MOCK_FAIL_REPOS="acme/gone"
place hier_component.yaml "services/build-api/catalog-info.yaml"
assert_main_fails "an unreadable hierarchy_repos entry → non-zero exit"
assert "…and nothing is written" "" ""

echo "── org_discovery_failure ──"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_REPOS="" LUNAR_VAR_ORGS="acme-x" MOCK_FAIL_ORGS="acme-x"
assert_main_fails "org discovery fails with nothing else to scan → non-zero exit"
fresh_repo; reset_out; reset_env
export LUNAR_VAR_ORGS="acme-x" MOCK_FAIL_ORGS="acme-x"
place payments.yaml "services/payments/catalog-info.yaml"
run_main
assert "a failed org beside explicit repos still catalogs those repos" \
    'has("github.com/acme/monorepo/services/payments")' ''

# ── Scenario: hard write failure propagates (non-zero exit → hub retries) ──
# Regression guard for the `if create_component` bug: a failed `lunar catalog
# raw` write must abort the run (exit non-zero), not be swallowed into exit 0.
echo "── write_failure_propagates ──"
fresh_repo; reset_out; reset_env
place payments.yaml "services/payments/catalog-info.yaml"
export MOCK_LUNAR_FAIL="1"
assert_main_fails "hard write failure → main.sh exits non-zero"

echo ""
echo "=========================================="
echo "Passed: $PASSED  Failed: $FAILED"
echo "=========================================="
[ "$FAILED" -gt 0 ] && exit 1 || exit 0
