"""Contracts for scheduled and manual guarded sync workflow activation."""
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github/workflows/sync.yml"

def assert_schedule(case, text, cron):
    """One schedule entry; timezone is optional but must be a real IANA name."""
    schedule = yaml.load(text, Loader=yaml.BaseLoader)["on"]["schedule"]
    case.assertEqual(len(schedule), 1)
    case.assertEqual(schedule[0]["cron"], cron)
    case.assertLessEqual(set(schedule[0]), {"cron", "timezone"})
    if "timezone" in schedule[0]:
        ZoneInfo(schedule[0]["timezone"])


def assert_utc_comment_above_cron(case, text):
    lines = text.splitlines()
    index = next(i for i, line in enumerate(lines)
                 if line.strip().startswith("- cron:"))
    indent = lines[index][:len(lines[index]) - len(lines[index].lstrip())]
    case.assertEqual(
        lines[index - 1],
        indent + "# Cron times are UTC unless a timezone: line is set (IANA name, e.g. America/Chicago).",
    )


class SyncWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # BaseLoader preserves the YAML key "on" (which SafeLoader treats as bool).
        cls.workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"),
                                 Loader=yaml.BaseLoader)
        cls.job = cls.workflow["jobs"]["sync"]
        cls.steps = {step["name"]: step for step in cls.job["steps"]
                     if "name" in step}

    def test_daily_schedule_and_main_branch_only(self):
        assert_schedule(self, WORKFLOW_PATH.read_text(encoding="utf-8"),
                        "23 3 * * *")
        self.assertIn("workflow_dispatch", self.workflow["on"])
        self.assertIn("github.ref == 'refs/heads/main'", self.job["if"])
        self.assertEqual(self.workflow["permissions"]["contents"], "read")

    def test_jobs_never_run_in_a_template_repository(self):
        for name in ("sync", "publish_inventory"):
            condition = self.workflow["jobs"][name]["if"]
            self.assertIn("github.event.repository.is_template != true",
                          condition, name)
            self.assertIn("github.ref == 'refs/heads/main'", condition, name)
        self.assertTrue(
            self.workflow["jobs"]["publish_inventory"]["if"].startswith("always() && "))

    def test_schedule_comment_explains_utc_and_timezone(self):
        assert_utc_comment_above_cron(
            self, WORKFLOW_PATH.read_text(encoding="utf-8"))

    def test_schedule_contract_holds_without_timezone_line(self):
        """The export strips the owner's timezone: line; contracts must hold."""
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        stripped = "\n".join(line for line in text.splitlines()
                             if not line.strip().startswith("timezone:")) + "\n"
        assert_schedule(self, stripped, "23 3 * * *")
        assert_utc_comment_above_cron(self, stripped)

    def test_manual_preview_cannot_receive_app_token(self):
        preview = self.steps["Preview discovered forks (no write credentials)"]
        self.assertIn("github.event_name == 'workflow_dispatch'", preview["if"])
        self.assertIn("inputs.mode == 'preview'", preview["if"])
        self.assertIn("--only-auto-sync", preview["run"])
        self.assertNotIn("--apply-sync", preview["run"])
        self.assertNotIn("GH_APP_TOKEN", preview["env"])

    def test_token_generation_is_explicitly_scoped(self):
        discovery = self.steps["Discover public forks and scope App token"]
        self.assertEqual(discovery["env"]["GITHUB_TOKEN"],
                         "${{ secrets.GITHUB_TOKEN }}")
        self.assertIn("--list-auto-sync-repositories", discovery["run"])
        token = self.steps["Create short-lived scoped App token"]
        self.assertIn("github.event_name == 'schedule'", token["if"])
        self.assertIn("inputs.mode == 'apply'", token["if"])
        self.assertIn("steps.scope.outputs.repositories != ''", token["if"])
        self.assertEqual(token["with"]["owner"], "${{ github.repository_owner }}")
        self.assertEqual(
            token["with"]["repositories"],
            "${{ steps.scope.outputs.repositories }}",
        )
        self.assertEqual(token["with"]["permission-contents"], "write")
        self.assertEqual(token["with"]["permission-administration"], "read")
        self.assertNotIn("permission-workflows", token["with"])

    def test_scheduled_and_manual_apply_share_guarded_path(self):
        apply = self.steps["Apply guarded fast-forward sync"]
        self.assertIn("github.event_name == 'schedule'", apply["if"])
        self.assertIn("inputs.mode == 'apply'", apply["if"])
        self.assertIn("--only-auto-sync --apply-sync", apply["run"])
        self.assertEqual(apply["env"]["GH_APP_TOKEN"], "${{ steps.app.outputs.token }}")

    def test_sync_checks_visibility_first(self):
        steps = self.job["steps"]
        visibility = next(i for i, s in enumerate(steps)
                          if s.get("id") == "visibility")
        scope = next(i for i, s in enumerate(steps) if s.get("id") == "scope")
        self.assertLess(visibility, scope)
        self.assertEqual(steps[visibility]["run"].strip(),
                         "uv run --locked python -m fork_updater.instance")
        self.assertEqual(steps[visibility]["env"]["GITHUB_TOKEN"],
                         "${{ secrets.GITHUB_TOKEN }}")

    def test_sync_scope_and_runs_pass_instance_public(self):
        for name in ("Discover public forks and scope App token",
                     "Preview discovered forks (no write credentials)",
                     "Apply guarded fast-forward sync"):
            step = self.steps[name]
            self.assertEqual(step["env"]["INSTANCE_PRIVATE"],
                             "${{ steps.visibility.outputs.private }}", name)
            self.assertIn('if [ "$INSTANCE_PRIVATE" != "true" ]',
                          step["run"], name)
            self.assertIn("--instance-public", step["run"], name)

    def test_tokens_never_request_workflows(self):
        for step in self.job["steps"]:
            self.assertNotIn("permission-workflows", step.get("with", {}),
                             step.get("name"))


if __name__ == "__main__":
    unittest.main()
