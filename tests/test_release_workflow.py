"""Only the template publishes releases."""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return yaml.load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"),
                     Loader=yaml.BaseLoader)


class ReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load("release-please.yml")
        cls.job = cls.workflow["jobs"]["release"]

    def test_runs_on_main_pushes_in_the_template_only(self):
        self.assertEqual(self.workflow["on"], {"push": {"branches": ["main"]}})
        self.assertEqual(self.job["if"], "github.ref == 'refs/heads/main' && "
                                         "github.event.repository.is_template == true")

    def test_write_permissions_stay_in_the_guarded_job(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertEqual(self.job["permissions"], {
            "contents": "write", "issues": "write", "pull-requests": "write"})

    def test_action_is_pinned_and_gets_no_app_credentials(self):
        [step] = self.job["steps"]
        self.assertRegex(step["uses"],
                         r"^googleapis/release-please-action@[0-9a-f]{40}$")
        self.assertEqual(step["with"], {
            "release-type": "simple", "target-branch": "main"})

    @unittest.skipUnless((ROOT / "version.txt").exists(), "version.txt belongs to the template")
    def test_version_file_is_semantic(self):
        # Release Please updates this file but never creates it.
        version = (ROOT / "version.txt").read_text(encoding="utf-8").strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")

    def test_docs_name_the_title_only_setting_and_version_override(self):
        section = (ROOT / "docs/HOW-IT-WORKS.md").read_text(
            encoding="utf-8").split("## Releases")[1]
        self.assertIn("set the default commit message to **Pull request title**", section)
        block = re.search(r"^BEGIN_COMMIT_OVERRIDE\n(.+?)\nEND_COMMIT_OVERRIDE$", section,
                          re.M | re.S).group(1)
        self.assertRegex(block, r"^fix: .+\n\nRelease-As: \d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
