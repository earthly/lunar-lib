-- Stand-ins for the SQL API's checks and component_deltas views (same columns
-- and types), plus helpers that write a policy verdict per commit and a
-- collector run as one row per `lunar collect` call. Used by cache-sql-test.sh.
CREATE TABLE checks (
  component_id text, committed_at timestamp, git_sha varchar, pr bigint, name text,
  description text, policy_id text, enforcement text, initiative_id text,
  manifest_version text, status text, failure_reasons text[], staleness interval);
CREATE TABLE component_deltas (
  component_id text, "timestamp" timestamp, git_sha varchar, pr bigint,
  collector_name text, collection_timestamp timestamp, delta jsonb);

-- add_checks(component, sha, pr, committed <ago>, the four oncall statuses[, staleness])
CREATE FUNCTION add_checks(c text, sha text, p bigint, ago interval, statuses text[], stale interval DEFAULT NULL)
RETURNS void LANGUAGE sql AS $$
  INSERT INTO checks (component_id, committed_at, git_sha, pr, name, policy_id, status, staleness)
  SELECT c, (now() AT TIME ZONE 'UTC') - ago, sha, p, n, 'oncall.' || n, s, stale
  FROM unnest(ARRAY['service-mapped','escalation-defined','schedule-configured','min-participants'], statuses) AS t(n, s);
$$;

-- add_run(component, sha, pr, collector, started <ago>, the run's .oncall writes)
CREATE FUNCTION add_run(c text, sha text, p bigint, collector text, ago interval, parts jsonb[])
RETURNS void LANGUAGE sql AS $$
  INSERT INTO component_deltas (component_id, "timestamp", git_sha, pr, collector_name, collection_timestamp, delta)
  SELECT c, (now() AT TIME ZONE 'UTC') - ago, sha, p, collector,
         date_trunc('second', (now() AT TIME ZONE 'UTC') - ago), jsonb_build_object('oncall', part)
  FROM unnest(parts) AS part;
$$;

-- reuse_of(source sha, source run started <ago>) — the marker a run writes when
-- it reuses that read, as cache-lookup.sql's `fetched_at` formats it.
CREATE FUNCTION reuse_of(sha text, ago interval) RETURNS jsonb[] LANGUAGE sql AS $$
  SELECT ARRAY[jsonb_build_object('cache', jsonb_build_object('git_sha', sha, 'pr', NULL,
    'fetched_at', to_char(date_trunc('second', (now() AT TIME ZONE 'UTC') - ago), 'YYYY-MM-DD"T"HH24:MI:SS"Z"')))];
$$;

-- healthy(service id) — the eight writes of a successful oncall run.
CREATE FUNCTION healthy(sid text) RETURNS jsonb[] LANGUAGE sql AS $$
  SELECT ARRAY[
    '{"source": {"tool": "pagerduty", "integration": "api"}}',
    jsonb_build_object('service', jsonb_build_object('id', sid, 'name', 'Payments', 'status', 'active', 'discovered_via', 'meta:pagerduty/service-id')),
    jsonb_build_object('native', jsonb_build_object('pagerduty', jsonb_build_object('service', jsonb_build_object('service', jsonb_build_object('id', sid))))),
    '{"native": {"pagerduty": {"escalation_policy": {"escalation_policy": {"name": "Primary"}}}}}',
    '{"escalation": {"exists": true, "levels": 2, "policy_name": "Primary"}}',
    '{"native": {"pagerduty": {"schedule": {"schedule": {"id": "PSCH001"}}}}}',
    '{"schedule": {"exists": true, "participants": 3, "rotation": "weekly"}}',
    '{"summary": {"has_oncall": true, "has_escalation": true, "min_participants": 3}}'
  ]::jsonb[];
$$;
