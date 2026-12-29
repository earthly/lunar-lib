#!/bin/bash
#
# Local offline test for the Backstage collector. Mocks `curl` (against the
# Backstage catalog by-name API) and `lunar` (capturing the collected
# `.catalog.native.backstage` write) so the collector can be exercised
# end-to-end — through the real `yq`/`python3` pipeline — without network
# access. Covers three things:
#   1. Multi-document parsing/linting (multiple entities separated by `---`).
#      This is the path the alpine CI unit tests can't reach (no yq there).
#   2. The optional referential-integrity feature.
#   3. Monorepo subdirectory components reading a shared ancestor file.
#   4. catalog_api_fallback, with no catalog file and with one that holds
#      only a Location.
#
# The mock curl returns an HTTP status keyed off the requested entity name:
#   typo*  -> 404 (definitive miss)      five -> 502 (transient 5xx)
#   boom   -> connection error (exit 7)  else -> 200 (exists)
#
# Run: ./test-local.sh   (needs bash, jq, yq)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

MOCK="$TEST_DIR/bin"
mkdir -p "$MOCK"

# Exported: the mock curl below reads it from its own environment.
export CURL_LOG="$TEST_DIR/curl.log"

# --- Mock curl ------------------------------------------------------------
# Logs every invocation (so tests can assert which auth flags were passed),
# then answers three families of request:
#   * AWS metadata endpoints (IMDSv2 / ECS container creds) -> always
#     unreachable, so the credential chain falls through deterministically
#     rather than depending on whatever the host VM happens to expose.
#   * STS AssumeRoleWithWebIdentity -> mock credentials when MOCK_STS=1.
#     Matched against the whole arg list, not the last arg: the STS call puts
#     --data-urlencode pairs *after* the URL.
#   * STS AssumeRole (the aws_assume_role_arns hop), keyed off the role name:
#     *denied* -> an AccessDenied error body (curl exits 0 on a 403),
#     *unreachable* -> curl exit 28, else -> credentials for the assumed role.
#   * the Backstage by-name API -> an http_code keyed off the entity name.
cat > "$MOCK/curl" << 'EOF'
#!/bin/bash
[ -n "${CURL_LOG:-}" ] && printf '%s\n' "$*" >> "$CURL_LOG"

args="$*"
case "$args" in
  *169.254.169.254*|*169.254.170.2*) exit 7 ;;
  *sts.*amazonaws.com*AssumeRoleWithWebIdentity*)
    if [ "${MOCK_STS:-0}" = "1" ]; then
      printf '%s' '<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleWithWebIdentityResult><Credentials><AccessKeyId>ASIAMOCKKEY</AccessKeyId><SecretAccessKey>mocksecret</SecretAccessKey><SessionToken>mocksessiontoken</SessionToken></Credentials></AssumeRoleWithWebIdentityResult></AssumeRoleWithWebIdentityResponse>'
      exit 0
    fi
    exit 7 ;;
  *sts.*amazonaws.com*Action=AssumeRole*)
    case "$args" in
      *RoleArn=*denied*)
        printf '%s' '<ErrorResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><Error><Type>Sender</Type><Code>AccessDenied</Code><Message>User: arn:aws:sts::111111111111:assumed-role/base/s is not authorized to perform: sts:AssumeRole on resource: arn:aws:iam::210987654321:role/denied-other-env</Message></Error><RequestId>r-1</RequestId></ErrorResponse>'
        exit 0 ;;
      *RoleArn=*unreachable*) exit 28 ;;
      *)
        printf '%s' '<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleResult><Credentials><AccessKeyId>ASIAASSUMED</AccessKeyId><SecretAccessKey>assumedsecret</SecretAccessKey><SessionToken>assumedtoken</SessionToken><Expiration>2026-09-23T16:00:00Z</Expiration></Credentials><AssumedRoleUser><AssumedRoleId>AROAEXAMPLE:lunar-backstage-collector</AssumedRoleId><Arn>arn:aws:sts::210987654321:assumed-role/backstage-api-reader/lunar-backstage-collector</Arn></AssumedRoleUser></AssumeRoleResult></AssumeRoleResponse>'
        exit 0 ;;
    esac ;;
  *sts.*amazonaws.com*) exit 7 ;;
esac

url="${@: -1}"

# Body of a resolved entity. A System carries `spec.domain`, so the
# component -> system -> that system's domain hop has something to follow. The
# domain it names is keyed off the system name, mirroring the status convention
# above, and is then resolved through the same mock:
#   *-nodomain -> System belonging to no domain (no spec.domain at all)
#   dangling*  -> spec.domain: typo-domain, which resolves 404 -> exists:false
#   flaky*     -> spec.domain: five, which answers 502 -> error
#   else       -> spec.domain: payments, which resolves 200 -> exists:true
# `namespace` is echoed back from the request so a cross-namespace hop (a bare
# spec.domain on a System in another namespace) can be asserted.
#   annotated* -> spec.domain: annotated-domain
# annotated* entities also carry an annotation naming their own kind, so a test
# can tell which entity's annotations landed where.
mock_entity() {
  local kind="$1" ns="$2" ename="$3" dom="" ann=""
  # withsys* -> a full Component as the catalog API returns it, for the
  # catalog_api_fallback tests: annotations, a spec.system to hop through,
  # and the relations/status that the collector must drop.
  if [ "$kind" = "component" ]; then
    case "$ename" in
      withsys*)
        printf '{"apiVersion":"backstage.io/v1alpha1","kind":"Component","metadata":{"name":"%s","namespace":"%s","annotations":{"backstage.io/view-url":"https://git.example.com/catalog/%s.yaml","pagerduty.com/service-id":"PFB0001"}},"spec":{"type":"service","owner":"team-fb","lifecycle":"production","system":"annotated-sys"},"relations":[{"type":"ownedBy","targetRef":"group:default/team-fb"}],"status":{"items":[]}}' \
          "$ename" "$ns" "$ename"
        return ;;
      # child* -> defined in services/<name>/ of github.com/acme/shop, the repo
      # the Location-only tests run in; rootsrc* -> sourced from its root.
      child*)
        printf '{"apiVersion":"backstage.io/v1alpha1","kind":"Component","metadata":{"name":"%s","namespace":"%s","annotations":{"backstage.io/source-location":"url:https://github.com/acme/shop/tree/main/services/%s/"}},"spec":{"type":"service","owner":"team-child"}}' \
          "$ename" "$ns" "$ename"
        return ;;
      rootsrc*)
        printf '{"apiVersion":"backstage.io/v1alpha1","kind":"Component","metadata":{"name":"%s","namespace":"%s","annotations":{"backstage.io/source-location":"url:https://github.com/acme/shop/"}},"spec":{"type":"service","owner":"team-root"}}' \
          "$ename" "$ns"
        return ;;
    esac
  fi
  if [ "$kind" = "system" ]; then
    case "$ename" in
      *-nodomain) dom="" ;;
      dangling*)  dom="typo-domain" ;;
      flaky*)     dom="five" ;;
      annotated*) dom="annotated-domain" ;;
      *)          dom="payments" ;;
    esac
  fi
  case "$ename" in
    annotated*) ann=",\"annotations\":{\"test/kind\":\"$kind\"}" ;;
  esac
  if [ -n "$dom" ]; then
    printf '{"kind":"%s","metadata":{"name":"%s","namespace":"%s"%s},"spec":{"domain":"%s"}}' \
      "$kind" "$ename" "$ns" "$ann" "$dom"
  else
    printf '{"kind":"%s","metadata":{"name":"%s","namespace":"%s"%s},"spec":{}}' \
      "$kind" "$ename" "$ns" "$ann"
  fi
}

# by-query: existence lives in the body, so answer with a real by-query
# envelope plus the trailing http_code that `-w '\n%{http_code}'` appends.
# The name is read back out of the filter, which is also how the tests assert
# the filter was built (and escaped) correctly. Like Backstage, the filter param
# is decoded before its grammar is parsed, so encoded and literal forms parse
# the same.
case "$url" in
  */catalog/entities/by-query\?*)
    filter="${url##*filter=}"
    filter="${filter%%&*}"
    filter=$(printf '%b' "${filter//%/\\x}")
    qname="${filter##*metadata.name=}"
    qkind="${filter#kind=}"
    qkind="${qkind%%,*}"
    qns="${filter##*metadata.namespace=}"
    qns="${qns%%,*}"
    case "$qname" in
      boom)  exit 7 ;;
      five)  printf '%s\n502' '{"message":"bad gateway"}'; exit 0 ;;
      # A gateway answering 200 with an SSO login page instead of JSON. Must
      # NOT be read as "the entity does not exist".
      login) printf '%s\n200' '<html><body>SSO login</body></html>'; exit 0 ;;
      # A 200 of the wrong shape (no .items array) — also not a miss.
      noitems) printf '%s\n200' '{"totalItems":0}'; exit 0 ;;
      typo*) printf '%s\n200' '{"items":[],"totalItems":0,"pageInfo":{}}'; exit 0 ;;
      *)     printf '%s\n200' "{\"items\":[$(mock_entity "$qkind" "$qns" "$qname")],\"totalItems\":1,\"pageInfo\":{}}"; exit 0 ;;
    esac ;;
esac

