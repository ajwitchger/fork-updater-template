from contextlib import redirect_stdout
import json
from io import BytesIO, StringIO
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from fork_updater.config import ConfigError, RepoPolicy, load_config
from fork_updater.github import (CompareUnavailable, GitHub, GitHubError,
                                 GitHubNotFound, NoCommonAncestor, RateLimited)
from fork_updater.dashboard import empty_inventory, merge_inventory
from fork_updater.main import inspect, main, run, sync_targets
from fixtures import OWNER
from fork_updater.statuses import NEEDS_REVIEW, REVIEW_STATUSES
from fork_updater.sync import SyncBlocked, SyncHeld


FORK = {
    "full_name": "example-user/example-fork", "fork": True,
    "default_branch": "master", "archived": False, "private": False,
    "owner": {"login": "example-user"},
    "parent": {"full_name": "geerlingguy/example-fork",
               "default_branch": "master"},
}


class FakeAPI:
    def __init__(self, *, limited=False, compare_error=None, repo=None, public=None,
                 private=None, private_limited=False):
        self.calls = []
        self.limited = limited
        self.compare_error = compare_error
        self.repo = repo if repo is not None else FORK
        self.public = public if public is not None else [
            {"full_name": FORK["full_name"], "private": False}
        ]
        self.private = private if private is not None else []
        self.private_limited = private_limited

    def public_forks(self, owner):
        self.calls.append("list")
        yield from self.public
        if self.limited:
            raise RateLimited("rate limit")

    def private_forks(self, owner):
        self.calls.append("private_list")
        yield from self.private
        if self.private_limited:
            raise RateLimited("private rate limit")

    def repository(self, full_name):
        self.calls.append("repository")
        return self.repo

    def compare(self, *args):
        self.calls.append("compare")
        if self.compare_error:
            raise self.compare_error
        return {"status": "behind", "ahead_by": 0, "behind_by": 2}


