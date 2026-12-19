"""Check setup must stay read-only and never route its probe token anywhere."""
import unittest
from pathlib import Path

import yaml

WORKFLOW_PATH = (Path(__file__).resolve().parents[1]
                 / ".github/workflows/check-setup.yml")


class CheckSetupWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"),
                                 Loader=yaml.BaseLoader)
        cls.job = cls.workflow["jobs"]["check"]
        cls.steps = {step["id"]: step for step in cls.job["steps"]
                     if "id" in step}

    def test_manual_trigger_only(self):
        self.assertEqual(list(self.workflow["on"]), ["workflow_dispatch"])

    def test_main_only_and_read_only_permissions(self):
        self.assertEqual(self.job["if"], "github.ref == 'refs/heads/main'")
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)

    def test_read_token_is_read_only(self):
        step = self.steps["read"]
        self.assertEqual(step["continue-on-error"], "true")
        self.assertIn("create-github-app-token@", step["uses"])
        self.assertEqual(step["with"]["permission-contents"], "read")
        self.assertEqual(step["with"]["owner"], "${{ github.repository_owner }}")
        self.assertNotIn("repositories", step["with"])

    def test_probe_is_scoped_and_has_no_workflows_permission(self):
        step = self.steps["probe"]
        self.assertEqual(step["continue-on-error"], "true")
        self.assertIn("create-github-app-token@", step["uses"])
        self.assertEqual(step["with"]["repositories"],
                         "${{ github.event.repository.name }}")
        self.assertEqual(step["with"]["owner"], "${{ github.repository_owner }}")
        self.assertEqual(step["with"]["permission-contents"], "write")
        self.assertEqual(step["with"]["permission-administration"], "read")
        self.assertNotIn("permission-workflows", step["with"])

    def test_update_probes_scoped_with_update_permissions(self):
        for key in ("update_probe_app", "update_probe_main"):
            step = self.steps[key]
            self.assertEqual(step["continue-on-error"], "true")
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
                "permission-pull-requests": "write"})
        self.assertEqual(
            self.steps["update_probe_app"]["with"]["client-id"],
            "${{ vars.UPDATE_APP_CLIENT_ID }}")
        self.assertEqual(
            self.steps["update_probe_app"]["with"]["private-key"],
            "${{ secrets.UPDATE_APP_PRIVATE_KEY }}")
        self.assertEqual(
            self.steps["update_probe_main"]["with"]["client-id"],
            "${{ vars.FORK_SYNC_APP_CLIENT_ID }}")
        self.assertEqual(
            self.steps["update_probe_main"]["with"]["private-key"],
            "${{ secrets.FORK_SYNC_APP_PRIVATE_KEY }}")

    def test_update_probes_are_mutually_exclusive(self):
        app = self.steps["update_probe_app"]["if"]
        main = self.steps["update_probe_main"]["if"]
        self.assertEqual(app, "env.UPDATE_APP == 'both'")
        self.assertIn("env.UPDATE_APP != 'both'", main)
        self.assertIn("env.HAS_CLIENT_ID == 'true'", main)
        self.assertIn("env.HAS_PRIVATE_KEY == 'true'", main)

    def test_allow_probe_requests_only_workflows_with_main_app(self):
        step = self.steps["allow_probe"]
        self.assertEqual(step["continue-on-error"], "true")
        self.assertIn("create-github-app-token@", step["uses"])
        self.assertIn("env.SYNC_ALLOW == 'true'", step["if"])
        self.assertIn("env.HAS_CLIENT_ID == 'true'", step["if"])
        self.assertIn("env.HAS_PRIVATE_KEY == 'true'", step["if"])
        permissions = {k: v for k, v in step["with"].items()
                       if k.startswith("permission-")}
        self.assertEqual(permissions, {"permission-workflows": "write"})
        self.assertEqual(step["with"]["client-id"],
                         "${{ vars.FORK_SYNC_APP_CLIENT_ID }}")
        self.assertEqual(step["with"]["private-key"],
                         "${{ secrets.FORK_SYNC_APP_PRIVATE_KEY }}")
        self.assertNotIn("steps.allow_probe.outputs",
                         WORKFLOW_PATH.read_text(encoding="utf-8"))
        run_step = next(s for s in self.job["steps"]
                        if "fork_updater.setup_check" in s.get("run", ""))
        self.assertEqual(run_step["env"]["ALLOW_PROBE_OK"],
                         "${{ steps.allow_probe.outcome }}")
        self.assertEqual(run_step["env"]["SYNC_ALLOW"], "${{ env.SYNC_ALLOW }}")

    def test_allow_flag_comes_from_print_sync_allow(self):
        step = next(s for s in self.job["steps"]
                    if "--print-sync-allow" in s.get("run", ""))
        self.assertIn("SYNC_ALLOW=", step["run"])

    def test_allow_lookup_passes_the_instance_visibility_signal(self):
        names = [s.get("id") for s in self.job["steps"]]
        self.assertLess(names.index("visibility"),
                        next(i for i, s in enumerate(self.job["steps"])
                             if "--print-sync-allow" in s.get("run", "")))
        step = next(s for s in self.job["steps"]
                    if "--print-sync-allow" in s.get("run", ""))
        self.assertEqual(step["env"]["INSTANCE_PRIVATE"],
                         "${{ steps.visibility.outputs.private }}")
        self.assertIn("--instance-public", step["run"])

    def test_failed_allow_lookup_warns_and_falls_back_to_false(self):
        step = next(s for s in self.job["steps"]
                    if "--print-sync-allow" in s.get("run", ""))
        self.assertIn("::warning::The --print-sync-allow lookup failed",
                      step["run"])
        self.assertIn("allow=false", step["run"])

    def test_probe_token_never_reaches_a_later_step(self):
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        for key in ("probe", "update_probe_app", "update_probe_main"):
            self.assertNotIn(f"steps.{key}.outputs", text)
        for step in self.job["steps"]:
            for section in ("env", "with"):
                for value in step.get(section, {}).values():
                    self.assertNotIn("steps.probe.outputs.token", value)
                    for key in ("probe", "update_probe_app",
                                "update_probe_main"):
                        self.assertNotIn(f"steps.{key}.outputs", value)
            for key in ("probe", "update_probe_app", "update_probe_main"):
                self.assertNotIn(f"steps.{key}.outputs", step.get("run", ""))
        run_step = [s for s in self.job["steps"]
                    if "setup_check" in s.get("run", "")][0]
        self.assertEqual(run_step["env"]["PROBE_OK"], "${{ steps.probe.outcome }}")
        self.assertEqual(
            run_step["env"]["UPDATE_PROBE_OK"],
            "${{ steps.update_probe_app.outcome == 'success' && 'success' "
            "|| steps.update_probe_main.outcome }}")
        self.assertEqual(run_step["env"]["UPDATE_APP"],
                         "${{ env.UPDATE_APP }}")
        self.assertEqual(run_step["env"]["GH_APP_TOKEN"],
                         "${{ steps.read.outputs.token }}")

    def test_credential_guard_on_token_steps(self):
        for key in ("read", "probe"):
            cond = self.steps[key]["if"]
            self.assertIn("env.HAS_CLIENT_ID == 'true'", cond)
            self.assertIn("env.HAS_PRIVATE_KEY == 'true'", cond)

    def test_presence_flags_expose_no_secret_values(self):
        step = next(s for s in self.job["steps"]
                    if "HAS_CLIENT_ID" in s.get("env", {}))
        self.assertEqual(step["env"]["HAS_CLIENT_ID"],
                         "${{ vars.FORK_SYNC_APP_CLIENT_ID != '' }}")
        self.assertEqual(step["env"]["HAS_PRIVATE_KEY"],
                         "${{ secrets.FORK_SYNC_APP_PRIVATE_KEY != '' }}")
        self.assertEqual(step["env"]["HAS_UPDATE_CLIENT_ID"],
                         "${{ vars.UPDATE_APP_CLIENT_ID != '' }}")
        self.assertEqual(step["env"]["HAS_UPDATE_PRIVATE_KEY"],
                         "${{ secrets.UPDATE_APP_PRIVATE_KEY != '' }}")

    def test_summary_step_has_no_condition(self):
        # No `if:` so the summary always runs, even with missing credentials.
        step = next(s for s in self.job["steps"]
                    if "fork_updater.setup_check" in s.get("run", ""))
        self.assertNotIn("if", step)

    def test_actions_are_pinned_to_monitor_shas(self):
        monitor = (WORKFLOW_PATH.parent / "monitor.yml").read_text(encoding="utf-8")
        for step in self.job["steps"]:
            if "uses" in step:
                self.assertIn(step["uses"], monitor)


if __name__ == "__main__":
    unittest.main()
