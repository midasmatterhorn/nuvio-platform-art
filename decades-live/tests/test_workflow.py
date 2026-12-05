"""Static guards for the scheduled workflow and the git publish script."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
REPO_PACKAGE = BASE.parent
WORKFLOW = REPO_PACKAGE / ".github" / "workflows" / "decades-live.yml"
PUBLISH = BASE / "publish_covers.sh"


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")
        cls.publish = PUBLISH.read_text(encoding="utf-8")

    def test_schedule_is_every_twelve_hours(self):
        self.assertIn('cron: "47 */12 * * *"', self.workflow)

    def test_manual_dispatch_has_a_dry_run_input(self):
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn("dry_run:", self.workflow)
        self.assertIn("--check", self.workflow)

    def test_secret_is_mapped_only_to_the_refresh_step(self):
        self.assertIn("NUVIO_TMDB_API_KEY", self.workflow)
        occurrences = self.workflow.count("secrets.NUVIO_TMDB_API_KEY")
        self.assertEqual(occurrences, 2)  # presence check + refresh step
        self.assertNotIn("echo ${{ secrets", self.workflow)
        self.assertNotIn("echo \"$TMDB_API_KEY", self.workflow)

    def test_writes_are_limited_to_the_cover_path(self):
        self.assertIn("decades-live/covers/", self.publish)
        self.assertIn("ALLOWED_PATH_REGEX", self.publish)
        self.assertIn("decades-live/publish_covers.sh", self.workflow)
        self.assertIn("permissions:\n  contents: write", self.workflow)

    def test_publish_only_runs_on_main_and_never_force_pushes(self):
        self.assertIn("github.ref == 'refs/heads/main'", self.workflow)
        self.assertNotIn("--force", self.publish)
        self.assertNotIn("push --force", self.publish)
        self.assertIn("git rebase origin/main", self.publish)
        self.assertIn("git push --quiet origin HEAD:main", self.publish)

    def test_publish_script_restricts_commit_paths(self):
        self.assertIn(
            "ALLOWED_PATH_REGEX='^decades-live/covers/folder-dc-(19[3-9]0|20[0-2]0)\\.png$'",
            self.publish,
        )
        self.assertIn("git -c diff.renames=false diff --cached --name-only -- \"$PUBLISH_DIR\"", self.publish)
        self.assertIn("Refusing to publish unexpected paths", self.publish)
        self.assertIn("Refusing to publish deletions", self.publish)
        self.assertIn("the rebased cover set failed validation", self.publish)

    def test_workflow_runs_the_offline_suite_before_downloading(self):
        tests = self.workflow.index("python -m unittest discover -s decades-live/tests")
        refresh = self.workflow.index("python decades-live/refresh.py")
        self.assertLess(tests, refresh)

    def test_cron_minute_is_unique_in_this_package(self):
        match = re.search(r'cron: "(\S+) (\S+)', self.workflow)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "47")

    def test_runner_context_is_not_used_in_job_level_env(self):
        # GitHub only allows the runner context inside a step; a job-level
        # env expression fails workflow parsing on every runner (Linux too).
        job_header = self.workflow.split("    steps:", 1)[0]
        self.assertNotIn("${{ runner.", job_header)


if __name__ == "__main__":
    unittest.main()
