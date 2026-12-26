import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fork_updater import sync
from fork_updater.github import GitHubError
from fork_updater.main import run
from fork_updater.sync import SyncBlocked, SyncHeld, fast_forward


FORK = {"full_name": "example-user/fork", "default_branch": "main"}
PARENT = {"full_name": "original/repo", "default_branch": "master"}


class FakeAPI:
    def __init__(self, enabled):
        self.enabled = enabled
        self.inspected = 0

    def actions_enabled(self, name):
        self.inspected += 1
        return self.enabled


class SyncTests(unittest.TestCase):
    def fake_git(self, files):
        calls = []

        def execute(directory, *args, **kwargs):
            calls.append(args[0])
            if args[0] == "rev-parse":
                return "b" if args[1] == "refs/sync/upstream" else "a"
            if args[0] == "diff":
                return files
            return ""
        return calls, execute

    def test_existing_enabled_actions_without_workflow_changes_can_sync(self):
        calls, execute = self.fake_git("")
        api = FakeAPI(True)
        with patch("fork_updater.sync._git", side_effect=execute):
            result = fast_forward(FORK, PARENT, token="test", api=api)
        self.assertEqual(result, "synced")
        self.assertIn("push", calls)
        self.assertEqual(api.inspected, 0)

    def test_changed_workflows_with_enabled_actions_are_blocked(self):
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")
        with patch("fork_updater.sync._git", side_effect=execute):
            with self.assertRaisesRegex(SyncBlocked, "manual review"):
                fast_forward(FORK, PARENT, token="test", api=FakeAPI(True),
                             workflow_changes="block")
        self.assertNotIn("push", calls)

    def test_review_mode_holds_fork_before_any_push(self):
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")
        api = FakeAPI(False)
        with patch("fork_updater.sync._git", side_effect=execute):
            with self.assertRaises(SyncHeld) as caught:
                fast_forward(FORK, PARENT, token="test", api=api,
                             workflow_changes="review")
        self.assertNotIn("push", calls)
        self.assertEqual(api.inspected, 0)
        self.assertIn("workflow_changes is review", str(caught.exception))
        self.assertNotIsInstance(caught.exception, SyncBlocked)

    def test_review_is_the_default_mode(self):
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")
        with patch("fork_updater.sync._git", side_effect=execute):
            with self.assertRaises(SyncHeld):
                fast_forward(FORK, PARENT, token="test", api=FakeAPI(False))
        self.assertNotIn("push", calls)

    def test_review_mode_without_workflow_changes_still_syncs(self):
        calls, execute = self.fake_git("")
        with patch("fork_updater.sync._git", side_effect=execute):
            result = fast_forward(FORK, PARENT, token="test", api=FakeAPI(True),
                                  workflow_changes="review")
        self.assertEqual(result, "synced")
        self.assertIn("push", calls)

    def test_disabled_actions_allow_workflow_file_update(self):
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")
        with patch("fork_updater.sync._git", side_effect=execute):
            self.assertEqual(fast_forward(FORK, PARENT, token="test", api=FakeAPI(False),
                                          workflow_changes="block"), "synced")
        self.assertIn("push", calls)

    def test_allow_mode_pushes_workflow_change_without_actions_lookup(self):
        for state in (True, False, None):
            with self.subTest(actions=state):
                calls, execute = self.fake_git(".github/workflows/ci.yml\0")
                api = FakeAPI(bool(state))
                if state is None:
                    api.actions_enabled = lambda _: (_ for _ in ()).throw(GitHubError("denied"))
                with patch("fork_updater.sync._git", side_effect=execute):
                    result = fast_forward(FORK, PARENT, token="test", api=api,
                                          workflow_changes="allow")
                self.assertEqual(result, "synced")
                self.assertIn("push", calls)
                self.assertEqual(api.inspected, 0)

    def test_allow_mode_refused_push_reports_workflows_write_hint(self):
        stderr = (" ! [remote rejected] abc -> main (refusing to allow a GitHub App to "
                  "create or update workflow `.github/workflows/ci.yml` without "
                  "`workflows` permission)")
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")

        def refuse_push(directory, *args, **kwargs):
            if args[0] == "push":
                raise SyncBlocked(sync._failure_message("push", 1, stderr, "test"))
            return execute(directory, *args, **kwargs)

        with patch("fork_updater.sync._git", side_effect=refuse_push):
            with self.assertRaises(SyncBlocked) as caught:
                fast_forward(FORK, PARENT, token="test", api=FakeAPI(True),
                             workflow_changes="allow")
        self.assertIn("App lacks Workflows: write", str(caught.exception))

    def test_private_upstream_fetch_is_authenticated(self):
        calls = []

        def execute(directory, *args, **kwargs):
            calls.append((args, kwargs))
            if args[0] == "rev-parse":
                return "b" if args[1] == "refs/sync/upstream" else "a"
            return ""

        with patch("fork_updater.sync._git", side_effect=execute):
            fast_forward(FORK, {**PARENT, "private": True},
                         token="test", api=FakeAPI(False))
        upstream_fetch = next((args, kwargs) for args, kwargs in calls
                              if args[0] == "fetch" and "master" in args[-1])
        self.assertTrue(upstream_fetch[1]["authenticated"])

    def test_unverifiable_actions_are_blocked(self):
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")
        api = FakeAPI(True)
        api.actions_enabled = lambda _: (_ for _ in ()).throw(GitHubError("denied"))
        with patch("fork_updater.sync._git", side_effect=execute):
            with self.assertRaisesRegex(SyncBlocked, "cannot verify"):
                fast_forward(FORK, PARENT, token="test", api=api,
                             workflow_changes="block")
        self.assertNotIn("push", calls)

    def test_fetch_only_holds_exactly_what_a_real_run_holds_and_never_pushes(self):
        cases = (
            (".github/workflows/ci.yml\0", "review", SyncHeld),
            ("", "review", "dry-run"),
            (".github/workflows/ci.yml\0", "allow", "dry-run"),
            (".github/workflows/ci.yml\0", "block", "dry-run"),
        )
        for files, mode, expected in cases:
            with self.subTest(files=bool(files), mode=mode):
                calls, execute = self.fake_git(files)
                api = FakeAPI(True)
                with patch("fork_updater.sync._git", side_effect=execute):
                    if expected is SyncHeld:
                        with self.assertRaises(SyncHeld):
                            fast_forward(FORK, PARENT, token="", api=api,
                                         workflow_changes=mode, fetch_only=True)
                    else:
                        self.assertEqual(
                            fast_forward(FORK, PARENT, token="", api=api,
                                         workflow_changes=mode, fetch_only=True),
                            expected)
                self.assertNotIn("push", calls)
                self.assertEqual(api.inspected, 0)

    def test_fetch_only_authenticates_only_private_repositories(self):
        for private in (False, True):
            calls = []

            def execute(directory, *args, **kwargs):
                calls.append((args, kwargs))
                if args[0] == "rev-parse":
                    return "b" if args[1] == "refs/sync/upstream" else "a"
                return ""

            with self.subTest(private=private), \
                 patch("fork_updater.sync._git", side_effect=execute):
                fast_forward({**FORK, "private": private}, PARENT, token="",
                             api=FakeAPI(False), fetch_only=True)
            fork_fetch = next(kwargs for args, kwargs in calls
                              if args[0] == "fetch" and "main" in args[-1])
            self.assertEqual(fork_fetch["authenticated"], private)
            self.assertNotIn("push", [args[0] for args, _ in calls])


