#!/bin/bash
#
# Runs cache-lookup.sql, the cache_hours lookup, against a real Postgres whose
# checks and component_deltas tables stand in for the SQL API views
# (test/fixtures/cache-schema.sql). Each case seeds commits, check results and
# collector runs, then asserts which PagerDuty read the query returns.
#
# Uses $PGTEST_URL when set. Otherwise it starts a throwaway cluster, which
# needs the postgresql server package and root (as in the Earthfile).
#
# Run: test/cache-sql-test.sh   (needs bash, jq, psql)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SQL="$SCRIPT_DIR/cache-lookup.sql"
PGTMP=""
cleanup() {
  if [ -n "$PGTMP" ]; then
    su postgres -s /bin/sh -c "'$PGBIN/pg_ctl' -D '$PGTMP/data' -m immediate stop" > /dev/null 2>&1 || true
    rm -rf "$PGTMP"
  fi
}
trap cleanup EXIT

if [ -n "${PGTEST_URL:-}" ]; then
  DB="$PGTEST_URL"
else
  PGBIN="$(dirname "$(readlink -f "$(command -v initdb)")")"
  PGTMP="$(mktemp -d)"
  chown postgres "$PGTMP"
  su postgres -s /bin/sh -c "'$PGBIN/initdb' -D '$PGTMP/data' -A trust -U postgres > /dev/null \
    && '$PGBIN/pg_ctl' -D '$PGTMP/data' -l '$PGTMP/log' -o '-k $PGTMP -p 5499' -w start > /dev/null"
  DB="postgresql:///postgres?host=$PGTMP&port=5499&user=postgres"
fi
psql "$DB" -X -q -v ON_ERROR_STOP=1 -c "SET client_min_messages = warning" \
  -c "DROP TABLE IF EXISTS checks, component_deltas CASCADE" \
  -c "DROP FUNCTION IF EXISTS add_checks, add_run, healthy, reuse_of" > /dev/null
psql "$DB" -X -q -v ON_ERROR_STOP=1 -f "$SCRIPT_DIR/test/fixtures/cache-schema.sql" > /dev/null

C=github.com/acme/payments
P4='{pass,pass,pass,pass}'
COLLECTORS=pagerduty.oncall,pagerduty.oncall-cron,pagerduty.from-backstage-collector

seed() {
  psql "$DB" -X -q -v ON_ERROR_STOP=1 -c "TRUNCATE checks, component_deltas" -c "$1" > /dev/null
}
# lookup <pr> <with_main> <service> [policy] — the read the query returns, as
# "<sha> pr=<pr> passed=<passed> keys=<merged .oncall keys>", or "none".
lookup() {
  local out
  out=$(psql "$DB" -X -q -t -A --single-transaction -v ON_ERROR_STOP=1 \
    -v component="$C" -v pr="$1" -v with_main="$2" -v collectors="$COLLECTORS" \
    -v policy="${4:-oncall}" -v service_id="$3" -f "$SQL" 2>&1) || { echo "psql error: $out"; return; }
  if [ -z "$out" ]; then echo none; return; fi
  printf '%s' "$out" | jq -r '"\(.git_sha) pr=\(.pr) passed=\(.passed) keys=\(reduce .parts[] as $p ({}; . * $p) | keys | join(","))"'
}
# age <pr> — "5h" when the returned read's age_seconds is 5 hours (to the minute).
age() {
  local s
  s=$(psql "$DB" -X -q -t -A --single-transaction -v component="$C" -v pr="$1" -v with_main=true \
    -v collectors="$COLLECTORS" -v policy=oncall -v service_id=P1 -f "$SQL" | jq -r '.age_seconds')
  if [ "$s" -ge 18000 ] && [ "$s" -lt 18060 ]; then echo 5h; else echo "$s"; fi
}

FAILS=0
check() {
  if [ "$2" = "$3" ]; then
    echo "  ok: $1"
  else
    echo "  FAIL: $1"
    echo "    want: $3"
    echo "    got:  $2"
    FAILS=$((FAILS + 1))
  fi
}

