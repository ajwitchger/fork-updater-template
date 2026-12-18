import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fork_updater import setup_check
from fork_updater.github import GitHubError
from fork_updater.setup_check import Check, evaluate, render_summary
from fixtures import OWNER

REPO = f"{OWNER}/fork-updater"
NAMES = [
    "App client ID variable",
    "App private key secret",
    "App token (read)",
    "App permissions",
    "Update permissions",
    "Repository visibility",
    "Issues enabled",
    "Forks discovered",
]


class FakeAPI:
    def __init__(self, *, private=False, has_issues=True, public=2,
                 private_forks=1, error=None, forbid_private=False):
        self.repo = {"full_name": REPO, "private": private,
                     "has_issues": has_issues}
        self.public = [{"full_name": f"{OWNER}/p{i}"} for i in range(public)]
        self.private = [{"full_name": f"{OWNER}/q{i}"}
                        for i in range(private_forks)]
        self.error = error
        self.forbid_private = forbid_private
        self.calls = []

    def repository(self, full_name):
        self.calls.append("repository")
        if self.error:
            raise self.error
        return self.repo

    def public_forks(self, owner):
        self.calls.append("public_forks")
        if self.error:
            raise self.error
        yield from self.public

    def private_forks(self, owner):
        self.calls.append("private_forks")
        if self.forbid_private:
            raise AssertionError("private_forks must not be called")
        yield from self.private


def run_evaluate(**overrides):
    args = dict(owner=OWNER, repository=REPO, has_client_id=True,
                has_private_key=True, read_token="token", probe_ok=True,
                update_probe_ok=True,
                public_api=FakeAPI(private=True), app_api=FakeAPI(private=True))
    args.update(overrides)
    return evaluate(**args)


class EvaluateTests(unittest.TestCase):
    def test_all_pass_private_repo(self):
        checks = run_evaluate()
        self.assertEqual([c.name for c in checks], NAMES)
        self.assertEqual([c.state for c in checks], ["pass"] * 8)
        self.assertEqual(checks[7].detail, "2 public, 1 private")

    def test_missing_key_fails_dependent_checks(self):
        checks = run_evaluate(has_private_key=False, read_token="",
                              probe_ok=False, update_probe_ok=False,
                              app_api=None)
        states = {c.name: c.state for c in checks}
        self.assertEqual(states["App private key secret"], "fail")
        self.assertEqual(states["App token (read)"], "fail")
        self.assertEqual(states["App permissions"], "fail")
        self.assertIn("skipped: missing credentials", checks[2].detail)
        self.assertIn("skipped: missing credentials", checks[3].detail)
        for check in checks[1:4]:
            self.assertTrue(check.fix)
        self.assertEqual(checks[7].state, "pass")
        self.assertEqual(checks[7].detail, "2 public")

    def test_public_repo_warns_and_hides_private_count(self):
        app = FakeAPI(forbid_private=True)
        checks = run_evaluate(public_api=FakeAPI(private=False), app_api=app)
        self.assertEqual(checks[5].state, "warn")
        self.assertEqual(checks[5].detail,
                         "public: private forks will not be monitored")
        self.assertEqual(checks[7].detail, "2 public")
        self.assertNotIn("private_forks", app.calls)

    def test_probe_failure_names_permissions(self):
        checks = run_evaluate(probe_ok=False)
        self.assertEqual(checks[3].state, "fail")
        self.assertIn("Contents", checks[3].fix)
        self.assertIn("Administration", checks[3].fix)

    def test_update_probe_failure_asks_to_accept_new_permissions(self):
        checks = run_evaluate(update_probe_ok=False)
        check = checks[4]
        self.assertEqual(check.name, "Update permissions")
        self.assertEqual(check.state, "fail")
        self.assertEqual(
            check.detail, "the App cannot get Workflows and Pull requests "
            "permissions on this repository")
        self.assertIn("Workflows: read & write", check.fix)
        self.assertIn("Pull requests: read & write", check.fix)
        self.assertIn("accept the new permissions", check.fix)

    def test_update_probe_success_passes(self):
        check = run_evaluate()[4]
        self.assertEqual(check.state, "pass")
        self.assertEqual(check.detail,
                         "the update workflow can open pull requests")

    def test_partial_update_app_fails(self):
        check = run_evaluate(update_app="partial")[4]
        self.assertEqual(check.state, "fail")
        self.assertEqual(
            check.detail, "only one of UPDATE_APP_CLIENT_ID and "
            "UPDATE_APP_PRIVATE_KEY is set")
        self.assertIn("Set both the UPDATE_APP_CLIENT_ID variable and the "
                      "UPDATE_APP_PRIVATE_KEY secret", check.fix)
        self.assertIn("or remove both to use the main App.", check.fix)

    def test_update_app_both_passes_with_separate_app_note(self):
        check = run_evaluate(update_app="both")[4]
        self.assertEqual(check.state, "pass")
        self.assertEqual(
            check.detail, "the update workflow can open pull requests "
            "(using the separate update App)")

    def test_missing_main_credentials_skips_update_check(self):
        checks = run_evaluate(has_client_id=False, read_token="",
                              probe_ok=False, update_probe_ok=False,
                              app_api=None)
        self.assertEqual(checks[4].state, "fail")
        self.assertIn("skipped: missing credentials", checks[4].detail)
        self.assertTrue(checks[4].fix)

    def test_separate_update_app_does_not_need_main_credentials(self):
        checks = run_evaluate(has_client_id=False, read_token="",
                              probe_ok=False, update_app="both",
                              app_api=None)
        self.assertEqual(checks[4].state, "pass")

    def test_issues_disabled_warns(self):
        checks = run_evaluate(public_api=FakeAPI(private=True, has_issues=False))
        self.assertEqual(checks[6].state, "warn")
        self.assertTrue(checks[6].fix)
        self.assertIn("The control panel needs them.", checks[6].fix)

    def test_api_error_does_not_crash(self):
        api = FakeAPI(error=GitHubError("boom"))
        checks = run_evaluate(public_api=api, app_api=None)
        self.assertEqual(len(checks), 8)
        self.assertEqual(checks[5].state, "fail")
        self.assertIn("boom", checks[5].detail)
        self.assertEqual(checks[7].state, "fail")

    def test_private_listing_error_is_reported(self):
        class Broken(FakeAPI):
            def private_forks(self, owner):
                raise GitHubError("no installation")
                yield
        checks = run_evaluate(app_api=Broken(private=True))
        self.assertEqual(checks[7].state, "fail")
        self.assertIn("no installation", checks[7].detail)


