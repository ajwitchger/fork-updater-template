"""The update workflow must only push template-update, with a scoped token."""
import unittest
from pathlib import Path

import yaml

WORKFLOW_PATH = (Path(__file__).resolve().parents[1]
                 / ".github/workflows/update-from-template.yml")
PUSH_REF = "refs/heads/template-update:refs/heads/template-update"
READY = "steps.prepare.outputs.result == 'ready'"


class UpdateWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"),
                                 Loader=yaml.BaseLoader)
        cls.job = cls.workflow["jobs"]["update"]
        cls.steps = {step["id"]: step for step in cls.job["steps"]
                     if "id" in step}

    def test_manual_trigger_only_with_template_inputs(self):
        self.assertEqual(list(self.workflow["on"]), ["workflow_dispatch"])
        inputs = self.workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(sorted(inputs), ["merge_base", "template"])
        for name in inputs:
            self.assertEqual(inputs[name]["default"], "")

    def test_main_only_read_only_github_token(self):
        self.assertEqual(self.job["if"], "github.ref == 'refs/heads/main'")
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)

    def test_concurrency(self):
        self.assertEqual(self.workflow["concurrency"],
                         {"group": "fork-updater-template-update",
                          "cancel-in-progress": "false"})

    def test_token_steps_scoped_to_instance_repo(self):
        for key in ("update_app", "main_app"):
            step = self.steps[key]
            self.assertIn("create-github-app-token@", step["uses"])
            self.assertEqual(step["with"]["repositories"],
                             "${{ github.event.repository.name }}")
            self.assertEqual(step["with"]["owner"],
                             "${{ github.repository_owner }}")
            permissions = {k: v for k, v in step["with"].items()
                           if k.startswith("permission-")}
            self.assertEqual(permissions, {
                "permission-contents": "write",
                "permission-workflows": "write",
                "permission-pull-requests": "write",
            })
            self.assertIn(READY, step["if"])

    def test_update_app_used_only_when_both_credentials_set(self):
        update = self.steps["update_app"]
        self.assertIn("steps.creds.outputs.use_update_app == 'true'",
                      update["if"])
        self.assertEqual(update["with"]["client-id"],
                         "${{ vars.UPDATE_APP_CLIENT_ID }}")
        self.assertEqual(update["with"]["private-key"],
                         "${{ secrets.UPDATE_APP_PRIVATE_KEY }}")
        main = self.steps["main_app"]
        self.assertIn("steps.creds.outputs.use_update_app != 'true'",
                      main["if"])
        self.assertEqual(main["with"]["client-id"],
                         "${{ vars.FORK_SYNC_APP_CLIENT_ID }}")
        self.assertEqual(main["with"]["private-key"],
                         "${{ secrets.FORK_SYNC_APP_PRIVATE_KEY }}")
        env = self.steps["creds"]["env"]
        self.assertIn(READY, self.steps["creds"]["if"])
        self.assertEqual(sorted(env.values()), [
            "${{ secrets.UPDATE_APP_PRIVATE_KEY != '' }}",
            "${{ vars.UPDATE_APP_CLIENT_ID != '' }}",
        ])

    def test_only_push_targets_template_update(self):
        runs = [step["run"] for step in self.job["steps"] if "run" in step]
        pushes = [line for run in runs for line in run.splitlines()
                  if "git push" in line]
        self.assertTrue(pushes)
        for line in pushes:
            self.assertIn(PUSH_REF, line)
        for run in runs:
            self.assertNotIn("refs/heads/main", run)
            self.assertNotIn("gh pr merge", run)
            self.assertNotIn("--auto", run)

    def test_inputs_reach_scripts_only_through_env(self):
        for step in self.job["steps"]:
            run = step.get("run", "")
            self.assertNotIn("${{ inputs.", run)
            self.assertNotIn("${{ github.event.inputs.", run)
        env = self.steps["prepare"]["env"]
        self.assertEqual(env["TEMPLATE"], "${{ inputs.template }}")
        self.assertEqual(env["MERGE_BASE"], "${{ inputs.merge_base }}")

    def test_checkout_does_not_persist_credentials(self):
        checkout = next(s for s in self.job["steps"]
                        if s.get("uses", "").startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        self.assertEqual(checkout["with"]["fetch-depth"], "0")

    def test_publish_runs_only_when_ready_with_the_scoped_token(self):
        step = self.steps["publish"]
        self.assertEqual(step["if"], READY)
        self.assertEqual(step["env"]["GH_TOKEN"],
                         "${{ steps.update_app.outputs.token "
                         "|| steps.main_app.outputs.token }}")

    def test_actions_are_pinned_to_monitor_shas(self):
        monitor = (WORKFLOW_PATH.parent / "monitor.yml").read_text(encoding="utf-8")
        for step in self.job["steps"]:
            if "uses" in step:
                self.assertIn(step["uses"], monitor)


if __name__ == "__main__":
    unittest.main()
