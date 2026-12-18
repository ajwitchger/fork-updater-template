import unittest

from fork_updater.config import ConfigError
from fork_updater.owner import resolve_owner

MISSING = "cannot determine owner: pass --owner or set GITHUB_REPOSITORY_OWNER"


class ResolveOwnerTests(unittest.TestCase):
    def test_explicit_wins(self):
        self.assertEqual(
            resolve_owner("Alice", {"GITHUB_REPOSITORY_OWNER": "bob"}), "Alice"
        )

    def test_env_fallback(self):
        self.assertEqual(
            resolve_owner(None, {"GITHUB_REPOSITORY_OWNER": "example-user"}),
            "example-user",
        )

    def test_missing_raises(self):
        with self.assertRaises(ConfigError) as caught:
            resolve_owner(None, {})
        self.assertEqual(str(caught.exception), MISSING)

    def test_invalid_rejected(self):
        for value in ["", "-bad", "a/b", "x" * 40, "has space"]:
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    resolve_owner(value, {})


if __name__ == "__main__":
    unittest.main()