# Fixture stderr only; the token is built here, never a real credential.
FAKE_TOKEN = "ghs_" + "A1b2C3d4E5f6G7h8I9"


def fake_run(stderr, code=1):
    def execute(command, **kwargs):
        return subprocess.CompletedProcess(command, code, stdout="", stderr=stderr)
    return execute


class ClassificationTests(unittest.TestCase):
    CASES = (
        ("remote: error: GH006: Protected branch update failed for refs/heads/main.\n"
         "To https://github.com/example-user/fork.git\n"
         " ! [remote rejected] abc -> main (protected branch hook declined)",
         "protected branch refused", "branch protection"),
        (" ! [rejected]        abc -> main (fetch first)\n"
         "error: failed to push some refs",
         "fork branch moved during sync", "never force-pushes"),
        (" ! [rejected]        abc -> main (non-fast-forward)",
         "fork branch moved during sync", "never force-pushes"),
        (" ! [remote rejected] abc -> main (refusing to allow a GitHub App to create "
         "or update workflow `.github/workflows/ci.yml` without `workflows` permission)",
         "workflow update refused", "App lacks Workflows: write"),
        ("remote: Invalid username or password.\n"
         "fatal: Authentication failed for 'https://github.com/example-user/fork.git/'",
         "authentication failed", "Contents: write"),
        ("fatal: unable to access 'https://github.com/o/r.git/': "
         "The requested URL returned error: 403",
         "authentication failed", "Contents: write"),
        ("remote: Repository not found.\n"
         "fatal: repository 'https://github.com/o/r.git/' not found",
         "repository not found", "App is installed"),
    )

    def blocked(self, stderr, token=FAKE_TOKEN, command="push", code=1):
        with patch("fork_updater.sync.subprocess.run", side_effect=fake_run(stderr, code)):
            with self.assertRaises(SyncBlocked) as caught:
                sync._git("unused", command, "x", authenticated=True, token=token)
        return str(caught.exception)

    def test_each_known_error_has_reason_and_hint(self):
        for stderr, reason, hint in self.CASES:
            with self.subTest(reason=reason, hint=hint):
                message = self.blocked(stderr)
                self.assertIn("git push failed (exit 1)", message)
                self.assertIn(reason, message)
                self.assertIn(hint, message)

    def test_workflow_refusal_hint_names_the_fix(self):
        message = self.blocked(self.CASES[3][0])
        self.assertIn("needed for allow and for block on forks with Actions disabled", message)
        self.assertIn("otherwise set workflow_changes to review)", message)
        self.assertNotIn("review or block", message)

    def test_unrecognized_error_falls_back_to_redacted_excerpt(self):
        stderr = "\n".join(f"odd failure line {n}" for n in range(6))
        message = self.blocked(stderr, code=7)
        self.assertTrue(message.startswith("git push failed (exit 7): odd failure line 0"))
        self.assertIn("odd failure line 2", message)
        self.assertNotIn("odd failure line 3", message)
        self.assertIn("sync this fork manually", message)

    def test_empty_stderr_still_has_reason(self):
        message = self.blocked("", code=3)
        self.assertTrue(message.startswith("git push failed (exit 3)"))

    def test_token_is_redacted_everywhere_in_message(self):
        stderr = (f"fatal: unable to access 'https://x-access-token:{FAKE_TOKEN}"
                  f"@github.com/o/r.git/'\nodd {FAKE_TOKEN}\nghs_OtherShapedSecret99")
        message = self.blocked(stderr)
        self.assertNotIn(FAKE_TOKEN, message)
        self.assertNotIn("OtherShapedSecret", message)
        self.assertNotIn("x-access-token", message)

    def test_exact_non_shaped_token_is_redacted(self):
        message = self.blocked("odd failure with plain-secret-value inside",
                               token="plain-secret-value")
        self.assertNotIn("plain-secret-value", message)

    def test_long_stderr_cannot_leave_partial_token_after_truncation(self):
        for pad in range(130):
            message = self.blocked("x" * pad + FAKE_TOKEN + " tail")
            for size in range(4, len(FAKE_TOKEN) + 1):
                self.assertNotIn(FAKE_TOKEN[:size], message[:250])

    def test_stderr_is_decoded_leniently(self):
        captured = {}

        def execute(command, **kwargs):
            captured.update(kwargs)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")
        with patch("fork_updater.sync.subprocess.run", side_effect=execute):
            with self.assertRaises(SyncBlocked):
                sync._git("unused", "fetch", "x")
        self.assertEqual(captured["errors"], "replace")

    def test_invalid_utf8_from_real_git_does_not_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            bad = os.fsdecode(b"no-such-\xff-ref")
            with self.assertRaises(SyncBlocked):
                sync._git(directory, "rev-parse", "--verify", bad)

    def test_ancestor_exit_one_is_non_fast_forward_other_is_unverifiable(self):
        def build(code):
            def execute(directory, *args, **kwargs):
                if args[0] == "rev-parse":
                    return "b" if args[1] == "refs/sync/upstream" else "a"
                if args[0] == "merge-base":
                    raise SyncBlocked("x", exit_code=code)
                return ""
            return execute
        with patch("fork_updater.sync._git", side_effect=build(1)):
            with self.assertRaisesRegex(SyncBlocked, "non-fast-forward"):
                fast_forward(FORK, PARENT, token="test", api=FakeAPI(True))
        for code in (128, None):
            with patch("fork_updater.sync._git", side_effect=build(code)):
                with self.assertRaisesRegex(SyncBlocked, "could not verify history"):
                    fast_forward(FORK, PARENT, token="test", api=FakeAPI(True))

    def test_token_absent_from_report_and_step_summary(self):
        fork = {"full_name": "example-user/fork", "fork": True, "default_branch": "main",
                "archived": False, "private": False, "owner": {"login": "example-user"},
                "parent": {"full_name": "original/repo", "default_branch": "master"}}

        class API:
            def public_forks(self, owner):
                yield {"full_name": fork["full_name"], "private": False}

            def repository(self, name):
                return fork

            def compare(self, *args):
                return {"status": "behind", "ahead_by": 0, "behind_by": 1}

        stderr = f"remote: bad {FAKE_TOKEN}\nfatal: {'z' * 400}{FAKE_TOKEN}"
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text("defaults:\n  policy: auto-sync\nrepositories: {}\n")
            output = Path(directory) / "report.json"
            summary = Path(directory) / "summary.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), \
                 patch("fork_updater.sync.subprocess.run", side_effect=fake_run(stderr)):
                run(config, owner="example-user", only_auto_sync=True, apply_sync=True,
                    output=output, public_api=API(), app_api=API(), app_token=FAKE_TOKEN)
            report = output.read_text()
            written = summary.read_text()
        self.assertEqual(json.loads(report)["repositories"][0]["status"], "blocked")
        for text in (report, written):
            self.assertNotIn(FAKE_TOKEN[:6], text)


class CredentialHelperTests(unittest.TestCase):
    def helper_output(self, request):
        captured = {}

        def execute(command, **kwargs):
            captured["command"] = command
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        with patch("fork_updater.sync.subprocess.run", side_effect=execute):
            sync._git("unused", "fetch", "x", authenticated=True, token=FAKE_TOKEN)
        setting = next(a for a in captured["command"] if a.startswith("credential.helper="))
        script = setting.split("=", 1)[1][1:] + " get"
        env = {**os.environ, "FORK_UPDATER_APP_TOKEN": FAKE_TOKEN}
        return subprocess.run(["sh", "-c", script], input=request, env=env, text=True,
                              capture_output=True, check=True).stdout

    def test_helper_answers_only_github_host(self):
        out = self.helper_output("protocol=https\nhost=github.com\n\n")
        self.assertIn("username=x-access-token", out)
        self.assertIn(f"password={FAKE_TOKEN}", out)
        self.assertEqual(self.helper_output("protocol=https\nhost=gitlab.com\n\n"), "")

    def test_helper_command_checks_host(self):
        self.assertIn("host=github.com", sync._CREDENTIAL_HELPER)


if __name__ == "__main__":
    unittest.main()
