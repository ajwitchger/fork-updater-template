"""Real local Git remotes exercise the non-force synchronization contract."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fork_updater import sync
from fork_updater.sync import SyncBlocked, SyncHeld, fast_forward


FORK = {"full_name": "example-user/fork", "default_branch": "main"}
PARENT = {"full_name": "original/repo", "default_branch": "master"}


class ActionsAPI:
    def __init__(self, enabled):
        self.enabled = enabled
        self.checks = 0

    def actions_enabled(self, name):
        self.checks += 1
        return self.enabled


class LocalGitSyncTests(unittest.TestCase):
    def git(self, *args, cwd=None):
        command = ["git"]
        if cwd is not None:
            command.extend(["-C", str(cwd)])
        command.extend(str(arg) for arg in args)
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=30, check=False)
        if result.returncode:
            self.fail(f"{command!r} failed: {result.stderr}")
        return result.stdout.strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.upstream = self.root / "upstream.git"
        self.fork = self.root / "fork.git"
        self.work = self.root / "upstream-work"
        self.git("init", "--bare", self.upstream)
        self.git("init", "--bare", self.fork)
        self.git("init", "-b", "master", self.work)
        self.identity(self.work)
        self.commit(self.work, "README.md", "initial\n", "initial")
        self.git("push", self.upstream, "HEAD:refs/heads/master", cwd=self.work)
        self.git("push", self.fork, "HEAD:refs/heads/main", cwd=self.work)

    def identity(self, work):
        self.git("config", "user.email", "test@example.invalid", cwd=work)
        self.git("config", "user.name", "Fork Sync Tests", cwd=work)

    def commit(self, work, relative_path, contents, message):
        path = work / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        self.git("add", "--", relative_path, cwd=work)
        self.git("commit", "-m", message, cwd=work)

    def update_upstream(self, relative_path="change.txt"):
        self.commit(self.work, relative_path, "upstream change\n", "upstream change")
        self.git("push", self.upstream, "HEAD:refs/heads/master", cwd=self.work)

    def fork_worktree(self):
        work = self.root / "fork-work"
        self.git("clone", "--branch", "main", self.fork, work)
        self.identity(work)
        return work

    def fork_sha(self):
        return self.git("--git-dir", self.fork, "rev-parse", "refs/heads/main")

    def upstream_sha(self):
        return self.git("--git-dir", self.upstream, "rev-parse", "refs/heads/master")

    def sync(self, enabled=True, mode="block"):
        urls = {"original/repo": str(self.upstream), "example-user/fork": str(self.fork)}
        api = ActionsAPI(enabled)
        with patch("fork_updater.sync._remote_url", side_effect=urls.__getitem__):
            result = fast_forward(FORK, PARENT, token="test-token", api=api,
                                  workflow_changes=mode)
        return result, api

    def test_fast_forward_updates_only_fork_default_branch(self):
        self.update_upstream()
        result, api = self.sync(enabled=True)
        self.assertEqual(result, "synced")
        self.assertEqual(api.checks, 0)
        self.assertEqual(self.fork_sha(), self.upstream_sha())

    def test_diverged_fork_never_rewrites_history(self):
        work = self.fork_worktree()
        self.commit(work, "fork.txt", "local change\n", "fork change")
        self.git("push", self.fork, "HEAD:refs/heads/main", cwd=work)
        previous = self.fork_sha()
        self.update_upstream()
        with self.assertRaisesRegex(SyncBlocked, "non-fast-forward"):
            self.sync()
        self.assertEqual(self.fork_sha(), previous)

    def test_workflow_change_blocks_only_when_actions_enabled(self):
        self.update_upstream(".github/workflows/ci.yml")
        previous = self.fork_sha()
        with self.assertRaisesRegex(SyncBlocked, "manual review"):
            self.sync(enabled=True)
        self.assertEqual(self.fork_sha(), previous)
        result, api = self.sync(enabled=False)
        self.assertEqual(result, "synced")
        self.assertEqual(api.checks, 1)
        self.assertEqual(self.fork_sha(), self.upstream_sha())

    def test_review_mode_holds_workflow_change_without_pushing(self):
        self.update_upstream(".github/workflows/ci.yml")
        previous = self.fork_sha()
        for enabled in (True, False):
            with self.subTest(actions_enabled=enabled):
                with self.assertRaises(SyncHeld):
                    self.sync(enabled=enabled, mode="review")
                self.assertEqual(self.fork_sha(), previous)

    def test_allow_mode_pushes_workflow_change_without_actions_lookup(self):
        self.update_upstream(".github/workflows/ci.yml")
        for enabled in (True, False):
            with self.subTest(actions_enabled=enabled):
                result, api = self.sync(enabled=enabled, mode="allow")
                self.assertIn(result, ("synced", "current"))
                self.assertEqual(api.checks, 0)
                self.assertEqual(self.fork_sha(), self.upstream_sha())

    def test_review_mode_still_syncs_non_workflow_change(self):
        self.update_upstream()
        result, _ = self.sync(mode="review")
        self.assertEqual(result, "synced")
        self.assertEqual(self.fork_sha(), self.upstream_sha())

    def test_competing_fork_push_rejects_stale_update(self):
        work = self.fork_worktree()
        self.update_upstream()
        original_git = sync._git
        raced = False
        urls = {"original/repo": str(self.upstream), "example-user/fork": str(self.fork)}

        def race(directory, *args, **kwargs):
            nonlocal raced
            if args[0] == "push" and not raced:
                raced = True
                self.commit(work, "fork-race.txt", "concurrent change\n", "race")
                self.git("push", self.fork, "HEAD:refs/heads/main", cwd=work)
            return original_git(directory, *args, **kwargs)

        with patch("fork_updater.sync._remote_url", side_effect=urls.__getitem__), \
             patch("fork_updater.sync._git", side_effect=race):
            with self.assertRaisesRegex(
                    SyncBlocked, r"git push failed \(exit 1\): fork branch moved during sync"):
                fast_forward(FORK, PARENT, token="test-token", api=ActionsAPI(True))
        self.assertTrue(raced)
        self.assertNotEqual(self.fork_sha(), self.upstream_sha())

    def test_server_side_refusal_is_classified_without_leaking_token(self):
        hook = self.fork / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'remote: error: GH006: Protected branch "
                        "update failed' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        self.update_upstream()
        previous = self.fork_sha()
        with self.assertRaises(SyncBlocked) as caught:
            self.sync()
        message = str(caught.exception)
        self.assertIn("protected branch refused the push", message)
        self.assertIn("exit 1", message)
        self.assertNotIn("test-token", message)
        self.assertEqual(self.fork_sha(), previous)


if __name__ == "__main__":
    unittest.main()