# by-name: the status is the existence answer, but the collector also reads the
# body off this endpoint (for the system -> domain hop), so emit both in the
# `<body>\n<http_code>` shape that `-w '\n%{http_code}'` actually produces.
rest="${url##*/by-name/}"
kind="${rest%%/*}"
nsname="${rest#*/}"
ns="${nsname%%/*}"
name="${nsname#*/}"
case "$name" in
  boom)  exit 7 ;;
  five)  printf '%s\n502' '{"message":"bad gateway"}'; exit 0 ;;
  # by-name trusts the status, so this reads as exists:true — but the body
  # isn't an entity, so nothing may be inferred from it.
  login) printf '%s\n200' '<html><body>SSO login</body></html>'; exit 0 ;;
  # Valid JSON that still isn't an entity: a gateway error object, and null.
  gatewayerr) printf '%s\n200' '{"error":{"name":"NotFoundError"}}'; exit 0 ;;
  nullbody) printf '%s\n200' 'null'; exit 0 ;;
  typo*) printf '%s\n404' '{}'; exit 0 ;;
  *)     printf '%s\n200' "$(mock_entity "$kind" "$ns" "$name")"; exit 0 ;;
esac
EOF
chmod +x "$MOCK/curl"

# --- Mock lunar: capture stdin (the collected JSON) -----------------------
printf '#!/bin/bash\ncat\n' > "$MOCK/lunar"
chmod +x "$MOCK/lunar"

# Run main.sh in a fresh workdir with a crafted catalog-info.yaml, echoing the
# collected `.refs` object (or `null` when none was written).
# run_full "EXTRA_ENV=..." <domain> <system> <url> [ns]
#   Emits the FULL collected `.catalog.native.backstage` object, so a test can
#   assert on `.refs` *and* on the parse/lint fields in the same run — which is
#   what the degrade-not-fail cases need. $extra is intentionally unquoted at
#   the call site so simple KEY=VALUE pairs word-split into env assignments.
run_full() {
  local extra="$1" domain="$2" system="$3" url="$4" ns="${5:-}"
  local wd="$TEST_DIR/wd"
  rm -rf "$wd"; mkdir -p "$wd"
  {
    echo "apiVersion: backstage.io/v1alpha1"
    echo "kind: Component"
    echo "metadata:"
    echo "  name: demo"
    [ -n "$ns" ] && echo "  namespace: $ns"
    echo "spec:"
    echo "  type: service"
    echo "  owner: team-demo"
    echo "  lifecycle: production"
    [ -n "$domain" ] && echo "  domain: $domain"
    [ -n "$system" ] && echo "  system: $system"
  } > "$wd/catalog-info.yaml"
  # shellcheck disable=SC2086  # $extra must word-split into env assignments
  ( cd "$wd" \
    && env PATH="$MOCK:$PATH" \
       LUNAR_VAR_PATHS="catalog-info.yaml,catalog-info.yml" \
       LUNAR_VAR_BACKSTAGE_URL="$url" \
       $extra \
       bash "$SCRIPT_DIR/main.sh" )
}

run() {
  run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=test-token" "$1" "$2" "$3" "${4:-}" | jq -c '.refs'
}

# Run main.sh against a catalog-info.yaml whose contents are supplied on stdin
# (no backstage_url, so no network / .refs), echoing the full collected
# `.catalog.native.backstage` object.
run_collect() {
  local wd="$TEST_DIR/wd"
  rm -rf "$wd"; mkdir -p "$wd"
  cat > "$wd/catalog-info.yaml"
  ( cd "$wd" \
    && PATH="$MOCK:$PATH" \
       LUNAR_VAR_PATHS="catalog-info.yaml,catalog-info.yml" \
       LUNAR_VAR_BACKSTAGE_URL="" \
       bash "$SCRIPT_DIR/main.sh" )
}

# Same as run_collect, but with referential integrity enabled against $1 — for
# catalog files whose shape run_full can't express (it always writes a
# `kind: Component`).
run_collect_url() {
  local url="$1"
  local wd="$TEST_DIR/wd"
  rm -rf "$wd"; mkdir -p "$wd"
  cat > "$wd/catalog-info.yaml"
  ( cd "$wd" \
    && PATH="$MOCK:$PATH" \
       LUNAR_VAR_PATHS="catalog-info.yaml,catalog-info.yml" \
       LUNAR_VAR_BACKSTAGE_URL="$url" \
       LUNAR_SECRET_BACKSTAGE_TOKEN="test-token" \
       bash "$SCRIPT_DIR/main.sh" )
}

FAILS=0
assert_eq() {
  local desc="$1" got="$2" want="$3"
  if [ "$got" = "$want" ]; then
    echo "  ok: $desc"
  else
    echo "  FAIL: $desc"
    echo "    want: $want"
    echo "    got:  $got"
    FAILS=$((FAILS + 1))
  fi
}

echo "Backstage collector multi-document parse/lint tests:"

# A legal Component + API file (the reported bug) must parse cleanly: valid,
# both entities captured, and the Component hoisted as the primary so the
# owner/lifecycle/system policies read its spec.
MULTI=$(run_collect < "$SCRIPT_DIR/test/fixtures/multi-doc-catalog-info.yaml")
assert_eq "multi-doc valid overall" \
  "$(echo "$MULTI" | jq -c '.valid')" 'true'
assert_eq "multi-doc captures every entity" \
  "$(echo "$MULTI" | jq -c '[.entities[].kind]')" '["Component","API"]'
assert_eq "multi-doc hoists the Component as primary" \
  "$(echo "$MULTI" | jq -c '{kind, owner:.spec.owner, system:.spec.system}')" \
  '{"kind":"Component","owner":"team-payments","system":"payment-platform"}'

# One invalid entity fails the whole file, and the error names which document.
BAD=$(run_collect <<'EOF'
apiVersion: backstage.io/v1alpha1
kind: Component
metadata: {name: good-comp}
spec: {owner: t, lifecycle: production}
---
apiVersion: backstage.io/v1alpha1
kind: API
metadata:
  name: bad-api
  tags: ["hosting/internal"]
spec: {owner: t}
EOF
)
assert_eq "multi-doc with a bad entity is invalid" \
  "$(echo "$BAD" | jq -c '.valid')" 'false'
assert_eq "error locates the offending document" \
  "$(echo "$BAD" | jq -r '.errors[0].message' | grep -c "document 2 (API 'bad-api')")" '1'

echo "Backstage collector referential-integrity tests:"

assert_eq "domain exists (200) + system miss (404)" \
  "$(run payments typo-platform http://fake:7007)" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"domain":{"name":"payments","exists":true,"ref":"domain:default/payments"},"system":{"name":"typo-platform","exists":false}}'

assert_eq "transient 5xx -> error marker, not exists" \
  "$(run '' five http://fake:7007 | jq -c '.system')" \
  '{"name":"five","error":"HTTP 502"}'

assert_eq "connection error -> error marker" \
  "$(run boom '' http://fake:7007 | jq -c '.domain')" \
  '{"name":"boom","error":"request failed (curl exit 7)"}'

assert_eq "qualified ns/name ref keeps its own namespace" \
  "$(run prod/payments '' http://fake:7007 compns | jq -c '.domain')" \
  '{"name":"prod/payments","exists":true,"ref":"domain:prod/payments"}'

assert_eq "unconfigured (no backstage_url) writes no .refs" \
  "$(run payments payment-platform '')" \
  'null'

STATIC_KEYS="LUNAR_SECRET_AWS_ACCESS_KEY_ID=AKIATEST LUNAR_SECRET_AWS_SECRET_ACCESS_KEY=secret123"

echo "Backstage collector api_path_prefix tests:"

# Default is the standard Backstage layout.
: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t" payments '' http://fake:7007 >/dev/null
assert_eq "default prefix hits /api/catalog/entities" \
  "$(grep -c 'http://fake:7007/api/catalog/entities/by-name/domain/default/payments' "$CURL_LOG")" '1'

# The case that matters for sigv4: an API gateway that strips the /api hop.
# `-` vs `:-` — an explicitly empty value must survive, not fall back to /api.
: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_API_PATH_PREFIX=" payments '' http://fake:7007 >/dev/null
assert_eq "empty prefix mounts the catalog API at the root" \
  "$(grep -c 'http://fake:7007/catalog/entities/by-name/domain/default/payments' "$CURL_LOG")" '1'
assert_eq "empty prefix does NOT fall back to /api" \
  "$(grep -c '/api/catalog' "$CURL_LOG" || true)" '0'

# Normalization: `api`, `/api/` and `/api` are equivalent.
for form in "api" "/api/"; do
  : > "$CURL_LOG"
  run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_API_PATH_PREFIX=$form" payments '' http://fake:7007 >/dev/null
  assert_eq "prefix '$form' normalizes to /api" \
    "$(grep -c 'http://fake:7007/api/catalog/entities/by-name/domain/default/payments' "$CURL_LOG")" '1'
done

# A custom gateway stage prefix passes through.
: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_API_PATH_PREFIX=/prod/api" payments '' http://fake:7007 >/dev/null
assert_eq "custom prefix is used verbatim" \
  "$(grep -c 'http://fake:7007/prod/api/catalog/entities/by-name/domain/default/payments' "$CURL_LOG")" '1'

# The gateway case end-to-end: sigv4 + a root-mounted catalog API must sign the
# *rewritten* path, not the /api one. This is the combination Fry flagged.
: > "$CURL_LOG"
SIGV4_ROOT=$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 LUNAR_VAR_API_PATH_PREFIX= $STATIC_KEYS" \
  payments '' http://fake:7007 | jq -c '.refs.domain')
assert_eq "sigv4 + root-mounted API resolves the ref" \
  "$SIGV4_ROOT" '{"name":"payments","exists":true,"ref":"domain:default/payments"}'
assert_eq "sigv4 + root-mounted API signs the root path" \
  "$(grep -c 'http://fake:7007/catalog/entities/by-name/domain/default/payments' "$CURL_LOG")" '1'

echo "Backstage collector auth-mode (bearer / sigv4) tests:"

