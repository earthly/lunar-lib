#!/bin/bash

set -e

# Collect GitLab protected-branch + approval configuration for the default
# branch into the shared .vcs.branch_protection shape (source: "gitlab").

GITLAB_HOST="${LUNAR_VAR_GITLAB_HOST:-gitlab.com}"
HOST="${LUNAR_COMPONENT_ID%%/*}"

if [ "$HOST" != "$GITLAB_HOST" ]; then
  echo "Skipping: LUNAR_COMPONENT_ID host '${HOST:-<unset>}' != gitlab_host '${GITLAB_HOST}'." >&2
  exit 0
fi

if [ -z "${LUNAR_SECRET_GL_TOKEN:-}" ]; then
  echo "Error: LUNAR_SECRET_GL_TOKEN is not set. Configure the GL_TOKEN secret for this collector." >&2
  exit 1
fi

PROJECT_PATH="${LUNAR_COMPONENT_ID#*/}"
PROJECT_ENC=$(printf '%s' "$PROJECT_PATH" | sed 's#/#%2F#g')
API_BASE="https://${HOST}/api/v4"

gl_api() {
  curl -sSL -H "PRIVATE-TOKEN: ${LUNAR_SECRET_GL_TOKEN}" "${API_BASE}$1"
}

# GitLab protected-branch access levels: 0=no one, 30=developer, 40=maintainer,
# 60=admin. Map to human-readable names for the restrictions object.
level_name() {
  case "$1" in
    0) echo "no one" ;;
    30) echo "developer" ;;
    40) echo "maintainer" ;;
    60) echo "admin" ;;
    "") echo "" ;;
    *) echo "$1" ;;
  esac
}

PROJECT=$(gl_api "/projects/${PROJECT_ENC}")
if [ -z "$PROJECT" ] || [ "$(echo "$PROJECT" | jq -r 'has("id")' 2>/dev/null)" != "true" ]; then
  echo "Error: could not fetch GitLab project ${PROJECT_PATH}. Aborting so last-known-good data is retained." >&2
  exit 1
fi
DEFAULT_BRANCH=$(echo "$PROJECT" | jq -r '.default_branch // empty')
REQUIRE_STATUS_CHECKS=$(echo "$PROJECT" | jq '.only_allow_merge_if_pipeline_succeeds // false')
# GitLab's "fast-forward merge" (ff) enforces a linear history — the closest
# analog to GitHub's require_linear_history.
MERGE_METHOD=$(echo "$PROJECT" | jq -r '.merge_method // "merge"')
if [ "$MERGE_METHOD" = "ff" ]; then REQUIRE_LINEAR_HISTORY=true; else REQUIRE_LINEAR_HISTORY=false; fi

PROTECTED=$(gl_api "/projects/${PROJECT_ENC}/protected_branches")
PB=$(echo "$PROTECTED" | jq -c --arg b "$DEFAULT_BRANCH" \
  'if type=="array" then (map(select(.name==$b)) | first) else null end' 2>/dev/null || echo "null")

if [ -z "$PB" ] || [ "$PB" = "null" ]; then
  # Default branch is not protected.
  lunar collect -j ".vcs.branch_protection.enabled" false \
                ".vcs.branch_protection.source" '"gitlab"'
  lunar collect ".vcs.branch_protection.branch" "$DEFAULT_BRANCH"
  exit 0
fi

ALLOW_FORCE_PUSH=$(echo "$PB" | jq '.allow_force_push // false')
REQUIRE_CODEOWNER=$(echo "$PB" | jq '.code_owner_approval_required // false')
PUSH_LEVEL=$(echo "$PB" | jq -r '.push_access_levels[0].access_level // empty')
MERGE_LEVEL=$(echo "$PB" | jq -r '.merge_access_levels[0].access_level // empty')

# gl_get <path>: sets GL_CODE (HTTP status, 000 when nothing came back) and
# GL_BODY. Redirects aren't followed: the API never answers with one.
gl_get() {
  local out
  out=$(curl -sS -w $'\n%{http_code}' -H "PRIVATE-TOKEN: ${LUNAR_SECRET_GL_TOKEN}" "${API_BASE}$1" 2>/dev/null) || out=$'\n000'
  GL_CODE=${out##*$'\n'}
  GL_BODY=${out%$'\n'*}
}

# 403 and 404 are stable per project and get recorded; anything else (401,
# 429, 5xx, a redirect, no answer) records nothing, so the last record stands.
read_approvals() {
  gl_get "/projects/${PROJECT_ENC}/$1"
  case "$GL_CODE" in
    200|403|404) ;;
    *) echo "Error: GitLab answered HTTP ${GL_CODE} for $1 on ${PROJECT_PATH}. Nothing recorded." >&2
       exit 1 ;;
  esac
}

