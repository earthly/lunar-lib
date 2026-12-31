"""Unit tests for the AWS SOC 2 checks in the terraform policy.

Run from this directory:  python3 -m unittest test_aws_soc2_checks -v

Each test builds a Component JSON node whose `.iac.native.terraform.files[].hcl`
mirrors the hcl2json shape the terraform collector produces, then asserts the
check resolves to PASS / FAIL / SKIPPED. Tests built with `hcl()` start from real
HCL parsed by hcl2json, which the Earthfile's test target installs.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lunar_policy import Node, CheckStatus  # noqa: E402

import aws_alb_waf_enabled
import aws_cloudtrail_multi_region
import aws_security_group_no_public_postgres
import aws_security_group_no_public_ssh
import aws_eks_control_plane_logging
import aws_elb_access_logging
import aws_ebs_snapshot_encryption
import aws_ebs_volume_encryption
import aws_elb_https_only
import aws_tls_policy_approved
import aws_stateful_backup_configured
import aws_guardduty_enabled
import aws_rds_cloudwatch_logging
import aws_s3_block_public_access
import aws_s3_access_logging
import aws_vpc_flow_logs
import aws_security_group_no_public_admin_ports
import aws_rds_encryption_at_rest
import aws_rds_not_publicly_accessible
import aws_rds_snapshot_encryption
import aws_s3_encryption_at_rest
import aws_s3_no_static_website
import aws_s3_no_public_acl
import aws_iam_password_min_length
import aws_iam_no_direct_user_policies
import aws_acm_cert_dns_validation
import aws_eks_private_endpoint
import aws_dynamodb_encryption
import aws_lambda_not_public
import aws_cloudtrail_log_file_validation
import aws_cloudtrail_kms_encryption
import aws_iam_role_permissions_boundary
import aws_imdsv2_required
import opentofu_state_encryption
import aws_s3_versioning_enabled
import aws_s3_deny_insecure_transport
import aws_s3_abort_incomplete_multipart
import aws_s3_object_lock_enabled
import aws_dynamodb_deletion_protection
import aws_secretsmanager_rotation_enabled
import aws_secretsmanager_block_public_policy
import aws_iam_no_wildcard_actions
import aws_iam_passrole_scoped
import allowed_resource_types
import policy_documents
from helpers import module_source_matches


def node(resource):
    """Build a node from a {type: {name: [cfg]}} resource map."""
    return Node.from_component_json(
        {"iac": {"native": {"terraform": {"files": [
            {"path": "main.tf", "hcl": {"resource": resource}}
        ]}}}}
    )


def node_module(module):
    """Build a node from a {name: [cfg]} module-call map."""
    return Node.from_component_json(
        {"iac": {"native": {"terraform": {"files": [
            {"path": "main.tf", "hcl": {"module": module}}
        ]}}}}
    )


def node_terraform(tf):
    """Build a node from a terraform {} block body (a list of block dicts)."""
    return Node.from_component_json(
        {"iac": {"native": {"terraform": {"files": [
            {"path": "main.tf", "hcl": {"terraform": tf}}
        ]}}}}
    )


EMPTY = Node.from_component_json({"iac": {"native": {"terraform": {"files": []}}}})


def failure_message(mod, n, **env):
    """The check's failure text — asserted where a wrong diagnosis would mislead."""
    for k, v in env.items():
        os.environ["LUNAR_VAR_" + k] = v
    try:
        c = mod.main(n)
    finally:
        for k in env:
            os.environ.pop("LUNAR_VAR_" + k, None)
    return " ".join(r.failure_message or "" for r in getattr(c, "_results", []))


def status(mod, n):
    # The SDK's Check.status property aggregates FAIL/ERROR/PENDING but not
    # SKIPPED (a skipped check reports PASS via .status while the real runtime
    # still receives the SKIPPED result). Detect the skip from the result set.
    c = mod.main(n)
    for r in getattr(c, "_results", []):
        if r.result == CheckStatus.SKIPPED:
            return CheckStatus.SKIPPED
    return c.status


class TestAlbWaf(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_lb": {"web": [{}]},
                  "aws_wafv2_web_acl_association": {"a": [{"resource_arn": "${aws_lb.web.arn}"}]}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_lb": {"web": [{}]}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.FAIL)

    def test_skip_internal_only(self):
        n = node({"aws_lb": {"internal": [{"internal": True}]}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.SKIPPED)

    def test_fail_substring_collision(self):
        # ALB "web" has no WAF; "web2" does. "web" must still FAIL (no substring match).
        n = node({"aws_lb": {"web": [{}], "web2": [{}]},
                  "aws_wafv2_web_acl_association": {"a": [{"resource_arn": "${aws_lb.web2.arn}"}]}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.FAIL)


class TestCloudTrail(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_cloudtrail": {"t": [
            {"is_multi_region_trail": True, "cloud_watch_logs_group_arn": "${aws_cloudwatch_log_group.t.arn}"}]}})
        self.assertEqual(status(aws_cloudtrail_multi_region, n), CheckStatus.PASS)

    def test_fail_absent(self):
        n = node({"aws_s3_bucket": {"b": [{}]}})
        self.assertEqual(status(aws_cloudtrail_multi_region, n), CheckStatus.FAIL)

    def test_fail_not_multiregion(self):
        n = node({"aws_cloudtrail": {"t": [{"is_multi_region_trail": False}]}})
        self.assertEqual(status(aws_cloudtrail_multi_region, n), CheckStatus.FAIL)


class TestSgPostgres(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_security_group_rule": {"r": [
            {"type": "ingress", "from_port": 5432, "to_port": 5432, "protocol": "tcp",
             "source_security_group_id": "${aws_security_group.eks.id}"}]}})
        self.assertEqual(status(aws_security_group_no_public_postgres, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_security_group_rule": {"r": [
            {"type": "ingress", "from_port": 5432, "to_port": 5432, "protocol": "tcp",
             "cidr_blocks": ["0.0.0.0/0"]}]}})
        self.assertEqual(status(aws_security_group_no_public_postgres, n), CheckStatus.FAIL)

    def test_skip(self):
        n = node({"aws_db_instance": {"db": [{}]}})
        self.assertEqual(status(aws_security_group_no_public_postgres, n), CheckStatus.SKIPPED)


class TestSgSsh(unittest.TestCase):
    def test_pass_inline(self):
        n = node({"aws_security_group": {"sg": [
            {"ingress": [{"from_port": 22, "to_port": 22, "protocol": "tcp",
                          "cidr_blocks": ["10.0.0.0/8"]}]}]}})
        self.assertEqual(status(aws_security_group_no_public_ssh, n), CheckStatus.PASS)

    def test_fail_all_ports(self):
        n = node({"aws_security_group": {"sg": [
            {"ingress": [{"protocol": "-1", "cidr_blocks": ["0.0.0.0/0"]}]}]}})
        self.assertEqual(status(aws_security_group_no_public_ssh, n), CheckStatus.FAIL)

    def test_fail_v6(self):
        n = node({"aws_vpc_security_group_ingress_rule": {"r": [
            {"from_port": 22, "to_port": 22, "ip_protocol": "tcp", "cidr_ipv6": "::/0"}]}})
        self.assertEqual(status(aws_security_group_no_public_ssh, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_security_group_no_public_ssh, EMPTY), CheckStatus.SKIPPED)


class TestEksLogging(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_eks_cluster": {"c": [
            {"enabled_cluster_log_types": ["api", "audit", "authenticator", "controllerManager", "scheduler"]}]}})
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.PASS)

    def test_fail_partial(self):
        n = node({"aws_eks_cluster": {"c": [{"enabled_cluster_log_types": ["api"]}]}})
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_eks_control_plane_logging, EMPTY), CheckStatus.SKIPPED)

    def test_pass_module(self):
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws",
                                  "cluster_enabled_log_types": ["api", "audit", "authenticator",
                                                                "controllerManager", "scheduler"]}]})
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.PASS)

    def test_fail_module_default(self):
        # module default (api/audit/authenticator) is missing controllerManager + scheduler
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws"}]})
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.FAIL)


