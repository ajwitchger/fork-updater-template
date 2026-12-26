import tempfile
import unittest
from pathlib import Path

from fork_updater.config import ConfigError, RepoPolicy, load_config
from fixtures import OWNER


class ConfigTests(unittest.TestCase):
    def parse(self, source):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yml"
            path.write_text(source, encoding="utf-8")
            return load_config(path, owner=OWNER)

    def test_default_auto_sync_applies_to_unlisted_public_forks(self):
        result = self.parse("defaults:\n  policy: auto-sync\nrepositories: {}\n")
        self.assertEqual(result.for_repo("example-user/new-fork").policy, "auto-sync")
        self.assertFalse(result.for_repo("example-user/new-fork").private)

    def test_monitor_default_can_be_selected_explicitly(self):
        result = self.parse("defaults:\n  policy: monitor\nrepositories: {}\n")
        self.assertEqual(result.for_repo("example-user/new-fork").policy, "monitor")

    def test_public_opt_outs_and_private_opt_in(self):
        result = self.parse(
            "defaults:\n  policy: auto-sync\nrepositories:\n"
            "  example-user/one:\n    policy: monitor\n"
            "  example-user/two:\n    policy: ignore\n"
            "  example-user/private-one:\n    policy: auto-sync\n    private: true\n"
            "  example-user/private-two:\n    policy: monitor\n    private: true\n")
        self.assertEqual(result.for_repo("EXAMPLE-USER/ONE").policy, "monitor")
        self.assertEqual(result.for_repo("example-user/two").policy, "ignore")
        self.assertTrue(result.for_repo("example-user/private-one").private)
        self.assertEqual(result.private_auto_sync_repositories(),
                         ("example-user/private-one",))

    def test_unknown_defaults_key_is_named_in_error(self):
        with self.assertRaises(ConfigError) as caught:
            self.parse("defaults:\n  policy: auto-sync\n  workflow_change: allow\n"
                       "repositories: {}\n")
        message = str(caught.exception)
        self.assertIn("workflow_change", message)
        self.assertIn("policy, workflow_changes", message)
        self.assertNotIn("must be 'monitor'", message)

    def test_missing_default_policy_keeps_policy_message(self):
        with self.assertRaisesRegex(ConfigError, "must be 'monitor' or 'auto-sync'"):
            self.parse("defaults:\n  workflow_changes: allow\nrepositories: {}\n")

    def test_valid_defaults_keys_pass(self):
        result = self.parse("defaults:\n  policy: monitor\n  workflow_changes: block\n"
                            "repositories: {}\n")
        self.assertEqual(result.default_policy, "monitor")

    def test_invalid_or_broad_defaults_rejected(self):
        for source in (
            "defaults:\n  policy: ignore\nrepositories: {}\n",
            "defaults:\n  policy: auto-sync\n  private: true\nrepositories: {}\n",
            "defaults:\n  policy: auto-sync\nrepositories:\n  wrong/repo:\n    policy: monitor\n",
            "defaults:\n  policy: auto-sync\nrepositories:\n  example-user/repo:\n    policy: something\n",
            "defaults:\n  policy: auto-sync\nrepositories:\n  example-user/a:\n    policy: monitor\n    private: maybe\n",
            "defaults:\n  policy: auto-sync\nrepositories:\n  example-user/../malformed:\n    policy: monitor\n",
        ):
            with self.subTest(source=source), self.assertRaises(ConfigError):
                self.parse(source)

    def test_workflow_changes_absent_resolves_to_review(self):
        result = self.parse(
            "defaults:\n  policy: monitor\nrepositories:\n"
            "  example-user/one:\n    policy: ignore\n")
        self.assertEqual(result.default_workflow_changes, "review")
        self.assertEqual(result.for_repo("example-user/one").workflow_changes, "review")
        self.assertEqual(result.for_repo("example-user/other").workflow_changes, "review")

    def test_workflow_changes_default_and_entry_override(self):
        result = self.parse(
            "defaults:\n  policy: monitor\n  workflow_changes: block\nrepositories:\n"
            "  Example-User/one:\n    policy: ignore\n    workflow_changes: allow\n"
            "  example-user/two:\n    policy: monitor\n")
        self.assertEqual(result.for_repo("example-user/ONE").workflow_changes, "allow")
        self.assertEqual(result.for_repo("example-user/two").workflow_changes, "block")
        self.assertEqual(result.for_repo("example-user/new").workflow_changes, "block")
        self.assertEqual(RepoPolicy().workflow_changes, "review")

    def test_invalid_workflow_changes_rejected(self):
        head = "defaults:\n  policy: monitor\n"
        for source in (
            head + "  workflow_changes: maybe\nrepositories: {}\n",
            head + "  workflow_changes: true\nrepositories: {}\n",
            head + "  workflow_changes: [review]\nrepositories: {}\n",
            head + "  workflow_changes:\nrepositories: {}\n",
            head + "  mode: review\nrepositories: {}\n",
            head + "repositories:\n  example-user/a:\n    policy: monitor\n"
                   "    workflow_changes: maybe\n",
            head + "repositories:\n  example-user/a:\n    policy: monitor\n"
                   "    workflow_changes: 1\n",
            head + "repositories:\n  example-user/a:\n    policy: monitor\n"
                   "    workflow_changes: {a: b}\n",
            head + "repositories:\n  example-user/a:\n    policy: monitor\n"
                   "    workflow: allow\n",
            head + "repositories:\n  example-user/a:\n    workflow_changes: allow\n",
            "defaults:\n  workflow_changes: allow\nrepositories: {}\n",
        ):
            with self.subTest(source=source), self.assertRaises(ConfigError):
                self.parse(source)

    def test_discovered_private_policy(self):
        result = self.parse(
            "defaults:\n  policy: auto-sync\n  workflow_changes: allow\nrepositories:\n"
            "  example-user/listed:\n    policy: auto-sync\n    private: true\n"
            "    workflow_changes: block\n")
        unlisted = result.discovered_private_policy("example-user/other")
        self.assertEqual(unlisted, RepoPolicy("monitor", True, "allow"))
        listed = result.discovered_private_policy("Example-User/LISTED")
        self.assertEqual(listed, RepoPolicy("auto-sync", True, "block"))

    def test_owner_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yml"
            path.write_text("defaults:\n  policy: monitor\nrepositories: {}\n",
                            encoding="utf-8")
            with self.assertRaises(TypeError):
                load_config(path)

    def test_owner_case_insensitive(self):
        result = self.parse(
            "defaults:\n  policy: monitor\nrepositories:\n"
            "  Example-User/one:\n    policy: ignore\n")
        self.assertEqual(result.for_repo("example-user/one").policy, "ignore")

    def test_other_owner_rejected(self):
        with self.assertRaises(ConfigError):
            self.parse("defaults:\n  policy: monitor\nrepositories:\n"
                       "  someone-else/one:\n    policy: ignore\n")

    def test_duplicate_key_rejected(self):
        with self.assertRaises(ConfigError):
            self.parse(
                "defaults:\n  policy: auto-sync\nrepositories:\n"
                "  example-user/one:\n    policy: monitor\n"
                "  example-user/one:\n    policy: auto-sync\n")


if __name__ == "__main__":
    unittest.main()