# Negative control: the default bearer path must be untouched by the sigv4
# work — the token still goes out as an Authorization header, and NO SigV4
# flags are added. Without this, a sigv4 regression could hide behind a
# green sigv4 test.
: > "$CURL_LOG"
BEARER_REFS=$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=test-token" payments '' http://fake:7007 | jq -c '.refs.domain')
assert_eq "bearer (default) still resolves refs" \
  "$BEARER_REFS" '{"name":"payments","exists":true,"ref":"domain:default/payments"}'
assert_eq "bearer sends the Authorization header on every lookup" \
  "$(grep -c 'Authorization: Bearer test-token' "$CURL_LOG")" '2'
assert_eq "bearer sends NO sigv4 flags" \
  "$(grep -c 'aws-sigv4' "$CURL_LOG" || true)" '0'

# sigv4 happy path via the static-key escape hatch (chain step 4): refs
# resolve exactly as under bearer, and the signing flags are on the wire.
: > "$CURL_LOG"
SIGV4_REFS=$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS" \
  payments typo-platform http://fake:7007 | jq -c '.refs')
assert_eq "sigv4 resolves refs (200 exists / 404 miss) like bearer" \
  "$SIGV4_REFS" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"domain":{"name":"payments","exists":true,"ref":"domain:default/payments"},"system":{"name":"typo-platform","exists":false}}'
assert_eq "sigv4 passes the signing flags with the right scope" \
  "$(grep -c -- '--aws-sigv4 aws:amz:us-east-1:execute-api' "$CURL_LOG")" '3'
assert_eq "sigv4 sends no Bearer header" \
  "$(grep -c 'Authorization: Bearer' "$CURL_LOG" || true)" '0'

# aws_service is overridable for non-API-Gateway fronting.
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=eu-west-2 LUNAR_VAR_AWS_SERVICE=lambda $STATIC_KEYS" \
  payments '' http://fake:7007 >/dev/null
assert_eq "aws_service override reaches the signature scope" \
  "$(grep -c -- '--aws-sigv4 aws:amz:eu-west-2:lambda' "$CURL_LOG")" '2'

# Temporary credentials must also send the session-token header.
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS LUNAR_SECRET_AWS_SESSION_TOKEN=tmptok" \
  payments '' http://fake:7007 >/dev/null
assert_eq "static session token is sent as x-amz-security-token" \
  "$(grep -c 'x-amz-security-token: tmptok' "$CURL_LOG")" '2'

# IRSA (chain step 1) wins over the static keys and self-refreshes.
: > "$CURL_LOG"
echo "mock-web-identity-token" > "$TEST_DIR/wit"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS MOCK_STS=1 AWS_ROLE_ARN=arn:aws:iam::123456789012:role/r AWS_WEB_IDENTITY_TOKEN_FILE=$TEST_DIR/wit" \
  payments '' http://fake:7007 >/dev/null
assert_eq "IRSA web-identity creds take precedence over static keys" \
  "$(grep -c -- '--user ASIAMOCKKEY:mocksecret' "$CURL_LOG")" '2'
assert_eq "IRSA session token is sent" \
  "$(grep -c 'x-amz-security-token: mocksessiontoken' "$CURL_LOG")" '2'

echo "Backstage collector aws_assume_role_arns (sts:AssumeRole hop) tests:"

OK_ROLE="arn:aws:iam::210987654321:role/backstage-api-reader"
DENIED_ROLE="arn:aws:iam::210987654321:role/denied-other-env"
DEAD_ROLE="arn:aws:iam::210987654321:role/unreachable"
ASSUMED_SIG='--user ASIAASSUMED:assumedsecret -H x-amz-security-token: assumedtoken'

# Negative control: unset means no STS hop, and the chain's own keys sign.
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS" payments '' http://fake:7007 >/dev/null
assert_eq "no aws_assume_role_arns -> no sts:AssumeRole call" \
  "$(grep -c -- 'Action=AssumeRole ' "$CURL_LOG" || true)" '0'

: > "$CURL_LOG"
assert_eq "an assumed role resolves refs (200 exists / 404 miss)" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-west-2 $STATIC_KEYS LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$OK_ROLE" \
     payments typo-platform http://fake:7007 | jq -c '.refs')" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"domain":{"name":"payments","exists":true,"ref":"domain:default/payments"},"system":{"name":"typo-platform","exists":false}}'
STS_CALL=$(grep -- 'Action=AssumeRole ' "$CURL_LOG" || true)
assert_eq "exactly one sts:AssumeRole call" \
  "$(grep -c -- 'Action=AssumeRole ' "$CURL_LOG" || true)" '1'
assert_eq "AssumeRole goes to the regional STS endpoint for aws_region" \
  "$(echo "$STS_CALL" | grep -c -- '--get https://sts.us-west-2.amazonaws.com/ ' || true)" '1'
assert_eq "AssumeRole is signed for sts with the chain's credentials" \
  "$(echo "$STS_CALL" | grep -c -- '--aws-sigv4 aws:amz:us-west-2:sts --user AKIATEST:secret123 ' || true)" '1'
assert_eq "AssumeRole names the role and the plugin's session" \
  "$(echo "$STS_CALL" | grep -c -- "RoleArn=$OK_ROLE --data-urlencode RoleSessionName=lunar-backstage-collector" || true)" '1'
assert_eq "keys without a session token send no x-amz-security-token to STS" \
  "$(echo "$STS_CALL" | grep -c 'x-amz-security-token' || true)" '0'
assert_eq "every lookup is signed with the assumed role's credentials" \
  "$(grep -c -- "--aws-sigv4 aws:amz:us-west-2:execute-api $ASSUMED_SIG http://fake:7007/" "$CURL_LOG" || true)" '3'
assert_eq "the chain's own keys never sign a lookup" \
  "$(grep 'fake:7007' "$CURL_LOG" | grep -c 'AKIATEST' || true)" '0'

# IRSA as the base: its temporary credentials (and their token) sign the hop.
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 MOCK_STS=1 AWS_ROLE_ARN=arn:aws:iam::123456789012:role/r AWS_WEB_IDENTITY_TOKEN_FILE=$TEST_DIR/wit LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$OK_ROLE" \
  payments '' http://fake:7007 >/dev/null 2>"$TEST_DIR/err"
assert_eq "IRSA credentials sign the AssumeRole call, token included" \
  "$(grep -- 'Action=AssumeRole ' "$CURL_LOG" | grep -c -- '--user ASIAMOCKKEY:mocksecret -H x-amz-security-token: mocksessiontoken' || true)" '1'
assert_eq "and the lookups are signed with the assumed role" \
  "$(grep -c -- "$ASSUMED_SIG http://fake:7007/" "$CURL_LOG" || true)" '2'
assert_eq "the auth log line shows both hops" \
  "$(grep -c 'credentials via irsa-web-identity+assume-role' "$TEST_DIR/err" || true)" '1'

# Temporary static keys carry their session token to STS, and only there.
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS LUNAR_SECRET_AWS_SESSION_TOKEN=tmptok LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$OK_ROLE" \
  payments '' http://fake:7007 >/dev/null
assert_eq "temporary base keys send their session token to STS" \
  "$(grep -- 'Action=AssumeRole ' "$CURL_LOG" | grep -c 'x-amz-security-token: tmptok' || true)" '1'
assert_eq "the base session token never reaches a lookup" \
  "$(grep 'fake:7007' "$CURL_LOG" | grep -c 'tmptok' || true)" '0'

# A list falls through a refused role and an unreachable STS to the first role
# that works. Set via the caller's env rather than $extra, which would
# word-split the spaces this case is about.
: > "$CURL_LOG"
LUNAR_VAR_AWS_ASSUME_ROLE_ARNS="$DENIED_ROLE, $DEAD_ROLE, $OK_ROLE" \
  run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS" \
  payments '' http://fake:7007 >/dev/null 2>"$TEST_DIR/err"
assert_eq "a list tries each role in order until one is assumed" \
  "$(grep -c -- 'Action=AssumeRole ' "$CURL_LOG" || true)" '3'
assert_eq "whitespace around list entries is ignored" \
  "$(grep -c -- "RoleArn=$OK_ROLE " "$CURL_LOG" || true)" '1'
assert_eq "the lookups are signed with the role that was assumed" \
  "$(grep -c -- "$ASSUMED_SIG http://fake:7007/" "$CURL_LOG" || true)" '2'
assert_eq "a refused role is logged by position and STS error code" \
  "$(grep -c 'aws_assume_role_arns role 1/3 not assumed (AccessDenied)' "$TEST_DIR/err" || true)" '1'
assert_eq "an unreachable STS is logged with the curl exit code" \
  "$(grep -c 'aws_assume_role_arns role 2/3 not assumed (request failed, curl exit 28)' "$TEST_DIR/err" || true)" '1'
assert_eq "no role ARN or account id reaches the log" \
  "$(grep -c -E '210987654321|111111111111|denied-other-env|backstage-api-reader' "$TEST_DIR/err" || true)" '0'

# A YAML block scalar puts one ARN per line, with no commas.
: > "$CURL_LOG"
LUNAR_VAR_AWS_ASSUME_ROLE_ARNS="$DENIED_ROLE
$OK_ROLE" run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS" \
  payments '' http://fake:7007 >/dev/null 2>&1
assert_eq "a newline-separated list is split like a comma-separated one" \
  "$(grep -c -- 'Action=AssumeRole ' "$CURL_LOG" || true) $(grep -c -- "$ASSUMED_SIG http://fake:7007/" "$CURL_LOG" || true)" '2 2'

: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$OK_ROLE,$DENIED_ROLE" \
  payments '' http://fake:7007 >/dev/null
assert_eq "roles after the first one assumed are never tried" \
  "$(grep -c -- 'Action=AssumeRole ' "$CURL_LOG" || true)" '1'

