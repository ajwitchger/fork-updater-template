"""Only the template publishes releases, and only with Conventional Commit titles."""
import json
import os
import re
import subprocess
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
        self.assertEqual(step["with"], {"target-branch": "main"})

    def test_config_is_one_simple_package(self):
        config = json.loads((ROOT / "release-please-config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["release-type"], "simple")
        self.assertEqual(config["packages"], {".": {}})

    @unittest.skipUnless((ROOT / "version.txt").exists(), "release files belong to the template")
    def test_version_files_agree(self):
        version = (ROOT / "version.txt").read_text(encoding="utf-8").strip()
        self.assertTrue(re.fullmatch(r"\d+\.\d+\.\d+", version))
        manifest = json.loads(
            (ROOT / ".release-please-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest, {".": version})


class PullRequestTitleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load("pr-title.yml")
        cls.job = cls.workflow["jobs"]["check"]
        [cls.step] = cls.job["steps"]

    def check(self, title):
        return subprocess.run(["bash", "-c", self.step["run"]], capture_output=True,
                              env={**os.environ, "PR_TITLE": title}, check=False).returncode

    def test_template_only_without_permissions(self):
        self.assertEqual(self.job["if"], "github.event.repository.is_template == true")
        self.assertEqual(self.workflow["permissions"], {})
        self.assertNotIn("${{", self.step["run"])

    def test_accepts_conventional_titles(self):
        for title in ("feat: add a setting", "fix(sync): correct a status",
                      "feat!: drop a setting", "refactor(api)!: rename",
                      "chore(main): release 1.0.0"):
            with self.subTest(title=title):
                self.assertEqual(self.check(title), 0)

    def test_release_docs_cover_every_accepted_type(self):
        types = re.search(r"\^\(([a-z|]+)\)", self.step["run"]).group(1).split("|")
        section = (ROOT / "docs/HOW-IT-WORKS.md").read_text(
            encoding="utf-8").split("## Releases")[1]
        rows = [line for line in section.splitlines() if line.startswith("| `")]
        for name in types:
            with self.subTest(type=name):
                self.assertEqual(sum(f"`{name}:`" in row for row in rows), 1)

    def test_release_docs_name_the_title_only_setting_and_version_override(self):
        section = (ROOT / "docs/HOW-IT-WORKS.md").read_text(
            encoding="utf-8").split("## Releases")[1]
        self.assertIn("set the default commit message to **Pull request title**", section)
        block = re.search(r"^BEGIN_COMMIT_OVERRIDE\n(.+?)\nEND_COMMIT_OVERRIDE$", section,
                          re.M | re.S).group(1)
        self.assertRegex(block, r"^fix: .+\n\nRelease-As: \d+\.\d+\.\d+$")

    def test_rejects_other_titles(self):
        for title in ("Update from template", "feat add", "feature: x", "feat:",
                      "$(exit 0)", ""):
            with self.subTest(title=title):
                self.assertEqual(self.check(title), 1)


if __name__ == "__main__":
    unittest.main()