ALL=keys=escalation,native,schedule,service,source,summary
# The default branch's commit A passed every oncall check; the daily refresh
# read PagerDuty 5h ago. PR 7's head B is still being judged.
BASE="SELECT add_checks('$C','A',NULL,'30 hours','$P4');
      SELECT add_run('$C','A',NULL,'pagerduty.oncall-cron','5 hours',healthy('P1'));
      SELECT add_checks('$C','B',7,'10 minutes','{pending,pending,pending,pending}');"

echo "cache-lookup.sql:"

seed "$BASE"
check "a PR gets the default branch's read, all eight writes merged" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"
check "the default branch gets it too" "$(lookup '' true P1)" "A pr=null passed=true $ALL"
check "its age is the time since that read" "$(age 7)" "5h"
check "another PagerDuty service: nothing" "$(lookup 7 true P2)" "none"
check "a PR that leaves out the default branch: nothing" "$(lookup 7 false P1)" "none"
check "a policy name with no checks: nothing" "$(lookup 7 true P1 oncall-guardrails)" "none"

seed "$BASE SELECT add_checks('$C','C',NULL,'2 hours','{pass,pass,fail,fail}');
      SELECT add_run('$C','C',NULL,'pagerduty.oncall','2 hours',
        (healthy('P1'))[1:6] || ARRAY['{\"schedule\": {\"exists\": false, \"participants\": 0, \"rotation\": \"unknown\"}}'::jsonb]);"
check "a newer failing read wins over an older pass" "$(lookup 7 true P1)" "C pr=null passed=false keys=escalation,native,schedule,service,source"

seed "$BASE SELECT add_checks('$C','K',NULL,'1 hour','{pass,fail,fail,fail}');
      SELECT add_run('$C','K',NULL,'pagerduty.oncall','1 hour', ARRAY['{\"source\": {\"tool\": \"pagerduty\", \"integration\": \"api\"}}',
        '{\"service\": {\"id\": \"P1\", \"discovered_via\": \"meta:pagerduty/service-id\", \"exists\": false}}']::jsonb[]);"
check "a newer 404 wins over an older pass" "$(lookup 7 true P1)" "K pr=null passed=false keys=service,source"

seed "$BASE SELECT add_checks('$C','D',7,'1 hour','{pass,fail,fail,fail}');
      SELECT add_run('$C','D',7,'pagerduty.oncall','1 hour', ARRAY['{\"source\": {\"tool\": \"pagerduty\", \"integration\": \"api\"}}',
        '{\"service\": {\"id\": \"P1\", \"discovered_via\": \"meta:pagerduty/service-id\", \"error\": \"HTTP 429\"}}']::jsonb[]);"
check "a 429 isn't a result: the older pass comes back" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"

seed "$BASE SELECT add_checks('$C','E',7,'30 minutes','$P4');
      SELECT add_run('$C','E',7,'pagerduty.oncall','30 minutes', healthy('P1') || ARRAY['{\"cache\": {\"fetched_at\": \"x\", \"git_sha\": \"A\"}}'::jsonb]);"
check "an earlier reuse isn't a read: the original comes back" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"
check "with its original age, not the reuse's" "$(age 7)" "5h"

seed "$BASE SELECT add_checks('$C','F',NULL,'1 hour','{pass,pass,pending,pending}');
      SELECT add_run('$C','F',NULL,'pagerduty.oncall','1 hour', healthy('P1'));"
check "a read whose checks are still pending doesn't count yet" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"
seed "$BASE SELECT add_checks('$C','F',NULL,'1 hour','$P4','10 minutes');
      SELECT add_run('$C','F',NULL,'pagerduty.oncall','1 hour', healthy('P1'));"
check "nor does one judged only by stale checks" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"

seed "$BASE SELECT add_checks('$C','G',8,'1 hour','$P4'); SELECT add_run('$C','G',8,'pagerduty.oncall','1 hour', healthy('P1'));
      SELECT add_checks('github.com/acme/other','H',NULL,'1 hour','$P4'); SELECT add_run('github.com/acme/other','H',NULL,'pagerduty.oncall','1 hour', healthy('P1'));
      SELECT add_checks('$C','I',NULL,'1 hour','$P4'); SELECT add_run('$C','I',NULL,'pd-legacy.oncall','1 hour', healthy('P1'));"
check "another PR's, another component's or another import's read never counts" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"

