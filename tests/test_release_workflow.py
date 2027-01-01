"""Only the template publishes releases."""
import json
import os
import re
import shutil
import subprocess
import tempfile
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

    def test_actions_are_pinned_and_get_no_app_credentials(self):
        propose, merge, publish, confirm = self.job["steps"]
        self.assertRegex(propose["uses"],
                         r"^googleapis/release-please-action@[0-9a-f]{40}$")
        self.assertEqual(publish["uses"], propose["uses"])
        self.assertEqual(propose["with"], {
            "release-type": "simple", "target-branch": "main"})
        self.assertEqual(publish["with"], {
            **propose["with"], "skip-github-pull-request": "true"})
        self.assertEqual(merge["env"]["GH_TOKEN"], "${{ github.token }}")
        self.assertEqual(publish["if"], "steps.merge.outputs.merged == 'true'")
        self.assertIn("steps.publish.outputs.releases_created != 'true'", confirm["if"])

    def merge(self, pulls, merge_exit=0):
        """Run the merge step with a fake gh; return exit code, merge calls and outputs."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "pulls.json").write_text(json.dumps(pulls), encoding="utf-8")
            (tmp / "output").touch()
            (tmp / "calls").touch()
            gh = tmp / "gh"
            gh.write_text(
                '#!/usr/bin/env bash\n'
                'if [[ "$2" == list ]]; then exec jq -r "${@: -1}" "$TMP_DIR/pulls.json"; fi\n'
                'echo "$*" >> "$TMP_DIR/calls"\n'
                f'exit {merge_exit}\n', encoding="utf-8")
            gh.chmod(0o755)
            done = subprocess.run(
                ["bash", "-c", self.job["steps"][1]["run"]], capture_output=True, check=False,
                env={**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
                     "TMP_DIR": str(tmp), "GITHUB_OUTPUT": str(tmp / "output")})
            return (done.returncode, (tmp / "calls").read_text(encoding="utf-8"),
                    (tmp / "output").read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("jq"), "needs jq")
    def test_merges_only_this_repositorys_release_pull_request(self):
        ours = {"number": 9, "headRefOid": "abc", "isCrossRepository": False}
        fork = {"number": 8, "headRefOid": "bad", "isCrossRepository": True}
        merged = (0, "pr merge 9 --squash --match-head-commit abc\n", "merged=true\n")
        self.assertEqual(self.merge([ours]), merged)
        self.assertEqual(self.merge([fork, ours]), merged)
        self.assertEqual(self.merge([fork]), (0, "", ""))
        self.assertEqual(self.merge([]), (0, "", ""))

    @unittest.skipUnless(shutil.which("jq"), "needs jq")
    def test_failed_merge_publishes_nothing(self):
        ours = {"number": 9, "headRefOid": "abc", "isCrossRepository": False}
        code, _, output = self.merge([ours], merge_exit=1)
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")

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
