import unittest
from unittest.mock import patch

from fork_updater.github import GitHubError
from fork_updater.sync import SyncBlocked, fast_forward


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
                fast_forward(FORK, PARENT, token="test", api=FakeAPI(True))
        self.assertNotIn("push", calls)

    def test_disabled_actions_allow_workflow_file_update(self):
        calls, execute = self.fake_git(".github/workflows/ci.yml\0")
        with patch("fork_updater.sync._git", side_effect=execute):
            self.assertEqual(fast_forward(FORK, PARENT, token="test", api=FakeAPI(False)),
                             "synced")
        self.assertIn("push", calls)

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
                fast_forward(FORK, PARENT, token="test", api=api)
        self.assertNotIn("push", calls)


if __name__ == "__main__":
    unittest.main()