seed "SELECT add_checks('$C','J',7,'3 hours','$P4'); SELECT add_run('$C','J',7,'pagerduty.oncall','3 hours', healthy('P1'));
      SELECT add_checks('$C','B',7,'10 minutes','{pending,pending,pending,pending}');"
check "a PR reuses its own earlier commit" "$(lookup 7 false P1)" "J pr=7 passed=true $ALL"
check "the default branch never reuses a PR's read" "$(lookup '' true P1)" "none"

# A commit can be on the default branch and in a PR, or in several PRs. Its runs
# are one set whichever context ran them, so it passes only if every context
# that judged it passed. The marker names the default branch or this PR.
seed "SELECT add_checks('$C','S',NULL,'2 hours','$P4'); SELECT add_checks('$C','S',8,'2 hours','{pass,fail,fail,fail}');
      SELECT add_run('$C','S',8,'pagerduty.oncall','2 hours', healthy('P1'));"
check "a default-branch commit that failed as another PR's head doesn't pass" "$(lookup 7 true P1)" "S pr=null passed=false $ALL"
seed "SELECT add_checks('$C','S',7,'2 hours','$P4'); SELECT add_checks('$C','S',8,'2 hours','{pass,fail,fail,fail}');
      SELECT add_run('$C','S',8,'pagerduty.oncall','2 hours', healthy('P1'));"
check "a commit this PR shares with another PR passes only if it passed there too" "$(lookup 7 false P1)" "S pr=7 passed=false $ALL"
seed "SELECT add_checks('$C','S',NULL,'2 hours','$P4'); SELECT add_checks('$C','S',7,'2 hours','$P4');
      SELECT add_run('$C','S',7,'pagerduty.oncall','2 hours', healthy('P1'));"
check "a commit on the default branch and in this PR is marked as the default branch's" "$(lookup 7 true P1)" "S pr=null passed=true $ALL"
check "leaving out the default branch, the same commit is marked as this PR's" "$(lookup 7 false P1)" "S pr=7 passed=true $ALL"

# The source's verdict is from when it was judged. A later commit that reused the
# read and failed (a stricter min_participants, a changed check) means the
# verdict on that same data flipped, so the read stops being reused.
FLIP="SELECT add_checks('$C','H1',NULL,'20 hours','$P4');
      SELECT add_run('$C','H1',NULL,'pagerduty.oncall-cron','10 hours', healthy('P1'));"
seed "$FLIP SELECT add_checks('$C','H2',NULL,'5 hours','{pass,pass,pass,fail}');
      SELECT add_run('$C','H2',NULL,'pagerduty.oncall','5 hours', healthy('P1') || reuse_of('H1','10 hours'));"
check "a later reuse of the read that failed stops it being reused" "$(lookup 7 true P1)" "H1 pr=null passed=false $ALL"
seed "$FLIP SELECT add_checks('$C','H2',NULL,'5 hours','$P4');
      SELECT add_run('$C','H2',NULL,'pagerduty.oncall','5 hours', healthy('P1') || reuse_of('H1','10 hours'));"
check "a later reuse that passed doesn't" "$(lookup 7 true P1)" "H1 pr=null passed=true $ALL"
seed "$FLIP SELECT add_run('$C','H1',NULL,'pagerduty.oncall-cron','12 hours', healthy('P1'));
      SELECT add_checks('$C','H2',NULL,'11 hours','{pass,pass,pass,fail}');
      SELECT add_run('$C','H2',NULL,'pagerduty.oncall','11 hours', healthy('P1') || reuse_of('H1','12 hours'));"
check "only a failed reuse of that same run counts, not of an older run on the commit" "$(lookup 7 true P1)" "H1 pr=null passed=true $ALL"

# A skipped check is finished and isn't a failure. Lookup-failure skips never
# get here: their runs carry .service.error.
seed "SELECT add_checks('$C','A',NULL,'30 hours','{pass,pass,skipped,pass}');
      SELECT add_run('$C','A',NULL,'pagerduty.oncall-cron','5 hours', healthy('P1'));"
check "a skipped check counts as finished and not failing" "$(lookup 7 true P1)" "A pr=null passed=true $ALL"

echo
if [ "$FAILS" -eq 0 ]; then
  echo "All cache-lookup.sql tests passed."
else
  echo "$FAILS cache-lookup.sql test(s) failed."
  exit 1
fi