class SummaryTests(unittest.TestCase):
    def test_summary_marks(self):
        text = render_summary([
            Check("One", "pass", "fine"),
            Check("Two", "warn", "hmm", "do this"),
            Check("Three", "fail", "bad", "fix that"),
        ])
        lines = text.splitlines()
        marked = [l for l in lines if l.lstrip("- ").startswith(("✅", "⚠️", "❌"))]
        self.assertEqual(len(marked), 3)
        self.assertIn("✅", marked[0])
        self.assertIn("⚠️", marked[1])
        self.assertIn("❌", marked[2])
        self.assertIn("do this", text)
        self.assertIn("fix that", text)
        self.assertLess(text.index("One"), text.index("Two"))
        self.assertLess(text.index("Two"), text.index("Three"))

    def test_pass_has_no_fix_text(self):
        text = render_summary([Check("One", "pass", "fine", "ignored fix")])
        self.assertNotIn("ignored fix", text)

    def test_summary_links_panel(self):
        checks = [Check("One", "pass", "fine")]
        text = render_summary(checks, repository=REPO)
        self.assertTrue(text.endswith(
            f"\n\nFork control panel: https://github.com/{REPO}/issues"
            "?q=is%3Aissue+is%3Aopen+label%3Afork-control-panel\n"))
        self.assertNotIn("Fork control panel", render_summary(checks))


class MainTests(unittest.TestCase):
    def run_main(self, env, api):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            env = {"GITHUB_STEP_SUMMARY": str(summary), "GITHUB_REPOSITORY": REPO,
                   "GITHUB_REPOSITORY_OWNER": OWNER, **env}
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(setup_check, "GitHub", lambda token="": api), \
                    redirect_stdout(StringIO()) as out:
                code = setup_check.main([])
            return code, out.getvalue(), summary.read_text(encoding="utf-8")

    GOOD = {"HAS_CLIENT_ID": "true", "HAS_PRIVATE_KEY": "true",
            "GH_APP_TOKEN": "t", "PROBE_OK": "success", "GITHUB_TOKEN": "g",
            "UPDATE_PROBE_OK": "success"}

    def test_main_exit_code(self):
        code, out, summary = self.run_main(
            {**self.GOOD, "PROBE_OK": "failure"}, FakeAPI(private=True))
        self.assertEqual(code, 1)
        self.assertIn("❌", summary)
        self.assertEqual(out.strip(), summary.strip())
        code, _, summary = self.run_main(self.GOOD, FakeAPI(private=False,
                                                            forbid_private=True))
        self.assertEqual(code, 0)
        self.assertIn("⚠️", summary)
        self.assertNotIn("❌", summary)

    def test_main_reads_update_env(self):
        code, _, summary = self.run_main(
            {**self.GOOD, "UPDATE_APP": "none"}, FakeAPI(private=True))
        self.assertEqual(code, 0)
        self.assertIn("✅ **Update permissions**", summary)
        code, _, summary = self.run_main(
            {**self.GOOD, "UPDATE_PROBE_OK": "failure"}, FakeAPI(private=True))
        self.assertEqual(code, 1)
        self.assertIn("❌ **Update permissions**", summary)
        code, _, summary = self.run_main(
            {**self.GOOD, "UPDATE_APP": "both"},
            FakeAPI(private=True))
        self.assertIn("separate update App", summary)

    def test_missing_key_still_writes_summary(self):
        code, _, summary = self.run_main(
            {"HAS_CLIENT_ID": "true", "HAS_PRIVATE_KEY": "false",
             "PROBE_OK": "skipped", "GITHUB_TOKEN": "g"}, FakeAPI(private=True))
        self.assertEqual(code, 1)
        self.assertIn("skipped: missing credentials", summary)

    def test_missing_owner_exits_2(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(setup_check.main([]), 2)
        self.assertIn("cannot determine owner", err.getvalue())


if __name__ == "__main__":
    unittest.main()
