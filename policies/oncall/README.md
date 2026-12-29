# On-Call Guardrails

Enforce on-call schedule, escalation, and staffing standards for production services.

## Overview

This policy validates that services have proper on-call operational readiness:
a mapping to an on-call service, an active schedule, a configured escalation
policy, and enough rotation participants to avoid burnout. It reads from the tool-agnostic `.oncall`
category, so the same guardrails work whether the data comes from PagerDuty,
OpsGenie, Datadog On-Call, or another incident management tool.

## Policies

This plugin provides the following policies (use `include` to select a subset):

| Policy | Description |
|--------|-------------|
| `service-mapped` | Verifies the component is mapped to an on-call service |
| `schedule-configured` | Verifies an on-call schedule exists for the service |
| `escalation-defined` | Verifies an escalation policy is configured |
| `min-participants` | Ensures the rotation has enough participants (default: 2) |

## Required Data

This policy reads from the following Component JSON paths:

| Path | Type | Provided By |
|------|------|-------------|
| `.oncall.service.id` | string | `pagerduty`, `opsgenie`, or `datadog` collector (or any oncall-category collector) |
| `.oncall.service_lookup` | object | `pagerduty` collector, when it looked for a service and found none |
| `.oncall.service.error` | string | `pagerduty` collector, when it couldn't read the mapped service |
| `.oncall.service.exists` | boolean | `pagerduty` collector: `false` when PagerDuty has no service with that ID |
| `.oncall.schedule.exists` | boolean | `pagerduty`, `opsgenie`, or `datadog` collector (or any oncall-category collector) |
| `.oncall.schedule.participants` | number | `pagerduty`, `opsgenie`, or `datadog` collector |
| `.oncall.escalation.exists` | boolean | `pagerduty`, `opsgenie`, or `datadog` collector |

**Note:** Ensure a collector that writes to the `.oncall` category is configured before enabling this policy.

## Installation

Add to your `lunar-config.yml`:

```yaml
policies:
  - uses: github://earthly/lunar-lib/policies/oncall@v1.0.0
    on: ["domain:your-domain"]
    enforcement: report-pr
    include:
      - service-mapped
      - schedule-configured
      - escalation-defined
      - min-participants
    # with:
    #   min_participants: "3"
    #   skip_when_lookup_fails: "true"
```

## Examples

### Passing Example

```json
{
  "oncall": {
    "schedule": { "exists": true, "participants": 4, "rotation": "weekly" },
    "escalation": { "exists": true, "levels": 3 }
  }
}
```

### Failing Example

```json
{
  "oncall": {
    "schedule": { "exists": false },
    "escalation": { "exists": true, "levels": 1 }
  }
}
```

**Failure message:** `"Service has no on-call schedule configured. Set up a schedule in your on-call tool (PagerDuty, OpsGenie, Datadog On-Call, etc.) and attach it to the service's escalation policy."`

### Unmapped Example

```json
{
  "oncall": {
    "source": { "tool": "pagerduty", "integration": "api" },
    "service_lookup": {
      "searched": ["meta:pagerduty/service-id", "input:service_id", "file:catalog-info.yaml", "component:default/checkout", "system:default/payment-platform"]
    }
  }
}
```

**Failure message (`service-mapped`):** `"No PagerDuty service is mapped to this component (looked in: meta:pagerduty/service-id, input:service_id, file:catalog-info.yaml, component:default/checkout, system:default/payment-platform). Annotate its Backstage Component, System or Domain with pagerduty.com/service-id, or set the pagerduty/service-id meta or the collector's service_id input."`

`service-mapped` passes whenever a collector wrote `.oncall.service.id`, even next to a `.oncall.service_lookup` another one wrote. It skips when no collector looked for a service, and when `.oncall.service_lookup.errors` says a lookup couldn't complete (e.g. Backstage was unreachable). The other checks report that lookup failure instead of missing configuration (see below).

### Lookup failures

When the collector has the service ID but can't read the service, it writes `.oncall.service.error` instead of escalation and schedule data:

```json
{
  "oncall": {
    "source": { "tool": "pagerduty", "integration": "api" },
    "service": { "id": "PXXXXXX", "discovered_via": "meta:pagerduty/service-id", "error": "HTTP 429" }
  }
}
```

**Failure message (`escalation-defined`):** `"Couldn't read PagerDuty service PXXXXXX: HTTP 429. Whether it has an escalation policy is unknown, not missing."`

`schedule-configured` and `min-participants` fail the same way, as they do when `.oncall.service_lookup.errors` shows a lookup failed before any service was found. Set `skip_when_lookup_fails: "true"` to skip these three checks instead, with the same reason: for example during a rollout, so a rate limit or an outage doesn't hold up pull requests. A skip is never a pass.

These fail in both modes: data that is present, such as `"exists": false` or `0` participants, even next to an `error` from another run; a missing `.oncall`; and a service ID PagerDuty doesn't know (`"exists": false` on `.oncall.service`), which fails with `"PagerDuty has no service PXXXXXX (HTTP 404). Fix the ID in meta:pagerduty/service-id."`

## Remediation

When this policy fails, you can resolve it by:

1. **service-mapped:** Map the component to its service: a `pagerduty.com/service-id` annotation on its Backstage Component (or its System or Domain, with the pagerduty collector's `from-backstage-collector` sub-collector and the backstage collector's `backstage_url`), the `pagerduty/service-id` component meta, or the collector's `service_id` input
2. **schedule-configured:** Create an on-call schedule in your incident-management tool (PagerDuty, OpsGenie, Datadog On-Call, etc.) for the service and assign team members
3. **escalation-defined:** Create an escalation policy in your incident-management tool with at least one level
4. **min-participants:** Add more team members to the on-call rotation (default minimum is 2)
5. **A lookup failure** (`Couldn't read …` / `Couldn't find …`): the service's on-call setup couldn't be checked, so there's nothing to fix in it; the next collector run reads it again. Repeated HTTP 429s mean the collector's PagerDuty API key is being rate-limited; HTTP 401 or 403 means the key was rejected
