#!/usr/bin/env python3
"""The staged workflow and package obey the static safety policy."""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from tools import scan_no_secrets, validate_workflow  # noqa: E402

WORKFLOW = os.path.join(REPO, ".github", "workflows", "studio-live.yml")


class WorkflowPolicyTests(unittest.TestCase):
    def test_workflow_policy_passes(self):
        self.assertTrue(os.path.isfile(WORKFLOW), WORKFLOW)
        self.assertEqual(validate_workflow.main([WORKFLOW]), 0)
        with open(WORKFLOW) as f:
            workflow_text = f.read()
        self.assertIn("group: nuvio-public-art-writes", workflow_text)
        self.assertIn("github.ref == 'refs/heads/main'", workflow_text)

    def test_package_and_workflow_have_no_secrets_or_forbidden_files(self):
        findings, files, images = scan_no_secrets.scan(ROOT)
        self.assertEqual(findings, [])
        self.assertGreater(files, 20)
        wf_findings, _, _ = scan_no_secrets.scan(os.path.dirname(WORKFLOW))
        self.assertEqual(wf_findings, [])

    def test_no_absolute_developer_paths_in_text(self):
        findings, _, _ = scan_no_secrets.scan(ROOT)
        self.assertFalse([f for f in findings if "home-path" in f])

    def test_policy_rejects_a_force_push(self):
        import tempfile
        with open(WORKFLOW) as f:
            text = f.read()
        broken = text.replace("bash studio-live/publish_covers.sh",
                              "git push --force origin HEAD:v2")
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as f:
            f.write(broken)
            path = f.name
        try:
            self.assertNotEqual(validate_workflow.main([path]), 0)
        finally:
            os.unlink(path)

    def test_policy_rejects_an_echoed_secret(self):
        import tempfile
        with open(WORKFLOW) as f:
            text = f.read()
        broken = text.replace(
            'echo "NUVIO_TMDB_API_KEY is configured (value not printed)."',
            'echo "${{ secrets.NUVIO_TMDB_API_KEY }}"')
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as f:
            f.write(broken)
            path = f.name
        try:
            self.assertNotEqual(validate_workflow.main([path]), 0)
        finally:
            os.unlink(path)

    def test_publisher_config_targets_the_live_studio_path(self):
        import json
        with open(os.path.join(ROOT, "publisher.json")) as f:
            pub = json.load(f)
        self.assertEqual(pub["repo_published_directory"], "covers/studios")
        self.assertEqual(pub["repo_published_branch"], "main")
        self.assertEqual(pub["expected_count"], 14)
        self.assertEqual(
            pub["base_url"],
            "https://raw.githubusercontent.com/midasmatterhorn/"
            "nuvio-platform-art/main/covers/studios",
        )

    def test_labels_and_studio_count_are_pinned(self):
        import json
        with open(os.path.join(ROOT, "assets", "labels.json")) as f:
            labels = json.load(f)
        self.assertEqual(len(labels), 14)
        self.assertEqual(set(labels), {
            "20th-century", "a24", "blumhouse", "dc", "lionsgate", "lucasfilm",
            "marvel-studios", "paramount", "pixar", "searchlight",
            "sony-pictures", "studio-ghibli", "universal", "warner-bros",
        })


if __name__ == "__main__":
    unittest.main(verbosity=2)