: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=,," \
  payments '' http://fake:7007 >/dev/null
assert_eq "a list of only separators is treated as unset" \
  "$(grep -c -- 'Action=AssumeRole ' "$CURL_LOG" || true)" '0'
assert_eq "so the chain's own keys sign the lookups" \
  "$(grep -c -- '--user AKIATEST:secret123 http://fake:7007/' "$CURL_LOG" || true)" '2'

: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$OK_ROLE" payments '' http://fake:7007 >/dev/null
assert_eq "bearer mode ignores aws_assume_role_arns" \
  "$(grep -c 'sts\.' "$CURL_LOG" || true)" '0'

echo "Backstage collector ref_lookup (by-name / by-query) tests:"

# Negative control first: an unset ref_lookup must keep hitting by-name and
# must NOT start sending by-query traffic. Without this a by-query regression
# could hide behind green by-query tests.
: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t" payments '' http://fake:7007 >/dev/null
assert_eq "default ref_lookup still uses by-name" \
  "$(grep -c '/catalog/entities/by-name/domain/default/payments' "$CURL_LOG")" '1'
assert_eq "default ref_lookup sends no by-query request" \
  "$(grep -c 'by-query' "$CURL_LOG" || true)" '0'

# by-query resolves both outcomes from the BODY, not the status: the mock
# answers 200 for every by-query request, so a miss can only come from an
# empty `.items`. Same `.refs` shape as by-name — policies are unaffected.
: > "$CURL_LOG"
BQ_REFS=$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" \
  payments typo-platform http://fake:7007 | jq -c '.refs')
assert_eq "by-query resolves exists (non-empty .items) + miss (empty .items)" \
  "$BQ_REFS" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"domain":{"name":"payments","exists":true,"ref":"domain:default/payments"},"system":{"name":"typo-platform","exists":false}}'
assert_eq "by-query calls the by-query endpoint with the entity filter" \
  "$(grep -c 'http://fake:7007/api/catalog/entities/by-query?limit=1&filter=kind%3Ddomain%2Cmetadata.namespace%3Ddefault%2Cmetadata.name%3Dpayments' "$CURL_LOG")" '1'
assert_eq "by-query filters on each reference's own kind" \
  "$(grep -c 'filter=kind%3Dsystem%2Cmetadata.namespace%3Ddefault%2Cmetadata.name%3Dtypo-platform' "$CURL_LOG")" '1'
# The grammar's own `=`/`,` go encoded too: curl < 8.14 mis-signs a literal `=`
# inside a query value under sigv4.
assert_eq "by-query sends no literal filter grammar on the wire" \
  "$(grep 'by-query' "$CURL_LOG" | grep -c 'filter=kind=' || true)" '0'
assert_eq "by-query sends no by-name request" \
  "$(grep -c 'by-name' "$CURL_LOG" || true)" '0'

# A qualified ns/name ref carries its own namespace into the filter.
: > "$CURL_LOG"
assert_eq "by-query keeps a qualified ref's own namespace" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" prod/payments '' http://fake:7007 compns | jq -c '.refs.domain')" \
  '{"name":"prod/payments","exists":true,"ref":"domain:prod/payments"}'
assert_eq "by-query puts that namespace in the filter, not the component's" \
  "$(grep -c 'metadata.namespace%3Dprod%2Cmetadata.name%3Dpayments' "$CURL_LOG")" '1'

# Non-definitive outcomes degrade exactly as they do under by-name.
assert_eq "by-query transient 5xx -> error marker, not exists" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" '' five http://fake:7007 | jq -c '.refs.system')" \
  '{"name":"five","error":"HTTP 502"}'
assert_eq "by-query connection error -> error marker" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" boom '' http://fake:7007 | jq -c '.refs.domain')" \
  '{"name":"boom","error":"request failed (curl exit 7)"}'

# The one that matters most. by-query reports "no match" as an empty result
# set, so a 200 we cannot read must NOT collapse to that: recording
# `exists: false` here would fail the user's policy over OUR inability to
# parse the response — a gateway login page would read as a missing domain.
assert_eq "by-query 200 with a non-JSON body -> error, NOT exists:false" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" login '' http://fake:7007 | jq -c '.refs.domain')" \
  '{"name":"login","error":"unparseable by-query response"}'
assert_eq "by-query 200 with no .items array -> error, NOT exists:false" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" noitems '' http://fake:7007 | jq -c '.refs.domain')" \
  '{"name":"noitems","error":"unparseable by-query response"}'

# Query injection. Backstage ORs repeated `filter` params, so an unescaped `&`
# in a declared reference could append a second filter and turn a miss into a
# hit on an unrelated entity. The `&` must arrive encoded inside the one param.
: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-query" 'a&filter=kind=system' '' http://fake:7007 >/dev/null
assert_eq "by-query percent-encodes the interpolated ref value" \
  "$(grep -c 'metadata.name%3Da%26filter%3Dkind%3Dsystem' "$CURL_LOG")" '1'
assert_eq "by-query does not inject a second filter param" \
  "$(grep -c '&filter=kind=system' "$CURL_LOG" || true)" '0'

# by-query composes with the other two deployment-shape inputs: sigv4 signing
# and a gateway that strips the /api hop.
: > "$CURL_LOG"
assert_eq "by-query + sigv4 + root-mounted API resolves the ref" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 LUNAR_VAR_REF_LOOKUP=by-query LUNAR_VAR_API_PATH_PREFIX= $STATIC_KEYS" \
     payments '' http://fake:7007 | jq -c '.refs.domain')" \
  '{"name":"payments","exists":true,"ref":"domain:default/payments"}'
assert_eq "by-query + sigv4 signs the by-query URL at the root path" \
  "$(grep -c 'http://fake:7007/catalog/entities/by-query?limit=1&filter=kind%3Ddomain' "$CURL_LOG")" '1'
assert_eq "by-query + sigv4 passes the signing flags" \
  "$(grep -c -- '--aws-sigv4 aws:amz:us-east-1:execute-api' "$CURL_LOG")" '2'
assert_eq "by-query + sigv4 sends no Bearer header" \
  "$(grep -c 'Authorization: Bearer' "$CURL_LOG" || true)" '0'

# --- Degrade, don't fail --------------------------------------------------
# The whole point of the collector-vs-cataloger divergence: an auth problem
# must never cost us the parse/lint results. Each case asserts BOTH that the
# ref degraded to {name, error} AND that the lint output survived intact.
assert_degraded() {
  local desc="$1" out="$2" want_err="$3"
  assert_eq "$desc -> ref carries the error" \
    "$(echo "$out" | jq -c '.refs.domain')" \
    "{\"name\":\"payments\",\"error\":\"$want_err\"}"
  assert_eq "$desc -> .refs.checked still true" \
    "$(echo "$out" | jq -c '.refs.checked')" 'true'
  assert_eq "$desc -> parse/lint output preserved" \
    "$(echo "$out" | jq -c '{valid, kind, owner:.spec.owner}')" \
    '{"valid":true,"kind":"Component","owner":"team-demo"}'
}

assert_degraded "sigv4 without aws_region" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 $STATIC_KEYS" payments '' http://fake:7007)" \
  "aws_region required for sigv4"

assert_degraded "sigv4 with no resolvable credentials" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1" payments '' http://fake:7007)" \
  "sigv4 credential resolution failed"

assert_degraded "no role in aws_assume_role_arns can be assumed" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$DENIED_ROLE,$DEAD_ROLE" payments '' http://fake:7007)" \
  "sts:AssumeRole failed for every role in aws_assume_role_arns"

: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 $STATIC_KEYS LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=$DENIED_ROLE" payments '' http://fake:7007 >/dev/null
assert_eq "a failed AssumeRole makes no Backstage request" \
  "$(grep -c 'fake:7007' "$CURL_LOG" || true)" '0'

assert_degraded "invalid auth_mode" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=oauth2" payments '' http://fake:7007)" \
  "invalid auth_mode 'oauth2' (expected 'bearer' or 'sigv4')"

assert_degraded "invalid ref_lookup" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-id" payments '' http://fake:7007)" \
  "invalid ref_lookup 'by-id' (expected 'by-name' or 'by-query')"

# Both misconfigured: the auth message wins, since an unresolvable credential
# is the more fundamental fault and naming it first is the more useful hint.
assert_degraded "invalid auth_mode outranks invalid ref_lookup" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=oauth2 LUNAR_VAR_REF_LOOKUP=by-id" payments '' http://fake:7007)" \
  "invalid auth_mode 'oauth2' (expected 'bearer' or 'sigv4')"

# A degraded run must not fire the request it knows cannot succeed.
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 $STATIC_KEYS" payments '' http://fake:7007 >/dev/null
assert_eq "degraded run makes no Backstage request" \
  "$(grep -c 'fake:7007' "$CURL_LOG" || true)" '0'

: > "$CURL_LOG"
run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=t LUNAR_VAR_REF_LOOKUP=by-id" payments '' http://fake:7007 >/dev/null
assert_eq "invalid ref_lookup makes no Backstage request" \
  "$(grep -c 'fake:7007' "$CURL_LOG" || true)" '0'

# aws_region falls back to the ambient AWS_REGION (IRSA sets it in-cluster).
: > "$CURL_LOG"
run_full "LUNAR_VAR_AUTH_MODE=sigv4 AWS_REGION=ap-south-1 $STATIC_KEYS" payments '' http://fake:7007 >/dev/null
assert_eq "aws_region falls back to the AWS_REGION env var" \
  "$(grep -c -- '--aws-sigv4 aws:amz:ap-south-1:execute-api' "$CURL_LOG")" '2'