class TestElbAccessLogging(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_lb": {"l": [{"access_logs": [{"enabled": True, "bucket": "logs"}]}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_lb": {"l": [{}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_elb_access_logging, EMPTY), CheckStatus.SKIPPED)

    def test_fail_lb_bucket_no_enabled(self):
        # aws_lb access_logs.enabled defaults to false even with a bucket.
        n = node({"aws_lb": {"l": [{"access_logs": [{"bucket": "logs"}]}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.FAIL)

    def test_pass_elb_bucket_no_enabled(self):
        # classic aws_elb access_logs defaults to enabled when the block is present.
        n = node({"aws_elb": {"l": [{"access_logs": [{"bucket": "logs"}]}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.PASS)


class TestEbsSnapshot(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(status(aws_ebs_snapshot_encryption,
                                 node({"aws_ebs_snapshot": {"s": [{"encrypted": True}]}})), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_ebs_snapshot_encryption,
                                 node({"aws_ebs_snapshot": {"s": [{}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_ebs_snapshot_encryption, EMPTY), CheckStatus.SKIPPED)


class TestEbsVolume(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(status(aws_ebs_volume_encryption,
                                 node({"aws_ebs_volume": {"v": [{"encrypted": True}]}})), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_ebs_volume_encryption,
                                 node({"aws_ebs_volume": {"v": [{"size": 100}]}})), CheckStatus.FAIL)

    def test_fail_instance_block_device(self):
        n = node({"aws_instance": {"web": [{"root_block_device": [{"volume_size": 50}]}]}})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_ebs_volume_encryption, EMPTY), CheckStatus.SKIPPED)


class TestElbHttps(unittest.TestCase):
    def test_pass_https(self):
        self.assertEqual(status(aws_elb_https_only,
                                 node({"aws_lb_listener": {"h": [{"protocol": "HTTPS"}]}})), CheckStatus.PASS)

    def test_pass_redirect(self):
        n = node({"aws_lb_listener": {"h": [
            {"protocol": "HTTP", "default_action": [
                {"type": "redirect", "redirect": [{"protocol": "HTTPS", "status_code": "HTTP_301"}]}]}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_elb_https_only,
                                 node({"aws_lb_listener": {"h": [{"protocol": "HTTP"}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_elb_https_only, EMPTY), CheckStatus.SKIPPED)


class TestGuardDuty(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(status(aws_guardduty_enabled,
                                 node({"aws_guardduty_detector": {"d": [{"enable": True}]}})), CheckStatus.PASS)

    def test_fail_absent(self):
        self.assertEqual(status(aws_guardduty_enabled,
                                 node({"aws_s3_bucket": {"b": [{}]}})), CheckStatus.FAIL)


class TestRdsLogging(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_db_instance": {"db": [{"enabled_cloudwatch_logs_exports": ["postgresql", "upgrade"]}]}})
        self.assertEqual(status(aws_rds_cloudwatch_logging, n), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_rds_cloudwatch_logging,
                                 node({"aws_db_instance": {"db": [{"engine": "postgres"}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_rds_cloudwatch_logging, EMPTY), CheckStatus.SKIPPED)

    def test_pass_module(self):
        n = node_module({"db": [{"source": "terraform-aws-modules/rds/aws",
                                 "enabled_cloudwatch_logs_exports": ["postgresql"]}]})
        self.assertEqual(status(aws_rds_cloudwatch_logging, n), CheckStatus.PASS)

    def test_fail_module(self):
        n = node_module({"db": [{"source": "terraform-aws-modules/rds/aws"}]})
        self.assertEqual(status(aws_rds_cloudwatch_logging, n), CheckStatus.FAIL)


class TestS3PublicAccess(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_public_access_block": {"b": [
                      {"bucket": "${aws_s3_bucket.b.id}", "block_public_acls": True,
                       "block_public_policy": True, "ignore_public_acls": True,
                       "restrict_public_buckets": True}]}})
        self.assertEqual(status(aws_s3_block_public_access, n), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_s3_block_public_access,
                                 node({"aws_s3_bucket": {"b": [{}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_s3_block_public_access, EMPTY), CheckStatus.SKIPPED)


class TestS3AccessLogging(unittest.TestCase):
    def logging_node(self, logging, bucket=None):
        return node({"aws_s3_bucket": {"b": [bucket if bucket is not None else {}]},
                     "aws_s3_bucket_logging": {"lg": [dict(
                         bucket="${aws_s3_bucket.b.id}", target_bucket="destination", **logging)]}})

    def test_literal_logging_count_zero_fails(self):
        self.assertEqual(status(aws_s3_access_logging, self.logging_node({"count": 0})), CheckStatus.FAIL)

    def test_literal_positive_logging_count_passes(self):
        self.assertEqual(status(aws_s3_access_logging, self.logging_node({"count": 1})), CheckStatus.PASS)

    def test_empty_logging_for_each_fails(self):
        self.assertEqual(status(aws_s3_access_logging, self.logging_node({"for_each": {}})), CheckStatus.FAIL)

    def test_nonempty_literal_logging_for_each_passes(self):
        self.assertEqual(status(aws_s3_access_logging, self.logging_node({"for_each": {"one": 1}})), CheckStatus.PASS)

    def test_symbolic_logging_condition_is_unverified(self):
        for condition in ({"count": "${var.enabled ? 1 : 0}"}, {"for_each": "${var.instances}"}):
            with self.subTest(condition=condition):
                n = self.logging_node(condition)
                self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.SKIPPED)
                self.assertIn("UNVERIFIED", failure_message(aws_s3_access_logging, n))

    def test_literal_absent_bucket_is_not_required_to_log(self):
        for condition in ({"count": 0}, {"for_each": {}}):
            with self.subTest(condition=condition):
                n = node({"aws_s3_bucket": {"b": [condition]}})
                self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.SKIPPED)

    def test_symbolic_bucket_without_logging_fails(self):
        n = node({"aws_s3_bucket": {"b": [{"count": "${var.enabled ? 1 : 0}"}]}})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.FAIL)

    def test_symbolic_bucket_with_inline_logging_passes(self):
        n = node({"aws_s3_bucket": {"b": [{"count": "${var.enabled ? 1 : 0}",
                                          "logging": [{"target_bucket": "destination"}]}]}})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.PASS)

    def test_symbolic_bucket_with_unconditional_logging_passes(self):
        n = self.logging_node({}, bucket={"count": "${var.enabled ? 1 : 0}"})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.PASS)

    def test_symbolic_bucket_and_logging_conditions_are_unverified(self):
        n = self.logging_node({"count": "${var.enabled ? 1 : 0}"},
                              bucket={"count": "${var.enabled ? 1 : 0}"})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.SKIPPED)
        self.assertIn("UNVERIFIED", failure_message(aws_s3_access_logging, n))

    def test_missing_or_empty_logging_target_fails(self):
        for target in ({}, {"target_bucket": ""}, {"target_bucket": None}):
            with self.subTest(target=target):
                n = node({"aws_s3_bucket": {"b": [{}]}, "aws_s3_bucket_logging": {
                    "lg": [dict(bucket="${aws_s3_bucket.b.id}", **target)]}})
                self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.FAIL)

    def test_known_failure_is_not_masked_by_unknown_condition(self):
        for buckets in ({"bad": [{}], "unknown": [{"count": "${var.count}"}]},
                        {"unknown": [{"count": "${var.count}"}], "bad": [{}]}):
            with self.subTest(buckets=buckets):
                n = node({"aws_s3_bucket": buckets, "aws_s3_bucket_logging": {
                    "unknown": [{"count": "${var.count}", "bucket": "${aws_s3_bucket.unknown.id}",
                                 "target_bucket": "destination"}]}})
                self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.FAIL)
                self.assertIn("aws_s3_bucket.bad", failure_message(aws_s3_access_logging, n))
                self.assertIn("UNVERIFIED", failure_message(aws_s3_access_logging, n))

    def test_active_logger_is_sufficient_despite_optional_duplicate(self):
        n = node({"aws_s3_bucket": {"b": [{}]}, "aws_s3_bucket_logging": {
            "active": [{"bucket": "${aws_s3_bucket.b.id}", "target_bucket": "destination"}],
            "optional": [{"count": "${var.count}", "bucket": "${aws_s3_bucket.b.id}",
                          "target_bucket": "destination"}]}})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.PASS)

    def test_inline_logging_target_passes(self):
        n = node({"aws_s3_bucket": {"b": [{"logging": [{"target_bucket": "destination"}]}]}})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.PASS)

    def test_pass_separate(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_logging": {"lg": [
                      {"bucket": "${aws_s3_bucket.b.id}", "target_bucket": "${aws_s3_bucket.logs.id}"}]}})
        self.assertEqual(status(aws_s3_access_logging, n), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_s3_access_logging,
                                 node({"aws_s3_bucket": {"b": [{}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_s3_access_logging, EMPTY), CheckStatus.SKIPPED)


class TestS3TerminalLogDestinations(unittest.TestCase):
    path = "modules/bootstrap/access-logs.tf"
    identity = path + ":aws_s3_bucket.logs"

    def resources(self):
        return {
            "aws_s3_bucket": {"src": [{}], "logs": [{}]},
            "aws_s3_bucket_logging": {"src": [{
                "bucket": "${aws_s3_bucket.src.id}",
                "target_bucket": "${aws_s3_bucket.logs.id}",
            }]},
        }

    def evaluate(self, resources, value=None, path=None, extra_files=()):
        files = [{"path": path or self.path, "hcl": {"resource": resources}}, *extra_files]
        n = Node.from_component_json({"iac": {"native": {"terraform": {"files": files}}}})
        if value is None:
            value = json.dumps({self.identity: "ENG-2400: approved terminal destination"})
        with patch.dict(os.environ, {"LUNAR_VAR_s3_terminal_log_destinations": value}):
            c = aws_s3_access_logging.main(n)
        results = list(c._results)
        outcome = CheckStatus.SKIPPED if any(r.result == CheckStatus.SKIPPED for r in results) else c.status
        return outcome, " ".join(r.failure_message or "" for r in results)

    def test_approved_destination_is_named_skip_not_pass(self):
        outcome, message = self.evaluate(self.resources())
        self.assertEqual(outcome, CheckStatus.SKIPPED)
        self.assertIn(self.identity, message)

    def test_no_exception_still_requires_destination_logging(self):
        self.assertEqual(self.evaluate(self.resources(), "{}")[0], CheckStatus.FAIL)

    def test_shared_input_does_not_fail_other_logged_component(self):
        resources = self.resources()
        del resources["aws_s3_bucket"]["logs"]
        resources["aws_s3_bucket_logging"]["src"][0]["target_bucket"] = "external-destination"
        self.assertEqual(self.evaluate(resources, path="other/main.tf")[0], CheckStatus.PASS)

    def test_shared_input_does_not_fail_component_without_s3(self):
        self.assertEqual(self.evaluate({})[0], CheckStatus.SKIPPED)

    def test_unmatched_entry_does_not_hide_an_unlogged_bucket(self):
        self.assertEqual(self.evaluate({"aws_s3_bucket": {"unlogged": [{}]}})[0], CheckStatus.FAIL)

    def test_renamed_destination_loses_exception(self):
        resources = self.resources()
        resources["aws_s3_bucket"]["renamed"] = resources["aws_s3_bucket"].pop("logs")
        resources["aws_s3_bucket_logging"]["src"][0]["target_bucket"] = "${aws_s3_bucket.renamed.id}"
        outcome, message = self.evaluate(resources)
        self.assertEqual(outcome, CheckStatus.FAIL)
        self.assertIn("aws_s3_bucket.renamed", message)

    def test_moved_destination_loses_exception(self):
        self.assertEqual(self.evaluate(self.resources(), path="moved/main.tf")[0], CheckStatus.FAIL)

    def test_invalid_configuration_fails_closed(self):
        invalid = ["", "[]", "null", "{", json.dumps({"*:aws_s3_bucket.logs": "reason"}),
                   json.dumps({self.identity: " "}), json.dumps({self.identity: 1}),
                   json.dumps({"./" + self.identity: "reason"}),
                   json.dumps({"../" + self.identity: "reason"})]
        for value in invalid:
            with self.subTest(value=value):
                outcome, message = self.evaluate(self.resources(), value)
                self.assertEqual(outcome, CheckStatus.FAIL)
                self.assertIn("Invalid s3_terminal_log_destinations", message)

    def test_exception_requires_incoming_reference(self):
        resources = self.resources()
        resources["aws_s3_bucket_logging"]["src"][0]["target_bucket"] = "external-destination"
        outcome, message = self.evaluate(resources)
        self.assertEqual(outcome, CheckStatus.FAIL)
        self.assertIn("not a referenced terminal", message)

    def test_disabled_incoming_logger_does_not_justify_exception(self):
        for condition in ({"count": 0}, {"for_each": {}}):
            with self.subTest(condition=condition):
                resources = self.resources()
                resources["aws_s3_bucket"]["src"][0]["logging"] = [{"target_bucket": "external"}]
                resources["aws_s3_bucket_logging"]["src"][0].update(condition)
                self.assertEqual(self.evaluate(resources)[0], CheckStatus.FAIL)

    def test_self_logging_does_not_justify_exception(self):
        resources = self.resources()
        resources["aws_s3_bucket"]["src"][0]["logging"] = [{"target_bucket": "external"}]
        resources["aws_s3_bucket_logging"]["src"][0]["bucket"] = "${aws_s3_bucket.logs.id}"
        self.assertEqual(self.evaluate(resources)[0], CheckStatus.FAIL)

    def test_inline_logging_can_feed_terminal_destination(self):
        resources = self.resources()
        del resources["aws_s3_bucket_logging"]
        resources["aws_s3_bucket"]["src"][0]["logging"] = [{"target_bucket": "${aws_s3_bucket.logs.id}"}]
        self.assertEqual(self.evaluate(resources)[0], CheckStatus.SKIPPED)

    def test_disabled_inline_source_does_not_justify_exception(self):
        resources = self.resources()
        del resources["aws_s3_bucket_logging"]
        resources["aws_s3_bucket"]["src"][0].update({
            "count": 0, "logging": [{"target_bucket": "${aws_s3_bucket.logs.id}"}]})
        self.assertEqual(self.evaluate(resources)[0], CheckStatus.FAIL)

    def test_inline_self_logging_does_not_justify_exception(self):
        resources = {"aws_s3_bucket": {"logs": [{"logging": [{"target_bucket": "${aws_s3_bucket.logs.id}"}]}]}}
        self.assertEqual(self.evaluate(resources)[0], CheckStatus.FAIL)

    def test_incoming_reference_must_be_in_same_module(self):
        resources = self.resources()
        logging = resources.pop("aws_s3_bucket_logging")
        resources["aws_s3_bucket"]["src"][0]["logging"] = [{"target_bucket": "external"}]
        other = {"path": "other/main.tf", "hcl": {"resource": {"aws_s3_bucket_logging": logging}}}
        self.assertEqual(self.evaluate(resources, extra_files=[other])[0], CheckStatus.FAIL)

    def test_exception_does_not_cover_same_name_in_other_module(self):
        other = {"path": "other/main.tf", "hcl": {"resource": {"aws_s3_bucket": {"logs": [{}]}}}}
        self.assertEqual(self.evaluate(self.resources(), extra_files=[other])[0], CheckStatus.FAIL)

    def test_exception_does_not_clear_other_bucket_failure(self):
        resources = self.resources()
        resources["aws_s3_bucket"]["unlogged"] = [{}]
        outcome, message = self.evaluate(resources)
        self.assertEqual(outcome, CheckStatus.FAIL)
        self.assertIn("aws_s3_bucket.unlogged", message)

    def test_conditional_logging_remains_unverified_and_names_exception(self):
        resources = self.resources()
        resources["aws_s3_bucket_logging"]["src"][0]["count"] = "${var.enabled ? 1 : 0}"
        outcome, message = self.evaluate(resources)
        self.assertEqual(outcome, CheckStatus.SKIPPED)
        self.assertIn("UNVERIFIED", message)
        self.assertIn(self.identity, message)

    def test_module_split_across_files_keeps_valid_coverage(self):
        for directory in ("", "modules/bootstrap/"):
            with self.subTest(directory=directory):
                resources = self.resources()
                logging = resources.pop("aws_s3_bucket_logging")
                other = {"path": directory + "logging.tf", "hcl": {"resource": {"aws_s3_bucket_logging": logging}}}
                key = directory + "buckets.tf:aws_s3_bucket.logs"
                outcome, _ = self.evaluate(resources, json.dumps({key: "reason"}),
                                           path=directory + "buckets.tf", extra_files=[other])
                self.assertEqual(outcome, CheckStatus.SKIPPED)


class TestVpcFlowLogs(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_vpc": {"v": [{}]},
                  "aws_flow_log": {"f": [{"vpc_id": "${aws_vpc.v.id}"}]}})
        self.assertEqual(status(aws_vpc_flow_logs, n), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_vpc_flow_logs,
                                 node({"aws_vpc": {"v": [{}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_vpc_flow_logs, EMPTY), CheckStatus.SKIPPED)

    def test_pass_module(self):
        n = node_module({"vpc": [{"source": "terraform-aws-modules/vpc/aws", "enable_flow_log": True}]})
        self.assertEqual(status(aws_vpc_flow_logs, n), CheckStatus.PASS)

    def test_fail_module(self):
        n = node_module({"vpc": [{"source": "terraform-aws-modules/vpc/aws"}]})
        self.assertEqual(status(aws_vpc_flow_logs, n), CheckStatus.FAIL)


class TestSgAdminPorts(unittest.TestCase):
    def test_pass_restricted(self):
        n = node({"aws_security_group": {"db": [
            {"ingress": [{"from_port": 3306, "to_port": 3306, "protocol": "tcp",
                          "cidr_blocks": ["10.0.0.0/8"]}]}]}})
        self.assertEqual(status(aws_security_group_no_public_admin_ports, n), CheckStatus.PASS)

    def test_fail_public_rdp(self):
        n = node({"aws_security_group": {"win": [
            {"ingress": [{"from_port": 3389, "to_port": 3389, "protocol": "tcp",
                          "cidr_blocks": ["0.0.0.0/0"]}]}]}})
        self.assertEqual(status(aws_security_group_no_public_admin_ports, n), CheckStatus.FAIL)

    def test_fail_public_mysql_v6(self):
        n = node({"aws_vpc_security_group_ingress_rule": {"r": [
            {"from_port": 3306, "to_port": 3306, "ip_protocol": "tcp", "cidr_ipv6": "::/0"}]}})
        self.assertEqual(status(aws_security_group_no_public_admin_ports, n), CheckStatus.FAIL)

    def test_pass_ssh_not_double_counted(self):
        # SSH (22) is owned by the dedicated check; admin-ports must ignore it.
        n = node({"aws_security_group": {"sg": [
            {"ingress": [{"from_port": 22, "to_port": 22, "protocol": "tcp",
                          "cidr_blocks": ["0.0.0.0/0"]}]}]}})
        self.assertEqual(status(aws_security_group_no_public_admin_ports, n), CheckStatus.PASS)

    def test_fail_all_ports(self):
        n = node({"aws_security_group": {"sg": [
            {"ingress": [{"protocol": "-1", "cidr_blocks": ["0.0.0.0/0"]}]}]}})
        self.assertEqual(status(aws_security_group_no_public_admin_ports, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_security_group_no_public_admin_ports, EMPTY), CheckStatus.SKIPPED)


class TestRdsEncryption(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_db_instance": {"db": [{"storage_encrypted": True}]}})
        self.assertEqual(status(aws_rds_encryption_at_rest, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_db_instance": {"db": [{"engine": "postgres"}]}})
        self.assertEqual(status(aws_rds_encryption_at_rest, n), CheckStatus.FAIL)

    def test_pass_replica_inherits(self):
        n = node({"aws_db_instance": {"replica": [{"replicate_source_db": "${aws_db_instance.db.identifier}"}]}})
        self.assertEqual(status(aws_rds_encryption_at_rest, n), CheckStatus.PASS)

    def test_pass_module(self):
        n = node_module({"db": [{"source": "terraform-aws-modules/rds/aws", "storage_encrypted": True}]})
        self.assertEqual(status(aws_rds_encryption_at_rest, n), CheckStatus.PASS)

    def test_fail_module(self):
        n = node_module({"db": [{"source": "terraform-aws-modules/rds/aws"}]})
        self.assertEqual(status(aws_rds_encryption_at_rest, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_rds_encryption_at_rest, EMPTY), CheckStatus.SKIPPED)


class TestRdsNotPublic(unittest.TestCase):
    def test_pass_default(self):
        n = node({"aws_db_instance": {"db": [{"engine": "postgres"}]}})
        self.assertEqual(status(aws_rds_not_publicly_accessible, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_db_instance": {"db": [{"publicly_accessible": True}]}})
        self.assertEqual(status(aws_rds_not_publicly_accessible, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_rds_not_publicly_accessible, EMPTY), CheckStatus.SKIPPED)


class TestRdsSnapshotEncryption(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_db_instance": {"db": [{"storage_encrypted": True}]},
                  "aws_db_snapshot": {"s": [{"db_instance_identifier": "${aws_db_instance.db.identifier}"}]}})
        self.assertEqual(status(aws_rds_snapshot_encryption, n), CheckStatus.PASS)

    def test_fail_unencrypted_source(self):
        n = node({"aws_db_instance": {"db": [{"engine": "postgres"}]},
                  "aws_db_snapshot": {"s": [{"db_instance_identifier": "${aws_db_instance.db.identifier}"}]}})
        self.assertEqual(status(aws_rds_snapshot_encryption, n), CheckStatus.FAIL)

    def test_pass_external_source_unresolved(self):
        # Literal external identifier we cannot inspect → no finding.
        n = node({"aws_db_snapshot": {"s": [{"db_instance_identifier": "legacy-db"}]}})
        self.assertEqual(status(aws_rds_snapshot_encryption, n), CheckStatus.PASS)

    def test_skip(self):
        self.assertEqual(status(aws_rds_snapshot_encryption, EMPTY), CheckStatus.SKIPPED)


class TestS3Encryption(unittest.TestCase):
    def test_pass_separate(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_server_side_encryption_configuration": {"e": [
                      {"bucket": "${aws_s3_bucket.b.id}"}]}})
        self.assertEqual(status(aws_s3_encryption_at_rest, n), CheckStatus.PASS)

    def test_pass_inline(self):
        n = node({"aws_s3_bucket": {"b": [{"server_side_encryption_configuration": [{"rule": [{}]}]}]}})
        self.assertEqual(status(aws_s3_encryption_at_rest, n), CheckStatus.PASS)

    def test_fail(self):
        self.assertEqual(status(aws_s3_encryption_at_rest,
                                 node({"aws_s3_bucket": {"b": [{}]}})), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_s3_encryption_at_rest, EMPTY), CheckStatus.SKIPPED)


class TestS3NoStaticWebsite(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(status(aws_s3_no_static_website,
                                 node({"aws_s3_bucket": {"b": [{}]}})), CheckStatus.PASS)

    def test_fail_separate(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_website_configuration": {"w": [{"bucket": "${aws_s3_bucket.b.id}"}]}})
        self.assertEqual(status(aws_s3_no_static_website, n), CheckStatus.FAIL)

    def test_fail_inline(self):
        n = node({"aws_s3_bucket": {"b": [{"website": [{"index_document": "index.html"}]}]}})
        self.assertEqual(status(aws_s3_no_static_website, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_s3_no_static_website, EMPTY), CheckStatus.SKIPPED)


class TestS3NoPublicAcl(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_acl": {"a": [{"bucket": "${aws_s3_bucket.b.id}", "acl": "private"}]}})
        self.assertEqual(status(aws_s3_no_public_acl, n), CheckStatus.PASS)

    def test_fail_canned(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_acl": {"a": [{"acl": "public-read"}]}})
        self.assertEqual(status(aws_s3_no_public_acl, n), CheckStatus.FAIL)

    def test_fail_inline_acl(self):
        n = node({"aws_s3_bucket": {"b": [{"acl": "public-read-write"}]}})
        self.assertEqual(status(aws_s3_no_public_acl, n), CheckStatus.FAIL)

    def test_fail_grant_allusers(self):
        n = node({"aws_s3_bucket": {"b": [{}]},
                  "aws_s3_bucket_acl": {"a": [{"access_control_policy": [
                      {"grant": [{"grantee": [
                          {"uri": "http://acs.amazonaws.com/groups/global/AllUsers", "type": "Group"}]}]}]}]}})
        self.assertEqual(status(aws_s3_no_public_acl, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_s3_no_public_acl, EMPTY), CheckStatus.SKIPPED)


class TestIamPasswordMinLength(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_iam_account_password_policy": {"p": [{"minimum_password_length": 16}]}})
        self.assertEqual(status(aws_iam_password_min_length, n), CheckStatus.PASS)

    def test_fail_too_short(self):
        n = node({"aws_iam_account_password_policy": {"p": [{"minimum_password_length": 8}]}})
        self.assertEqual(status(aws_iam_password_min_length, n), CheckStatus.FAIL)

    def test_fail_absent_is_violation(self):
        # Account-scoped (like guardduty/cloudtrail): no password policy at all
        # is a finding, not a skip — absence IS the violation.
        n = node({"aws_s3_bucket": {"b": [{}]}})
        self.assertEqual(status(aws_iam_password_min_length, n), CheckStatus.FAIL)


class TestIamNoDirectUserPolicies(unittest.TestCase):
    def test_pass_group(self):
        n = node({"aws_iam_user": {"u": [{}]},
                  "aws_iam_group_policy_attachment": {"g": [{}]}})
        self.assertEqual(status(aws_iam_no_direct_user_policies, n), CheckStatus.PASS)

    def test_fail_inline(self):
        n = node({"aws_iam_user_policy": {"up": [{"user": "${aws_iam_user.u.name}"}]}})
        self.assertEqual(status(aws_iam_no_direct_user_policies, n), CheckStatus.FAIL)

    def test_fail_attachment(self):
        n = node({"aws_iam_user_policy_attachment": {"a": [{}]}})
        self.assertEqual(status(aws_iam_no_direct_user_policies, n), CheckStatus.FAIL)

    def test_fail_policy_attachment_with_users(self):
        n = node({"aws_iam_policy_attachment": {"a": [{"users": ["${aws_iam_user.u.name}"]}]}})
        self.assertEqual(status(aws_iam_no_direct_user_policies, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_iam_no_direct_user_policies, EMPTY), CheckStatus.SKIPPED)


class TestAcmDnsValidation(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_acm_certificate": {"c": [{"domain_name": "x.io", "validation_method": "DNS"}]}})
        self.assertEqual(status(aws_acm_cert_dns_validation, n), CheckStatus.PASS)

    def test_fail_email(self):
        n = node({"aws_acm_certificate": {"c": [{"domain_name": "x.io", "validation_method": "EMAIL"}]}})
        self.assertEqual(status(aws_acm_cert_dns_validation, n), CheckStatus.FAIL)

    def test_pass_imported(self):
        n = node({"aws_acm_certificate": {"c": [{"private_key": "x", "certificate_body": "y"}]}})
        self.assertEqual(status(aws_acm_cert_dns_validation, n), CheckStatus.PASS)

    def test_skip(self):
        self.assertEqual(status(aws_acm_cert_dns_validation, EMPTY), CheckStatus.SKIPPED)


class TestEksPrivateEndpoint(unittest.TestCase):
    def test_pass_raw(self):
        n = node({"aws_eks_cluster": {"c": [{"vpc_config": [{"endpoint_private_access": True}]}]}})
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.PASS)

    def test_fail_raw_default(self):
        n = node({"aws_eks_cluster": {"c": [{"vpc_config": [{"endpoint_public_access": True}]}]}})
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.FAIL)

    def test_pass_module_default(self):
        # The module defaults cluster_endpoint_private_access to true.
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws"}]})
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.PASS)

    def test_fail_module_explicit_false(self):
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws",
                                  "cluster_endpoint_private_access": False}]})
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_eks_private_endpoint, EMPTY), CheckStatus.SKIPPED)


class TestDynamoEncryption(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_dynamodb_table": {"t": [{"server_side_encryption": [{"enabled": True}]}]}})
        self.assertEqual(status(aws_dynamodb_encryption, n), CheckStatus.PASS)

    def test_fail_absent_block(self):
        n = node({"aws_dynamodb_table": {"t": [{"name": "items"}]}})
        self.assertEqual(status(aws_dynamodb_encryption, n), CheckStatus.FAIL)

    def test_fail_disabled(self):
        n = node({"aws_dynamodb_table": {"t": [{"server_side_encryption": [{"enabled": False}]}]}})
        self.assertEqual(status(aws_dynamodb_encryption, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_dynamodb_encryption, EMPTY), CheckStatus.SKIPPED)


class TestLambdaNotPublic(unittest.TestCase):
    def test_pass_scoped(self):
        n = node({"aws_lambda_permission": {"p": [
            {"principal": "s3.amazonaws.com", "source_arn": "${aws_s3_bucket.b.arn}"}]}})
        self.assertEqual(status(aws_lambda_not_public, n), CheckStatus.PASS)

    def test_pass_star_with_source(self):
        n = node({"aws_lambda_permission": {"p": [{"principal": "*", "source_account": "123456789012"}]}})
        self.assertEqual(status(aws_lambda_not_public, n), CheckStatus.PASS)

    def test_pass_star_with_org_id(self):
        # principal "*" scoped to an AWS Organization is org-internal, not public.
        n = node({"aws_lambda_permission": {"p": [{"principal": "*", "principal_org_id": "o-abc123"}]}})
        self.assertEqual(status(aws_lambda_not_public, n), CheckStatus.PASS)

    def test_fail_star(self):
        n = node({"aws_lambda_permission": {"p": [{"principal": "*"}]}})
        self.assertEqual(status(aws_lambda_not_public, n), CheckStatus.FAIL)

    def test_fail_url_none(self):
        n = node({"aws_lambda_function_url": {"u": [{"authorization_type": "NONE"}]}})
        self.assertEqual(status(aws_lambda_not_public, n), CheckStatus.FAIL)

    def test_skip(self):
        self.assertEqual(status(aws_lambda_not_public, EMPTY), CheckStatus.SKIPPED)


class TestCloudTrailLogFileValidation(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_cloudtrail": {"t": [{"enable_log_file_validation": True}]}})
        self.assertEqual(status(aws_cloudtrail_log_file_validation, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_cloudtrail": {"t": [{"name": "main"}]}})
        self.assertEqual(status(aws_cloudtrail_log_file_validation, n), CheckStatus.FAIL)

    def test_skip_no_trail(self):
        # Trail absence is owned by aws-cloudtrail-multi-region.
        n = node({"aws_s3_bucket": {"b": [{}]}})
        self.assertEqual(status(aws_cloudtrail_log_file_validation, n), CheckStatus.SKIPPED)


class TestCloudTrailKmsEncryption(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_cloudtrail": {"t": [{"kms_key_id": "${aws_kms_key.ct.arn}"}]}})
        self.assertEqual(status(aws_cloudtrail_kms_encryption, n), CheckStatus.PASS)

    def test_fail(self):
        n = node({"aws_cloudtrail": {"t": [{"name": "main"}]}})
        self.assertEqual(status(aws_cloudtrail_kms_encryption, n), CheckStatus.FAIL)

    def test_skip_no_trail(self):
        n = node({"aws_s3_bucket": {"b": [{}]}})
        self.assertEqual(status(aws_cloudtrail_kms_encryption, n), CheckStatus.SKIPPED)



class TestIamRolePermissionsBoundary(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_iam_role": {"app": [
            {"permissions_boundary": "arn:aws:iam::1:policy/boundary"}]}})
        self.assertEqual(
            status(aws_iam_role_permissions_boundary, n), CheckStatus.PASS)

    def test_fail_absent(self):
        n = node({"aws_iam_role": {"app": [{"name": "app"}]}})
        self.assertEqual(
            status(aws_iam_role_permissions_boundary, n), CheckStatus.FAIL)

    def test_fail_empty_string(self):
        # An empty boundary is as unbounded as no boundary.
        n = node({"aws_iam_role": {"app": [{"permissions_boundary": "  "}]}})
        self.assertEqual(
            status(aws_iam_role_permissions_boundary, n), CheckStatus.FAIL)

    def test_skip_no_roles(self):
        n = node({"aws_s3_bucket": {"b": [{}]}})
        self.assertEqual(
            status(aws_iam_role_permissions_boundary, n), CheckStatus.SKIPPED)

    def test_skip_no_terraform(self):
        self.assertEqual(
            status(aws_iam_role_permissions_boundary, EMPTY), CheckStatus.SKIPPED)


class TestImdsv2Required(unittest.TestCase):
    def test_pass(self):
        n = node({"aws_launch_template": {"lt": [{"metadata_options": [
            {"http_tokens": "required", "http_put_response_hop_limit": 1}]}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.PASS)

    def test_pass_string_hop_limit(self):
        # hcl2json renders numbers as strings in some shapes.
        n = node({"aws_instance": {"i": [{"metadata_options": [
            {"http_tokens": "required", "http_put_response_hop_limit": "1"}]}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.PASS)

    def test_fail_optional_tokens(self):
        n = node({"aws_instance": {"i": [{"metadata_options": [
            {"http_tokens": "optional", "http_put_response_hop_limit": 1}]}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.FAIL)

    def test_fail_hop_limit_two(self):
        # The AWS default. A pod on the host can reach the node role at 2.
        n = node({"aws_launch_template": {"lt": [{"metadata_options": [
            {"http_tokens": "required", "http_put_response_hop_limit": 2}]}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.FAIL)

    def test_pass_hop_limit_unset(self):
        # The provider default is 1, which is already safe — requiring it to be
        # written out would fail a hardened config on a wrong premise.
        n = node({"aws_instance": {"i": [{"metadata_options": [
            {"http_tokens": "required"}]}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.PASS)

    def test_fail_no_metadata_options(self):
        # http_tokens defaults to "optional", so absence leaves IMDSv1 open.
        n = node({"aws_instance": {"i": [{"ami": "ami-1"}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.FAIL)

    def test_fail_hop_limit_unresolved(self):
        # Set but not a literal — unknown is not the same as unset.
        n = node({"aws_instance": {"i": [{"metadata_options": [
            {"http_tokens": "required",
             "http_put_response_hop_limit": "${var.hops}"}]}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.FAIL)

    def test_skip_no_instances(self):
        n = node({"aws_s3_bucket": {"b": [{}]}})
        self.assertEqual(status(aws_imdsv2_required, n), CheckStatus.SKIPPED)


class TestOpenTofuStateEncryption(unittest.TestCase):
    def test_pass(self):
        n = node_terraform([{"encryption": [{
            "key_provider": [{"aws_kms": [{"key": [{"kms_key_id": "k"}]}]}],
            "state": [{"method": "${method.aes_gcm.m}", "enforced": True}],
        }]}])
        self.assertEqual(status(opentofu_state_encryption, n), CheckStatus.PASS)

    def test_fail_no_encryption_block(self):
        n = node_terraform([{"required_version": ">= 1.6"}])
        self.assertEqual(status(opentofu_state_encryption, n), CheckStatus.FAIL)

    def test_fail_not_enforced(self):
        # Without enforced it falls back to plaintext instead of failing.
        n = node_terraform([{"encryption": [{
            "key_provider": [{"aws_kms": [{"key": [{}]}]}],
            "state": [{"method": "${method.aes_gcm.m}", "enforced": False}],
        }]}])
        self.assertEqual(status(opentofu_state_encryption, n), CheckStatus.FAIL)

    def test_fail_no_key_provider(self):
        n = node_terraform([{"encryption": [{
            "state": [{"method": "${method.aes_gcm.m}", "enforced": True}]}]}])
        self.assertEqual(status(opentofu_state_encryption, n), CheckStatus.FAIL)

    def test_skip_no_terraform(self):
        self.assertEqual(
            status(opentofu_state_encryption, EMPTY), CheckStatus.SKIPPED)


class TlsPolicyApprovedTest(unittest.TestCase):
    """aws-tls-policy-approved: the negotiated suite, not just that TLS is on."""

    APPROVED = "ELBSecurityPolicy-TLS13-1-2-2021-06,TLSv1.2_2021"

    def run_with(self, n, approved=None):
        val = self.APPROVED if approved is None else approved
        os.environ["LUNAR_VAR_approved_tls_policies"] = val
        try:
            return status(aws_tls_policy_approved, n)
        finally:
            os.environ.pop("LUNAR_VAR_approved_tls_policies", None)

    def listener(self, **kw):
        cfg = {"protocol": "HTTPS"}
        cfg.update(kw)
        return node({"aws_lb_listener": {"web": [cfg]}})

    def test_approved_ssl_policy_passes(self):
        self.assertEqual(
            self.run_with(self.listener(ssl_policy="ELBSecurityPolicy-TLS13-1-2-2021-06")),
            CheckStatus.PASS)

    def test_unapproved_ssl_policy_fails(self):
        self.assertEqual(
            self.run_with(self.listener(ssl_policy="ELBSecurityPolicy-TLS-1-0-2015-04")),
            CheckStatus.FAIL)

    def test_https_listener_with_no_ssl_policy_fails(self):
        self.assertEqual(self.run_with(self.listener()), CheckStatus.FAIL)

    def test_missing_ssl_policy_says_so_rather_than_naming_a_bogus_policy(self):
        # Without its own branch this still fails, but reports `uses None` and
        # sends the reader looking for a policy called "None".
        msg = failure_message(aws_tls_policy_approved, self.listener(),
                              approved_tls_policies=self.APPROVED)
        self.assertIn("sets no ssl_policy", msg)
        self.assertNotIn("uses None", msg)

    def test_plaintext_listener_is_not_this_checks_business(self):
        n = node({"aws_lb_listener": {"web": [{"protocol": "HTTP"}]}})
        self.assertEqual(self.run_with(n), CheckStatus.SKIPPED)

    def test_skips_when_no_approved_list_configured(self):
        n = self.listener(ssl_policy="ELBSecurityPolicy-TLS-1-0-2015-04")
        self.assertEqual(self.run_with(n, approved=""), CheckStatus.SKIPPED)

    def test_cloudfront_minimum_protocol_version(self):
        bad = node({"aws_cloudfront_distribution": {"cdn": [
            {"viewer_certificate": [{"minimum_protocol_version": "TLSv1"}]}]}})
        good = node({"aws_cloudfront_distribution": {"cdn": [
            {"viewer_certificate": [{"minimum_protocol_version": "TLSv1.2_2021"}]}]}})
        self.assertEqual(self.run_with(bad), CheckStatus.FAIL)
        self.assertEqual(self.run_with(good), CheckStatus.PASS)

    def test_cloudfront_default_certificate_pins_its_own_policy(self):
        n = node({"aws_cloudfront_distribution": {"cdn": [
            {"viewer_certificate": [{"cloudfront_default_certificate": True}]}]}})
        self.assertEqual(self.run_with(n), CheckStatus.SKIPPED)

    def test_explicit_false_default_certificate_is_still_checked(self):
        # The provider only accepts minimum_protocol_version when this is false,
        # so `= false` is the normal ACM shape. Skipping on presence let a weak
        # minimum_protocol_version through unchecked.
        n = node({"aws_cloudfront_distribution": {"cdn": [{"viewer_certificate": [{
            "cloudfront_default_certificate": False,
            "minimum_protocol_version": "TLSv1",
        }]}]}})
        self.assertEqual(self.run_with(n), CheckStatus.FAIL)

    def test_api_gateway_security_policy(self):
        bad = node({"aws_api_gateway_domain_name": {"api": [
            {"security_policy": "TLS_1_0"}]}})
        self.assertEqual(self.run_with(bad), CheckStatus.FAIL)

    def test_skips_with_no_terraform_data(self):
        self.assertEqual(self.run_with(EMPTY), CheckStatus.SKIPPED)


class StatefulBackupConfiguredTest(unittest.TestCase):
    """aws-stateful-backup-configured: MC 9 backup coverage."""

    def test_rds_with_retention_passes(self):
        n = node({"aws_db_instance": {"db": [{"backup_retention_period": 7}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.PASS)

    def test_rds_with_zero_retention_fails(self):
        n = node({"aws_db_instance": {"db": [{"backup_retention_period": 0}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    def test_rds_with_undeclared_retention_fails(self):
        n = node({"aws_db_instance": {"db": [{"engine": "postgres"}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    def test_undeclared_retention_is_not_reported_as_unparseable(self):
        # as_int(None) is None, so without its own branch this fails with "not a
        # literal value" — which points at interpolation rather than absence.
        n = node({"aws_db_instance": {"db": [{"engine": "postgres"}]}})
        msg = failure_message(aws_stateful_backup_configured, n)
        self.assertIn("does not declare backup_retention_period", msg)
        self.assertNotIn("not a literal value", msg)

    def test_rds_with_unresolved_retention_fails(self):
        # Unknown is not known-good.
        n = node({"aws_db_instance": {"db": [
            {"backup_retention_period": "${var.retention}"}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    def test_read_replica_is_skipped(self):
        n = node({"aws_db_instance": {"replica": [
            {"replicate_source_db": "primary"}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.SKIPPED)

    def test_dynamodb_pitr_enabled_passes(self):
        n = node({"aws_dynamodb_table": {"t": [
            {"point_in_time_recovery": [{"enabled": True}]}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.PASS)

    def test_dynamodb_pitr_disabled_fails(self):
        n = node({"aws_dynamodb_table": {"t": [
            {"point_in_time_recovery": [{"enabled": False}]}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    def test_dynamodb_without_pitr_block_fails(self):
        n = node({"aws_dynamodb_table": {"t": [{"name": "t"}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    # EFS backups are a separate aws_efs_backup_policy resource keyed by
    # file_system_id. The first cut asserted an inline backup_policy block that
    # the provider has no such argument for, so the check could never pass on
    # real configuration and the test only went green on an invented shape.
    def test_efs_with_enabled_backup_policy_resource_passes(self):
        n = node({
            "aws_efs_file_system": {"fs": [{"encrypted": True}]},
            "aws_efs_backup_policy": {"fs": [{
                "file_system_id": "${aws_efs_file_system.fs.id}",
                "backup_policy": [{"status": "ENABLED"}],
            }]},
        })
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.PASS)

    def test_efs_with_disabled_backup_policy_resource_fails(self):
        n = node({
            "aws_efs_file_system": {"fs": [{"encrypted": True}]},
            "aws_efs_backup_policy": {"fs": [{
                "file_system_id": "${aws_efs_file_system.fs.id}",
                "backup_policy": [{"status": "DISABLED"}],
            }]},
        })
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    def test_efs_with_no_backup_policy_resource_fails(self):
        n = node({"aws_efs_file_system": {"fs": [{"encrypted": True}]}})
        msg = failure_message(aws_stateful_backup_configured, n)
        self.assertIn("has no aws_efs_backup_policy", msg)

    def test_efs_backup_policy_for_a_different_filesystem_does_not_count(self):
        # Correlation must be by file_system_id, not "some backup policy exists".
        n = node({
            "aws_efs_file_system": {"unbacked": [{"encrypted": True}]},
            "aws_efs_backup_policy": {"other": [{
                "file_system_id": "${aws_efs_file_system.somethingelse.id}",
                "backup_policy": [{"status": "ENABLED"}],
            }]},
        })
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.FAIL)

    def test_skips_when_no_stateful_resources(self):
        n = node({"aws_lb": {"lb": [{"internal": True}]}})
        self.assertEqual(status(aws_stateful_backup_configured, n), CheckStatus.SKIPPED)

    def test_skips_with_no_terraform_data(self):
        self.assertEqual(status(aws_stateful_backup_configured, EMPTY), CheckStatus.SKIPPED)


class TestEksModuleV21Arguments(unittest.TestCase):
    """terraform-aws-modules/eks v21 dropped the cluster_ prefix from these arguments."""

    def test_logging_pass_v21_name(self):
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws", "version": "21.24.2",
                                  "enabled_log_types": ["api", "audit", "authenticator", "controllerManager", "scheduler"]}]})
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.PASS)

    def test_logging_fail_v21_name_partial(self):
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws",
                                  "enabled_log_types": ["api"]}]})
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.FAIL)
        # The configured list is read, not the module default (which has audit).
        self.assertIn("audit, authenticator", failure_message(aws_eks_control_plane_logging, n))

    def test_private_endpoint_fail_v21_false(self):
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws",
                                  "endpoint_private_access": False}]})
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.FAIL)
        self.assertIn("sets endpoint_private_access = false",
                      failure_message(aws_eks_private_endpoint, n))

    def test_private_endpoint_pass_v21_true_with_public(self):
        # A public endpoint is not this check's concern.
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws",
                                  "endpoint_private_access": True, "endpoint_public_access": True}]})
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.PASS)

    def test_private_endpoint_fail_v20_false_message(self):
        n = node_module({"eks": [{"source": "terraform-aws-modules/eks/aws",
                                  "cluster_endpoint_private_access": "false"}]})
        self.assertIn("sets cluster_endpoint_private_access = false",
                      failure_message(aws_eks_private_endpoint, n))


class TestModuleSourceMatching(unittest.TestCase):
    """Module calls match the registry path by whole segment; submodules only on request."""

    def test_matches(self):
        for src in ("terraform-aws-modules/eks/aws",
                    "registry.terraform.io/terraform-aws-modules/eks/aws",
                    "terraform-aws-modules/eks/aws?ref=v21.0.0",
                    "Terraform-AWS-Modules/EKS/aws"):
            self.assertTrue(module_source_matches(src, "terraform-aws-modules/eks/aws"), src)

    def test_no_match(self):
        for src in ("terraform-aws-modules/eks-pod-identity/aws",
                    "terraform-aws-modules/eks/aws//modules/karpenter",
                    "terraform-aws-modules/eks/aws//modules/eks-managed-node-group?ref=v21.0.0",
                    "terraform-aws-modules/eks",
                    "./modules/eks"):
            self.assertFalse(module_source_matches(src, "terraform-aws-modules/eks/aws"), src)

    def test_submodule_on_request(self):
        want = "terraform-aws-modules/rds/aws//modules/db_instance"
        self.assertTrue(module_source_matches("terraform-aws-modules/rds/aws//modules/db_instance", want))
        self.assertFalse(module_source_matches("terraform-aws-modules/rds/aws", want))
        self.assertFalse(module_source_matches("terraform-aws-modules/rds/aws//modules/db_subnet_group", want))

    def test_git_subdir_not_confused_with_scheme(self):
        self.assertFalse(module_source_matches(
            "git::https://example.com/terraform-aws-modules/vpc/aws//modules/vpc-endpoints?ref=v6",
            "terraform-aws-modules/vpc/aws"))

    def test_eks_ignores_sibling_and_submodules(self):
        # One real cluster plus the karpenter submodule and eks-pod-identity:
        # only the cluster is evaluated.
        n = node_module({
            "eks": [{"source": "terraform-aws-modules/eks/aws", "enabled_log_types": ["api", "audit", "authenticator", "controllerManager", "scheduler"]}],
            "karpenter": [{"source": "terraform-aws-modules/eks/aws//modules/karpenter"}],
            "pod_identity": [{"source": "terraform-aws-modules/eks-pod-identity/aws"}],
        })
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.PASS)

    def test_eks_skip_when_only_non_cluster_modules(self):
        n = node_module({
            "karpenter": [{"source": "terraform-aws-modules/eks/aws//modules/karpenter"}],
            "pod_identity": [{"source": "terraform-aws-modules/eks-pod-identity/aws"}],
        })
        self.assertEqual(status(aws_eks_control_plane_logging, n), CheckStatus.SKIPPED)
        self.assertEqual(status(aws_eks_private_endpoint, n), CheckStatus.SKIPPED)

    def test_vpc_skip_vpc_endpoints_submodule(self):
        n = node_module({"endpoints": [{"source": "terraform-aws-modules/vpc/aws//modules/vpc-endpoints"}]})
        self.assertEqual(status(aws_vpc_flow_logs, n), CheckStatus.SKIPPED)

    def test_rds_skip_parameter_group_submodule(self):
        n = node_module({"pg": [{"source": "terraform-aws-modules/rds/aws//modules/db_parameter_group"}]})
        self.assertEqual(status(aws_rds_cloudwatch_logging, n), CheckStatus.SKIPPED)

    def test_rds_db_instance_submodule_and_aurora_still_evaluated(self):
        for src in ("terraform-aws-modules/rds/aws//modules/db_instance",
                    "terraform-aws-modules/rds-aurora/aws"):
            n = node_module({"db": [{"source": src}]})
            self.assertEqual(status(aws_rds_cloudwatch_logging, n), CheckStatus.FAIL, src)


class TestElbNetworkLoadBalancers(unittest.TestCase):
    """Only plaintext HTTP is flagged; NLB/GWLB access logs are out of scope."""

    def test_https_only_skip_tcp_only(self):
        n = node({"aws_lb_listener": {"tcp": [{"protocol": "TCP"}], "udp": [{"protocol": "UDP"}],
                                      "both": [{"protocol": "TCP_UDP"}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.SKIPPED)

    def test_https_only_pass_tcp_alongside_https(self):
        n = node({"aws_lb_listener": {"tcp": [{"protocol": "TCP"}], "web": [{"protocol": "HTTPS"}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.PASS)

    def test_https_only_pass_nlb_tls(self):
        n = node({"aws_lb_listener": {"tls": [{"protocol": "TLS"}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.PASS)

    def test_https_only_fail_names_only_http(self):
        n = node({"aws_lb_listener": {"tcp": [{"protocol": "TCP"}], "web": [{"protocol": "HTTP"}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.FAIL)
        msg = failure_message(aws_elb_https_only, n)
        self.assertIn("aws_lb_listener.web", msg)
        self.assertNotIn("aws_lb_listener.tcp", msg)

    def test_https_only_fail_default_protocol_is_http(self):
        n = node({"aws_lb_listener": {"web": [{"port": 80}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.FAIL)

    def test_https_only_fail_classic_tcp(self):
        # Classic listeners stay strict: Security Hub ELB.3 flags TCP too.
        n = node({"aws_elb": {"c": [{"listener": [{"lb_protocol": "TCP"}]}]}})
        self.assertEqual(status(aws_elb_https_only, n), CheckStatus.FAIL)

    def test_access_logging_skip_nlb_and_gwlb(self):
        n = node({"aws_lb": {"nlb": [{"load_balancer_type": "network"}],
                             "gwlb": [{"load_balancer_type": "gateway"}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.SKIPPED)

    def test_access_logging_nlb_ignored_alb_checked(self):
        n = node({"aws_lb": {"nlb": [{"load_balancer_type": "network"}],
                             "alb": [{"load_balancer_type": "application"}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.FAIL)
        msg = failure_message(aws_elb_access_logging, n)
        self.assertIn("aws_lb.alb", msg)
        self.assertNotIn("aws_lb.nlb", msg)

    def test_access_logging_classic_still_checked(self):
        n = node({"aws_elb": {"c": [{}]}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.FAIL)



def node_files(*files):
    """Build a node from (path, hcl) pairs."""
    return Node.from_component_json(
        {"iac": {"native": {"terraform": {"files": [
            {"path": path, "hcl": hcl} for path, hcl in files
        ]}}}}
    )


LBC = "alb.ingress.kubernetes.io/"


def ingress(annotations=None, ingress_class="alb"):
    """A kubernetes_ingress_v1 body as hcl2json renders it."""
    cfg = {"metadata": [{"name": "x"}], "spec": [{"rule": [{}]}]}
    if annotations is not None:
        cfg["metadata"][0]["annotations"] = annotations
    if ingress_class is not None:
        cfg["spec"][0]["ingress_class_name"] = ingress_class
    return [cfg]


PUBLIC = {LBC + "group.name": "web", LBC + "scheme": "internet-facing",
          LBC + "load-balancer-attributes": "idle_timeout.timeout_seconds=600"}
INTERNAL = {LBC + "group.name": "web-internal", LBC + "scheme": "internal",
            LBC + "load-balancer-attributes": "idle_timeout.timeout_seconds=600"}

# The annotations expression hcl2json emits for merge(local.<name>, {...}),
# comments and an unquoted value included.
MERGED = ('${merge(local.%s, {\n      "' + LBC + 'group.order" = "10"\n'
          '      # a comment with "quotes" and = signs\n'
          '      "' + LBC + 'inbound-cidrs" = var.vpc_cidr_block # trailing comment\n'
          '      "' + LBC + 'backend-protocol-version" = "GRPC"\n    })}')


class TestLoadBalancerControllerAlbs(unittest.TestCase):
    """ALBs the AWS Load Balancer Controller builds from Terraform-declared Ingresses."""

    def test_waf_fail_names_group_and_members(self):
        n = node({"kubernetes_ingress_v1": {"api": ingress(PUBLIC), "ui": ingress(PUBLIC)}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.FAIL)
        self.assertIn('ALB group "web" (kubernetes_ingress_v1.api, kubernetes_ingress_v1.ui)',
                      failure_message(aws_alb_waf_enabled, n))

    def test_waf_pass_when_one_group_member_sets_acl(self):
        waf = dict(PUBLIC, **{LBC + "wafv2-acl-arn": "${aws_wafv2_web_acl.main.arn}"})
        n = node({"kubernetes_ingress_v1": {"api": ingress(PUBLIC), "ui": ingress(waf)}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.PASS)

    def test_waf_pass_legacy_acl_id(self):
        waf = dict(PUBLIC, **{LBC + "waf-acl-id": "abc-123"})
        n = node({"kubernetes_ingress": {"api": ingress(waf)}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.PASS)

    def test_waf_empty_acl_is_no_waf(self):
        waf = dict(PUBLIC, **{LBC + "wafv2-acl-arn": ""})
        n = node({"kubernetes_ingress_v1": {"api": ingress(waf)}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.FAIL)

    def test_waf_skip_internal_and_default_scheme(self):
        no_scheme = {LBC + "group.name": "g"}
        n = node({"kubernetes_ingress_v1": {"a": ingress(INTERNAL), "b": ingress(no_scheme)}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.SKIPPED)

    def test_waf_fail_names_only_internet_facing_group(self):
        n = node({"kubernetes_ingress_v1": {"pub": ingress(PUBLIC), "priv": ingress(INTERNAL)}})
        msg = failure_message(aws_alb_waf_enabled, n)
        self.assertIn('ALB group "web" (kubernetes_ingress_v1.pub)', msg)
        self.assertNotIn("web-internal", msg)

    def test_ungrouped_ingress_is_its_own_alb(self):
        n = node({"kubernetes_ingress_v1": {"solo": ingress({LBC + "scheme": "internet-facing"})}})
        self.assertIn("ALB for kubernetes_ingress_v1.solo", failure_message(aws_alb_waf_enabled, n))

    def test_class_annotation_or_alb_annotation_counts_as_controller(self):
        n = node({"kubernetes_ingress_v1": {
            "a": ingress({"kubernetes.io/ingress.class": "alb"}, ingress_class=None),
            "b": ingress({LBC + "scheme": "internet-facing"}, ingress_class=None)}})
        self.assertIn("ALB for kubernetes_ingress_v1.a", failure_message(aws_elb_access_logging, n))
        self.assertIn("ALB for kubernetes_ingress_v1.b", failure_message(aws_alb_waf_enabled, n))

    def test_other_ingress_controllers_ignored(self):
        n = node({"kubernetes_ingress_v1": {"a": ingress({"nginx.ingress.kubernetes.io/ssl-redirect": "true"},
                                                          ingress_class="nginx")}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.SKIPPED)
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.SKIPPED)

    def test_merge_with_local_resolved(self):
        n = node_files(("app/locals.tf", {"locals": [{"common": PUBLIC}]}),
                       ("app/ingress.tf", {"resource": {"kubernetes_ingress_v1": {
                           "api": ingress(MERGED % "common")}}}))
        self.assertIn('ALB group "web" (kubernetes_ingress_v1.api)', failure_message(aws_alb_waf_enabled, n))
        self.assertIn('ALB group "web" (kubernetes_ingress_v1.api)', failure_message(aws_elb_access_logging, n))

    def test_merge_inline_pair_overrides_local(self):
        # The key right after an unquoted value with a trailing comment.
        logs = MERGED.replace('# trailing comment\n', '# trailing comment\n "' + LBC +
                              'load-balancer-attributes" = "access_logs.s3.enabled=true,access_logs.s3.bucket=logs"\n')
        n = node_files(("locals.tf", {"locals": [{"common": INTERNAL}]}),
                       ("ingress.tf", {"resource": {"kubernetes_ingress_v1": {"api": ingress(logs % "common")}}}))
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.PASS)

    def test_local_from_another_directory_not_used(self):
        n = node_files(("other/locals.tf", {"locals": [{"common": PUBLIC}]}),
                       ("app/ingress.tf", {"resource": {"kubernetes_ingress_v1": {
                           "api": ingress(MERGED % "common")}}}))
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.SKIPPED)
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.PASS)

    def test_access_logs_attribute_present(self):
        on = dict(INTERNAL, **{LBC + "load-balancer-attributes":
                               "idle_timeout.timeout_seconds=600, Access_Logs.S3.Enabled=TRUE,access_logs.s3.bucket=logs"})
        n = node({"kubernetes_ingress_v1": {"a": ingress(INTERNAL), "b": ingress(on)}})
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.PASS)

    def test_access_logs_attribute_absent_or_disabled(self):
        off = dict(PUBLIC, **{LBC + "load-balancer-attributes": "access_logs.s3.enabled=false"})
        n = node({"kubernetes_ingress_v1": {"a": ingress(off), "b": ingress(INTERNAL)}})
        msg = failure_message(aws_elb_access_logging, n)
        self.assertIn('ALB group "web" (kubernetes_ingress_v1.a)', msg)
        self.assertIn('ALB group "web-internal" (kubernetes_ingress_v1.b)', msg)

    def test_unknown_expressions_never_fail(self):
        unknown_attrs = dict(INTERNAL, **{LBC + "load-balancer-attributes": "${var.lb_attributes}"})
        unknown_group = dict(PUBLIC, **{LBC + "group.name": "${var.group}"})
        n = node_files(("locals.tf", {"locals": [{"common": PUBLIC}]}),
                       ("ingress.tf", {"resource": {"kubernetes_ingress_v1": {
                           "whole": ingress("${var.annotations}"),
                           "merged": ingress("${merge(local.common, var.extra)}"),
                           "missing_local": ingress("${merge(local.nope, {})}"),
                           "malformed": ingress("${merge(var.x})}"),
                           "attrs": ingress(unknown_attrs),
                       }, "kubernetes_ingress": {"group": ingress(unknown_group)}}}))
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.PASS)
        self.assertEqual(status(aws_elb_access_logging, n), CheckStatus.PASS)

    def test_waf_association_on_looked_up_alb_not_failed(self):
        n = node({"kubernetes_ingress_v1": {"api": ingress(PUBLIC)},
                  "aws_wafv2_web_acl_association": {"a": [{"resource_arn": "${data.aws_lb.ingress.arn}"}]}})
        self.assertEqual(status(aws_alb_waf_enabled, n), CheckStatus.PASS)


class TestEbsImplicitRootVolumes(unittest.TestCase):
    """Root volumes left to the AMI default: instances and EKS-module node groups."""

    EKS = "terraform-aws-modules/eks/aws"
    ENCRYPTED = {"xvda": {"device_name": "/dev/xvda", "ebs": {"volume_size": 50, "encrypted": True}}}

    def eks(self, **args):
        return dict({"source": self.EKS, "version": "21.24.2"}, **args)

    def test_instance_without_root_block_device_fails(self):
        n = node({"aws_instance": {"bastion": [{"instance_type": "t4g.nano"}]}})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.FAIL)
        self.assertIn("aws_instance.bastion root volume", failure_message(aws_ebs_volume_encryption, n))

    def test_instance_without_root_block_device_passes_with_account_default(self):
        n = node({"aws_instance": {"bastion": [{"instance_type": "t4g.nano"}]},
                  "aws_ebs_encryption_by_default": {"this": [{}]}})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.PASS)

    def test_account_default_disabled_does_not_count(self):
        n = node({"aws_instance": {"bastion": [{}]},
                  "aws_ebs_encryption_by_default": {"this": [{"enabled": False}]}})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.FAIL)

    def test_account_default_keeps_explicit_offenders_and_names_covered(self):
        n = node({"aws_instance": {"bastion": [{}]}, "aws_ebs_volume": {"data": [{}]},
                  "aws_ebs_encryption_by_default": {"this": [{"enabled": True}]}})
        msg = failure_message(aws_ebs_volume_encryption, n)
        self.assertIn("aws_ebs_volume.data", msg)
        self.assertIn("aws_instance.bastion root volume (no root_block_device) covered by "
                      "aws_ebs_encryption_by_default", msg)

    def test_instance_from_launch_template_not_flagged(self):
        n = node({"aws_instance": {"web": [{"launch_template": [{"id": "${aws_launch_template.web.id}"}]}]}})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.PASS)

    def test_node_groups_without_mappings_fail(self):
        n = node_module({"eks": [self.eks(eks_managed_node_groups={
            "system": {"instance_types": ["m6i.large"], "disk_size": 50},
            "services": {"instance_types": ["m6i.large"], "block_device_mappings": self.ENCRYPTED},
        })]})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.FAIL)
        msg = failure_message(aws_ebs_volume_encryption, n)
        self.assertIn("module.eks.eks_managed_node_groups.system", msg)
        self.assertNotIn("services", msg)

    def test_node_groups_with_encrypted_mappings_pass(self):
        n = node_module({"eks": [self.eks(
            eks_managed_node_groups={"system": {"block_device_mappings": self.ENCRYPTED}},
            self_managed_node_groups={"batch": {"block_device_mappings": self.ENCRYPTED}})]})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.PASS)

    def test_mapping_without_encrypted_fails(self):
        plain = {"xvda": {"device_name": "/dev/xvda", "ebs": {"volume_size": 50}}}
        n = node_module({"eks": [self.eks(self_managed_node_groups={"batch": {"block_device_mappings": plain}})]})
        self.assertIn("module.eks.self_managed_node_groups.batch", failure_message(aws_ebs_volume_encryption, n))

    def test_node_groups_pass_with_account_default(self):
        n = node_files(("eks.tf", {"module": {"eks": [self.eks(eks_managed_node_groups={"system": {}})]}}),
                       ("ebs.tf", {"resource": {"aws_ebs_encryption_by_default": {"this": [{"enabled": True}]}}}))
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.PASS)

    def test_v20_defaults_block(self):
        defaults = {"block_device_mappings": self.ENCRYPTED}
        n = node_module({"eks": [self.eks(eks_managed_node_group_defaults=defaults,
                                          eks_managed_node_groups={"system": {}})]})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.PASS)
        plain = {"xvda": {"ebs": {"encrypted": False}}}
        n = node_module({"eks": [self.eks(eks_managed_node_group_defaults=defaults,
                                          eks_managed_node_groups={"gpu": {"block_device_mappings": plain}})]})
        self.assertIn("module.eks.eks_managed_node_groups.gpu", failure_message(aws_ebs_volume_encryption, n))

    def test_standalone_node_group_submodule(self):
        src = self.EKS + "//modules/eks-managed-node-group"
        n = node_module({"ng": [{"source": src, "block_device_mappings": self.ENCRYPTED}]})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.PASS)
        n = node_module({"ng": [{"source": src}]})
        self.assertIn("module.ng", failure_message(aws_ebs_volume_encryption, n))

    def test_launch_template_choice(self):
        # EKS's default launch template ignores block_device_mappings; an existing
        # launch template (launch_template_id) decides for itself.
        n = node_module({"eks": [self.eks(eks_managed_node_groups={
            "default_lt": {"use_custom_launch_template": False, "block_device_mappings": self.ENCRYPTED},
            "own_lt": {"create_launch_template": False, "launch_template_id": "${aws_launch_template.x.id}"},
        })]})
        msg = failure_message(aws_ebs_volume_encryption, n)
        self.assertIn("module.eks.eks_managed_node_groups.default_lt", msg)
        self.assertNotIn("own_lt", msg)

    def test_unevaluable_node_groups_not_flagged(self):
        n = node_module({"eks": [self.eks(eks_managed_node_groups="${var.node_groups}")]})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.SKIPPED)
        n = node_module({"eks": [self.eks(eks_managed_node_groups={
            "a": "${var.group_a}",
            "b": {"block_device_mappings": "${local.mappings}"},
            "c": {"block_device_mappings": {"xvda": {"ebs": {"encrypted": "${var.encrypt}"}}}},
            "d": {"use_custom_launch_template": "${var.custom}"},
        })]})
        self.assertEqual(status(aws_ebs_volume_encryption, n), CheckStatus.SKIPPED)


# ---------------------------------------------------------------------------
# Checks tested from real HCL. hcl2json is the parser the terraform collector
# ships, so these fixtures exercise the exact shapes production data has.
# ---------------------------------------------------------------------------

HCL2JSON = shutil.which("hcl2json")
_PARSED = {}


def parse_hcl(src):
    if src not in _PARSED:
        if not HCL2JSON:
            raise RuntimeError("hcl2json is not on PATH; the Earthfile's test target installs it")
        with tempfile.NamedTemporaryFile("w", suffix=".tf", delete=False) as f:
            f.write(src)
        try:
            proc = subprocess.run([HCL2JSON, f.name], capture_output=True, text=True)
        finally:
            os.unlink(f.name)
        if proc.returncode != 0:
            raise RuntimeError("hcl2json rejected a fixture: " + proc.stderr)
        _PARSED[src] = json.loads(proc.stdout)
    return _PARSED[src]


def hcl(files):
    """A node from HCL: a source string (main.tf), or {path: source}."""
    if isinstance(files, str):
        files = {"main.tf": files}
    return Node.from_component_json({"iac": {"native": {"terraform": {"files": [
        {"path": path, "hcl": parse_hcl(src)} for path, src in files.items()
    ]}}}})


def run(mod, n, **inputs):
    """``(status, failure or skip text)`` with policy inputs set."""
    for k, v in inputs.items():
        os.environ["LUNAR_VAR_" + k] = v
    try:
        c = mod.main(n)
    finally:
        for k in inputs:
            os.environ.pop("LUNAR_VAR_" + k, None)
    results = getattr(c, "_results", [])
    text = " ".join(r.failure_message or "" for r in results)
    if any(r.result == CheckStatus.SKIPPED for r in results):
        return CheckStatus.SKIPPED, text
    return c.status, text


BUCKET = '''
resource "aws_s3_bucket" "data" {
  bucket = "acme-data"
}
'''


class S3VersioningEnabledTest(unittest.TestCase):
    """aws-s3-versioning-enabled"""

    def check(self, src, **inputs):
        return run(aws_s3_versioning_enabled, hcl(src), **inputs)

    def test_versioning_resource_enabled_passes(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_legacy_inline_versioning_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "data" {
  bucket = "acme-data"
  versioning {
    enabled = true
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_object_lock_on_the_bucket_counts_as_versioning(self):
        # S3 turns versioning on with Object Lock and will not suspend it.
        st, _ = self.check('''
resource "aws_s3_bucket" "data" {
  bucket              = "acme-data"
  object_lock_enabled = true
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_object_lock_configuration_resource_counts_as_versioning(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket_object_lock_configuration" "data" {
  bucket = aws_s3_bucket.data.id
  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = 30
    }
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_versioning_matched_by_literal_bucket_name_passes(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket_versioning" "data" {
  bucket = "acme-data"
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_for_each_bucket_referenced_by_key_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "data" {
  for_each = toset(["a", "b"])
  bucket   = "acme-${each.key}"
}
resource "aws_s3_bucket_versioning" "data" {
  for_each = aws_s3_bucket.data
  bucket   = aws_s3_bucket.data[each.key].id
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_bucket_without_versioning_fails(self):
        st, msg = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_s3_bucket.data does not enable versioning", msg)

    def test_suspended_versioning_fails_and_says_so(self):
        st, msg = self.check(BUCKET + '''
resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Suspended"
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('versioning status "Suspended"', msg)

    def test_versioning_for_another_bucket_does_not_count(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket" "logs" {
  bucket = "acme-logs"
}
resource "aws_s3_bucket_versioning" "logs" {
  bucket = aws_s3_bucket.logs.id
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_versioning_in_another_module_does_not_count(self):
        # Two environments reuse aws_s3_bucket.data; prod's versioning must not
        # vouch for dev's bucket.
        versioned = BUCKET + '''
resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Enabled"
  }
}'''
        st, msg = run(aws_s3_versioning_enabled, hcl({
            "envs/prod/main.tf": versioned,
            "envs/dev/main.tf": BUCKET,
        }))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertEqual(msg.count("does not enable versioning"), 1)
        self.assertIn("aws_s3_bucket.data (envs/dev) does not enable versioning", msg)

    FOR_EACH_BUCKETS = '''
resource "aws_s3_bucket" "buckets" {
  for_each = toset(var.s3_buckets)
  bucket   = each.key
}
'''

    def test_one_versioning_per_bucket_through_for_each_passes(self):
        st, _ = self.check(self.FOR_EACH_BUCKETS + '''
resource "aws_s3_bucket_versioning" "buckets" {
  for_each = aws_s3_bucket.buckets
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_for_each_over_a_filtering_for_expression_passes(self):
        st, _ = self.check(self.FOR_EACH_BUCKETS + '''
resource "aws_s3_bucket_versioning" "buckets" {
  for_each = { for name, b in aws_s3_bucket.buckets : name => b if name != "scratch" }
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_for_each_over_another_bucket_resource_does_not_count(self):
        st, _ = self.check(self.FOR_EACH_BUCKETS + '''
resource "aws_s3_bucket" "buckets2" {
  for_each = toset(var.more)
  bucket   = each.key
}
resource "aws_s3_bucket_versioning" "buckets2" {
  for_each = aws_s3_bucket.buckets2
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_each_key_names_do_not_match_across_resources(self):
        # "${each.key}" means a different thing in each resource that writes it.
        st, msg = self.check('''
resource "aws_s3_bucket" "logs" {
  for_each = toset(["a-logs"])
  bucket   = each.key
}
resource "aws_s3_bucket" "data" {
  for_each = toset(["a-data"])
  bucket   = each.key
}
resource "aws_s3_bucket_versioning" "data" {
  for_each = aws_s3_bucket.data
  bucket   = each.key
  versioning_configuration {
    status = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_s3_bucket.logs does not enable versioning", msg)
        self.assertNotIn("aws_s3_bucket.data does not", msg)

    PER_INSTANCE = '''
resource "aws_s3_bucket" "data" {
  %s
  bucket = %s
}
resource "aws_s3_bucket_versioning" "data" {
  %s
  bucket = %s
  versioning_configuration {
    status = "Enabled"
  }
}'''

    def test_the_same_name_under_the_same_for_each_or_count_matches(self):
        for repeat, name in (
            ("for_each = toset(var.vpcs)", 'format("%s-%s", var.name, aws_vpc.main[each.value]["id"])'),
            ("count = length(var.vpcs)", '"acme-${count.index}"'),
        ):
            with self.subTest(repeat):
                st, _ = self.check(self.PER_INSTANCE % (repeat, name, repeat, name))
                self.assertEqual(st, CheckStatus.PASS)

    def test_a_different_name_or_for_each_does_not_match(self):
        same, name = "for_each = toset(var.vpcs)", '"acme-${each.key}"'
        for repeat, other in ((same, '"other-${each.key}"'), ("for_each = toset(var.others)", name)):
            with self.subTest(repeat + " " + other):
                st, _ = self.check(self.PER_INSTANCE % (same, name, repeat, other))
                self.assertEqual(st, CheckStatus.FAIL)

    def test_versioning_in_a_sibling_file_of_the_same_module_counts(self):
        st, _ = run(aws_s3_versioning_enabled, hcl({
            "infra/buckets.tf": BUCKET,
            "infra/versioning.tf": '''
resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Enabled"
  }
}''',
        }))
        self.assertEqual(st, CheckStatus.PASS)

    def test_skips_without_buckets(self):
        st, _ = self.check('resource "aws_sqs_queue" "q" {\n  name = "q"\n}')
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_skips_without_terraform_data(self):
        self.assertEqual(run(aws_s3_versioning_enabled, EMPTY)[0], CheckStatus.SKIPPED)


DENY_INSECURE_JSONENCODE = '''
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]
        Condition = {
          Bool = { "aws:SecureTransport" = "false" }
        }
      },
    ]
  })
}
'''


class S3DenyInsecureTransportTest(unittest.TestCase):
    """aws-s3-deny-insecure-transport"""

    def check(self, src):
        return run(aws_s3_deny_insecure_transport, hcl(src))

    def policy(self, statement):
        """A bucket plus an aws_s3_bucket_policy holding one jsonencode statement."""
        return BUCKET + '''
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [%s]
  })
}''' % statement

    def test_canonical_jsonencode_deny_passes(self):
        self.assertEqual(self.check(BUCKET + DENY_INSECURE_JSONENCODE)[0], CheckStatus.PASS)

    def test_heredoc_policy_on_the_bucket_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "data" {
  bucket = "acme-data"
  policy = <<POLICY
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowSSLRequestsOnly",
      "Action": "s3:*",
      "Effect": "Deny",
      "Resource": ["arn:aws:s3:::acme-data", "arn:aws:s3:::acme-data/*"],
      "Condition": {"Bool": {"aws:SecureTransport": "false"}},
      "Principal": "*"
    }
  ]
}
POLICY
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_heredoc_with_quotes_inside_an_interpolation_passes(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = <<POLICY
{
  "Statement": [{
    "Effect": "Deny",
    "Principal": "*",
    "Action": "s3:*",
    "Resource": ["${aws_s3_bucket.data["arn"]}", "${aws_s3_bucket.data["arn"]}/*"],
    "Condition": {"Bool": {"aws:SecureTransport": "false"}}
  }]
}
POLICY
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_policy_document_data_source_passes(self):
        st, _ = self.check(BUCKET + '''
data "aws_iam_policy_document" "tls" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.data.arn,
      "${aws_s3_bucket.data.arn}/*",
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.tls.json
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_deny_inherited_through_source_policy_documents_passes(self):
        st, _ = self.check(BUCKET + '''
data "aws_iam_policy_document" "tls" {
  statement {
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = ["${aws_s3_bucket.data.arn}/*"]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}
data "aws_iam_policy_document" "bucket" {
  source_policy_documents = [data.aws_iam_policy_document.tls.json]
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.data.arn}/*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::123456789012:root"]
    }
  }
}
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.bucket.json
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_deny_replaced_by_an_override_document_fails(self):
        # override_policy_documents replaces a statement with the same sid.
        st, _ = self.check(BUCKET + '''
data "aws_iam_policy_document" "loosen" {
  statement {
    sid       = "TLS"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.data.arn}/*"]
  }
}
data "aws_iam_policy_document" "bucket" {
  override_policy_documents = [data.aws_iam_policy_document.loosen.json]
  statement {
    sid       = "TLS"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = ["${aws_s3_bucket.data.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.bucket.json
}''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_policy_built_in_a_local_passes(self):
        st, _ = self.check(BUCKET + '''
locals {
  deny_insecure = {
    Effect    = "Deny"
    Principal = { AWS = "*" }
    Action    = "s3:*"
    Resource  = "${aws_s3_bucket.data.arn}/*"
    Condition = { Bool = { "aws:SecureTransport" = false } }
  }
}
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [local.deny_insecure]
  })
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_bucket_without_a_policy_fails(self):
        st, msg = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("has no bucket policy", msg)

    def test_policy_without_a_deny_fails(self):
        st, msg = self.check(self.policy('''{
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::123456789012:root" }
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.data.arn}/*"
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("does not deny s3:*", msg)

    def test_deny_on_the_bucket_arn_alone_fails(self):
        # Object requests do not match the bucket ARN, so they stay allowed.
        st, msg = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = aws_s3_bucket.data.arn
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("does not deny", msg)

    def test_deny_narrowed_by_a_second_condition_fails(self):
        # Conditions are ANDed: plaintext requests from the endpoint get through.
        st, _ = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = {
        Bool         = { "aws:SecureTransport" = "false" }
        StringEquals = { "aws:SourceVpce" = "vpce-1a2b3c4d" }
      }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_deny_on_some_actions_only_fails(self):
        st, _ = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = "*"
      Action    = ["s3:GetObject"]
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_deny_for_one_principal_fails(self):
        st, _ = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = { AWS = "arn:aws:iam::123456789012:role/app" }
      Action    = "s3:*"
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_deny_whose_resources_come_from_a_local_passes(self):
        st, _ = self.check(BUCKET + '''
locals {
  data_bucket_resources = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]
}
data "aws_iam_policy_document" "tls" {
  statement {
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = local.data_bucket_resources
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = data.aws_iam_policy_document.tls.json
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_deny_with_resources_from_a_variable_is_unverifiable_not_missing(self):
        st, msg = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = var.bucket_resources
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("can't be verified", msg)
        self.assertNotIn("does not deny", msg)

    def test_canonical_statement_with_allow_fails(self):
        st, _ = self.check(self.policy('''{
      Effect    = "Allow"
      Principal = "*"
      Action    = "s3:*"
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_deny_on_secure_transport_true_fails(self):
        # That denies the TLS requests and leaves plaintext allowed.
        st, _ = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = { Bool = { "aws:SecureTransport" = "true" } }
    }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_uppercase_service_prefix_is_still_s3(self):
        # Action names are case-insensitive; AWS's own S3.5 text says "S3:*".
        st, _ = self.check(self.policy('''{
      Effect    = "Deny"
      Principal = "*"
      Action    = "S3:*"
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_policy_loaded_from_a_file_fails_as_unreadable(self):
        st, msg = self.check(BUCKET + '''
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = file("${path.module}/policy.json")
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("can't be fully read without running Terraform", msg)
        self.assertNotIn("does not deny", msg)

    def test_policy_for_another_bucket_does_not_count(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket" "logs" {
  bucket = "acme-logs"
}''' + DENY_INSECURE_JSONENCODE.replace("aws_s3_bucket.data", "aws_s3_bucket.logs"))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_skips_without_buckets(self):
        st, _ = self.check('resource "aws_sqs_queue" "q" {\n  name = "q"\n}')
        self.assertEqual(st, CheckStatus.SKIPPED)


class S3AbortIncompleteMultipartTest(unittest.TestCase):
    """aws-s3-abort-incomplete-multipart"""

    def check(self, src):
        return run(aws_s3_abort_incomplete_multipart, hcl(src))

    def lifecycle(self, rule):
        return BUCKET + '''
resource "aws_s3_bucket_lifecycle_configuration" "data" {
  bucket = aws_s3_bucket.data.id
  %s
}''' % rule

    def test_rule_with_empty_filter_passes(self):
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_rule_without_a_filter_passes(self):
        # The provider applies a rule with no filter and no prefix to "".
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_rule_with_empty_prefix_filter_passes(self):
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {
      prefix = ""
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 3
    }
  }'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_days_from_a_variable_passes(self):
        # Any day count S3 accepts aborts uploads; the number is not the point.
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = var.abort_days
    }
  }'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_legacy_inline_lifecycle_rule_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "data" {
  bucket = "acme-data"
  lifecycle_rule {
    id                                     = "abort-mpu"
    enabled                                = true
    abort_incomplete_multipart_upload_days = 7
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_bucket_without_lifecycle_fails(self):
        st, msg = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("no enabled lifecycle rule that aborts incomplete multipart uploads", msg)

    def test_lifecycle_without_an_abort_action_fails(self):
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration {
      days = 90
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_disabled_abort_rule_fails_and_says_so(self):
        st, msg = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = "Disabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('rule "abort-mpu" is disabled', msg)

    def test_abort_rule_limited_to_a_prefix_fails_and_says_so(self):
        st, msg = self.check(self.lifecycle('''
  rule {
    id     = "abort-uploads"
    status = "Enabled"
    filter {
      prefix = "uploads/"
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('limited to prefix "uploads/"', msg)

    def test_legacy_rule_limited_to_a_prefix_fails(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "data" {
  bucket = "acme-data"
  lifecycle_rule {
    id                                     = "abort-uploads"
    prefix                                 = "uploads/"
    enabled                                = true
    abort_incomplete_multipart_upload_days = 7
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_abort_rule_with_an_and_filter_fails(self):
        st, msg = self.check(self.lifecycle('''
  rule {
    id     = "abort-uploads"
    status = "Enabled"
    filter {
      and {
        prefix                   = "uploads/"
        object_size_greater_than = 0
      }
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("limited to an and filter", msg)

    def test_dynamic_rules_fail_and_say_why(self):
        st, msg = self.check(self.lifecycle('''
  dynamic "rule" {
    for_each = var.lifecycle_rules
    content {
      id     = rule.value.id
      status = "Enabled"
      abort_incomplete_multipart_upload {
        days_after_initiation = 7
      }
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("rules come from a dynamic block", msg)

    def test_status_from_a_variable_is_reported_as_unknown_not_disabled(self):
        st, msg = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = var.lifecycle_enabled ? "Enabled" : "Disabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('rule "abort-mpu" has a status that is not a literal value', msg)
        self.assertNotIn("disabled", msg)

    def test_legacy_enabled_from_a_variable_is_reported_as_unknown(self):
        st, msg = self.check('''
resource "aws_s3_bucket" "data" {
  bucket = "acme-data"
  lifecycle_rule {
    id                                     = "abort-mpu"
    enabled                                = var.lifecycle_enabled
    abort_incomplete_multipart_upload_days = 7
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("has a status that is not a literal value", msg)

    def test_zero_days_does_not_count(self):
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 0
    }
  }'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_bucket_wide_rule_among_scoped_rules_passes(self):
        st, _ = self.check(self.lifecycle('''
  rule {
    id     = "logs"
    status = "Enabled"
    filter {
      prefix = "logs/"
    }
    expiration {
      days = 30
    }
  }
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_skips_without_buckets(self):
        self.assertEqual(run(aws_s3_abort_incomplete_multipart, EMPTY)[0], CheckStatus.SKIPPED)


class S3ObjectLockEnabledTest(unittest.TestCase):
    """aws-s3-object-lock-enabled"""

    SCOPE = "*audit*   # audit trails, kept WORM\nevidence-*, *-ledger"

    def check(self, src, scope=None):
        return run(aws_s3_object_lock_enabled, hcl(src),
                   object_lock_buckets=self.SCOPE if scope is None else scope)

    def test_skips_when_no_buckets_are_configured(self):
        st, _ = self.check('resource "aws_s3_bucket" "audit" {\n  bucket = "acme-audit"\n}', scope="")
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_skips_when_no_bucket_matches(self):
        st, _ = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_matched_by_resource_name_with_object_lock_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "audit_trail" {
  bucket              = "acme-trail"
  object_lock_enabled = true
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_matched_by_templated_bucket_name_with_lock_resource_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "records" {
  bucket = "${var.env}-ledger"
}
resource "aws_s3_bucket_object_lock_configuration" "records" {
  bucket = aws_s3_bucket.records.id
  rule {
    default_retention {
      mode  = "COMPLIANCE"
      years = 7
    }
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_legacy_inline_object_lock_configuration_passes(self):
        st, _ = self.check('''
resource "aws_s3_bucket" "evidence" {
  bucket = "evidence-2026"
  object_lock_configuration {
    object_lock_enabled = "Enabled"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_matched_bucket_without_object_lock_fails(self):
        st, msg = self.check('''
resource "aws_s3_bucket" "evidence" {
  bucket = "evidence-2026"
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_s3_bucket.evidence matches object_lock_buckets", msg)

    def test_object_lock_from_a_variable_fails_and_says_so(self):
        st, msg = self.check('''
resource "aws_s3_bucket" "evidence" {
  bucket              = "evidence-2026"
  object_lock_enabled = var.lock
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("sets object_lock_enabled to an expression that is not a literal value", msg)

    def test_unmatched_buckets_are_not_required_to_lock(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket" "audit" {
  bucket              = "acme-audit"
  object_lock_enabled = true
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_lock_resource_for_another_bucket_does_not_count(self):
        st, _ = self.check(BUCKET + '''
resource "aws_s3_bucket" "audit" {
  bucket = "acme-audit"
}
resource "aws_s3_bucket_object_lock_configuration" "data" {
  bucket = aws_s3_bucket.data.id
}''')
        self.assertEqual(st, CheckStatus.FAIL)


class DynamoDeletionProtectionTest(unittest.TestCase):
    """aws-dynamodb-deletion-protection"""

    def check(self, src):
        return run(aws_dynamodb_deletion_protection, hcl(src))

    TABLE = '''
resource "aws_dynamodb_table" "orders" {
  name         = "orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"
  attribute {
    name = "id"
    type = "S"
  }
  %s
}'''

    def test_protected_table_passes(self):
        st, _ = self.check(self.TABLE % "deletion_protection_enabled = true")
        self.assertEqual(st, CheckStatus.PASS)

    def test_unset_fails_and_says_so(self):
        st, msg = self.check(self.TABLE % "")
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_dynamodb_table.orders does not set deletion_protection_enabled", msg)

    def test_false_fails_and_says_so(self):
        st, msg = self.check(self.TABLE % "deletion_protection_enabled = false")
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("sets deletion_protection_enabled = false", msg)

    def test_expression_fails_as_not_literal(self):
        st, msg = self.check(self.TABLE % 'deletion_protection_enabled = var.env == "prod"')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("not a literal value", msg)

    def test_unprotected_replica_fails(self):
        st, msg = self.check(self.TABLE % '''deletion_protection_enabled = true
  replica {
    region_name = "us-west-2"
  }''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("replica in us-west-2 does not set deletion_protection_enabled", msg)

    def test_protected_table_and_replica_pass(self):
        st, _ = self.check(self.TABLE % '''deletion_protection_enabled = true
  replica {
    region_name                 = "us-west-2"
    deletion_protection_enabled = true
  }''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_unprotected_dynamic_replicas_fail(self):
        st, msg = self.check(self.TABLE % '''deletion_protection_enabled = true
  dynamic "replica" {
    for_each = ["us-west-2", "eu-west-1"]
    content {
      region_name = replica.value
    }
  }''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("replica from a dynamic block does not set deletion_protection_enabled", msg)

    def test_protected_dynamic_replicas_pass(self):
        st, _ = self.check(self.TABLE % '''deletion_protection_enabled = true
  dynamic "replica" {
    for_each = var.replica_regions
    content {
      region_name                 = replica.value
      deletion_protection_enabled = true
    }
  }''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_table_replica_resource_is_checked(self):
        st, msg = self.check(self.TABLE % "deletion_protection_enabled = true" + '''
resource "aws_dynamodb_table_replica" "orders_west" {
  provider         = aws.west
  global_table_arn = aws_dynamodb_table.orders.arn
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_dynamodb_table_replica.orders_west", msg)

    def test_prevent_destroy_is_not_deletion_protection(self):
        st, _ = self.check(self.TABLE % '''lifecycle {
    prevent_destroy = true
  }''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_skips_without_tables(self):
        st, _ = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.SKIPPED)


SECRET = '''
resource "aws_secretsmanager_secret" "db" {
  name = "prod/db"
}
'''


class SecretsManagerRotationTest(unittest.TestCase):
    """aws-secretsmanager-rotation-enabled"""

    def check(self, src):
        return run(aws_secretsmanager_rotation_enabled, hcl(src))

    def test_rotation_with_days_passes(self):
        st, _ = self.check(SECRET + '''
resource "aws_secretsmanager_secret_rotation" "db" {
  secret_id           = aws_secretsmanager_secret.db.id
  rotation_lambda_arn = aws_lambda_function.rotate.arn
  rotation_rules {
    automatically_after_days = 30
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_rotation_with_schedule_expression_passes(self):
        st, _ = self.check(SECRET + '''
resource "aws_secretsmanager_secret_rotation" "db" {
  secret_id = aws_secretsmanager_secret.db.arn
  rotation_rules {
    schedule_expression = "rate(30 days)"
    duration            = "3h"
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_rotation_matched_by_secret_name_passes(self):
        st, _ = self.check(SECRET + '''
resource "aws_secretsmanager_secret_rotation" "db" {
  secret_id = "prod/db"
  rotation_rules {
    automatically_after_days = 30
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_pre_v5_inline_rotation_passes(self):
        st, _ = self.check('''
resource "aws_secretsmanager_secret" "db" {
  name                = "prod/db"
  rotation_lambda_arn = aws_lambda_function.rotate.arn
  rotation_rules {
    automatically_after_days = 30
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_pre_v5_inline_rules_without_a_lambda_fail(self):
        # Provider v4 only called RotateSecret when rotation_lambda_arn was set.
        st, msg = self.check('''
resource "aws_secretsmanager_secret" "db" {
  name = "prod/db"
  rotation_rules {
    automatically_after_days = 30
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("sets rotation_rules without rotation_lambda_arn", msg)

    def test_secret_without_rotation_fails(self):
        st, msg = self.check(SECRET)
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_secretsmanager_secret.db has no aws_secretsmanager_secret_rotation", msg)

    def test_rotation_turned_off_fails_and_says_so(self):
        st, msg = self.check(SECRET + '''
resource "aws_secretsmanager_secret_rotation" "db" {
  secret_id        = aws_secretsmanager_secret.db.id
  rotation_enabled = false
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("sets rotation_enabled = false", msg)

    def test_dynamic_rotation_rules_fail_and_say_why(self):
        st, msg = self.check(SECRET + '''
resource "aws_secretsmanager_secret_rotation" "db" {
  secret_id = aws_secretsmanager_secret.db.id
  dynamic "rotation_rules" {
    for_each = var.rotation_rules != null ? [var.rotation_rules] : []
    content {
      automatically_after_days = rotation_rules.value.automatically_after_days
    }
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("builds rotation_rules in a dynamic block", msg)
        self.assertNotIn("has no rotation_rules", msg)

    def test_one_rotation_per_secret_through_for_each_passes(self):
        st, _ = self.check('''
resource "aws_secretsmanager_secret" "app" {
  for_each = toset(["db", "api"])
  name     = "prod/${each.key}"
}
resource "aws_secretsmanager_secret_rotation" "app" {
  for_each  = aws_secretsmanager_secret.app
  secret_id = each.value.id
  rotation_rules {
    automatically_after_days = 30
  }
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_rotation_of_another_secret_does_not_count(self):
        st, _ = self.check(SECRET + '''
resource "aws_secretsmanager_secret" "api" {
  name = "prod/api"
}
resource "aws_secretsmanager_secret_rotation" "api" {
  secret_id = aws_secretsmanager_secret.api.id
  rotation_rules {
    automatically_after_days = 30
  }
}''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_skips_without_secrets(self):
        st, _ = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.SKIPPED)


class SecretsManagerBlockPublicPolicyTest(unittest.TestCase):
    """aws-secretsmanager-block-public-policy"""

    def check(self, src):
        return run(aws_secretsmanager_block_public_policy, hcl(src))

    POLICY = SECRET + '''
resource "aws_secretsmanager_secret_policy" "db" {
  secret_arn = aws_secretsmanager_secret.db.arn
  policy     = data.aws_iam_policy_document.db.json
  %s
}'''

    def test_blocking_policy_passes(self):
        st, _ = self.check(self.POLICY % "block_public_policy = true")
        self.assertEqual(st, CheckStatus.PASS)

    def test_unset_fails_and_says_so(self):
        st, msg = self.check(self.POLICY % "")
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_secretsmanager_secret_policy.db does not set block_public_policy", msg)

    def test_false_fails(self):
        st, msg = self.check(self.POLICY % "block_public_policy = false")
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("sets block_public_policy = false", msg)

    def test_inline_policy_on_the_secret_fails(self):
        # The provider puts an inline policy without BlockPublicPolicy.
        st, msg = self.check('''
resource "aws_secretsmanager_secret" "db" {
  name   = "prod/db"
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { AWS = "*" }, Action = "secretsmanager:GetSecretValue", Resource = "*" }]
  })
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_secretsmanager_secret.db sets its resource policy inline", msg)

    def test_empty_inline_policy_means_no_policy(self):
        for empty in ('"{}"', '""', 'jsonencode({})'):
            with self.subTest(policy=empty):
                st, _ = self.check('''
resource "aws_secretsmanager_secret" "db" {
  name   = "prod/db"
  policy = %s
}''' % empty)
                self.assertEqual(st, CheckStatus.SKIPPED)

    def test_unreadable_inline_policy_still_fails(self):
        st, _ = self.check('''
resource "aws_secretsmanager_secret" "db" {
  name   = "prod/db"
  policy = file("${path.module}/db-policy.json")
}''')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_skips_when_no_secret_has_a_resource_policy(self):
        st, _ = self.check(SECRET)
        self.assertEqual(st, CheckStatus.SKIPPED)


def iam_policy(document):
    return '''
resource "aws_iam_policy" "app" {
  name   = "app"
  policy = %s
}''' % document


class IamNoWildcardActionsTest(unittest.TestCase):
    """aws-iam-no-wildcard-actions"""

    def check(self, src):
        return run(aws_iam_no_wildcard_actions, hcl(src))

    def test_service_wildcard_in_jsonencode_fails(self):
        st, msg = self.check(iam_policy('''jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:*", "ec2:DescribeInstances"], Resource = "*" },
    ]
  })'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('aws_iam_policy.app allows "s3:*"', msg)
        self.assertNotIn("ec2:DescribeInstances", msg)

    def test_full_wildcard_in_heredoc_fails(self):
        st, msg = self.check(iam_policy('''<<POLICY
{
  "Version": "2012-10-17",
  "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]
}
POLICY'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('allows "*"', msg)

    def test_heredoc_with_quotes_inside_an_interpolation_is_read(self):
        # Real policies index a resource by attribute name, which is not JSON as written.
        st, msg = self.check(iam_policy('''<<POLICY
{
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:GetObject", "kms:*"],
    "Resource": ["${aws_s3_bucket.data[each.key]["arn"]}/*", "${var.keys["app"]}"]
  }]
}
POLICY'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('aws_iam_policy.app allows "kms:*"', msg)

    def test_heredoc_with_an_interpolated_value_is_read(self):
        st, msg = self.check(iam_policy('''<<POLICY
{
  "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": ${jsonencode(var.arns)}}]
}
POLICY'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('allows "s3:*"', msg)

    def test_wildcard_in_a_policy_document_data_source_fails(self):
        st, msg = self.check('''
data "aws_iam_policy_document" "app" {
  statement {
    actions   = ["iam:*"]
    resources = ["*"]
  }
}
resource "aws_iam_role_policy" "app" {
  role   = aws_iam_role.app.id
  policy = data.aws_iam_policy_document.app.json
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('aws_iam_role_policy.app allows "iam:*"', msg)

    def test_action_names_are_case_insensitive(self):
        st, _ = self.check(iam_policy('''jsonencode({
    Statement = [{ Effect = "Allow", Action = "S3:*", Resource = "*" }]
  })'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_allow_with_not_action_fails(self):
        st, msg = self.check(iam_policy('''jsonencode({
    Statement = [{ Effect = "Allow", NotAction = "iam:*", Resource = "*" }]
  })'''))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("NotAction", msg)

    def test_user_group_and_inline_role_policies_are_checked(self):
        wildcard = 'jsonencode({ Statement = [{ Effect = "Allow", Action = "dynamodb:*", Resource = "*" }] })'
        st, msg = self.check('''
resource "aws_iam_user_policy" "u" {
  user   = aws_iam_user.u.name
  policy = %s
}
resource "aws_iam_group_policy" "g" {
  group  = aws_iam_group.g.name
  policy = %s
}
resource "aws_iam_role" "r" {
  name               = "r"
  assume_role_policy = data.aws_iam_policy_document.trust.json
  inline_policy {
    name   = "inline"
    policy = %s
  }
}''' % (wildcard, wildcard, wildcard))
        self.assertEqual(st, CheckStatus.FAIL)
        for label in ("aws_iam_user_policy.u", "aws_iam_group_policy.g", "aws_iam_role.r inline_policy"):
            self.assertIn(label, msg)

    def test_specific_and_partial_wildcard_actions_pass(self):
        st, _ = self.check(iam_policy('''jsonencode({
    Statement = [{ Effect = "Allow", Action = ["s3:GetObject", "s3:List*"], Resource = "*" }]
  })'''))
        self.assertEqual(st, CheckStatus.PASS)

    def test_deny_with_wildcard_passes(self):
        st, _ = self.check(iam_policy('''jsonencode({
    Statement = [
      { Effect = "Allow", Action = "s3:GetObject", Resource = "*" },
      { Effect = "Deny", Action = "*", Resource = "*", Condition = { Bool = { "aws:MultiFactorAuthPresent" = "false" } } },
    ]
  })'''))
        self.assertEqual(st, CheckStatus.PASS)

    BOUNDARY = '''
resource "aws_iam_policy" "boundary" {
  name   = "boundary"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = ["s3:*", "dynamodb:*"], Resource = "*" }] })
}
resource "aws_iam_role" "app" {
  name                 = "app"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = aws_iam_policy.boundary.arn
}'''

    def test_permissions_boundary_policy_is_not_a_grant(self):
        # A boundary caps the role's permissions and grants nothing, and
        # aws-iam-role-permissions-boundary requires one on every role.
        st, _ = self.check(self.BOUNDARY + '''
resource "aws_iam_role_policy" "app" {
  role   = aws_iam_role.app.id
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "s3:GetObject", Resource = "*" }] })
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_boundary_matched_by_literal_arn_is_not_a_grant(self):
        st, _ = self.check(self.BOUNDARY.replace(
            "aws_iam_policy.boundary.arn", '"arn:aws:iam::123456789012:policy/boundary"'))
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_boundary_named_by_arn_from_another_directory_is_not_a_grant(self):
        st, _ = run(aws_iam_no_wildcard_actions, hcl({
            "iam/boundaries/main.tf": '''
resource "aws_iam_policy" "boundary" {
  name   = "boundary"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "s3:*", Resource = "*" }] })
}''',
            "services/app/main.tf": '''
resource "aws_iam_role" "app" {
  name                 = "app"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = "arn:aws:iam::123456789012:policy/boundary"
}''',
        }))
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_boundary_arn_with_an_interpolated_account_is_not_a_grant(self):
        st, _ = self.check(self.BOUNDARY.replace(
            "aws_iam_policy.boundary.arn",
            '"arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/boundary"'))
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_boundary_passed_to_a_module_is_not_a_grant(self):
        st, _ = self.check('''
resource "aws_iam_policy" "boundary" {
  name   = "boundary"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "s3:*", Resource = "*" }] })
}
module "app_role" {
  source                        = "terraform-aws-modules/iam/aws//modules/iam-role"
  version                       = "6.0.0"
  role_permissions_boundary_arn = aws_iam_policy.boundary.arn
}''')
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_boundary_that_is_also_attached_is_a_grant(self):
        st, msg = self.check(self.BOUNDARY + '''
resource "aws_iam_role_policy_attachment" "app" {
  role       = aws_iam_role.app.name
  policy_arn = aws_iam_policy.boundary.arn
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('aws_iam_policy.boundary allows "s3:*"', msg)

    def test_same_name_boundary_on_another_path_does_not_exempt_a_grant(self):
        st, msg = run(aws_iam_no_wildcard_actions, hcl({
            "accounts/sandbox/main.tf": '''
resource "aws_iam_role" "dev" {
  name                 = "dev"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = "arn:aws:iam::111111111111:policy/boundaries/developer"
}''',
            "accounts/prod/iam.tf": '''
resource "aws_iam_policy" "developer" {
  name   = "developer"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = ["s3:*", "iam:*"], Resource = "*" }] })
}''',
        }))
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_iam_policy.developer (accounts/prod)", msg)

    def test_actions_from_a_local_in_a_policy_document_are_read(self):
        st, msg = self.check('''
locals {
  admin_actions = ["s3:*", "iam:*"]
}
data "aws_iam_policy_document" "admin" {
  statement {
    actions   = local.admin_actions
    resources = ["*"]
  }
}
resource "aws_iam_policy" "admin" {
  name   = "admin"
  policy = data.aws_iam_policy_document.admin.json
}''')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('allows "s3:*", "iam:*"', msg)

    def test_only_a_boundary_skips(self):
        self.assertEqual(self.check(self.BOUNDARY)[0], CheckStatus.SKIPPED)

    def test_same_policy_is_a_grant_when_nothing_uses_it_as_a_boundary(self):
        st, _ = self.check(self.BOUNDARY.replace("permissions_boundary", "description         "))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_trust_policy_is_not_a_permissions_policy(self):
        st, _ = self.check('''
resource "aws_iam_role" "app" {
  name               = "app"
  assume_role_policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "sts:*", Principal = { Service = "ec2.amazonaws.com" } }] })
}
resource "aws_iam_role_policy" "app" {
  role   = aws_iam_role.app.id
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "s3:GetObject", Resource = "*" }] })
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_wildcard_statement_overridden_by_sid_passes(self):
        st, _ = self.check('''
data "aws_iam_policy_document" "narrow" {
  statement {
    sid       = "Data"
    actions   = ["s3:GetObject"]
    resources = ["*"]
  }
}
data "aws_iam_policy_document" "app" {
  override_policy_documents = [data.aws_iam_policy_document.narrow.json]
  statement {
    sid       = "Data"
    actions   = ["s3:*"]
    resources = ["*"]
  }
}
resource "aws_iam_policy" "app" {
  name   = "app"
  policy = data.aws_iam_policy_document.app.json
}''')
        self.assertEqual(st, CheckStatus.PASS)

    def test_unreadable_policy_is_not_evidence_of_a_wildcard(self):
        st, _ = self.check(iam_policy('file("${path.module}/app.json")'))
        self.assertEqual(st, CheckStatus.PASS)

    def test_skips_without_iam_policies(self):
        st, _ = self.check(BUCKET)
        self.assertEqual(st, CheckStatus.SKIPPED)


class IamPassRoleScopedTest(unittest.TestCase):
    """aws-iam-passrole-scoped"""

    def check(self, statement):
        return run(aws_iam_passrole_scoped, hcl(iam_policy(
            'jsonencode({ Version = "2012-10-17", Statement = [%s] })' % statement)))

    def test_passrole_on_star_fails(self):
        st, msg = self.check('{ Effect = "Allow", Action = "iam:PassRole", Resource = "*" }')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn('aws_iam_policy.app allows iam:PassRole on "*"', msg)

    def test_iam_wildcard_on_star_fails(self):
        st, _ = self.check('{ Effect = "Allow", Action = "iam:*", Resource = "*" }')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_single_character_wildcard_matches_passrole(self):
        st, _ = self.check('{ Effect = "Allow", Action = "iam:PassRol?", Resource = "*" }')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_every_role_in_the_account_fails(self):
        st, _ = self.check(
            '{ Effect = "Allow", Action = "iam:PassRole", Resource = "arn:aws:iam::123456789012:role/*" }')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_every_role_with_an_interpolated_account_fails(self):
        st, _ = self.check(
            '{ Effect = "Allow", Action = "iam:PassRole", '
            'Resource = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/*" }')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_not_resource_fails(self):
        st, msg = self.check(
            '{ Effect = "Allow", Action = "iam:PassRole", NotResource = "arn:aws:iam::123456789012:role/admin" }')
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("NotResource", msg)

    def test_not_action_that_leaves_passrole_fails(self):
        st, _ = self.check('{ Effect = "Allow", NotAction = "s3:*", Resource = "*" }')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_not_action_that_excludes_passrole_passes(self):
        st, _ = self.check('{ Effect = "Allow", NotAction = "iam:*", Resource = "*" }')
        self.assertEqual(st, CheckStatus.PASS)

    def test_specific_role_passes(self):
        st, _ = self.check('{ Effect = "Allow", Action = "iam:PassRole", Resource = aws_iam_role.app.arn }')
        self.assertEqual(st, CheckStatus.PASS)

    def test_role_name_prefix_passes(self):
        # AWS's own PassRole example scopes by a name prefix.
        st, _ = self.check(
            '{ Effect = "Allow", Action = "iam:PassRole", Resource = "arn:aws:iam::123456789012:role/EC2-roles-for-XYZ-*" }')
        self.assertEqual(st, CheckStatus.PASS)

    def test_passed_to_service_condition_does_not_scope_the_roles(self):
        st, _ = self.check(
            '{ Effect = "Allow", Action = "iam:PassRole", Resource = "*", '
            'Condition = { StringEquals = { "iam:PassedToService" = "ec2.amazonaws.com" } } }')
        self.assertEqual(st, CheckStatus.FAIL)

    def test_deny_passes(self):
        st, _ = self.check('{ Effect = "Deny", Action = "iam:PassRole", Resource = "*" }')
        self.assertEqual(st, CheckStatus.PASS)

    def test_policy_document_data_source_is_checked(self):
        st, _ = run(aws_iam_passrole_scoped, hcl('''
data "aws_iam_policy_document" "deploy" {
  statement {
    actions   = ["iam:PassRole", "ecs:UpdateService"]
    resources = ["*"]
  }
}
resource "aws_iam_role_policy" "deploy" {
  role   = aws_iam_role.deploy.id
  policy = data.aws_iam_policy_document.deploy.json
}'''))
        self.assertEqual(st, CheckStatus.FAIL)

    def test_skips_without_iam_policies(self):
        self.assertEqual(run(aws_iam_passrole_scoped, hcl(BUCKET))[0], CheckStatus.SKIPPED)


class AllowedResourceTypesTest(unittest.TestCase):
    """allowed-resource-types"""

    SRC = BUCKET + '''
resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Enabled"
  }
}
resource "aws_dynamodb_table" "orders" {
  name     = "orders"
  hash_key = "id"
  attribute {
    name = "id"
    type = "S"
  }
}
data "aws_iam_policy_document" "unlisted_data_source" {}
'''

    def check(self, allowed, src=None):
        return run(allowed_resource_types, hcl(self.SRC if src is None else src),
                   allowed_resource_types=allowed)

    def test_skips_when_unset(self):
        self.assertEqual(self.check("")[0], CheckStatus.SKIPPED)

    def test_exact_types_pass(self):
        st, _ = self.check("aws_s3_bucket, aws_s3_bucket_versioning, aws_dynamodb_table")
        self.assertEqual(st, CheckStatus.PASS)

    def test_glob_patterns_and_comments_pass(self):
        st, _ = self.check("aws_s3_*          # S3, including the v4 split resources\naws_dynamodb_table")
        self.assertEqual(st, CheckStatus.PASS)

    def test_unlisted_type_fails_naming_each_instance(self):
        st, msg = self.check("aws_s3_*")
        self.assertEqual(st, CheckStatus.FAIL)
        self.assertIn("aws_dynamodb_table is not in allowed_resource_types (aws_dynamodb_table.orders)", msg)
        self.assertNotIn("aws_iam_policy_document", msg)  # data sources create nothing

    def test_message_does_not_depend_on_file_order(self):
        a, b = 'resource "aws_sqs_queue" "a" {}', 'resource "aws_sqs_queue" "b" {}'
        for files in ({"a.tf": a, "b.tf": b}, {"b.tf": b, "a.tf": a}):
            _, msg = self.check("aws_s3_*", src=files)
            self.assertIn("(aws_sqs_queue.a, aws_sqs_queue.b)", msg)

    def test_skips_without_resources(self):
        st, _ = self.check("aws_s3_*", src='data "aws_caller_identity" "current" {}')
        self.assertEqual(st, CheckStatus.SKIPPED)

    def test_skips_without_terraform_data(self):
        st, _ = run(allowed_resource_types, EMPTY, allowed_resource_types="aws_s3_*")
        self.assertEqual(st, CheckStatus.SKIPPED)


class SwitchedOffResourcesTest(unittest.TestCase):
    """``count`` and ``for_each`` decide whether a resource exists at all."""

    BUCKET = '''
resource "aws_s3_bucket" "data" {
  %s
  bucket = "acme-data"
}
'''
    SECRET = '''
resource "aws_secretsmanager_secret" "db" {
  %s
  name = "prod/db"
}
'''
    # check -> (the resource it requires a setting on, the resource providing it)
    SPLIT = {
        aws_s3_versioning_enabled: (BUCKET, '''
resource "aws_s3_bucket_versioning" "data" {
  %s
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Enabled"
  }
}'''),
        aws_s3_deny_insecure_transport: (BUCKET, '''
resource "aws_s3_bucket_policy" "data" {
  %s
  bucket = aws_s3_bucket.data.id
  policy = jsonencode({
    Statement = [{
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = "${aws_s3_bucket.data.arn}/*"
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
}'''),
        aws_s3_abort_incomplete_multipart: (BUCKET, '''
resource "aws_s3_bucket_lifecycle_configuration" "data" {
  %s
  bucket = aws_s3_bucket.data.id
  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}'''),
        aws_s3_object_lock_enabled: (BUCKET, '''
resource "aws_s3_bucket_object_lock_configuration" "data" {
  %s
  bucket = aws_s3_bucket.data.id
  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = 30
    }
  }
}'''),
        aws_secretsmanager_rotation_enabled: (SECRET, '''
resource "aws_secretsmanager_secret_rotation" "db" {
  %s
  secret_id = aws_secretsmanager_secret.db.id
  rotation_rules {
    automatically_after_days = 30
  }
}'''),
    }

    def verdict(self, mod, target="", provider="", extra=""):
        t, p = self.SPLIT[mod]
        return run(mod, hcl(t % target + p % provider + extra), object_lock_buckets="data, other")

    def assert_each(self, expected, conditions, sides=("provider",), text=""):
        for mod in self.SPLIT:
            for condition in conditions:
                with self.subTest(check=mod.__name__, condition=condition):
                    st, msg = self.verdict(mod, **{side: condition for side in sides})
                    self.assertEqual(st, expected)
                    self.assertIn(text, msg)

    def test_setting_that_is_never_created_fails(self):
        self.assert_each(CheckStatus.FAIL, ["count = 0", "for_each = {}"])

    def test_setting_that_is_always_created_passes(self):
        self.assert_each(CheckStatus.PASS, ["", "count = 1", 'for_each = { a = "b" }'])

    CONDITIONS = ["count = var.on ? 1 : 0", "for_each = var.regions"]

    def test_setting_behind_its_own_condition_is_unverified(self):
        self.assert_each(CheckStatus.SKIPPED, self.CONDITIONS, text="UNVERIFIED")

    def test_setting_with_the_same_condition_as_its_target_passes(self):
        self.assert_each(CheckStatus.PASS, self.CONDITIONS, sides=("target", "provider"))

    def test_setting_with_a_narrower_condition_than_its_target_is_unverified(self):
        for mod in self.SPLIT:
            with self.subTest(check=mod.__name__):
                st, _ = self.verdict(mod, "count = var.on ? 1 : 0", "count = var.on && var.strict ? 1 : 0")
                self.assertEqual(st, CheckStatus.SKIPPED)

    def test_setting_counted_from_its_target_passes(self):
        st, _ = self.verdict(aws_s3_versioning_enabled, "count = var.on ? 1 : 0", "count = length(aws_s3_bucket.data)")
        self.assertEqual(st, CheckStatus.PASS)

    def test_missing_setting_still_fails_next_to_an_unverified_one(self):
        # Check.skip() clears earlier failures, so it can't report the unverified one here.
        for mod in self.SPLIT:
            with self.subTest(check=mod.__name__):
                other = (self.SPLIT[mod][0] % "").replace('"data"', '"other"').replace('"db"', '"other"')
                other = other.replace("acme-data", "acme-other").replace("prod/db", "prod/other")
                st, msg = self.verdict(mod, provider="count = var.on ? 1 : 0", extra=other)
                self.assertEqual(st, CheckStatus.FAIL)
                self.assertIn(".other", msg)
                self.assertIn("UNVERIFIED", msg)

    def test_target_behind_a_condition_is_still_checked(self):
        for mod in self.SPLIT:
            with self.subTest(check=mod.__name__):
                target = self.SPLIT[mod][0] % "count = var.on ? 1 : 0"
                self.assertEqual(run(mod, hcl(target), object_lock_buckets="data")[0], CheckStatus.FAIL)

    def test_resources_that_are_never_created_are_not_checked(self):
        off = '''
resource "aws_dynamodb_table" "t" {
  count = 0
  name  = "t"
}
resource "aws_iam_policy" "admin" {
  count  = 0
  name   = "admin"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "*", Resource = "*" }] })
}
resource "aws_secretsmanager_secret_policy" "db" {
  count      = 0
  secret_arn = "arn:aws:secretsmanager:us-east-1:111111111111:secret:db"
  policy     = "{}"
}
''' + self.BUCKET % "count = 0" + self.SECRET % "for_each = {}"
        for mod in (*self.SPLIT, aws_dynamodb_deletion_protection, aws_iam_no_wildcard_actions,
                    aws_iam_passrole_scoped, aws_secretsmanager_block_public_policy, allowed_resource_types):
            with self.subTest(check=mod.__name__):
                st, _ = run(mod, hcl(off), object_lock_buckets="data", allowed_resource_types="aws_sqs_queue")
                self.assertEqual(st, CheckStatus.SKIPPED)


class JsonencodeReaderTest(unittest.TestCase):
    """policy_documents.parse_hcl_value against hcl2json itself.

    The same object literal is written into a local, which hcl2json renders as
    structured JSON, and into jsonencode(), which it renders as source text for
    our reader. The two must agree.
    """

    SAMPLES = [
        '{\n  Version = "2012-10-17"\n  Statement = [\n    {\n      Effect = "Deny"\n      Principal = "*"\n'
        '      Action = "s3:*"\n      Resource = [aws_s3_bucket.b.arn, "${aws_s3_bucket.b.arn}/*"]\n'
        '      Condition = { Bool = { "aws:SecureTransport" = "false" } }\n    },\n  ]\n}',
        '{\n  # comment\n  Version = "2012-10-17", // trailing\n  Statement = [{ Effect: "Allow", '
        'Action: ["iam:PassRole"], Resource: "arn:aws:iam::$${aws:username}:role/*" }]\n}',
        '{ Statement = [{ Effect = var.e == "a" ? "Allow" : "Deny", Action = [for a in var.x : a], '
        'Resource = concat(["a"], var.b), Principal = { AWS = ["*"] } }] }',
        '{ a = 1, b = -2, c = 1.5, d = true, e = null, f = "t\\tq\\"u\\u00e9", '
        'g = "x-${var.y}-$${z}-%%{w}", h = [], i = {} }',
        '{ "quoted key" = "v", (var.k) = 1, nested = { deeper = { deepest = [1, [2, [3]]] } } }',
        '{ list = [\n  "a",\n  "b",\n  var.c,\n] }',
        '{ fn = format("%s/*", aws_s3_bucket.b.arn), idx = var.list[0], attr = { a = 1 }.a, math = 1 + 2 }',
        '{ tmpl = "${var.a}${var.b}", nested_str = "${format("%s", "}")}" }',
        '{ heredoc = <<-EOT\n    line one\n      line two\n    EOT\n  after = "x"\n}',
        '{ forobj = { for k, v in var.m : k => v }, splat = var.l[*].id, /* c */ z = "z" }',
        # A newline, not a comma, ends each item: the expression must stop there.
        '{\n  Effect   = var.effect\n  Action   = "s3:GetObject"\n  Resource = aws_s3_bucket.b.arn # note\n'
        '  Sid      = lookup(var.sids, "read", "Read")\n}',
    ]

    def test_reader_matches_hcl2json(self):
        for sample in self.SAMPLES:
            with self.subTest(sample=sample[:60]):
                parsed = parse_hcl('locals {\n  x = %s\n}\nresource "aws_iam_policy" "p" {\n'
                                   '  policy = jsonencode(%s)\n}\n' % (sample, sample))
                raw = parsed["resource"]["aws_iam_policy"]["p"][0]["policy"]
                arg = policy_documents._JSONENCODE.match(raw).group(1)
                self.assertEqual(policy_documents.parse_hcl_value(arg), parsed["locals"][0]["x"])

    def test_malformed_input_is_rejected(self):
        for bad in ('{ a = }', '{ a = "x" b = "y" }', '[1, 2', '{ a = "unterminated }'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                policy_documents.parse_hcl_value(bad)


class PolicyDocumentTest(unittest.TestCase):
    """policy_documents.resolve"""

    def resolve(self, files, module=""):
        """The Document for aws_iam_policy.p's policy argument."""
        native = hcl(files).get_node(".iac.native.terraform.files")
        for m, _, name, cfg in policy_documents.iter_module_resources(native, "aws_iam_policy"):
            if name == "p" and m == module:
                return policy_documents.resolve(cfg.get("policy"), m, policy_documents.ModuleIndex(native))
        raise AssertionError("aws_iam_policy.p not found")

    def summary(self, doc):
        return [(st.sid, st.action, st.resource) for st in doc.statements]

    def test_json_keeps_interpolations_as_text(self):
        text = r'{"Sid": "a \"b ${f("x")}", "Id": "$${aws:username} \u00e9", "Resource": ${jsonencode({a = "}"})}}'
        self.assertEqual(policy_documents._load_json(text), {
            "Sid": 'a "b ${f("x")}',
            "Id": "$${aws:username} \u00e9",
            "Resource": '${jsonencode({a = "}"})}',
        })

    def test_an_unterminated_interpolation_is_unread(self):
        doc = policy_documents.resolve('{"Statement": "${x"}', "", None)
        self.assertFalse(doc.complete)

    # The provider docs' merge examples, with the rendered JSON they document.
    SOURCE = '''
data "aws_iam_policy_document" "source" {
  statement {
    actions   = ["ec2:*"]
    resources = ["*"]
  }
  statement {
    sid       = "SidToOverride"
    actions   = ["s3:*"]
    resources = ["*"]
  }
}
'''

    def test_provider_example_source_document(self):
        doc = self.resolve(self.SOURCE + '''
data "aws_iam_policy_document" "source_document_example" {
  source_policy_documents = [data.aws_iam_policy_document.source.json]
  statement {
    sid       = "SidToOverride"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::somebucket", "arn:aws:s3:::somebucket/*"]
  }
}
resource "aws_iam_policy" "p" {
  policy = data.aws_iam_policy_document.source_document_example.json
}''')
        self.assertTrue(doc.complete)
        self.assertEqual(self.summary(doc), [
            (None, ["ec2:*"], ["*"]),
            ("SidToOverride", ["s3:*"], ["arn:aws:s3:::somebucket", "arn:aws:s3:::somebucket/*"]),
        ])

    def test_provider_example_override_document(self):
        doc = self.resolve('''
data "aws_iam_policy_document" "override" {
  statement {
    sid       = "SidToOverride"
    actions   = ["s3:*"]
    resources = ["*"]
  }
}
data "aws_iam_policy_document" "override_policy_document_example" {
  override_policy_documents = [data.aws_iam_policy_document.override.json]
  statement {
    actions   = ["ec2:*"]
    resources = ["*"]
  }
  statement {
    sid       = "SidToOverride"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::somebucket", "arn:aws:s3:::somebucket/*"]
  }
}
resource "aws_iam_policy" "p" {
  policy = data.aws_iam_policy_document.override_policy_document_example.json
}''')
        self.assertEqual(self.summary(doc), [
            (None, ["ec2:*"], ["*"]),
            ("SidToOverride", ["s3:*"], ["*"]),
        ])

    def test_provider_example_source_and_override(self):
        doc = self.resolve('''
data "aws_iam_policy_document" "source" {
  statement {
    sid       = "OverridePlaceholder"
    actions   = ["ec2:DescribeAccountAttributes"]
    resources = ["*"]
  }
}
data "aws_iam_policy_document" "override" {
  statement {
    sid       = "OverridePlaceholder"
    actions   = ["s3:GetObject"]
    resources = ["*"]
  }
}
data "aws_iam_policy_document" "politik" {
  source_policy_documents   = [data.aws_iam_policy_document.source.json]
  override_policy_documents = [data.aws_iam_policy_document.override.json]
}
resource "aws_iam_policy" "p" {
  policy = data.aws_iam_policy_document.politik.json
}''')
        self.assertEqual(self.summary(doc), [("OverridePlaceholder", ["s3:GetObject"], ["*"])])

    def test_statement_without_effect_defaults_to_allow(self):
        doc = self.resolve(self.SOURCE + '''
resource "aws_iam_policy" "p" {
  policy = data.aws_iam_policy_document.source.json
}''')
        self.assertTrue(all(st.effect_is("Allow") for st in doc.statements))

    def test_counted_data_source_and_local_resolve(self):
        doc = self.resolve(self.SOURCE + '''
locals {
  policy_json = data.aws_iam_policy_document.source[0].json
}
resource "aws_iam_policy" "p" {
  policy = local.policy_json
}''')
        self.assertEqual(len(doc.statements), 2)

    def test_indexed_local_is_not_mistaken_for_the_whole_map(self):
        doc = self.resolve('''
locals {
  policies = {
    app = jsonencode({ Statement = [{ Effect = "Allow", Action = "s3:*", Resource = "*" }] })
  }
}
resource "aws_iam_policy" "p" {
  policy = local.policies["app"]
}''')
        self.assertFalse(doc.complete)
        self.assertEqual(doc.statements, [])

    def test_data_source_in_a_nested_module_resolves(self):
        doc = self.resolve({
            "modules/app/iam.tf": 'resource "aws_iam_policy" "p" {\n  policy = data.aws_iam_policy_document.source.json\n}',
            "modules/app/data.tf": self.SOURCE,
        }, module="modules/app")
        self.assertTrue(doc.complete)
        self.assertEqual(len(doc.statements), 2)

    def test_dynamic_statement_blocks_are_read(self):
        doc = self.resolve('''
data "aws_iam_policy_document" "d" {
  dynamic "statement" {
    for_each = var.buckets
    content {
      actions   = ["s3:*"]
      resources = ["arn:aws:s3:::${statement.value}/*"]
    }
  }
}
resource "aws_iam_policy" "p" {
  policy = data.aws_iam_policy_document.d.json
}''')
        self.assertEqual(self.summary(doc), [(None, ["s3:*"], ["arn:aws:s3:::${statement.value}/*"])])

    def test_data_source_resolves_only_within_its_module(self):
        doc = self.resolve({
            "app/main.tf": 'resource "aws_iam_policy" "p" {\n  policy = data.aws_iam_policy_document.source.json\n}',
            "other/main.tf": self.SOURCE,
        }, module="app")
        self.assertFalse(doc.complete)
        self.assertEqual(doc.statements, [])

    def test_unreadable_values_are_incomplete(self):
        for value in ('file("p.json")', 'var.policy', 'templatefile("p.tpl", {})', 'module.x.json'):
            with self.subTest(value=value):
                doc = self.resolve('resource "aws_iam_policy" "p" {\n  policy = %s\n}' % value)
                self.assertFalse(doc.complete)

    def test_unreadable_source_document_keeps_the_known_statements(self):
        doc = self.resolve('''
data "aws_iam_policy_document" "d" {
  source_policy_documents = [file("base.json")]
  statement {
    actions   = ["s3:*"]
    resources = ["*"]
  }
}
resource "aws_iam_policy" "p" {
  policy = data.aws_iam_policy_document.d.json
}''')
        self.assertFalse(doc.complete)
        self.assertEqual(self.summary(doc), [(None, ["s3:*"], ["*"])])


if __name__ == "__main__":
    unittest.main()
