"""Unit tests for the oncall policy checks. Wired into the root +test target."""

import os
import unittest
from unittest import mock

from lunar_policy import CheckStatus, Node

from escalation_defined import main as check_escalation
from min_participants import main as check_min_participants
from schedule_configured import main as check_schedule


def node(oncall=None, finished=True):
    data = {} if oncall is None else {"oncall": oncall}
    return Node.from_component_json(data, {"workflows_finished": finished})


def failures(check):
    return [r.failure_message for r in check._results if r.result == CheckStatus.FAIL]


# The normalized shape every oncall collector writes (see collectors/datadog's
# example_component_json; pagerduty and opsgenie write the same keys).
STAFFED = {
    "service": {"id": "8f3b4c1e-6d2a-4b7e-9c1f-2a5d8e7b3c90", "name": "Payments"},
    "escalation": {"exists": True, "levels": 2, "policy_name": "Payments escalation"},
    "schedule": {"exists": True, "participants": 2, "rotation": "weekly"},
    "summary": {"has_oncall": True, "has_escalation": True, "min_participants": 2},
    "source": {"tool": "datadog", "integration": "api"},
}

# What a collector records for a team whose routing rules page no policy.
UNSTAFFED = {
    "service": {"id": "8f3b4c1e-6d2a-4b7e-9c1f-2a5d8e7b3c90", "name": "Payments"},
    "escalation": {"exists": False, "levels": 0, "policy_name": ""},
    "schedule": {"exists": False, "participants": 0, "rotation": "unknown"},
    "summary": {"has_oncall": False, "has_escalation": False, "min_participants": 0},
    "source": {"tool": "datadog", "integration": "api"},
}


class ScheduleConfiguredTest(unittest.TestCase):
    def test_pass_when_a_schedule_exists(self):
        self.assertEqual(check_schedule(node(STAFFED)).status, CheckStatus.PASS)

    def test_fail_when_no_schedule(self):
        c = check_schedule(node(UNSTAFFED))
        self.assertEqual(c.status, CheckStatus.FAIL)
        self.assertIn("no on-call schedule", failures(c)[0])

    def test_fail_when_no_oncall_data_after_collection(self):
        self.assertEqual(check_schedule(node()).status, CheckStatus.FAIL)

    def test_pending_while_collection_runs(self):
        self.assertEqual(check_schedule(node(finished=False)).status, CheckStatus.PENDING)


class EscalationDefinedTest(unittest.TestCase):
    def test_pass_when_a_policy_exists(self):
        self.assertEqual(check_escalation(node(STAFFED)).status, CheckStatus.PASS)

    def test_fail_when_no_policy(self):
        c = check_escalation(node(UNSTAFFED))
        self.assertEqual(c.status, CheckStatus.FAIL)
        self.assertIn("no escalation policy", failures(c)[0])

    def test_fail_when_no_oncall_data_after_collection(self):
        self.assertEqual(check_escalation(node()).status, CheckStatus.FAIL)

    def test_pending_while_collection_runs(self):
        self.assertEqual(check_escalation(node(finished=False)).status, CheckStatus.PENDING)


class MinParticipantsTest(unittest.TestCase):
    def test_pass_at_the_default_minimum(self):
        self.assertEqual(check_min_participants(node(STAFFED)).status, CheckStatus.PASS)

    def test_fail_below_the_default_minimum(self):
        oncall = {**STAFFED, "schedule": {"exists": True, "participants": 1, "rotation": "weekly"}}
        c = check_min_participants(node(oncall))
        self.assertEqual(c.status, CheckStatus.FAIL)
        self.assertIn("1 participant(s); at least 2 required", failures(c)[0])

    def test_fail_when_the_schedule_is_empty(self):
        self.assertEqual(check_min_participants(node(UNSTAFFED)).status, CheckStatus.FAIL)

    def test_min_participants_input(self):
        with mock.patch.dict(os.environ, {"LUNAR_VAR_min_participants": "3"}):
            c = check_min_participants(node(STAFFED))
        self.assertEqual(c.status, CheckStatus.FAIL)
        self.assertIn("at least 3 required", failures(c)[0])
        with mock.patch.dict(os.environ, {"LUNAR_VAR_min_participants": "1"}):
            self.assertEqual(check_min_participants(node(UNSTAFFED)).status, CheckStatus.FAIL)
            oncall = {**STAFFED, "schedule": {"exists": True, "participants": 1, "rotation": "daily"}}
            self.assertEqual(check_min_participants(node(oncall)).status, CheckStatus.PASS)

    def test_fail_when_no_oncall_data_after_collection(self):
        c = check_min_participants(node())
        self.assertEqual(c.status, CheckStatus.FAIL)
        self.assertIn("no participants configured", failures(c)[0])

    def test_pending_while_collection_runs(self):
        self.assertEqual(check_min_participants(node(finished=False)).status, CheckStatus.PENDING)