class MonitorTests(unittest.TestCase):
    def test_screenshot_reproduced_without_sync(self):
        api = FakeAPI()
        result = inspect(FORK["full_name"], RepoPolicy(), api)
        self.assertEqual(result["behind_by"], 2)
        self.assertEqual(result["status"], "behind")
        self.assertEqual(api.calls, ["repository", "compare"])

    def test_allowlisted_but_no_apply_flag_is_dry_run(self):
        api = FakeAPI()
        result = inspect(FORK["full_name"], RepoPolicy("auto-sync"), api)
        self.assertEqual(result["sync"], "dry-run")
        self.assertEqual(api.calls, ["repository", "compare"])

    def test_ignored_repo_never_calls_api(self):
        api = FakeAPI()
        result = inspect(FORK["full_name"], RepoPolicy("ignore"), api)
        self.assertEqual(result["status"], "ignored")
        self.assertEqual(api.calls, [])

    def test_apply_without_app_token_is_blocked(self):
        result = inspect(FORK["full_name"], RepoPolicy("auto-sync"),
                         FakeAPI(), apply_sync=True)
        self.assertEqual(result["status"], "blocked")

    def test_unrelated_fork_is_informational_in_monitor_mode(self):
        api = FakeAPI(compare_error=NoCommonAncestor("no common ancestor"))
        result = inspect(FORK["full_name"], RepoPolicy(), api)
        self.assertEqual(result["status"], "unrelated")
        self.assertEqual(result["upstream"], "geerlingguy/example-fork")
        self.assertEqual(result["fork_branch"], "master")
        self.assertNotIn("ahead_by", result)
        self.assertEqual(api.calls, ["repository", "compare"])

    def test_unrelated_fork_blocks_auto_sync_before_any_write(self):
        api = FakeAPI(compare_error=NoCommonAncestor("no common ancestor"))
        app_api = FakeAPI()
        result = inspect(FORK["full_name"], RepoPolicy("auto-sync"),
                         api, apply_sync=True, app_api=app_api, app_token="fake")
        self.assertEqual(result["status"], "blocked")
        self.assertIn("common ancestor", result["reason"])
        self.assertEqual(app_api.calls, [])

    def test_unrelated_monitor_does_not_fail_daily_run(self):
        api = FakeAPI(compare_error=NoCommonAncestor("no common ancestor"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertIsNone(report["halted"])
        self.assertEqual(report["repositories"][0]["status"], "unrelated")

    def test_report_owner_is_resolved_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            run(config, owner=OWNER, public_api=FakeAPI(), output=output)
            report = json.loads(output.read_text())
        self.assertEqual(report["owner"], "example-user")

    def test_cli_without_owner_exits_2(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories: {}\n")
            for flags in (["--check-config"], []):
                with self.subTest(flags=flags), \
                        patch.dict(os.environ, {}, clear=True), \
                        patch("sys.stderr", new_callable=StringIO) as err:
                    code = main(["--config", str(config), *flags])
                self.assertEqual(code, 2)
                self.assertIn("cannot determine owner", err.getvalue())

    def test_cli_owner_from_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories:\n"
                              "  Example-User/one:\n    policy: ignore\n")
            buffer = StringIO()
            with patch.dict(os.environ, {"GITHUB_REPOSITORY_OWNER": "EXAMPLE-USER"},
                            clear=True), redirect_stdout(buffer):
                code = main(["--config", str(config), "--check-config"])
        self.assertEqual(code, 0)

    def test_compare_404_only_classifies_no_common_ancestor(self):
        def http_error(message):
            body = json.dumps({"message": message}).encode("utf-8")
            return HTTPError("https://api.github.com/compare", 404, "Not Found",
                             {}, BytesIO(body))

        with patch("fork_updater.github.urlopen",
                   side_effect=http_error("No common ancestor between upstream:master and fork:main.")):
            with self.assertRaises(NoCommonAncestor):
                GitHub().compare("upstream/repo", "master", "fork", "main")

        with patch("fork_updater.github.urlopen", side_effect=http_error("Not Found")):
            with self.assertRaises(CompareUnavailable):
                GitHub().compare("upstream/repo", "master", "fork", "main")
            with self.assertRaises(GitHubNotFound):
                GitHub().repository("upstream/repo")

    def test_app_scope_cli_discovers_public_and_explicit_private_only(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n    private: true\n"
                              "  example-user/other-private:\n    policy: monitor\n    private: true\n"
                              "  example-user/not-discovered:\n    policy: auto-sync\n")
            buffer = StringIO()
            with patch("fork_updater.main.GitHub", return_value=api), redirect_stdout(buffer):
                code = main(["--config", str(config), "--list-auto-sync-repositories",
                             "--owner", OWNER])
        self.assertEqual(code, 0)
        self.assertEqual(buffer.getvalue(), "example-fork,secret\n")
        self.assertEqual(api.calls, ["list"])

    def test_sync_preview_discovers_unlisted_public_forks(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"][0]["sync"], "dry-run")
        self.assertEqual(api.calls, ["list", "repository", "compare"])

    def test_public_monitor_override_is_not_selected_for_sync(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/example-fork:\n    policy: monitor\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"], [])
        self.assertEqual(api.calls, ["list"])

    def test_apply_requires_sync_only_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories: {}\n")
            with self.assertRaises(ConfigError):
                run(config, owner=OWNER, apply_sync=True, output=Path(directory) / "report.json")

    def test_sync_refusal_is_reported_blocked(self):
        api = FakeAPI()
        with patch("fork_updater.main.fast_forward",
                   side_effect=SyncBlocked("non-fast-forward")):
            record = inspect(FORK["full_name"], RepoPolicy("auto-sync"),
                             api, app_api=api, app_token="fake", apply_sync=True)
        self.assertEqual(record["status"], "blocked")
        self.assertIn("non-fast-forward", record["reason"])

    def test_held_fork_is_reported_needs_review_not_blocked(self):
        api = FakeAPI()
        with patch("fork_updater.main.fast_forward",
                   side_effect=SyncHeld("fork held for review: workflows changed")):
            record = inspect(FORK["full_name"], RepoPolicy("auto-sync"),
                             api, app_api=api, app_token="fake", apply_sync=True)
        self.assertEqual(record["status"], NEEDS_REVIEW)
        self.assertEqual(record["status"], "needs-review")
        self.assertIn("held", record["reason"])

    def test_inspect_passes_the_fork_workflow_mode_to_sync(self):
        api = FakeAPI()
        for mode in ("review", "allow", "block"):
            with self.subTest(mode=mode), \
                 patch("fork_updater.main.fast_forward", return_value="synced") as push:
                inspect(FORK["full_name"],
                        RepoPolicy("auto-sync", workflow_changes=mode),
                        api, app_api=api, app_token="fake", apply_sync=True)
            self.assertEqual(push.call_args.kwargs["workflow_changes"], mode)

    def test_every_record_carries_the_resolved_workflow_mode(self):
        api = FakeAPI()
        for mode in ("review", "allow", "block"):
            policy = RepoPolicy("auto-sync", workflow_changes=mode)
            outcomes = (
                ("synced", None), ("held", SyncHeld("held")),
                ("blocked", SyncBlocked("refused")), ("error", GitHubError("boom")))
            for label, error in outcomes:
                with self.subTest(mode=mode, outcome=label), \
                     patch("fork_updater.main.fast_forward", return_value="synced",
                           side_effect=error):
                    record = inspect(FORK["full_name"], policy, api, app_api=api,
                                     app_token="fake", apply_sync=True)
                self.assertEqual(record["workflow_changes"], mode)
            ignored = inspect(FORK["full_name"],
                              RepoPolicy("ignore", workflow_changes=mode), api)
            self.assertEqual(ignored["workflow_changes"], mode)

    def test_private_blockers_carry_the_workflow_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text(
                "defaults:\n  policy: monitor\nrepositories:\n"
                "  example-user/secret:\n    policy: auto-sync\n    private: true\n"
                "    workflow_changes: allow\n")
            output = Path(directory) / "report.json"
            for public in (False, True):
                with self.subTest(instance_public=public), redirect_stdout(StringIO()):
                    run(config, owner=OWNER, public_api=FakeAPI(public=[]),
                        only_auto_sync=True, instance_public=public, output=output)
                    report = json.loads(output.read_text())
                self.assertEqual([r["workflow_changes"] for r in report["repositories"]],
                                 ["allow"])

    def test_review_statuses_include_needs_review_and_failures(self):
        self.assertEqual(REVIEW_STATUSES, {"unrelated", "unavailable", "blocked",
                                           "error", "needs-review"})

    def run_two_forks(self, side_effect, *, summary=None):
        api = FakeAPI(public=[{"full_name": "example-user/a", "private": False},
                              {"full_name": "example-user/b", "private": False}])
        buffer = StringIO()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            environment = {"GITHUB_STEP_SUMMARY": str(Path(directory) / "summary.md")}
            with patch.dict(os.environ, environment), \
                 patch("fork_updater.main.fast_forward", side_effect=side_effect) as push, \
                 redirect_stdout(buffer):
                code = run(config, owner=OWNER, public_api=api, app_api=api,
                           app_token="fake", only_auto_sync=True,
                           apply_sync=True, output=output)
            report = json.loads(output.read_text())
            text = Path(environment["GITHUB_STEP_SUMMARY"]).read_text()
        return code, report, buffer.getvalue(), text, push

    def test_held_fork_does_not_stop_other_forks_and_run_exits_zero(self):
        code, report, out, text, push = self.run_two_forks(
            [SyncHeld("fork held for review: workflows changed"), "synced"])
        self.assertEqual(code, 0)
        self.assertEqual(push.call_count, 2)
        self.assertEqual([r["status"] for r in report["repositories"]],
                         ["needs-review", "synced"])
        self.assertEqual(report["review_needed"], 1)
        self.assertIsNone(report["halted"])

    def test_sync_run_prints_held_count_notice_and_apply_summary(self):
        _, _, out, text, _ = self.run_two_forks(
            [SyncHeld("fork held for review: workflows changed"), "synced"])
        self.assertIn("::notice::1 forks held for review", out)
        self.assertIn("needs-review=1", out)
        self.assertIn("**Held for review:** 1 forks change workflows; "
                      "nothing was pushed to them; other forks synced normally.", text)
        self.assertNotIn("no writes were attempted", text)

    def test_apply_summary_does_not_claim_normal_sync_when_another_fork_failed(self):
        _, _, _, text, _ = self.run_two_forks(
            [SyncHeld("fork held for review: workflows changed"),
             SyncBlocked("non-fast-forward")])
        self.assertIn("nothing was pushed to them; see the table for details.", text)
        self.assertNotIn("other forks synced normally", text)

    def test_apply_summary_does_not_count_a_diverged_fork_as_synced(self):
        with patch.object(FakeAPI, "compare", side_effect=[
            {"status": "behind", "ahead_by": 0, "behind_by": 2},
            {"status": "diverged", "ahead_by": 1, "behind_by": 2},
        ]):
            code, report, _, text, push = self.run_two_forks([SyncHeld("held")])
        self.assertEqual(code, 0)
        self.assertEqual(report["review_needed"], 1)
        push.assert_called_once()
        self.assertIn("| example-user/b | diverged |", text)
        self.assertNotIn("other forks synced normally", text)

    def test_real_failures_still_exit_one_next_to_a_held_fork(self):
        code, report, _, _, _ = self.run_two_forks(
            [SyncHeld("fork held for review: workflows changed"),
             SyncBlocked("non-fast-forward")])
        self.assertEqual(code, 1)
        self.assertEqual(report["review_needed"], 2)

    def test_non_apply_summary_says_no_writes_were_attempted(self):
        # Wording for a non-apply sync run that somehow carries held records.
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            summary = Path(directory) / "summary.md"
            held = {"repository": "example-user/example-fork", "status": NEEDS_REVIEW,
                    "reason": "held"}
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), \
                 patch("fork_updater.main.inspect", return_value=held), \
                 redirect_stdout(StringIO()):
                code = run(config, owner=OWNER, public_api=api,
                           only_auto_sync=True, output=output)
            text = summary.read_text()
        self.assertEqual(code, 0)
        self.assertIn("no writes were attempted", text)

    def test_preview_fetch_reports_hold_and_dry_run_without_pushing(self):
        api = FakeAPI()
        for result, expected in ((SyncHeld("fork held for review"), "needs-review"),
                                 ("dry-run", "behind")):
            effect = {"side_effect": result} if isinstance(result, Exception) \
                else {"return_value": result}
            with self.subTest(expected=expected), \
                 patch("fork_updater.main.fast_forward", **effect) as push:
                record = inspect(FORK["full_name"], RepoPolicy("auto-sync"), api,
                                 fetch_only=True)
            self.assertTrue(push.call_args.kwargs["fetch_only"])
            self.assertEqual(record["status"], expected)
            if expected == "behind":
                self.assertEqual(record["sync"], "dry-run")

    def test_preview_fetch_needs_no_app_token_and_apply_unchanged(self):
        api = FakeAPI()
        with patch("fork_updater.main.fast_forward", return_value="dry-run") as push:
            inspect(FORK["full_name"], RepoPolicy("auto-sync"), api, fetch_only=True)
        self.assertEqual(push.call_args.kwargs["token"], "")
        with patch("fork_updater.main.fast_forward", return_value="synced") as push:
            inspect(FORK["full_name"], RepoPolicy("auto-sync"), api,
                    app_api=api, app_token="fake", apply_sync=True)
        self.assertFalse(push.call_args.kwargs.get("fetch_only", False))

    def test_preview_fetch_run_stays_out_of_apply_and_flag_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            for options in ({"only_auto_sync": False},
                            {"only_auto_sync": True, "apply_sync": True}):
                with self.subTest(options=options), self.assertRaises(ConfigError):
                    run(config, owner=OWNER, public_api=FakeAPI(), output=output,
                        fetch_only=True, **options)
            with patch("fork_updater.main.fast_forward",
                       side_effect=SyncHeld("fork held for review")), \
                 redirect_stdout(StringIO()):
                code = run(config, owner=OWNER, public_api=FakeAPI(),
                           only_auto_sync=True, fetch_only=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertFalse(report["apply_sync"])
        self.assertEqual(report["repositories"][0]["status"], "needs-review")

    def test_private_only_list_prints_only_private_targets(self):
        public = {**FORK, "full_name": "example-user/open"}
        api = FakeAPI(public=[{"full_name": public["full_name"], "private": False}])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n"
                              "    private: true\n")
            buffer = StringIO()
            with patch("fork_updater.main.GitHub", return_value=api), \
                 redirect_stdout(buffer):
                code = main(["--config", str(config), "--owner", OWNER,
                             "--list-auto-sync-repositories", "--private-only"])
        self.assertEqual(code, 0)
        self.assertEqual(buffer.getvalue().strip(), "secret")

    def test_discovered_private_fork_uses_config_resolver_and_default_mode(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork, private=[private_fork])
        seen = []

        def record(name, policy, api, **kwargs):
            seen.append((name, policy))
            return {"repository": name, "status": "behind"}

        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\n  workflow_changes: block\n"
                              "repositories: {}\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.inspect", side_effect=record):
                run(config, owner=OWNER, public_api=FakeAPI(public=[]), app_api=app_api,
                    app_token="read-only", output=output)
        self.assertEqual(seen, [("example-user/secret",
                                 RepoPolicy("monitor", private=True,
                                            workflow_changes="block"))])

    def test_private_apply_with_workflow_change_is_held_without_push(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n"
                              "    private: true\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.fast_forward",
                       side_effect=SyncHeld("fork held for review")), \
                 redirect_stdout(StringIO()):
                code = run(config, owner=OWNER, public_api=FakeAPI(public=[]),
                           app_api=app_api, app_token="fake", only_auto_sync=True,
                           apply_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"][0]["status"], "needs-review")

    def test_private_allowlist_requires_app_without_access_attempt(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n    private: true\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertEqual(report["repositories"][0]["status"], "blocked")
        self.assertEqual(api.calls, ["list"])

    def test_sync_only_rate_limit_stops_without_retry(self):
        api = FakeAPI(compare_error=RateLimited("rate limit"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories:\n"
                              "  example-user/example-fork:\n    policy: auto-sync\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertIsNotNone(report["halted"])
        self.assertEqual(len(report["repositories"]), 1)
        self.assertEqual(api.calls, ["list", "repository", "compare"])

    def test_same_sync_blocker_applies_to_public_and_private_targets(self):
        public_api = FakeAPI()
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n    private: true\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.fast_forward",
                       side_effect=SyncBlocked("unsafe workflow update")):
                code = run(config, owner=OWNER, public_api=public_api, app_api=app_api,
                           app_token="fake", only_auto_sync=True,
                           apply_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertEqual([item["status"] for item in report["repositories"]],
                         ["blocked", "blocked"])
        self.assertTrue(all("unsafe workflow" in item["reason"]
                            for item in report["repositories"]))
        self.assertEqual(app_api.calls, ["repository", "compare"])

    def test_configured_private_target_that_is_public_blocks_per_repo(self):
        public_api = FakeAPI()
        app_api = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/example-fork:\n"
                              "    policy: auto-sync\n    private: true\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=public_api, app_api=app_api,
                       app_token="fake", only_auto_sync=True,
                       apply_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertEqual(report["repositories"][0]["status"], "blocked")
        self.assertIn("now public", report["repositories"][0]["reason"])
        self.assertEqual(public_api.calls, ["list"])
        self.assertEqual(app_api.calls, ["repository"])

    def test_fork_that_becomes_private_is_blocked_without_explicit_opt_in(self):
        api = FakeAPI(repo={**FORK, "private": True})
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, app_api=api, app_token="fake",
                       only_auto_sync=True, apply_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertEqual(report["repositories"][0]["status"], "blocked")
        self.assertIn("private: true", report["repositories"][0]["reason"])
        self.assertEqual(api.calls, ["list", "repository"])

    def test_private_listing_item_is_never_automatically_selected(self):
        api = FakeAPI(public=[{"full_name": "example-user/secret", "private": True}])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"], [])
        self.assertEqual(api.calls, ["list"])

    def test_discovery_rate_limit_stops_scope_before_token_creation(self):
        api = FakeAPI(limited=True)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            buffer = StringIO()
            with patch("fork_updater.main.GitHub", return_value=api), redirect_stdout(buffer):
                code = main(["--config", str(config), "--list-auto-sync-repositories",
                             "--owner", OWNER])
        self.assertEqual(code, 1)
        self.assertEqual(buffer.getvalue(), "")
        self.assertEqual(api.calls, ["list"])

    def test_more_than_500_targets_fails_closed(self):
        public = [{"full_name": f"example-user/fork-{i}", "private": False}
                  for i in range(501)]
        api = FakeAPI(public=public)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertIn("500-repository", report["halted"])
        self.assertEqual(report["repositories"], [])
        self.assertEqual(api.calls, ["list"])

    def test_private_fork_auto_discovery_is_monitor_only_without_config(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        public_api = FakeAPI()
        app_api = FakeAPI(repo=private_fork, private=[private_fork])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.fast_forward") as push:
                code = run(config, owner=OWNER, public_api=public_api, app_api=app_api,
                           app_token="read-only", output=output)
                push.assert_not_called()
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertTrue(report["private_discovery"])
        by_name = {item["repository"]: item for item in report["repositories"]}
        self.assertEqual(by_name[FORK["full_name"]]["policy"], "auto-sync")
        self.assertEqual(by_name[private_fork["full_name"]]["policy"], "monitor")
        self.assertEqual(by_name[private_fork["full_name"]]["status"], "behind")
        self.assertNotIn("sync", by_name[private_fork["full_name"]])
        self.assertEqual(app_api.calls, ["private_list", "repository", "compare"])

    def test_discovered_private_fork_respects_explicit_sync_opt_in(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork, private=[private_fork])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n    private: true\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.fast_forward") as push:
                code = run(config, owner=OWNER, public_api=FakeAPI(), app_api=app_api,
                           app_token="read-only", output=output)
                push.assert_not_called()
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        private_record = next(item for item in report["repositories"]
                              if item["repository"] == private_fork["full_name"])
        self.assertEqual(private_record["policy"], "auto-sync")
        self.assertEqual(private_record["sync"], "dry-run")

    def test_discovered_private_fork_ignore_override(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork, private=[private_fork])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/secret:\n    policy: ignore\n    private: true\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=FakeAPI(), app_api=app_api, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        private_record = next(item for item in report["repositories"]
                              if item["repository"] == "example-user/secret")
        self.assertEqual(private_record["status"], "ignored")
        self.assertEqual(app_api.calls, ["private_list"])

    def test_private_repo_with_missing_private_flag_blocks_without_write(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork, private=[private_fork])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories:\n"
                              "  example-user/secret:\n    policy: auto-sync\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.fast_forward") as push:
                code = run(config, owner=OWNER, public_api=FakeAPI(), app_api=app_api,
                           app_token="read-only", output=output)
                push.assert_not_called()
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        private_record = next(item for item in report["repositories"]
                              if item["repository"] == "example-user/secret")
        self.assertEqual(private_record["status"], "blocked")
        self.assertEqual(report["review_needed"], 1)
        self.assertIn("private: true", private_record["reason"])
        self.assertEqual(app_api.calls, ["private_list"])

    def test_private_discovery_rate_limit_stops_and_preserves_partial_report(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork, private=[private_fork],
                          private_limited=True)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=FakeAPI(), app_api=app_api,
                       app_token="read-only", output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertIn("private rate limit", report["halted"])
        self.assertEqual(len(report["repositories"]), 2)
        self.assertEqual(app_api.calls, ["private_list", "repository", "compare"])

    def test_guarded_sync_does_not_auto_discover_private_forks(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        app_api = FakeAPI(repo=private_fork, private=[private_fork])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=FakeAPI(), app_api=app_api,
                       app_token="write-token", only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"], [])
        self.assertFalse(report["private_discovery"])
        self.assertEqual(app_api.calls, [])

    def test_private_discovery_api_filters_and_paginates(self):
        first = [{"full_name": f"example-user/private-{i}", "private": True,
                  "fork": True, "owner": {"login": "example-user"}} for i in range(100)]
        second = [
            {"full_name": "example-user/private-100", "private": True,
             "fork": True, "owner": {"login": "example-user"}},
            {"full_name": "example-user/original", "private": True,
             "fork": False, "owner": {"login": "example-user"}},
            {"full_name": "other/private", "private": True,
             "fork": True, "owner": {"login": "other"}},
            {"full_name": "example-user/public", "private": False,
             "fork": True, "owner": {"login": "example-user"}},
        ]
        api = GitHub("read-only-token")
        with patch.object(api, "get",
                          side_effect=[{"repositories": first},
                                       {"repositories": second}]) as fetch:
            names = [repo["full_name"] for repo in api.private_forks("example-user")]
        self.assertEqual(len(names), 101)
        self.assertEqual(names[-1], "example-user/private-100")
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args_list[0].args[0],
                         "/installation/repositories?per_page=100&page=1")
        self.assertEqual(fetch.call_args_list[1].args[0],
                         "/installation/repositories?per_page=100&page=2")

    def test_private_discovery_requires_app_token_and_valid_response(self):
        with self.assertRaisesRegex(GitHubError, "App token"):
            list(GitHub().private_forks("example-user"))
        api = GitHub("read-only-token")
        with patch.object(api, "get", return_value={"repositories": None}):
            with self.assertRaisesRegex(GitHubError, "unexpected"):
                list(api.private_forks("example-user"))

    def test_readonly_monitor_reports_public_unrelated_without_failing(self):
        api = FakeAPI(compare_error=NoCommonAncestor("no common ancestor"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"][0]["status"], "unrelated")
        self.assertEqual(report["review_needed"], 1)
        self.assertIsNone(report["halted"])

    def test_private_comparison_404_is_unavailable_not_fatal_in_monitor(self):
        private_fork = {**FORK, "full_name": "example-user/secret", "private": True}
        public_api = FakeAPI(public=[])
        app_api = FakeAPI(repo=private_fork, private=[private_fork],
                          compare_error=CompareUnavailable("upstream comparison unavailable"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=public_api, app_api=app_api,
                       app_token="read-only", output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertTrue(report["private_discovery"])
        self.assertEqual(report["repositories"][0]["policy"], "monitor")
        self.assertEqual(report["repositories"][0]["status"], "unavailable")
        self.assertIn("unavailable", report["repositories"][0]["reason"])
        self.assertEqual(report["review_needed"], 1)
        self.assertIsNone(report["halted"])
        self.assertEqual(app_api.calls, ["private_list", "repository", "compare"])

    def test_other_per_repo_errors_warn_without_hiding_them(self):
        api = FakeAPI(repo={**FORK, "fork": False})
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(report["repositories"][0]["status"], "error")
        self.assertEqual(report["review_needed"], 1)
        self.assertIsNone(report["halted"])

    def test_guarded_preview_fails_closed_on_unavailable_comparison(self):
        api = FakeAPI(compare_error=CompareUnavailable("upstream unavailable"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, only_auto_sync=True, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertEqual(report["repositories"][0]["status"], "blocked")
        self.assertIn("unavailable", report["repositories"][0]["reason"])

    def test_guarded_apply_does_not_push_when_comparison_is_unavailable(self):
        api = FakeAPI(compare_error=CompareUnavailable("upstream unavailable"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            with patch("fork_updater.main.fast_forward") as push:
                code = run(config, owner=OWNER, public_api=api, app_api=api, app_token="write-token",
                           only_auto_sync=True, apply_sync=True, output=output)
                push.assert_not_called()
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertEqual(report["repositories"][0]["status"], "blocked")

    def test_monitor_job_summary_prominently_warns_on_per_repo_issues(self):
        api = FakeAPI(compare_error=CompareUnavailable("upstream unavailable"))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            summary = Path(directory) / "summary.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
                code = run(config, owner=OWNER, public_api=api,
                           output=Path(directory) / "report.json")
            content = summary.read_text()
        self.assertEqual(code, 0)
        self.assertIn("Review needed", content)
        self.assertIn("unavailable", content)
        self.assertIn("no writes were attempted", content)

    def test_rate_limit_stops_all_and_writes_partial_report(self):
        api = FakeAPI(limited=True)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            code = run(config, owner=OWNER, public_api=api, output=output)
            report = json.loads(output.read_text())
        self.assertEqual(code, 1)
        self.assertIsNotNone(report["halted"])
        self.assertEqual(len(report["repositories"]), 1)
        self.assertEqual(api.calls, ["list", "repository", "compare"])


def load_config_text(text):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "config.yml"
        path.write_text(text)
        return load_config(path, owner=OWNER)


class PublicInstanceTests(unittest.TestCase):
    CONFIG = ("defaults:\n  policy: monitor\nrepositories:\n"
              "  example-user/example-fork:\n    policy: auto-sync\n"
              "  example-user/secret:\n    policy: auto-sync\n    private: true\n")
    SECRET = {**FORK, "full_name": "example-user/secret", "private": True}

    def run_case(self, directory, **kwargs):
        config = Path(directory) / "config.yml"
        config.write_text(self.CONFIG)
        output = Path(directory) / "report.json"
        code = run(config, owner=OWNER, output=output, **kwargs)
        return code, json.loads(output.read_text())

    def test_public_instance_excludes_private_from_token_scope(self):
        config = load_config_text(self.CONFIG)
        targets = sync_targets(config, FakeAPI(), OWNER, instance_public=True)
        self.assertEqual([name for name, _, _ in targets], ["example-user/example-fork"])
        targets = sync_targets(config, FakeAPI(), OWNER)
        self.assertEqual([name for name, _, _ in targets],
                         ["example-user/example-fork", "example-user/secret"])

    @patch("fork_updater.main.fast_forward", return_value="synced")
    def test_public_apply_retains_scoped_client_for_public_fork_only(self, push):
        app = FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            code, report = self.run_case(
                directory, public_api=FakeAPI(), app_api=app, app_token="t",
                only_auto_sync=True, apply_sync=True, instance_public=True)
        self.assertEqual(code, 1)  # The explicit private target stays blocked.
        self.assertEqual([r["status"] for r in report["repositories"]],
                         ["synced", "blocked"])
        push.assert_called_once_with(FORK, FORK["parent"], token="t", api=app,
                                     workflow_changes="review")
        self.assertEqual(app.calls, [])

    @patch("fork_updater.main.fast_forward")
    def test_private_apply_reports_missing_parent_access(self, push):
        secret = {**self.SECRET, "parent": {**FORK["parent"], "private": True}}
        app = FakeAPI(repo=secret, compare_error=CompareUnavailable("GitHub 404"))
        with tempfile.TemporaryDirectory() as directory:
            code, report = self.run_case(
                directory, public_api=FakeAPI(public=[]), app_api=app,
                app_token="t", only_auto_sync=True, apply_sync=True)
        self.assertEqual(code, 1)
        record, = report["repositories"]
        self.assertEqual(record["status"], "blocked")
        self.assertIn("GitHub 404", record["reason"])
        self.assertIn("private upstream", record["reason"])
        push.assert_not_called()

    def test_public_instance_blocks_private_auto_sync(self):
        app_api = FakeAPI(repo=self.SECRET)
        with tempfile.TemporaryDirectory() as directory:
            code, report = self.run_case(directory, public_api=FakeAPI(), app_api=app_api,
                                         app_token="t", only_auto_sync=True,
                                         instance_public=True)
        self.assertEqual(code, 1)
        self.assertIn({"repository": "example-user/secret", "status": "blocked",
                       "visibility": "private", "workflow_changes": "review",
                       "reason": "instance repo is public"},
                      report["repositories"])
        self.assertEqual(app_api.calls, [])

    def test_public_instance_ignores_app_token_for_discovery(self):
        app_api = FakeAPI(repo=self.SECRET, private=[self.SECRET])
        with tempfile.TemporaryDirectory() as directory:
            code, report = self.run_case(directory, public_api=FakeAPI(), app_api=app_api,
                                         app_token="t", instance_public=True)
        self.assertEqual(code, 0)
        self.assertFalse(report["private_discovery"])
        self.assertEqual(app_api.calls, [])
        secret = next(r for r in report["repositories"]
                      if r["repository"] == "example-user/secret")
        self.assertEqual(secret["status"], "blocked")
        self.assertEqual(secret["reason"], "instance repo is public")

    def test_probe_failure_halts_monitor_and_blocks_private_forks(self):
        app_api = FakeAPI(repo=self.SECRET, private=[self.SECRET])
        with tempfile.TemporaryDirectory() as directory:
            code, report = self.run_case(directory, public_api=FakeAPI(), app_api=app_api,
                                         app_token="t", instance_probe_failed=True)
        self.assertEqual(code, 1)
        self.assertEqual(report["halted"], "could not read instance visibility")
        self.assertFalse(report["private_discovery"])
        self.assertEqual(app_api.calls, [])
        secret = next(r for r in report["repositories"]
                      if r["repository"] == "example-user/secret")
        self.assertEqual(secret["status"], "blocked")
        self.assertEqual(secret["reason"], "could not read instance visibility")

    def test_private_reason_differs_between_public_and_failed_probe(self):
        reasons = {}
        for flag in ("instance_public", "instance_probe_failed"):
            with tempfile.TemporaryDirectory() as directory:
                _, report = self.run_case(directory, public_api=FakeAPI(),
                                          only_auto_sync=True, **{flag: True})
            reasons[flag] = next(r["reason"] for r in report["repositories"]
                                 if r["repository"] == "example-user/secret")
        self.assertEqual(reasons, {"instance_public": "instance repo is public",
                                   "instance_probe_failed": "could not read instance visibility"})

    def test_probe_failure_keeps_sync_report_running_without_private_access(self):
        app_api = FakeAPI(repo=self.SECRET)
        with tempfile.TemporaryDirectory() as directory:
            _, report = self.run_case(directory, public_api=FakeAPI(), app_api=app_api,
                                      app_token="t", only_auto_sync=True,
                                      instance_probe_failed=True)
        self.assertIsNone(report["halted"])
        self.assertEqual(app_api.calls, [])

    def test_probe_failure_keeps_prior_private_inventory(self):
        previous = {"owner": OWNER, "checked_at": "2026-11-01T00:00:00+00:00",
                    "apply_sync": False, "halted": None,
                    "repositories": [{"repository": "example-user/secret",
                                      "visibility": "private", "status": "behind"}]}
        inventory = merge_inventory(empty_inventory(OWNER), previous, kind="monitor",
                                    run_id=1, conclusion="success")
        with tempfile.TemporaryDirectory() as directory:
            _, report = self.run_case(directory, public_api=FakeAPI(),
                                      instance_probe_failed=True)
        report["checked_at"] = "2026-11-02T00:00:00+00:00"
        merged = merge_inventory(inventory, report, kind="monitor",
                                 run_id=2, conclusion="failure")
        self.assertEqual(merged["repositories"], inventory["repositories"])
        self.assertEqual(merged["repositories"][0]["visibility"], "private")
        self.assertEqual(merged["monitor"]["halted"], "could not read instance visibility")

    def test_probe_failure_flag_is_passed_to_run(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text(self.CONFIG)
            with patch("fork_updater.main.run", return_value=0) as fake_run:
                main(["--config", str(config), "--owner", OWNER, "--instance-public",
                      "--instance-probe-failed"])
        self.assertTrue(fake_run.call_args.kwargs["instance_probe_failed"])

    def test_public_instance_private_ignore_stays_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: monitor\nrepositories:\n"
                              "  example-user/secret:\n    policy: ignore\n    private: true\n")
            output = Path(directory) / "report.json"
            run(config, owner=OWNER, output=output, public_api=FakeAPI(public=[]),
                instance_public=True)
            report = json.loads(output.read_text())
        self.assertEqual(report["repositories"],
                         [{"repository": "example-user/secret", "status": "ignored",
                           "visibility": "private", "workflow_changes": "review"}])

    def test_private_instance_unchanged(self):
        app_api = FakeAPI(repo=self.SECRET)
        with tempfile.TemporaryDirectory() as directory:
            code, report = self.run_case(directory, public_api=FakeAPI(), app_api=app_api,
                                         app_token="t", only_auto_sync=True)
        self.assertEqual(code, 0)
        secret = next(r for r in report["repositories"]
                      if r["repository"] == "example-user/secret")
        self.assertEqual(secret["sync"], "dry-run")

    def test_list_flag_honors_instance_public(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text(self.CONFIG)
            buffer = StringIO()
            with patch("fork_updater.main.GitHub", return_value=FakeAPI()), \
                    redirect_stdout(buffer):
                code = main(["--config", str(config), "--list-auto-sync-repositories",
                             "--owner", OWNER, "--instance-public"])
        self.assertEqual(code, 0)
        self.assertEqual(buffer.getvalue(), "example-fork\n")


class InstanceRepoTargetTests(unittest.TestCase):
    """The instance repo may itself be a fork; sync must never target it."""
    INSTANCE = f"{OWNER}/fork-updater"
    PUBLIC = [{"full_name": f"{OWNER}/fork-updater", "private": False},
              {"full_name": f"{OWNER}/other", "private": False}]

    def test_instance_repo_is_never_a_sync_target(self):
        config = load_config_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
        api = FakeAPI(public=self.PUBLIC)
        targets = sync_targets(config, api, OWNER,
                               instance_repository=f"{OWNER}/Fork-Updater")
        names = [name for name, _, _ in targets]
        self.assertNotIn(self.INSTANCE, names)
        self.assertIn(f"{OWNER}/other", names)
        # Without the exclusion the same config does select it.
        names = [name for name, _, _ in sync_targets(config, api, OWNER)]
        self.assertIn(self.INSTANCE, names)

    def test_instance_repo_excluded_from_private_opt_ins(self):
        config = load_config_text(
            "defaults:\n  policy: monitor\nrepositories:\n"
            f"  {self.INSTANCE}:\n    policy: auto-sync\n    private: true\n"
            f"  {OWNER}/secret:\n    policy: auto-sync\n    private: true\n")
        targets = sync_targets(config, FakeAPI(public=[]), OWNER,
                               instance_repository=self.INSTANCE.upper())
        self.assertEqual([name for name, _, _ in targets], [f"{OWNER}/secret"])

    def test_list_auto_sync_repositories_excludes_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            buffer = StringIO()
            with patch("fork_updater.main.GitHub",
                       return_value=FakeAPI(public=self.PUBLIC)), \
                    patch.dict(os.environ, {"GITHUB_REPOSITORY": self.INSTANCE}), \
                    redirect_stdout(buffer):
                code = main(["--config", str(config), "--list-auto-sync-repositories",
                             "--owner", OWNER])
        self.assertEqual(code, 0)
        self.assertEqual(buffer.getvalue(), "other\n")

    def run_print_sync_allow(self, text, *extra, public=None):
        api = FakeAPI(public=public) if public is not None else FakeAPI()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text(text)
            buffer = StringIO()
            with patch("fork_updater.main.GitHub", return_value=api), \
                    redirect_stdout(buffer):
                code = main(["--config", str(config), "--owner", OWNER,
                             "--print-sync-allow", *extra])
        self.assertEqual(code, 0)
        return buffer.getvalue()

    def test_print_sync_allow_default_allow(self):
        out = self.run_print_sync_allow(
            "defaults:\n  policy: auto-sync\n  workflow_changes: allow\n"
            "repositories: {}\n")
        self.assertEqual(out, "true\n")

    def test_print_sync_allow_default_review_is_false(self):
        out = self.run_print_sync_allow(
            "defaults:\n  policy: auto-sync\nrepositories: {}\n")
        self.assertEqual(out, "false\n")

    def test_print_sync_allow_per_fork(self):
        out = self.run_print_sync_allow(
            "defaults:\n  policy: auto-sync\nrepositories:\n"
            f"  {OWNER}/example-fork:\n    policy: auto-sync\n"
            "    workflow_changes: allow\n")
        self.assertEqual(out, "true\n")

    def test_print_sync_allow_ignores_non_target_allow(self):
        out = self.run_print_sync_allow(
            "defaults:\n  policy: monitor\nrepositories:\n"
            f"  {OWNER}/example-fork:\n    policy: monitor\n"
            "    workflow_changes: allow\n")
        self.assertEqual(out, "false\n")

    def test_print_sync_allow_private_target(self):
        text = ("defaults:\n  policy: auto-sync\nrepositories:\n"
                f"  {OWNER}/secret:\n    policy: auto-sync\n    private: true\n"
                "    workflow_changes: allow\n")
        self.assertEqual(self.run_print_sync_allow(text), "true\n")
        self.assertEqual(self.run_print_sync_allow(text, "--instance-public"),
                         "false\n")


if __name__ == "__main__":
    unittest.main()
