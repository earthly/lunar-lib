"""Why a check's own `.oncall` field is missing, when the collector recorded it.

A collector that couldn't read the component's on-call service writes no
escalation, schedule or participants, so those checks would otherwise report
missing configuration. It records why instead:

- `.oncall.service.error`: the service read failed (a rate limit that outlived
  the retries, an outage, a rejected key).
- `.oncall.service.exists: false`: the tool has no service with that ID.
- `.oncall.service_lookup.errors`: a lookup failed before any ID was found.

A failed lookup fails the check with its reason, or skips it when
`skip_when_lookup_fails` is "true". A missing service always fails.
"""

from lunar_policy import variable_or_default


def skip_when_lookup_fails():
    """Whether the operator opted into skipping on a failed lookup."""
    return variable_or_default("skip_when_lookup_fails", "false").strip().lower() == "true"


def strings(value):
    """The distinct non-empty strings of a list, in order."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(s for s in value if isinstance(s, str) and s.strip()))


def explain_missing(c, unknown):
    """Report the recorded reason a check's own field is missing.

    Call only once the field is known to be missing, i.e. after
    `node.exists()` returned False, which happens only when collection has
    finished. `unknown` names what can't be judged, e.g. "Whether it has an
    escalation policy". Returns True when it recorded a failure, raises via
    `c.skip()` when it skipped, and returns False when nothing was recorded,
    so the check reports the missing configuration as before.
    """
    pagerduty = c.get_value_or_default(".oncall.source.tool", None) == "pagerduty"
    what = "PagerDuty service" if pagerduty else "on-call service"
    service = c.get_value_or_default(".oncall.service", None)
    service = service if isinstance(service, dict) else {}
    sid = service.get("id") if isinstance(service.get("id"), str) and service.get("id") else None

    if sid and service.get("exists") is False:
        via = service.get("discovered_via")
        where = f" in {via}" if isinstance(via, str) and via else ""
        tool = "PagerDuty has no service" if pagerduty else "The on-call tool has no service"
        status = " (HTTP 404)" if pagerduty else ""
        c.fail(f"{tool} {sid}{status}. Fix the ID{where}.")
        return True

    error = service.get("error")
    if sid and isinstance(error, str) and error.strip():
        reason = f"Couldn't read {what} {sid}: {error.strip()}. {unknown} is unknown, not missing"
    else:
        errors = [] if sid else strings(c.get_value_or_default(".oncall.service_lookup.errors", []))
        if not errors:
            return False
        reason = (
            f"Couldn't find the {what}: a lookup didn't finish ({'; '.join(errors)}). "
            f"{unknown} is unknown, not missing"
        )

    if skip_when_lookup_fails():
        c.skip(f"{reason} (skip_when_lookup_fails is set).")
    c.fail(f"{reason}.")
    return True