PD_SOURCE = {"tool": "pagerduty", "integration": "api"}
# What the pagerduty collector writes when it has the ID but can't read the service.
RATE_LIMITED = {
    "source": PD_SOURCE,
    "service": {"id": "PLIMIT1", "discovered_via": "meta:pagerduty/service-id", "error": "HTTP 429"},
}
NOT_FOUND = {
    "source": PD_SOURCE,
    "service": {"id": "PGONE01", "discovered_via": "input:service_id", "exists": False},
}
# What it writes when a Backstage lookup failed before any ID was found.
BACKSTAGE_DOWN = {
    "source": PD_SOURCE,
    "service_lookup": {
        "searched": ["component:default/checkout"],
        "errors": ["system:default/payments: HTTP 503"],
    },
}
LOOKUP_CHECKS = [
    ("escalation-defined", check_escalation, "Whether it has an escalation policy is unknown, not missing"),
    ("schedule-configured", check_schedule, "Whether it has an on-call schedule is unknown, not missing"),
    ("min-participants", check_min_participants, "Whether its rotation has enough participants is unknown, not missing"),
]
TODAYS_TEXT = {
    "escalation-defined": "no escalation policy configured",
    "schedule-configured": "no on-call schedule configured",
    "min-participants": "participant",
}


def skip_input(value):
    return mock.patch.dict(os.environ, {"LUNAR_VAR_skip_when_lookup_fails": value})


def verdicts(check):
    """Each result's status and message. Check.status reports a skip as a pass."""
    return [(r.result, r.failure_message) for r in check._results]


class LookupFailureTest(unittest.TestCase):
    def test_a_failed_read_fails_with_its_reason_by_default(self):
        for name, check, unknown in LOOKUP_CHECKS:
            with self.subTest(name):
                c = check(node(RATE_LIMITED))
                self.assertEqual(verdicts(c), [(CheckStatus.FAIL, f"Couldn't read PagerDuty service PLIMIT1: HTTP 429. {unknown}.")])

    def test_a_failed_read_skips_with_the_input(self):
        for name, check, unknown in LOOKUP_CHECKS:
            for value in ("true", " TRUE "):
                with self.subTest(name, value=value), skip_input(value):
                    c = check(node(RATE_LIMITED))
                    self.assertEqual(
                        verdicts(c),
                        [(CheckStatus.SKIPPED, f"Couldn't read PagerDuty service PLIMIT1: HTTP 429. {unknown} (skip_when_lookup_fails is set).")],
                    )

    def test_other_input_values_keep_the_default(self):
        for value in ("false", "", "yes", "1"):
            with self.subTest(value=value), skip_input(value):
                self.assertEqual(check_escalation(node(RATE_LIMITED)).status, CheckStatus.FAIL)

    def test_a_failed_backstage_lookup_with_no_service(self):
        for name, check, unknown in LOOKUP_CHECKS:
            with self.subTest(name):
                reason = f"Couldn't find the PagerDuty service: a lookup didn't finish (system:default/payments: HTTP 503). {unknown}"
                self.assertEqual(verdicts(check(node(BACKSTAGE_DOWN))), [(CheckStatus.FAIL, f"{reason}.")])
                with skip_input("true"):
                    self.assertEqual(
                        verdicts(check(node(BACKSTAGE_DOWN))),
                        [(CheckStatus.SKIPPED, f"{reason} (skip_when_lookup_fails is set).")],
                    )

    def test_a_service_another_sub_collector_mapped_ignores_the_lookup_error(self):
        mapped = {**STAFFED, "source": PD_SOURCE, "service_lookup": BACKSTAGE_DOWN["service_lookup"]}
        with skip_input("true"):
            for name, check, _ in LOOKUP_CHECKS:
                with self.subTest(name):
                    self.assertEqual(verdicts(check(node(mapped)))[0][0], CheckStatus.PASS)

    def test_a_missing_service_fails_in_both_modes(self):
        want = "PagerDuty has no service PGONE01 (HTTP 404). Fix the ID in input:service_id."
        for value in ("false", "true"):
            for name, check, _ in LOOKUP_CHECKS:
                with self.subTest(name, value=value), skip_input(value):
                    self.assertEqual(verdicts(check(node(NOT_FOUND))), [(CheckStatus.FAIL, want)])

    def test_present_data_is_judged_next_to_a_leftover_error(self):
        error = {"service": {**STAFFED["service"], "error": "HTTP 429"}}
        with skip_input("true"):
            for name, check, _ in LOOKUP_CHECKS:
                with self.subTest(name):
                    self.assertEqual(check(node({**STAFFED, **error})).status, CheckStatus.PASS)
                    c = check(node({**UNSTAFFED, **error}))
                    self.assertEqual(c.status, CheckStatus.FAIL)
                    self.assertIn(TODAYS_TEXT[name], failures(c)[0])

    def test_no_oncall_data_still_fails_in_both_modes(self):
        for value in ("false", "true"):
            for name, check, _ in LOOKUP_CHECKS:
                with self.subTest(name, value=value), skip_input(value):
                    c = check(node())
                    self.assertEqual(c.status, CheckStatus.FAIL)
                    self.assertIn(TODAYS_TEXT[name], failures(c)[0])

    def test_pending_while_collection_runs(self):
        for value in ("false", "true"):
            for name, check, _ in LOOKUP_CHECKS:
                with self.subTest(name, value=value), skip_input(value):
                    self.assertEqual(check(node(RATE_LIMITED, finished=False)).status, CheckStatus.PENDING)

    def test_another_tool_is_named_generically(self):
        oncall = {"source": {"tool": "opsgenie", "integration": "api"}, "service": {"id": "abc", "error": "HTTP 503"}}
        self.assertIn("Couldn't read on-call service abc: HTTP 503.", failures(check_escalation(node(oncall)))[0])


if __name__ == "__main__":
    unittest.main()
