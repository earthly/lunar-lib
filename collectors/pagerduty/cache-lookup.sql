-- The cache_hours lookup, run through the SQL API by reuse_cached_result in
-- helpers.sh. Returns this component's newest PagerDuty read of :service_id as
-- one JSON object, or no row. It only considers commits whose :policy checks
-- have all finished, on the default branch (:with_main) and on PR :pr.
-- helpers.sh decides from `passed` and `age_seconds` whether to reuse it.
SET LOCAL statement_timeout = '10s';

WITH candidates AS (  -- the newest commits on the default branch (:with_main) or in PR :pr
  SELECT git_sha, bool_or(pr IS NULL) AS on_default_branch, max(committed_at) AS committed_at
  FROM checks
  WHERE component_id = :'component'
    AND starts_with(policy_id, :'policy' || '.')
    AND ((pr IS NULL AND :'with_main'::boolean) OR pr = NULLIF(:'pr', '')::bigint)
  GROUP BY git_sha
  ORDER BY committed_at DESC
  LIMIT 50  -- bounds the per-commit verdict lookups below, however long the history
),
commits AS (  -- the recent ones judged, and finished, in every context: a commit's runs are shared by all of them
  SELECT c.git_sha,
         bool_and(k.status = 'pass') AS passed,
         CASE WHEN c.on_default_branch THEN NULL ELSE NULLIF(:'pr', '')::bigint END AS pr
  FROM candidates c
  JOIN checks k ON k.component_id = :'component' AND k.git_sha = c.git_sha
               AND starts_with(k.policy_id, :'policy' || '.')
  GROUP BY c.git_sha, c.on_default_branch, c.committed_at
  HAVING bool_and(k.status IN ('pass', 'fail') AND k.staleness IS NULL)
  ORDER BY c.committed_at DESC
  LIMIT 20
),
runs AS (  -- this collector's runs on those commits; each `lunar collect` call is a row
  SELECT d.git_sha, d.collection_timestamp,
         jsonb_agg(d.delta -> 'oncall') FILTER (WHERE d.delta ? 'oncall') AS parts
  FROM component_deltas d
  JOIN commits USING (git_sha)
  WHERE d.component_id = :'component'
    AND d.collector_name = ANY (string_to_array(:'collectors', ','))
  GROUP BY d.git_sha, d.collector_name, d.collection_timestamp
)
SELECT jsonb_build_object(
         'fetched_at', to_char(r.collection_timestamp, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
         'age_seconds', floor(extract(epoch FROM (now() AT TIME ZONE 'UTC') - r.collection_timestamp))::bigint,
         'git_sha', r.git_sha, 'pr', c.pr, 'passed', c.passed, 'parts', r.parts)
FROM runs r
JOIN commits c USING (git_sha)
WHERE jsonb_path_exists(r.parts, '$[*].service ? (@.id == $id)',
                        jsonb_build_object('id', :'service_id'))
  AND NOT jsonb_path_exists(r.parts, '$[*].service.error')  -- a 429 etc. isn't a result
  AND NOT jsonb_path_exists(r.parts, '$[*].cache')          -- nor is an earlier reuse
ORDER BY r.collection_timestamp DESC
LIMIT 1;
