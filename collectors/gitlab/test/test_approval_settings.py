#!/usr/bin/env python3
"""Tests for the .vcs.branch_protection.approval_settings that
branch_protection.sh records for vcs require-non-author-approval.

The script runs unmodified with real curl against the local HTTPS mock of the
GitLab API from test_job_token_allowlist, so status codes take the production
code paths. Only `lunar` is stubbed.
"""

import http.server
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest

from test_job_token_allowlist import LUNAR_STUB, _Handler, ok

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "branch_protection.sh")

HOST = "gitlab.example.com"
TOKEN = "test-only-gl-token"
PROJECT = "/api/v4/projects/acme%2Fplatform%2Fbackend"
RULES = PROJECT + "/approval_rules"
SETTINGS = PROJECT + "/approvals"
METADATA = "/api/v4/metadata"
NAMESPACE = "/api/v4/namespaces/acme"

GOOD_SETTINGS = {
    "approvals_before_merge": 0,
    "reset_approvals_on_push": True,
    "merge_requests_author_approval": False,
    "merge_requests_disable_committers_approval": True,
    "disable_overriding_approvers_per_merge_request": True,
}


def status(code):
    return (code, {"message": f"{code}"}, {})


def rule(name="All eligible users", rule_type="any_approver", required=1, eligible=0, branches=(), all_protected=False):
    return {
        "id": abs(hash(name)) % 1000,
        "name": name,
        "rule_type": rule_type,
        "approvals_required": required,
        "eligible_approvers": [{"id": i, "username": f"user{i}"} for i in range(eligible)],
        "protected_branches": [{"id": i, "name": b} for i, b in enumerate(branches)],
        "applies_to_all_protected_branches": all_protected,
    }


class ApprovalSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.certdir = tempfile.mkdtemp(prefix="gl-as-cert-")
        cls.cert = os.path.join(cls.certdir, "cert.pem")
        key = os.path.join(cls.certdir, "key.pem")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
             "-nodes", "-keyout", key, "-out", cls.cert, "-days", "1", "-subj", f"/CN={HOST}",
             "-addext", f"subjectAltName=DNS:{HOST},DNS:gitlab.com"],
            check=True, capture_output=True,
        )
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.daemon_threads = True
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cls.cert, key)
        cls.server.socket = ctx.wrap_socket(cls.server.socket, server_side=True)
        port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.curlrc = (f'connect-to = "{HOST}:443:127.0.0.1:{port}"\n'
                      f'connect-to = "gitlab.com:443:127.0.0.1:{port}"\n'
                      f'cacert = "{cls.cert}"\n')

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.certdir, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gl-as-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        with open(os.path.join(self.bin, "lunar"), "w") as f:
            f.write(LUNAR_STUB)
        os.chmod(os.path.join(self.bin, "lunar"), 0o755)
        with open(os.path.join(self.tmp, ".curlrc"), "w") as f:
            f.write(self.curlrc)
        self.capture = os.path.join(self.tmp, "collect.jsonl")
        self.reset()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reset(self):
        self.server.routes = {}
        self.server.served = {}
        self.server.requests = []
        if os.path.exists(self.capture):
            os.remove(self.capture)

    def route(self, path, *responses):
        self.server.routes[path] = list(responses)

    def protected_project(self, rules=(), settings=GOOD_SETTINGS, project=PROJECT):
        self.route(project, ok({"id": 42, "default_branch": "main", "merge_method": "merge",
                                "only_allow_merge_if_pipeline_succeeds": False}))
        self.route(project + "/protected_branches", ok([{
            "name": "main", "allow_force_push": False, "code_owner_approval_required": False,
            "push_access_levels": [{"access_level": 40}], "merge_access_levels": [{"access_level": 30}]}]))
        self.route(project + "/approval_rules", ok(list(rules)))
        self.route(project + "/approvals", ok(settings))
        self.route(project + "/push_rule", ok({}))
        self.route(project + "/external_status_checks", ok([]))

    def run_script(self, host=HOST):
        env = {
            "PATH": self.bin + ":" + os.environ["PATH"],
            "HOME": self.tmp,
            "CURL_HOME": self.tmp,
            "LUNAR_CAPTURE": self.capture,
            "LUNAR_COMPONENT_ID": f"{host}/acme/platform/backend",
            "LUNAR_VAR_GITLAB_HOST": host,
            "LUNAR_SECRET_GL_TOKEN": TOKEN,
        }
        result = subprocess.run(["bash", SCRIPT], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120)
        self.assertNotIn(TOKEN, result.stdout + result.stderr, "the token leaked into the output")
        return result

    def collected(self):
        if not os.path.exists(self.capture):
            return []
        with open(self.capture) as f:
            calls = [json.loads(line) for line in f]
        return [(c["args"], json.loads(c["stdin"]) if c["stdin"] else None) for c in calls]

    def approval_settings(self):
        written = [v for args, v in self.collected()
                   if args == ["collect", "-j", ".vcs.branch_protection.approval_settings", "-"]]
        self.assertEqual(len(written), 1, self.collected())
        return written[0]

    def scalar(self, path):
        for args, _ in self.collected():
            if path in args:
                return args[args.index(path) + 1]
        self.fail(f"{path} not collected: {self.collected()}")

    def paths(self):
        return [r["path"] for r in self.server.requests]

    # --- recorded settings ---------------------------------------------------

    def test_three_settings_and_an_any_approver_rule(self):
        self.protected_project(rules=[rule()])
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.approval_settings(), {
            "status": "ok", "allow_author_approval": False, "allow_committer_approval": False,
            "allow_rule_overrides": False, "enforced_rule_approvals": 1})
        self.assertEqual(self.scalar(".vcs.branch_protection.required_approvals"), "1")
        self.assertNotIn(METADATA, self.paths(), "Free/CE is only checked after a 403 or 404")

    def test_flags_are_the_inverse_where_gitlab_names_the_prevention(self):
        self.protected_project(rules=[rule()], settings=dict(
            GOOD_SETTINGS, merge_requests_author_approval=True,
            merge_requests_disable_committers_approval=False,
            disable_overriding_approvers_per_merge_request=False))
        self.run_script()
        got = self.approval_settings()
        self.assertEqual((got["allow_author_approval"], got["allow_committer_approval"], got["allow_rule_overrides"]),
                         (True, True, True))

    # --- which rules count ---------------------------------------------------

    def test_a_regular_rule_counts_only_while_gitlab_cant_approve_it_automatically(self):
        cases = [
            # (eligible, required, author approval allowed, committer approval prevented) -> enforced_rule_approvals
            ((1, 1, False, False), 0),  # the author is its only approver: auto-approved
            ((2, 1, False, False), 1),
            ((2, 2, False, False), 0),
            ((1, 1, True, False), 1),   # the author stays eligible, so one approver is enough
            ((2, 1, False, True), 0),   # commits can name every approver: auto-approved
            ((9, 1, True, True), 0),
        ]
        for (eligible, required, author_allowed, committers_prevented), want in cases:
            with self.subTest(eligible=eligible, required=required, author_allowed=author_allowed,
                              committers_prevented=committers_prevented):
                self.reset()
                self.protected_project(
                    rules=[rule("Security", "regular", required=required, eligible=eligible)],
                    settings=dict(GOOD_SETTINGS, merge_requests_author_approval=author_allowed,
                                  merge_requests_disable_committers_approval=committers_prevented))
                self.run_script()
                self.assertEqual(self.approval_settings()["enforced_rule_approvals"], want)

    def test_committer_prevention_leaves_only_all_eligible_users_rules(self):
        # GitLab filters everyone the MR's commits name, author or committer, out of a
        # rule's approvers; the MR author writes those commits, so a regular rule can be
        # emptied and approved automatically. An any_approver rule never is.
        backend = rule("Backend", "regular", required=1, eligible=2)
        for rules, want in (([backend], 0), ([backend, rule(required=1)], 1)):
            with self.subTest(rules=[r["name"] for r in rules]):
                self.reset()
                self.protected_project(rules=rules)
                self.run_script()
                self.assertEqual(self.approval_settings()["enforced_rule_approvals"], want)

    def test_rules_that_dont_count_still_add_to_required_approvals(self):
        self.protected_project(rules=[
            rule("Lunar guardrails", "regular", required=1, eligible=2),
            rule("Coverage-Check", "report_approver", required=1),
            rule("Release", "any_approver", required=1, branches=["release"]),
            rule("Optional", "any_approver", required=0),
        ])
        self.run_script()
        self.assertEqual(self.approval_settings()["enforced_rule_approvals"], 0)
        # minimum-approvals reads today's sum: every rule for the default branch.
        self.assertEqual(self.scalar(".vcs.branch_protection.required_approvals"), "2")

    def test_rule_branch_scope(self):
        cases = [
            (dict(all_protected=True), 1),
            (dict(branches=["main"]), 1),
            (dict(branches=["ma*"]), 1),
            (dict(branches=["release/*"]), 0),
        ]
        for scope, want in cases:
            with self.subTest(scope=scope):
                self.reset()
                self.protected_project(rules=[rule(**scope)])
                self.run_script()
                self.assertEqual(self.approval_settings()["enforced_rule_approvals"], want)

    def test_largest_single_rule_not_the_sum(self):
        self.protected_project(rules=[rule("A", required=1), rule("B", required=2)])
        self.run_script()
        self.assertEqual(self.approval_settings()["enforced_rule_approvals"], 2)
        self.assertEqual(self.scalar(".vcs.branch_protection.required_approvals"), "3")

    # --- when GitLab doesn't answer --------------------------------------------

    def test_403_is_forbidden_and_required_approvals_keeps_its_fallback(self):
        self.protected_project(settings=dict(GOOD_SETTINGS, approvals_before_merge=2))
        self.route(RULES, status(403))
        self.route(METADATA, ok({"enterprise": True, "plan": "ultimate"}))
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.approval_settings(), {"status": "forbidden"})
        self.assertEqual(self.scalar(".vcs.branch_protection.required_approvals"), "2")

    def test_a_reporter_token_reads_the_rules_but_not_the_settings(self):
        # GitLab lists approval rules to Reporters but shows the settings only to Maintainers.
        self.protected_project(rules=[rule(required=1)])
        self.route(SETTINGS, status(403))
        self.route(METADATA, ok({"enterprise": True, "plan": "ultimate"}))
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.approval_settings(), {"status": "forbidden"})
        self.assertEqual(self.scalar(".vcs.branch_protection.required_approvals"), "1")
        self.assertIn("HTTP 200 for approval_rules and HTTP 403 for approvals", result.stderr)
        self.assertIn("needs a token whose user is a Maintainer", result.stderr)

    def test_free_or_ce_confirmed_is_unsupported(self):
        cases = [
            ("CE", HOST, 404, {"enterprise": False}, None),
            ("unlicensed instance", HOST, 403, {"enterprise": True, "plan": "free"}, None),
            ("free GitLab.com namespace", "gitlab.com", 403, {"enterprise": True, "plan": None}, {"plan": "free"}),
        ]
        for name, host, code, metadata, namespace in cases:
            with self.subTest(name):
                self.reset()
                self.protected_project()
                self.route(RULES, status(code))
                self.route(SETTINGS, status(code))
                self.route(METADATA, ok(metadata))
                if namespace is not None:
                    self.route(NAMESPACE, ok(namespace))
                self.run_script(host=host)
                self.assertEqual(self.approval_settings(), {"status": "unsupported"})

    def test_unconfirmed_404_is_unverified(self):
        for metadata in (ok({"enterprise": True, "plan": None}), status(404)):
            with self.subTest(metadata=metadata[0]):
                self.reset()
                self.protected_project()
                self.route(RULES, status(404))
                self.route(SETTINGS, status(404))
                self.route(METADATA, metadata)
                self.run_script()
                self.assertEqual(self.approval_settings(), {"status": "unverified"})

    def test_a_namespace_plan_only_counts_on_gitlab_com(self):
        self.protected_project()
        self.route(RULES, status(403))
        self.route(METADATA, ok({"enterprise": True, "plan": None}))
        self.route(NAMESPACE, ok({"plan": "free"}))
        self.run_script()
        self.assertEqual(self.approval_settings(), {"status": "forbidden"})
        self.assertNotIn(NAMESPACE, self.paths())

    def test_settings_without_the_flags_are_unverified(self):
        self.protected_project(rules=[rule()], settings={"approvals_before_merge": 0})
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.approval_settings(), {"status": "unverified"})
        self.assertEqual(self.scalar(".vcs.branch_protection.required_approvals"), "1")

    def test_token_and_server_failures_record_nothing(self):
        for endpoint, code in ((RULES, 401), (RULES, 429), (RULES, 500), (RULES, 302), (SETTINGS, 503)):
            with self.subTest(endpoint=endpoint, code=code):
                self.reset()
                self.protected_project(rules=[rule()])
                self.route(endpoint, status(code))
                result = self.run_script()
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"HTTP {code}", result.stderr)
                self.assertEqual(self.collected(), [], "a failed run must leave the last record standing")

    def test_unprotected_default_branch_reads_no_approvals(self):
        self.protected_project(rules=[rule()])
        self.route(PROJECT + "/protected_branches", ok([]))
        self.run_script()
        self.assertEqual(self.scalar(".vcs.branch_protection.enabled"), "false")
        self.assertNotIn(RULES, self.paths())
        self.assertNotIn(SETTINGS, self.paths())


if __name__ == "__main__":
    unittest.main()
