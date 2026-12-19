"""Read-only private discovery must not grant write authority to the monitor."""
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github/workflows/monitor.yml"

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


class MonitorWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"),
                                 Loader=yaml.BaseLoader)
        cls.job = cls.workflow["jobs"]["monitor"]
        cls.steps = {step["name"]: step for step in cls.job["steps"]
                     if "name" in step}

    def test_monitor_uses_private_app_key_only_on_main(self):
        self.assertIn("github.ref == 'refs/heads/main'", self.job["if"])
        self.assertEqual(self.workflow["permissions"]["contents"], "read")
        assert_schedule(self, WORKFLOW_PATH.read_text(encoding="utf-8"),
                        "23 2 * * *")

    def test_jobs_never_run_in_a_template_repository(self):
        for name in ("monitor", "publish_inventory"):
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
        assert_schedule(self, stripped, "23 2 * * *")
        assert_utc_comment_above_cron(self, stripped)

    def test_private_discovery_token_is_read_only(self):
        token = self.steps["Create read-only App token for private discovery"]
        self.assertIn("create-github-app-token@", token["uses"])
        self.assertEqual(token["if"],
                         "steps.visibility.outputs.private == 'true'")
        self.assertEqual(token["with"]["owner"], "${{ github.repository_owner }}")
        self.assertEqual(token["with"]["permission-contents"], "read")
        self.assertNotIn("repositories", token["with"])
        self.assertNotIn("permission-administration", token["with"])
        self.assertNotIn("permission-workflows", token["with"])
        self.assertNotIn("skip-token-revoke", token["with"])
        self.assertEqual(token["with"]["client-id"],
                         "${{ vars.FORK_SYNC_APP_CLIENT_ID }}")
        self.assertEqual(token["with"]["private-key"],
                         "${{ secrets.FORK_SYNC_APP_PRIVATE_KEY }}")

    def test_monitor_passes_read_token_only_to_readonly_inventory(self):
        inventory = self.steps["Read-only inventory and comparison"]
        self.assertEqual(inventory["env"]["GH_APP_TOKEN"],
                         "${{ steps.private_app.outputs.token }}")
        self.assertEqual(inventory["env"]["GITHUB_TOKEN"],
                         "${{ secrets.GITHUB_TOKEN }}")
        self.assertNotIn("--apply-sync", inventory["run"])
        self.assertNotIn("--only-auto-sync", inventory["run"])

    def _index(self, predicate):
        for index, step in enumerate(self.job["steps"]):
            if predicate(step):
                return index
        self.fail("step not found")

    def test_visibility_checked_before_app_token(self):
        visibility = self._index(lambda s: s.get("id") == "visibility")
        token = self._index(lambda s: s.get("id") == "private_app")
        self.assertLess(visibility, token)
        step = self.job["steps"][visibility]
        self.assertEqual(step["run"].strip(),
                         "uv run --locked python -m fork_updater.instance")
        self.assertEqual(step["env"]["GITHUB_TOKEN"],
                         "${{ secrets.GITHUB_TOKEN }}")

    def test_private_token_minted_only_for_private_instance(self):
        token = self.steps["Create read-only App token for private discovery"]
        self.assertEqual(token["if"],
                         "steps.visibility.outputs.private == 'true'")

    def test_monitor_passes_instance_public_flag(self):
        inventory = self.steps["Read-only inventory and comparison"]
        self.assertEqual(inventory["env"]["INSTANCE_PRIVATE"],
                         "${{ steps.visibility.outputs.private }}")
        self.assertIn('if [ "$INSTANCE_PRIVATE" != "true" ]', inventory["run"])
        self.assertIn("--instance-public", inventory["run"])
        self.assertIn("--output reports/latest.json", inventory["run"])

    def test_monitor_passes_probe_failure_flag(self):
        inventory = self.steps["Read-only inventory and comparison"]
        self.assertEqual(inventory["env"]["INSTANCE_PROBE_FAILED"],
                         "${{ steps.visibility.outputs.probe_failed }}")
        self.assertIn('if [ "$INSTANCE_PROBE_FAILED" = "true" ]', inventory["run"])
        self.assertIn("--instance-probe-failed", inventory["run"])

    def test_publish_refreshes_panel_last(self):
        steps = self.workflow["jobs"]["publish_inventory"]["steps"]
        last = steps[-1]
        self.assertEqual(last["name"], "Refresh fork control panel")
        self.assertEqual(last["if"], "always()")
        self.assertEqual(last["run"].strip(), "scripts/publish-panel.sh")
        self.assertEqual(last["env"]["GH_TOKEN"], "${{ secrets.GITHUB_TOKEN }}")
        self.assertEqual(last["env"]["INSTANCE_PRIVATE"],
                         "${{ steps.visibility.outputs.private }}")
        names = [step.get("name") for step in steps]
        self.assertLess(names.index("Publish dashboard from completed report"),
                        len(steps) - 1)
        visibility = [step for step in steps if step.get("id") == "visibility"]
        self.assertEqual(len(visibility), 1)
        self.assertEqual(visibility[0]["run"].strip(),
                         "uv run --locked python -m fork_updater.instance")
        self.assertEqual(visibility[0]["env"]["GITHUB_TOKEN"],
                         "${{ secrets.GITHUB_TOKEN }}")

    def test_publish_permissions(self):
        self.assertEqual(self.workflow["jobs"]["publish_inventory"]["permissions"],
                         {"contents": "write", "actions": "read", "issues": "write"})

    def test_publish_job_has_no_app_credentials(self):
        job = yaml.safe_dump(self.workflow["jobs"]["publish_inventory"])
        for needle in ("FORK_SYNC_APP_PRIVATE_KEY", "FORK_SYNC_APP_CLIENT_ID",
                       "create-github-app-token"):
            self.assertNotIn(needle, job)

    def test_tokens_never_request_workflows(self):
        for step in self.job["steps"]:
            self.assertNotIn("permission-workflows", step.get("with", {}),
                             step.get("name"))


if __name__ == "__main__":
    unittest.main()