# Auth mode is irrelevant when the feature is off — still no network at all.
: > "$CURL_LOG"
assert_eq "sigv4 with no backstage_url writes no .refs" \
  "$(run_full "LUNAR_VAR_AUTH_MODE=sigv4" payments payment-platform '' | jq -c '.refs')" \
  'null'
assert_eq "sigv4 with no backstage_url makes no requests at all" \
  "$(wc -l < "$CURL_LOG" | tr -d ' ')" '0'

# --- Transitive domain: component -> its system -> that system's domain ----
# A Component has no domain of its own in the Backstage model, so this is the
# only way to answer "is my domain real?" for an ordinary Component file.
echo
echo "Transitive system -> domain tests:"

for mode in by-name by-query; do
  MODE_ENV="LUNAR_SECRET_BACKSTAGE_TOKEN=test-token LUNAR_VAR_REF_LOOKUP=$mode"

  # The customer case: the system resolves, but the domain IT belongs to does
  # not. `system-exists` is happy; only the transitive entry catches this.
  DANGLING=$(run_full "$MODE_ENV" '' dangling-system http://fake:7007 | jq -c '.refs')
  assert_eq "[$mode] system resolves but its domain is missing -> exists:false" \
    "$(echo "$DANGLING" | jq -c '.system_domain')" \
    '{"name":"typo-domain","exists":false,"via_system":"dangling-system"}'
  assert_eq "[$mode] a dangling system domain leaves system-exists passing" \
    "$(echo "$DANGLING" | jq -c '.system.exists')" 'true'
  assert_eq "[$mode] a system with a dangling domain still declares one" \
    "$(echo "$DANGLING" | jq -c '.system.has_domain')" 'true'
  assert_eq "[$mode] the component declares no spec.domain, so .refs.domain stays absent" \
    "$(echo "$DANGLING" | jq -c 'has("domain")')" 'false'

  # A failed lookup of that domain is an error, never a missing domain: the
  # policy fails a missing one and skips an error.
  assert_eq "[$mode] errored domain lookup -> error marker, not exists:false" \
    "$(run_full "$MODE_ENV" '' flaky-system http://fake:7007 | jq -c '.refs.system_domain')" \
    '{"name":"five","error":"HTTP 502","via_system":"flaky-system"}'

  # Healthy chain.
  HEALTHY=$(run_full "$MODE_ENV" '' payment-platform http://fake:7007 | jq -c '.refs')
  assert_eq "[$mode] healthy chain -> exists:true" \
    "$(echo "$HEALTHY" | jq -c '.system_domain')" \
    '{"name":"payments","exists":true,"ref":"domain:default/payments","via_system":"payment-platform"}'
  assert_eq "[$mode] healthy chain -> has_domain:true" \
    "$(echo "$HEALTHY" | jq -c '.system')" \
    '{"name":"payment-platform","exists":true,"ref":"system:default/payment-platform","has_domain":true}'

  # A System that belongs to no domain has nothing to resolve, so no
  # system_domain entry — but it is recorded, for `system-domain-set`.
  NODOMAIN=$(run_full "$MODE_ENV" '' team-nodomain http://fake:7007 | jq -c '.refs')
  assert_eq "[$mode] system belonging to no domain writes no system_domain" \
    "$(echo "$NODOMAIN" | jq -c 'has("system_domain")')" 'false'
  assert_eq "[$mode] system belonging to no domain -> has_domain:false" \
    "$(echo "$NODOMAIN" | jq -c '.system')" \
    '{"name":"team-nodomain","exists":true,"ref":"system:default/team-nodomain","has_domain":false}'

  # An unresolvable system has no entity to read a domain off, and the failure
  # is already `system-exists`'s to report — don't double-report it.
  assert_eq "[$mode] missing system writes no system_domain" \
    "$(run_full "$MODE_ENV" '' typo-system http://fake:7007 | jq -c '.refs | has("system_domain")')" \
    'false'
  assert_eq "[$mode] missing system records no has_domain" \
    "$(run_full "$MODE_ENV" '' typo-system http://fake:7007 | jq -c '.refs.system')" \
    '{"name":"typo-system","exists":false}'

  # A transient failure resolving the system stops the hop too.
  assert_eq "[$mode] errored system lookup writes no system_domain" \
    "$(run_full "$MODE_ENV" '' five http://fake:7007 | jq -c '.refs | has("system_domain")')" \
    'false'
  assert_eq "[$mode] errored system lookup records no has_domain" \
    "$(run_full "$MODE_ENV" '' five http://fake:7007 | jq -c '.refs.system | has("has_domain")')" \
    'false'

  # A bare spec.domain on the System resolves against the SYSTEM's namespace,
  # not the component's — they can differ.
  : > "$CURL_LOG"
  run_full "$MODE_ENV" '' other-ns/remote-system http://fake:7007 comp-ns >/dev/null
  assert_eq "[$mode] the domain hop uses the system's namespace, not the component's" \
    "$(grep -c 'other-ns' "$CURL_LOG")" '2'
  assert_eq "[$mode] and never looks the domain up in the component's namespace" \
    "$(grep -c 'domain/comp-ns/' "$CURL_LOG" || true)" '0'
done

# A by-name 200 whose body isn't an entity (a gateway login page): the system
# counts as found, but "belongs to no domain" must not be inferred from a body
# that couldn't be read.
assert_eq "an unreadable System body records no has_domain" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=test-token" '' login http://fake:7007 | jq -c '.refs')" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"system":{"name":"login","exists":true}}'
assert_eq "a JSON body that isn't an entity records no has_domain" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=test-token" '' gatewayerr http://fake:7007 | jq -c '.refs')" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"system":{"name":"gatewayerr","exists":true}}'
assert_eq "a null body records no has_domain" \
  "$(run_full "LUNAR_SECRET_BACKSTAGE_TOKEN=test-token" '' nullbody http://fake:7007 | jq -c '.refs')" \
  '{"checked":true,"entity":{"kind":"Component","name":"demo","exists":true,"ref":"component:default/demo"},"system":{"name":"nullbody","exists":true}}'

# The transitive entry is additive: a `kind: System` catalog file still gets its
# own `.refs.domain` from spec.domain, unchanged by any of the above.
assert_eq "kind:System file still reports its own dangling spec.domain" \
  "$(run_collect_url http://fake:7007 <<'EOF' | jq -c '.refs'
apiVersion: backstage.io/v1alpha1
kind: System
metadata: {name: orphan-system}
spec: {owner: team-demo, domain: typo-domain}
EOF
)" \
  '{"checked":true,"entity":{"kind":"System","name":"orphan-system","exists":true,"ref":"system:default/orphan-system"},"domain":{"name":"typo-domain","exists":false}}'

# --- Monorepo: a subdirectory component reading a shared ancestor file -----
echo
echo "Live entity (refs.entity, ref, annotations) tests:"

annotated_file() {
  cat <<EOF
apiVersion: backstage.io/v1alpha1
kind: Component
metadata:
  name: ${1:-annotated-svc}
  ${2:+namespace: $2}
spec: {type: service, owner: team-demo, lifecycle: production, system: annotated-platform}
EOF
}