# Confirmed Free or CE: CE in /metadata, a free instance licence (19.6+), or on
# GitLab.com a free top-level namespace.
free_or_ce_confirmed() {
  gl_get "/metadata"
  if [ "$GL_CODE" = 200 ] && echo "$GL_BODY" | jq -e '.enterprise == false or .plan == "free"' >/dev/null 2>&1; then
    return 0
  fi
  [ "$GITLAB_HOST" = "gitlab.com" ] || return 1
  gl_get "/namespaces/$(printf '%s' "${PROJECT_PATH%%/*}" | jq -sRr @uri)"
  [ "$GL_CODE" = 200 ] && echo "$GL_BODY" | jq -e '.plan == "free"' >/dev/null 2>&1
}

# Required approvals: prefer the approval_rules endpoint (the real, current
# source on instances that enforce MR approval rules), summing approvals_required
# across rules that apply to the default branch — a rule with no protected_branches
# applies to all branches. Fall back to the deprecated project-level
# approvals_before_merge, then 0. Unchanged, so minimum-approvals keeps its results.
read_approvals approval_rules
RULES_CODE=$GL_CODE
RULES=$GL_BODY
REQUIRED_APPROVALS=""
if echo "$RULES" | jq -e 'type == "array" and length > 0' >/dev/null 2>&1; then
  REQUIRED_APPROVALS=$(echo "$RULES" | jq --arg b "$DEFAULT_BRANCH" '
    [ .[]
      | select(((.protected_branches // []) | length == 0)
               or ((.protected_branches // []) | any(.name == $b)))
      | (.approvals_required // 0) ]
    | add // 0' 2>/dev/null)
fi
# Project MR-approval settings: the approvals_before_merge fallback above, plus
# reset_approvals_on_push (GitLab's equivalent of GitHub's dismiss_stale_reviews).
read_approvals approvals
SETTINGS_CODE=$GL_CODE
APPROVAL_SETTINGS=$GL_BODY
if [ -z "$REQUIRED_APPROVALS" ] || [ "$REQUIRED_APPROVALS" = "null" ]; then
  REQUIRED_APPROVALS=$(echo "$APPROVAL_SETTINGS" | jq '.approvals_before_merge // 0' 2>/dev/null || echo 0)
fi
DISMISS_STALE=$(echo "$APPROVAL_SETTINGS" | jq '.reset_approvals_on_push // false' 2>/dev/null || echo false)

# approval_settings, for the vcs require-non-author-approval check. A rule
# counts only if it applies to the default branch and GitLab can't approve it
# automatically: GitLab approves a non-any_approver rule that requires more
# approvals than it has eligible approvers once the author is removed, and,
# with committer prevention on, everyone the MR's commits name. The author
# writes that commit metadata, so then no regular rule counts.
if [ "$RULES_CODE" = 200 ] && [ "$SETTINGS_CODE" = 200 ]; then
  APPROVAL_JSON=$(jq -cn --arg b "$DEFAULT_BRANCH" \
    --slurpfile rules <(printf '%s' "$RULES") --slurpfile s <(printf '%s' "$APPROVAL_SETTINGS") '
    def glob_re: "^" + (gsub("(?<c>[.+?^${}()|\\[\\]\\\\])"; "\\\(.c)") | gsub("\\*"; ".*")) + "$";
    def applies: ((.protected_branches // []) | length == 0)
      or .applies_to_all_protected_branches == true
      or ((.protected_branches // []) | any(.name as $n | $n == $b or (($n | contains("*")) and ($b | test($n | glob_re)))));
    $s[0] as $s | $rules[0] as $rules
    | if ([$s.merge_requests_author_approval, $s.merge_requests_disable_committers_approval,
           $s.disable_overriding_approvers_per_merge_request] | all(type == "boolean")) and ($rules | type) == "array"
      then {status: "ok",
            allow_author_approval: $s.merge_requests_author_approval,
            allow_committer_approval: ($s.merge_requests_disable_committers_approval | not),
            allow_rule_overrides: ($s.disable_overriding_approvers_per_merge_request | not),
            enforced_rule_approvals: ([ $rules[] | select(applies) | select((.approvals_required // 0) >= 1)
              | select((.rule_type // "regular") as $t
                  | $t == "any_approver"
                    or ($t == "regular" and .name != "Lunar guardrails"
                        and ($s.merge_requests_disable_committers_approval | not)
                        and (((.eligible_approvers // []) | length) as $e
                             | if $s.merge_requests_author_approval then $e >= .approvals_required
                               else $e > .approvals_required end)))
              | .approvals_required ] | max // 0)}
      else {status: "unverified"} end' 2>/dev/null) || APPROVAL_JSON='{"status":"unverified"}'
elif free_or_ce_confirmed; then
  APPROVAL_JSON='{"status":"unsupported"}'
elif [ "$RULES_CODE" = 403 ] || [ "$SETTINGS_CODE" = 403 ]; then
  echo "GitLab answered HTTP ${RULES_CODE} for approval_rules and HTTP ${SETTINGS_CODE} for approvals on ${PROJECT_PATH}. Reading both needs a token whose user is a Maintainer. Recording approval_settings as forbidden." >&2
  APPROVAL_JSON='{"status":"forbidden"}'
else
  APPROVAL_JSON='{"status":"unverified"}'
fi

# require_signed_commits: GitLab enforces this via the push rule
# reject_unsigned_commits (premium). 403 on unlicensed → graceful false.
PUSH_RULE=$(gl_api "/projects/${PROJECT_ENC}/push_rule" 2>/dev/null || echo "{}")
REQUIRE_SIGNED_COMMITS=$(echo "$PUSH_RULE" | jq '.reject_unsigned_commits // false' 2>/dev/null || echo false)

# External Status Checks gate MR merge via external systems (premium) — the
# GitLab mechanism for blocking an MR on external checks. Fold their presence
# into require_status_checks (alongside the pipeline-success gate) and surface
# the names in required_checks, mirroring the github collector. 403 → graceful.
EXTERNAL_CHECKS=$(gl_api "/projects/${PROJECT_ENC}/external_status_checks" 2>/dev/null || echo "")
REQUIRED_CHECKS='[]'
if echo "$EXTERNAL_CHECKS" | jq -e 'type == "array" and length > 0' >/dev/null 2>&1; then
  REQUIRED_CHECKS=$(echo "$EXTERNAL_CHECKS" | jq -c --arg b "$DEFAULT_BRANCH" \
    '[ .[]
       | select(((.protected_branches // []) | length == 0)
                or ((.protected_branches // []) | any(.name == $b)))
       | .name ]' 2>/dev/null || echo '[]')
fi
if [ "$REQUIRE_STATUS_CHECKS" != "true" ] && [ "$(echo "$REQUIRED_CHECKS" | jq 'length' 2>/dev/null || echo 0)" -gt 0 ]; then
  REQUIRE_STATUS_CHECKS=true
fi

# A protected default branch restricts direct pushes, so changes land via MR,
# and GitLab does not allow deleting a protected branch.
lunar collect -j \
      ".vcs.branch_protection.enabled" true \
      ".vcs.branch_protection.source" '"gitlab"' \
      ".vcs.branch_protection.require_pr" true \
      ".vcs.branch_protection.required_approvals" "$REQUIRED_APPROVALS" \
      ".vcs.branch_protection.require_codeowner_review" "$REQUIRE_CODEOWNER" \
      ".vcs.branch_protection.dismiss_stale_reviews" "$DISMISS_STALE" \
      ".vcs.branch_protection.require_status_checks" "$REQUIRE_STATUS_CHECKS" \
      ".vcs.branch_protection.require_signed_commits" "$REQUIRE_SIGNED_COMMITS" \
      ".vcs.branch_protection.require_linear_history" "$REQUIRE_LINEAR_HISTORY" \
      ".vcs.branch_protection.allow_force_push" "$ALLOW_FORCE_PUSH" \
      ".vcs.branch_protection.allow_deletions" false

lunar collect \
      ".vcs.branch_protection.branch" "$DEFAULT_BRANCH" \
      ".vcs.branch_protection.restrictions.push_access_level" "$(level_name "$PUSH_LEVEL")" \
      ".vcs.branch_protection.restrictions.merge_access_level" "$(level_name "$MERGE_LEVEL")"

echo "$REQUIRED_CHECKS" | lunar collect -j ".vcs.branch_protection.required_checks" -

# status goes on every record, so the newest of the push and -cron records wins.
echo "$APPROVAL_JSON" | lunar collect -j ".vcs.branch_protection.approval_settings" -
