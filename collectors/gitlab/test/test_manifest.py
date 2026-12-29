#!/usr/bin/env python3
"""The -cron sub-collectors run the same scripts as their push counterparts."""

import os
import unittest

import yaml

MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lunar-collector.yml")
SCHEDULED = ("repository", "branch-protection", "access-permissions", "job-token-allowlist")


class CronVariantsTest(unittest.TestCase):
    def setUp(self):
        with open(MANIFEST) as f:
            self.manifest = yaml.safe_load(f)
        self.subs = {c["name"]: c for c in self.manifest["collectors"]}

    def test_each_cron_variant_mirrors_its_push_collector(self):
        for name in SCHEDULED:
            with self.subTest(name=name):
                push, cron = self.subs[name], self.subs[f"{name}-cron"]
                self.assertEqual(push["hook"]["type"], "code")
                self.assertEqual(cron["mainBash"], push["mainBash"])
                self.assertEqual(cron["hook"], {"type": "cron", "schedule": "${{ inputs.cron_schedule }}"})
                self.assertEqual(cron["runs_on"], ["default-branch"])

    def test_only_the_listed_collectors_have_cron_variants(self):
        cron = sorted(n for n, c in self.subs.items() if c["hook"]["type"] == "cron")
        self.assertEqual(cron, sorted(f"{n}-cron" for n in SCHEDULED))

    def test_default_schedule_runs_at_most_hourly(self):
        # A fixed minute (not */N) keeps the default from firing more than hourly.
        fields = self.manifest["inputs"]["cron_schedule"]["default"].split()
        self.assertEqual(len(fields), 5)
        self.assertTrue(fields[0].isdigit(), fields)


if __name__ == "__main__":
    unittest.main()