for mode in by-name by-query; do
  LIVE=$(annotated_file | LUNAR_VAR_REF_LOOKUP=$mode run_collect_url http://fake:7007 | jq -c '.refs')
  assert_eq "[$mode] the component's own entity is looked up, with its annotations" \
    "$(echo "$LIVE" | jq -c '.entity')" \
    '{"kind":"Component","name":"annotated-svc","exists":true,"ref":"component:default/annotated-svc","annotations":{"test/kind":"component"}}'
  assert_eq "[$mode] the System keeps its own annotations" \
    "$(echo "$LIVE" | jq -c '.system | {ref, annotations}')" \
    '{"ref":"system:default/annotated-platform","annotations":{"test/kind":"system"}}'
  assert_eq "[$mode] the System's Domain keeps its own annotations" \
    "$(echo "$LIVE" | jq -c '.system_domain | {ref, annotations, via_system}')" \
    '{"ref":"domain:default/annotated-domain","annotations":{"test/kind":"domain"},"via_system":"annotated-platform"}'
done

: > "$CURL_LOG"
assert_eq "the entity is looked up in its own namespace" \
  "$(annotated_file annotated-svc ops | run_collect_url http://fake:7007 | jq -c '.refs.entity.ref')" \
  '"component:ops/annotated-svc"'
assert_eq "by its kind, namespace and name" \
  "$(grep -c 'http://fake:7007/api/catalog/entities/by-name/component/ops/annotated-svc' "$CURL_LOG")" '1'

assert_eq "an entity missing from the catalog is a miss" \
  "$(annotated_file typo-svc | run_collect_url http://fake:7007 | jq -c '.refs.entity')" \
  '{"kind":"Component","name":"typo-svc","exists":false}'
assert_eq "a failed entity lookup records the error" \
  "$(annotated_file five | run_collect_url http://fake:7007 | jq -c '.refs.entity')" \
  '{"kind":"Component","name":"five","error":"HTTP 502"}'
assert_eq "a setup error is recorded on the entity too" \
  "$(annotated_file | LUNAR_VAR_AUTH_MODE=oauth2 run_collect_url http://fake:7007 2>/dev/null | jq -c '.refs.entity')" \
  '{"kind":"Component","name":"annotated-svc","error":"invalid auth_mode '"'"'oauth2'"'"' (expected '"'"'bearer'"'"' or '"'"'sigv4'"'"')"}'
assert_eq "no backstage_url: no lookup, no .refs" \
  "$(annotated_file | run_collect | jq -c '.refs')" 'null'

echo "Monorepo ancestor catalog file tests:"

# $MONO is a repo root holding the shared fixture. Its `.git` is a file whose
# gitdir doesn't exist, like the hub's per-snippet worktree seen from a box
# where git can't resolve it, so the `.git` walk (not git) finds the root.
MONO="$TEST_DIR/repos/monorepo"
make_mono() {
  rm -rf "$TEST_DIR/repos"
  mkdir -p "$MONO"
  echo "gitdir: $TEST_DIR/no-such-gitdir" > "$MONO/.git"
  cp "$SCRIPT_DIR/test/fixtures/monorepo-catalog-info.yaml" "$MONO/catalog-info.yaml"
}

# mono_main <subdir> [KEY=VALUE ...] — main.sh from $MONO/<subdir> with only the
# given inputs (the rest at their defaults), component id
# github.com/acme/monorepo/<subdir> unless overridden. Emits the collected
# object, or nothing when the collector wrote nothing.
mono_main() {
  local sub="$1"
  shift
  mkdir -p "$MONO/$sub"
  ( cd "$MONO/$sub" \
    && env PATH="$MOCK:$PATH" \
       LUNAR_VAR_PATHS="catalog-info.yaml,catalog-info.yml" \
       LUNAR_VAR_BACKSTAGE_URL="" \
       LUNAR_COMPONENT_ID="github.com/acme/monorepo/$sub" \
       "$@" \
       bash "$SCRIPT_DIR/main.sh" )
}

# The lookup is opt-in, so most cases run with it on: search_parent_dirs plus
# source-location matching. Later KEY=VALUE arguments override these.
LOOKUP_ON=(LUNAR_VAR_SEARCH_PARENT_DIRS=true LUNAR_VAR_MATCH_SOURCE_LOCATION=true)
run_mono() {
  local sub="$1"
  shift
  mono_main "$sub" "${LOOKUP_ON[@]}" "$@" 2>/dev/null
}

names() { jq -c '[.entities[].metadata.name]'; }
LINKS_ON=LUNAR_VAR_MATCH_LINKS=true

make_mono
assert_eq "the parent lookup is off by default" \
  "$(mono_main services/payments 2>/dev/null | wc -c | tr -d ' ')" '0'
assert_eq "and stays quiet" \
  "$({ mono_main services/payments >/dev/null; } 2>&1 | wc -c | tr -d ' ')" '0'
assert_eq "search_parent_dirs alone matches nothing" \
  "$(mono_main services/payments LUNAR_VAR_SEARCH_PARENT_DIRS=true 2>/dev/null | wc -c | tr -d ' ')" '0'
assert_eq "and logs why" \
  "$({ mono_main services/payments LUNAR_VAR_SEARCH_PARENT_DIRS=true >/dev/null; } 2>&1 | grep -c 'both off')" '1'

OUT=$(run_mono services/payments)
assert_eq "source-location picks the dir's entities from the root file" \
  "$(echo "$OUT" | names)" '["payments-api","payments-grpc"]'
assert_eq "the primary is the dir's Component, path points up at the shared file" \
  "$(echo "$OUT" | jq -c '{name: .metadata.name, owner: .spec.owner, path}')" \
  '{"name":"payments-api","owner":"team-payments","path":"../../catalog-info.yaml"}'
assert_eq "another dir's bad entity doesn't fail this component" \
  "$(echo "$OUT" | jq -c '.valid')" 'true'

assert_eq "links are off by default" \
  "$(run_mono services/web | wc -c | tr -d ' ')" '0'
assert_eq "match_links matches when source-location only names the repo root" \
  "$(run_mono services/web "$LINKS_ON" | names)" '["web-frontend"]'
assert_eq "an entity whose source-location names another dir isn't matched by its link" \
  "$(run_mono services/docs "$LINKS_ON" | names)" '["docs-site"]'
assert_eq "with match_source_location off, links decide for every entity" \
  "$(run_mono services/web "$LINKS_ON" LUNAR_VAR_MATCH_SOURCE_LOCATION=false | names)" \
  '["web-frontend","docs-site"]'
assert_eq "with match_source_location off, source-location alone matches nothing" \
  "$(run_mono services/payments "$LINKS_ON" LUNAR_VAR_MATCH_SOURCE_LOCATION=false | wc -c | tr -d ' ')" '0'
assert_eq "search_parent_dirs=false reads only the component's own dir" \
  "$(run_mono services/payments LUNAR_VAR_SEARCH_PARENT_DIRS=false | wc -c | tr -d ' ')" '0'

WORKER=$(run_mono services/worker)
assert_eq "the selected entity's own lint errors still count" \
  "$(echo "$WORKER" | jq -c '.valid')" 'false'
assert_eq "its error names its document in the shared file" \
  "$(echo "$WORKER" | jq -r '.errors[0].message' | grep -c "^document 5 (Component 'broken-worker')")" '1'

assert_eq "a dir no entity points at collects nothing" \
  "$(run_mono services/unlisted | wc -c | tr -d ' ')" '0'

assert_eq "the root component still reads the whole file, unfiltered" \
  "$(run_mono . LUNAR_COMPONENT_ID=github.com/acme/monorepo | jq -c '{name: .metadata.name, n: (.entities | length), path}')" \
  '{"name":"monorepo-root","n":6,"path":"catalog-info.yaml"}'

# A file in the component's own directory is used as-is — nothing filtered.
mkdir -p "$MONO/services/payments"
printf '%s\n' 'apiVersion: backstage.io/v1alpha1' 'kind: Component' \
  'metadata: {name: local-payments}' 'spec: {owner: team-local, lifecycle: production}' \
  > "$MONO/services/payments/catalog-info.yaml"
assert_eq "the component's own file wins over the shared one" \
  "$(run_mono services/payments | jq -c '{name: .metadata.name, path}')" \
  '{"name":"local-payments","path":"catalog-info.yaml"}'
assert_eq "and is read with every input at its default" \
  "$(mono_main services/payments 2>/dev/null | jq -c '{name: .metadata.name, path}')" \
  '{"name":"local-payments","path":"catalog-info.yaml"}'

# The nearest ancestor wins over the root.
make_mono
mkdir -p "$MONO/services"
sed 's/payments-api/mid-level-payments/' "$SCRIPT_DIR/test/fixtures/monorepo-catalog-info.yaml" \
  > "$MONO/services/catalog-info.yml"
assert_eq "the nearest ancestor file wins" \
  "$(run_mono services/payments | jq -c '{name: .metadata.name, path}')" \
  '{"name":"mid-level-payments","path":"../catalog-info.yml"}'

# The walk stops at the repo root: a file above it is never read.
make_mono
mv "$MONO/catalog-info.yaml" "$TEST_DIR/repos/catalog-info.yaml"
assert_eq "no file at or below the repo root collects nothing" \
  "$(run_mono services/payments | wc -c | tr -d ' ')" '0'

# No repo root found: no walk at all.
make_mono
rm "$MONO/.git"
assert_eq "without a .git to find the repo root there is no walk" \
  "$(run_mono services/payments | wc -c | tr -d ' ')" '0'

# URLs only match the component's own repo, taken from its id.
make_mono
assert_eq "a component of another repo doesn't match this repo's URLs" \
  "$(run_mono services/payments LUNAR_COMPONENT_ID=github.com/acme/other/services/payments | wc -c | tr -d ' ')" '0'
assert_eq "an id that doesn't end in the dir disables the walk" \
  "$(run_mono services/payments LUNAR_COMPONENT_ID=github.com/acme/monorepo/elsewhere | wc -c | tr -d ' ')" '0'

# GitLab ids put `/-/` before the subdir; the repo is what precedes it, so
# GitLab's older dash-less tree URLs match too.
make_mono
GL=gitlab.com/acme/platform/monorepo
printf '%s\n' 'apiVersion: backstage.io/v1alpha1' 'kind: Component' 'metadata:' '  name: gl-api' \
  '  annotations:' "    backstage.io/source-location: url:https://$GL/-/tree/main/services/api/" \
  'spec: {owner: team-api, lifecycle: production}' '---' \
  'apiVersion: backstage.io/v1alpha1' 'kind: Component' 'metadata:' '  name: gl-legacy' \
  '  annotations:' "    backstage.io/source-location: url:https://$GL/tree/main/services/legacy/" \
  'spec: {owner: team-legacy, lifecycle: production}' > "$MONO/catalog-info.yaml"
assert_eq "a GitLab component id matches a GitLab tree URL" \
  "$(run_mono services/api LUNAR_COMPONENT_ID=$GL/-/services/api | names)" '["gl-api"]'
assert_eq "and a dash-less GitLab tree URL" \
  "$(run_mono services/legacy LUNAR_COMPONENT_ID=$GL/-/services/legacy | names)" '["gl-legacy"]'

# An unparseable shared file is reported against the path that was read.
make_mono
printf 'kind: [unclosed\n' > "$MONO/catalog-info.yaml"
assert_eq "an unparseable shared file is reported with its path" \
  "$(run_mono services/payments | jq -c '{valid, path}')" \
  '{"valid":false,"path":"../../catalog-info.yaml"}'

# Referential integrity runs on the selected entity.
make_mono
assert_eq "refs resolve from the selected entity's spec" \
  "$(run_mono services/payments LUNAR_VAR_BACKSTAGE_URL=http://fake:7007 LUNAR_SECRET_BACKSTAGE_TOKEN=t | jq -c '.refs.system')" \
  '{"name":"payment-platform","exists":true,"ref":"system:default/payment-platform","has_domain":true}'

# Real git resolves the root when it can (the hub's worktrees have git).
if command -v git >/dev/null 2>&1; then
  make_mono
  rm "$MONO/.git"
  git -C "$MONO" init -q
  assert_eq "git rev-parse finds the repo root" \
    "$(run_mono services/payments | names)" '["payments-api","payments-grpc"]'
else
  echo "  skip: git not installed, rev-parse path not exercised"
fi

echo "catalog_api_fallback tests:"

# run_fallback <meta-json> [KEY=VALUE ...] — main.sh in a directory with no
# catalog file, catalog_api_fallback on and backstage_url set unless overridden.
# Emits the collected object, or nothing when the collector wrote nothing.
run_fallback() {
  local meta="$1"
  shift
  local wd="$TEST_DIR/fb"
  rm -rf "$wd"; mkdir -p "$wd"
  : > "$CURL_LOG"
  ( cd "$wd" \
    && env PATH="$MOCK:$PATH" \
       LUNAR_VAR_PATHS="catalog-info.yaml,catalog-info.yml" \
       LUNAR_VAR_BACKSTAGE_URL="http://fake:7007" \
       LUNAR_VAR_CATALOG_API_FALLBACK=true \
       LUNAR_SECRET_BACKSTAGE_TOKEN=test-token \
       LUNAR_COMPONENT_META="$meta" \
       "$@" \
       bash "$SCRIPT_DIR/main.sh" 2>"$TEST_DIR/fb.err" )
}
lookups() { grep -c '/catalog/entities/' "$CURL_LOG" || true; }
REF='{"backstage/entity-ref":"component:default/withsys-app"}'

assert_eq "off by default: a ref in meta is ignored, nothing written" \
  "$(run_fallback "$REF" LUNAR_VAR_CATALOG_API_FALLBACK=)" ''
assert_eq "off by default: no Backstage request" "$(lookups)" '0'
assert_eq "no backstage/entity-ref meta: nothing written" \
  "$(run_fallback '{"pagerduty/service-id":"P1"}')" ''
assert_eq "no meta at all: nothing written" "$(run_fallback '')" ''
assert_eq "no meta: no Backstage request" "$(lookups)" '0'
assert_eq "a non-string ref is no ref" "$(run_fallback '{"backstage/entity-ref":{"name":"x"}}')" ''
assert_eq "meta that isn't JSON is no ref" "$(run_fallback 'not json')" ''
assert_eq "no backstage_url: nothing written" \
  "$(run_fallback "$REF" LUNAR_VAR_BACKSTAGE_URL=)" ''
assert_eq "no backstage_url: no request, and says why" \
  "$(lookups) $(grep -c 'needs backstage_url' "$TEST_DIR/fb.err")" '0 1'

OUT=$(run_fallback "$REF")
assert_eq "a hit writes the entity, hoisted like a file's primary entity" \
  "$(echo "$OUT" | jq -c '[.apiVersion, .kind, .metadata.name, .spec.owner, .spec.system]')" \
  '["backstage.io/v1alpha1","Component","withsys-app","team-fb","annotated-sys"]'
assert_eq "no file-only fields, and relations/status dropped" \
  "$(echo "$OUT" | jq -c '[has("path"), has("valid"), has("errors"), has("entities"), has("relations"), has("status")]')" \
  '[false,false,false,false,false,false]'
assert_eq "refs.entity is the fetched entity, with ref and annotations" \
  "$(echo "$OUT" | jq -c '.refs.entity | [.kind, .name, .exists, .ref, .annotations["pagerduty.com/service-id"]]')" \
  '["Component","withsys-app",true,"component:default/withsys-app","PFB0001"]'
assert_eq "the System and Domain hops run off the fetched spec" \
  "$(echo "$OUT" | jq -c '[.refs.checked, .refs.system.exists, .refs.system_domain.name, .refs.system_domain.via_system]')" \
  '[true,true,"annotated-domain","annotated-sys"]'
assert_eq "one lookup for the entity, then the System and its Domain" "$(lookups)" '3'
assert_eq "the entity lookup is by-name for its kind, namespace and name" \
  "$(grep -c '/by-name/component/default/withsys-app' "$CURL_LOG")" '1'

assert_eq "a bare name defaults to component in the default namespace" \
  "$(run_fallback '{"backstage/entity-ref":"withsys-app"}' | jq -c '.refs.entity.ref')" '"component:default/withsys-app"'
run_fallback '{"backstage/entity-ref":" Component:ns2/withsys-app "}' > /dev/null
assert_eq "an explicit kind and namespace are used, kind lowercased, spaces trimmed" \
  "$(grep -c '/by-name/component/ns2/withsys-app' "$CURL_LOG")" '1'

BYQ=$(run_fallback "$REF" LUNAR_VAR_REF_LOOKUP=by-query)
assert_eq "by-query writes the same shape as by-name" \
  "$(echo "$BYQ" | jq -cS 'del(.refs)')" "$(echo "$OUT" | jq -cS 'del(.refs)')"
assert_eq "by-query records the same refs" \
  "$(echo "$BYQ" | jq -cS '.refs')" "$(echo "$OUT" | jq -cS '.refs')"
assert_eq "by-query filters on the ref's kind, namespace and name" \
  "$(grep -c 'filter=kind%3Dcomponent%2Cmetadata.namespace%3Ddefault%2Cmetadata.name%3Dwithsys-app' "$CURL_LOG")" '1'

SIGV4_FB=(LUNAR_VAR_AUTH_MODE=sigv4 LUNAR_VAR_AWS_REGION=us-east-1 LUNAR_VAR_REF_LOOKUP=by-query
  MOCK_STS=1 AWS_ROLE_ARN=arn:aws:iam::123456789012:role/r AWS_WEB_IDENTITY_TOKEN_FILE="$TEST_DIR/wit")
assert_eq "by-query + SigV4 fetches the entity" \
  "$(run_fallback "$REF" "${SIGV4_FB[@]}" | jq -c '.metadata.name')" '"withsys-app"'
assert_eq "every fallback lookup is SigV4-signed" \
  "$(grep '/catalog/entities/' "$CURL_LOG" | grep -c -- '--aws-sigv4 aws:amz:us-east-1:execute-api')" '3'
assert_eq "an assumed role signs the fallback lookup too" \
  "$(run_fallback "$REF" "${SIGV4_FB[@]}" LUNAR_VAR_AWS_ASSUME_ROLE_ARNS=arn:aws:iam::210987654321:role/ok-reader | jq -c '.metadata.name')" '"withsys-app"'

for case in "by-name typo-app" "by-query typo-app" "by-name five" "by-name boom" "by-name login" \
            "by-name gatewayerr" "by-name nullbody" "by-query five" "by-query login" "by-query noitems"; do
  mode="${case% *}"; name="${case#* }"
  assert_eq "$mode $name: nothing written" \
    "$(run_fallback "{\"backstage/entity-ref\":\"$name\"}" LUNAR_VAR_REF_LOOKUP="$mode")" ''
done
run_fallback '{"backstage/entity-ref":"typo-app"}' > /dev/null
assert_eq "a miss says the entity isn't in the catalog" \
  "$(grep -c "Couldn't fetch typo-app from the Backstage catalog (not in the catalog)" "$TEST_DIR/fb.err")" '1'
run_fallback '{"backstage/entity-ref":"five"}' > /dev/null
assert_eq "a 5xx names the error" "$(grep -c '(HTTP 502); nothing collected' "$TEST_DIR/fb.err")" '1'
assert_eq "sigv4 without a region: nothing written, and says why" \
  "$(run_fallback "$REF" LUNAR_VAR_AUTH_MODE=sigv4 AWS_REGION= AWS_DEFAULT_REGION=) $(grep -c 'aws_region required for sigv4); nothing collected' "$TEST_DIR/fb.err")" ' 1'
assert_eq "an invalid auth_mode: nothing written" \
  "$(run_fallback "$REF" LUNAR_VAR_AUTH_MODE=oauth2)" ''
assert_eq "by-query escapes a ref that tries to add a filter" \
  "$(run_fallback '{"backstage/entity-ref":"x&filter=kind=system"}' LUNAR_VAR_REF_LOOKUP=by-query > /dev/null; grep -c 'metadata.name%3Dx%26filter%3Dkind%3Dsystem' "$CURL_LOG")" '1'

FILE_OUT=$(cd "$TEST_DIR" && mkdir -p fbfile && cd fbfile && printf 'apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: from-file\nspec:\n  owner: team-file\n' > catalog-info.yaml \
  && env PATH="$MOCK:$PATH" LUNAR_VAR_PATHS="catalog-info.yaml" LUNAR_VAR_BACKSTAGE_URL="http://fake:7007" \
     LUNAR_VAR_CATALOG_API_FALLBACK=true LUNAR_COMPONENT_META="$REF" bash "$SCRIPT_DIR/main.sh" 2>/dev/null)
assert_eq "a local file wins over the fallback" \
  "$(echo "$FILE_OUT" | jq -c '[.path, .metadata.name, .refs.entity.name]')" '["catalog-info.yaml","from-file","from-file"]'

make_mono
assert_eq "a parent file with no entity for this directory falls back" \
  "$(mono_main services/unlisted "${LOOKUP_ON[@]}" LUNAR_VAR_BACKSTAGE_URL=http://fake:7007 \
     LUNAR_VAR_CATALOG_API_FALLBACK=true LUNAR_COMPONENT_META="$REF" 2>/dev/null | jq -c '[has("path"), .metadata.name]')" \
  '[false,"withsys-app"]'
assert_eq "a parent file that describes this directory wins" \
  "$(mono_main services/payments "${LOOKUP_ON[@]}" LUNAR_VAR_BACKSTAGE_URL=http://fake:7007 \
     LUNAR_VAR_CATALOG_API_FALLBACK=true LUNAR_COMPONENT_META="$REF" 2>/dev/null | jq -c '.path')" \
  '"../../catalog-info.yaml"'

assert_eq "the no-file fallback marks its entity as fetched" \
  "$(run_fallback "$REF" | jq -c '.entity_source')" '"catalog-api"'

echo "Location-only catalog file tests:"

LOCREPO="$TEST_DIR/repos/shop"
# loc_main <subdir> <catalog-info.yaml> <meta-json> [KEY=VALUE ...] — main.sh
# from $LOCREPO/<subdir> (. for the root) with that catalog file, component id
# github.com/acme/shop[/<subdir>], catalog_api_fallback on and backstage_url set
# unless overridden. Emits the collected object.
loc_main() {
  local sub="$1" content="$2" meta="$3" id="github.com/acme/shop"
  shift 3
  rm -rf "$LOCREPO"
  mkdir -p "$LOCREPO/$sub"
  echo "gitdir: $TEST_DIR/no-such-gitdir" > "$LOCREPO/.git"
  printf '%s\n' "$content" > "$LOCREPO/$sub/catalog-info.yaml"
  [ "$sub" = . ] || id="$id/$sub"
  : > "$CURL_LOG"
  ( cd "$LOCREPO/$sub" \
    && env PATH="$MOCK:$PATH" \
       LUNAR_VAR_PATHS="catalog-info.yaml,catalog-info.yml" \
       LUNAR_VAR_BACKSTAGE_URL="http://fake:7007" \
       LUNAR_VAR_CATALOG_API_FALLBACK=true \
       LUNAR_SECRET_BACKSTAGE_TOKEN=test-token \
       LUNAR_COMPONENT_ID="$id" \
       LUNAR_COMPONENT_META="$meta" \
       "$@" \
       bash "$SCRIPT_DIR/main.sh" 2>"$TEST_DIR/loc.err" )
}
FALLBACK_OFF=LUNAR_VAR_CATALOG_API_FALLBACK=

LOCATION='apiVersion: backstage.io/v1alpha1
kind: Location
metadata:
  name: shop-services
spec:
  targets:
    - ./services/cart/catalog-info.yaml
    - ./services/checkout/catalog-info.yaml'

OUT=$(loc_main . "$LOCATION" "$REF")
assert_eq "the ref's Component replaces the Location" \
  "$(echo "$OUT" | jq -c '[.kind, .metadata.name, .spec.owner, .entity_source]')" \
  '["Component","withsys-app","team-fb","catalog-api"]'
assert_eq "the file's path, valid, errors and entities[] stay" \
  "$(echo "$OUT" | jq -c '[.path, .valid, .errors, [.entities[].kind], has("relations")]')" \
  '["catalog-info.yaml",true,[],["Location"],false]'
assert_eq "refs.entity is the Component, and the hops run off its spec" \
  "$(echo "$OUT" | jq -c '.refs | [.entity.ref, .entity.annotations["pagerduty.com/service-id"], .system.exists, .system_domain.via_system]')" \
  '["component:default/withsys-app","PFB0001",true,"annotated-sys"]'
assert_eq "the Location itself isn't looked up" "$(grep -c '/by-name/location/' "$CURL_LOG")" '0'
assert_eq "and the log says why" \
  "$(grep -c 'catalog-info.yaml holds only a Location; judging component:default/withsys-app' "$TEST_DIR/loc.err")" '1'
assert_eq "by-query writes the same" \
  "$(loc_main . "$LOCATION" "$REF" LUNAR_VAR_REF_LOOKUP=by-query | jq -cS .)" "$(echo "$OUT" | jq -cS .)"
assert_eq "a Component sourced from the repo root is accepted" \
  "$(loc_main . "$LOCATION" '{"backstage/entity-ref":"rootsrc-app"}' | jq -c '[.metadata.name, .spec.owner]')" \
  '["rootsrc-app","team-root"]'
NS_LOCATION="${LOCATION/name: shop-services/name: shop-services
  namespace: platform}"
