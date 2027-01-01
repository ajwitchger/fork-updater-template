"""Only the template publishes releases."""
import json
import os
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

    def test_runs_in_the_template_on_main_pushes_or_by_its_owner(self):
        triggers = self.workflow["on"]
        self.assertEqual(set(triggers), {"push", "workflow_dispatch"})
        self.assertEqual(triggers["push"], {"branches": ["main"]})
        self.assertEqual(triggers["workflow_dispatch"]["inputs"]["version"]["required"], "true")
        self.assertEqual(
            self.job["if"],
            "github.ref == 'refs/heads/main' && github.event.repository.is_template == true && "
            "(github.event_name == 'push' || (github.actor == github.repository_owner && "
            "github.triggering_actor == github.repository_owner))")

    def test_write_permissions_stay_in_the_guarded_job(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertEqual(self.job["permissions"], {
            "contents": "write", "issues": "write", "pull-requests": "write"})

    def test_actions_are_pinned_and_get_no_app_credentials(self):
        request, propose, merge, publish, confirm = self.job["steps"]
        self.assertEqual(request["if"], "github.event_name == 'workflow_dispatch'")
        self.assertEqual(request["env"]["VERSION"], "${{ inputs.version }}")
        self.assertNotIn("${{", request["run"])
        self.assertRegex(propose["uses"],
                         r"^googleapis/release-please-action@[0-9a-f]{40}$")
        self.assertEqual(publish["uses"], propose["uses"])
        self.assertEqual(propose["with"], {
            "release-type": "simple", "target-branch": "main"})
        self.assertEqual(publish["with"], {
            **propose["with"], "skip-github-pull-request": "true"})
        for step in (request, merge):
            self.assertEqual(step["env"]["GH_TOKEN"], "${{ github.token }}")
        self.assertEqual(publish["if"], "steps.merge.outputs.merged == 'true'")
        self.assertIn("steps.publish.outputs.releases_created != 'true'", confirm["if"])

    def run_step(self, step_id, fake_gh, files=None, **env):
        """Run a step with a fake gh; return exit code, recorded calls and outputs."""
        script = next(s["run"] for s in self.job["steps"] if s.get("id") == step_id)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name, text in (files or {}).items():
                (tmp / name).write_text(text, encoding="utf-8")
            (tmp / "output").touch()
            (tmp / "calls").touch()
            gh = tmp / "gh"
            gh.write_text("#!/usr/bin/env bash\n" + fake_gh, encoding="utf-8")
            gh.chmod(0o755)
            done = subprocess.run(
                ["bash", "-c", script], capture_output=True, check=False,
                env={**os.environ, **env, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
                     "TMP_DIR": str(tmp), "GITHUB_OUTPUT": str(tmp / "output")})
            return (done.returncode, (tmp / "calls").read_text(encoding="utf-8"),
                    (tmp / "output").read_text(encoding="utf-8"))

    def merge(self, pulls, merge_exit=0, requested=""):
        return self.run_step(
            "merge",
            'if [[ "$2" == list ]]; then exec jq -r "${@: -1}" "$TMP_DIR/pulls.json"; fi\n'
            'echo "$*" >> "$TMP_DIR/calls"\n'
            f'exit {merge_exit}\n', {"pulls.json": json.dumps(pulls)}, REQUESTED=requested)

    def request(self, version, current="1.9.0", update_exit=0):
        return self.run_step(
            "request",
            'case "$*" in\n'
            f'  *version.txt*) echo {current} ;;\n'
            '  *git/ref/heads/main*) echo headsha ;;\n'
            '  *git/commits/headsha*) echo treesha ;;\n'
            '  *PATCH*) echo "$*" >> "$TMP_DIR/calls"; exit ' f'{update_exit} ;;\n'
            '  *git/commits*) echo "$*" >> "$TMP_DIR/calls"; echo newsha ;;\n'
            '  *) exit 9 ;;\n'
            'esac\n', VERSION=version, GH_REPO="o/r")

    def test_requested_version_adds_an_empty_release_commit(self):
        for version in ("1.9.1", "1.10.0", "2.0.0"):
            with self.subTest(version):
                self.assertEqual(self.request(version), (
                    0,
                    "api repos/o/r/git/commits --jq .sha "
                    f"-f message=chore: release {version}\n\nRelease-As: {version} "
                    "-f tree=treesha -f parents[]=headsha\n"
                    "api -X PATCH repos/o/r/git/refs/heads/main -f sha=newsha --silent\n",
                    "requested=true\n"))

    def test_invalid_or_lower_version_changes_nothing(self):
        for version in ("", "2", "2.0", "v2.0.0", "2.0.0-rc.1", "02.0.0", "2.0.0 ", "2.0.0\n3.0.0",
                        "$(id)", "1.8.9", "0.9.0"):
            with self.subTest(version):
                self.assertEqual(self.request(version), (1, "", ""))

    def test_current_version_only_finishes_its_release(self):
        self.assertEqual(self.request("1.9.0"), (0, "", ""))

    def test_failed_main_update_is_not_reported_as_requested(self):
        code, _, output = self.request("2.0.0", update_exit=1)
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")

    @unittest.skipUnless(shutil.which("jq"), "needs jq")
    def test_merges_only_this_repositorys_release_pull_request(self):
        ours = {"number": 9, "headRefOid": "abc", "isCrossRepository": False}
        fork = {"number": 8, "headRefOid": "bad", "isCrossRepository": True}
        merged = (0, "pr merge 9 --squash --match-head-commit abc\n", "merged=true\n")
        self.assertEqual(self.merge([ours]), merged)
        self.assertEqual(self.merge([fork, ours]), merged)
        self.assertEqual(self.merge([fork]), (0, "", ""))
        self.assertEqual(self.merge([]), (0, "", ""))
        self.assertEqual(self.merge([], requested="true"), (1, "", ""))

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

    def test_docs_name_the_title_only_setting_and_manual_release(self):
        section = (ROOT / "docs/HOW-IT-WORKS.md").read_text(
            encoding="utf-8").split("## Releases")[1]
        self.assertIn("set the default commit message to **Pull request title**", section)
        self.assertIn(f"**Actions > {self.workflow['name']} > Run workflow**", section)


if __name__ == "__main__":
    unittest.main()
