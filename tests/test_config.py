import tempfile
import unittest
from pathlib import Path

from fork_updater.config import ConfigError, load_config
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
