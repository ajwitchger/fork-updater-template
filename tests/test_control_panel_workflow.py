"""The panel workflow applies only owner edits to the bot's panel issue."""
import unittest
from pathlib import Path

import yaml


WORKFLOW_PATH = (Path(__file__).resolve().parents[1]
                 / ".github/workflows/control-panel.yml")


class ControlPanelWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.workflow = yaml.load(cls.text, Loader=yaml.BaseLoader)
        cls.job = cls.workflow["jobs"]["apply"]
        cls.steps = cls.job["steps"]
        cls.named = {step["name"]: step for step in cls.steps if "name" in step}

    def test_triggers_only_on_issue_edits(self):
        self.assertEqual(self.workflow["on"], {"issues": {"types": ["edited"]}})

    def test_guards(self):
        for guard in ("github.ref == 'refs/heads/main'",
                      "github.event.issue.user.login == 'github-actions[bot]'",
                      "github.event.sender.login == github.repository_owner",
                      "contains(github.event.issue.labels.*.name, 'fork-control-panel')"):
            self.assertIn(guard, self.job["if"])

    def test_permissions_minimal(self):
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(self.job["permissions"],
                         {"contents": "write", "issues": "write"})

    def test_no_app_credentials(self):
        for needle in ("FORK_SYNC_APP_PRIVATE_KEY", "FORK_SYNC_APP_CLIENT_ID",
                       "create-github-app-token"):
            self.assertNotIn(needle, self.text)

    def test_shares_publish_concurrency(self):
        self.assertEqual(self.job["concurrency"],
                         {"group": "fork-updater-inventory-publish",
                          "cancel-in-progress": "false"})

    def test_reads_current_body_not_payload(self):
        runs = [step.get("run", "") for step in self.steps]
        self.assertTrue(any("gh issue view" in run for run in runs))
        self.assertFalse(any("github.event.issue.body" in run for run in runs))
        self.assertNotIn("github.event.issue.body", self.text)

    def test_commits_only_repositories_yml(self):
        commit = self.named["Commit policy change"]["run"]
        self.assertIn("git add -- repositories.yml", commit)
        self.assertIn("chore: apply fork control panel changes", commit)
        self.assertIn("git push origin HEAD:main", commit)

    def test_failed_push_restores_policy_and_drops_comment(self):
        commit = self.named["Commit policy change"]["run"]
        self.assertIn('git reset --hard "$base"', commit)
        self.assertIn('rm -f "$RUNNER_TEMP/comment.md"', commit)
        self.assertIn("git push origin HEAD:main || not_saved", commit)
        self.assertIn("|| not_saved", commit.split("git push")[0])

    def test_apply_tolerates_invalid_edit_only(self):
        apply = self.named["Apply panel changes"]
        self.assertEqual(apply["id"], "apply")
        self.assertEqual(apply["env"]["INSTANCE_PRIVATE"],
                         "${{ steps.visibility.outputs.private }}")
        self.assertIn("set +e", apply["run"])
        self.assertIn("--comment-out \"$RUNNER_TEMP/comment.md\"", apply["run"])

    def test_refresh_and_comment_always_run(self):
        refresh = self.named["Refresh the panel"]
        self.assertEqual(refresh["if"], "always()")
        self.assertEqual(refresh["run"].strip(), "scripts/publish-panel.sh")
        self.assertEqual(refresh["env"]["PANEL_ISSUE"],
                         "${{ github.event.issue.number }}")
        self.assertEqual(refresh["env"]["PANEL_EXPECTED_BODY"],
                         "${{ runner.temp }}/edited.md")
        read = self.named["Read the panel"]["run"]
        self.assertIn('> "$RUNNER_TEMP/edited.md"', read)
        confirm = self.named["Confirm in a comment"]
        self.assertEqual(confirm["if"], "always()")
        self.assertIn('[ -s "$RUNNER_TEMP/comment.md" ]', confirm["run"])
        names = [step.get("name") for step in self.steps]
        self.assertLess(names.index("Commit policy change"),
                        names.index("Refresh the panel"))
        self.assertLess(names.index("Refresh the panel"),
                        names.index("Confirm in a comment"))


if __name__ == "__main__":
    unittest.main()