loc_main . "$NS_LOCATION" '{"backstage/entity-ref":"withsys-app"}' > /dev/null
assert_eq "a bare ref resolves in the default namespace, not the Location's" \
  "$(grep -c '/by-name/component/default/withsys-app' "$CURL_LOG")" '1'

BASE=$(loc_main . "$LOCATION" "$REF" "$FALLBACK_OFF")
assert_eq "fallback off: the Location, as before" \
  "$(echo "$BASE" | jq -c '[.kind, .refs.entity.name, has("entity_source")]')" '["Location","shop-services",false]'
for case in "no ref|" \
            "a ref the catalog doesn't have|{\"backstage/entity-ref\":\"typo-app\"}" \
            "a ref to another kind|{\"backstage/entity-ref\":\"system:default/annotated-sys\"}" \
            "a child below this component|{\"backstage/entity-ref\":\"child-cart\"}"; do
  assert_eq "${case%%|*}: exactly the fallback-off output" \
    "$(loc_main . "$LOCATION" "${case#*|}")" "$BASE"
done
# A lookup that couldn't finish keeps the Location too, and records why.
for case in "a 5xx|five|HTTP 502" \
            "a connection error|boom|request failed (curl exit 7)" \
            "an unreadable body|login|unreadable response"; do
  IFS='|' read -r label name err <<< "$case"
  OUT=$(loc_main . "$LOCATION" "{\"backstage/entity-ref\":\"$name\"}")
  assert_eq "$label: the fallback-off output plus refs.entity_ref" \
    "$(echo "$OUT" | jq -c 'del(.refs.entity_ref)')" "$(echo "$BASE" | jq -c .)"
  assert_eq "$label: refs.entity_ref names the ref and the error" \
    "$(echo "$OUT" | jq -c '.refs.entity_ref')" "{\"name\":\"$name\",\"error\":\"$err\"}"
done
assert_eq "a setup error is recorded the same way" \
  "$(loc_main . "$LOCATION" "$REF" LUNAR_VAR_AUTH_MODE=sigv4 AWS_REGION= AWS_DEFAULT_REGION= | jq -c '.refs.entity_ref')" \
  '{"name":"component:default/withsys-app","error":"aws_region required for sigv4"}'
assert_eq "a ref the catalog doesn't have records nothing" \
  "$(loc_main . "$LOCATION" '{"backstage/entity-ref":"typo-app"}' | jq -c '.refs | has("entity_ref")')" 'false'
assert_eq "no backstage_url: exactly the fallback-off output" \
  "$(loc_main . "$LOCATION" "$REF" LUNAR_VAR_BACKSTAGE_URL=)" \
  "$(loc_main . "$LOCATION" "$REF" LUNAR_VAR_BACKSTAGE_URL= "$FALLBACK_OFF")"
loc_main . "$LOCATION" '{"backstage/entity-ref":"system:default/annotated-sys"}' > /dev/null
assert_eq "a ref to another kind isn't looked up" "$(grep -c '/by-name/system/' "$CURL_LOG")" '0'
loc_main . "$LOCATION" '{"backstage/entity-ref":"child-cart"}' > /dev/null
assert_eq "a child says where it is defined" \
  "$(grep -c 'child-cart is defined in services/child-cart, below this component' "$TEST_DIR/loc.err")" '1'
assert_eq "in a subdirectory component, an entity below it is a child" \
  "$(loc_main services "$LOCATION" '{"backstage/entity-ref":"child-cart"}' | jq -c '.kind')" '"Location"'
assert_eq "and one beside it is not" \
  "$(loc_main services/api "$LOCATION" '{"backstage/entity-ref":"child-cart"}' | jq -c '.metadata.name')" '"child-cart"'

INVALID="${LOCATION/name: shop-services/name: shop-services
  tags: [Not/Valid]}"
assert_eq "an invalid Location: exactly the fallback-off output" \
  "$(loc_main . "$INVALID" "$REF")" "$(loc_main . "$INVALID" "$REF" "$FALLBACK_OFF")"
assert_eq "and no lookup of the ref" "$(grep -c '/by-name/component/' "$CURL_LOG")" '0'
MALFORMED='kind: Location
spec: [unclosed'
assert_eq "malformed YAML: exactly the fallback-off output" \
  "$(loc_main . "$MALFORMED" "$REF")" "$(loc_main . "$MALFORMED" "$REF" "$FALLBACK_OFF")"
WITH_API="$LOCATION
---
apiVersion: backstage.io/v1alpha1
kind: API
metadata:
  name: shop-api
spec:
  type: openapi"
assert_eq "a Location next to another kind: exactly the fallback-off output" \
  "$(loc_main . "$WITH_API" "$REF")" "$(loc_main . "$WITH_API" "$REF" "$FALLBACK_OFF")"
WITH_COMPONENT="$LOCATION
---
apiVersion: backstage.io/v1alpha1
kind: Component
metadata:
  name: shop-root
spec:
  owner: team-file"
assert_eq "a Location next to a Component: the file's Component wins" \
  "$(loc_main . "$WITH_COMPONENT" "$REF")" "$(loc_main . "$WITH_COMPONENT" "$REF" "$FALLBACK_OFF")"
loc_main . "$WITH_COMPONENT" "$REF" > /dev/null
assert_eq "and a ref that names something else is logged" \
  "$(grep -c 'describes component:default/shop-root, but backstage/entity-ref is component:default/withsys-app; the file wins' "$TEST_DIR/loc.err")" '1'
loc_main . "$WITH_COMPONENT" '{"backstage/entity-ref":"Component:Default/Shop-Root"}' > /dev/null
assert_eq "but a ref that names the file's Component is not" "$(grep -c 'the file wins' "$TEST_DIR/loc.err")" '0'

if [ "$FAILS" -eq 0 ]; then
  echo "All referential-integrity and auth-mode tests passed."
else
  echo "$FAILS test(s) failed."
  exit 1
fi
