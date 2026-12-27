"""Workflow privilege separation and automatic SVG publication contracts."""
import ast
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


REPOSITORY_OWNER_EXPRESSION = "${{ github.repository_owner }}"


def workflow_owner_violations(source):
    """Return `with.owner` values in a workflow that are not the Actions expression."""
    workflow = yaml.load(source, Loader=yaml.BaseLoader)
    bad = []
    for job in (workflow.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            owner = (step.get("with") or {}).get("owner")
            if owner is not None and owner != REPOSITORY_OWNER_EXPRESSION:
                bad.append(owner)
    return bad


def module_owner_constants(source):
    """Return module-level `OWNER = "<string>"` assignments in Python source."""
    found = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            found.extend(
                t.id for t in targets if isinstance(t, ast.Name) and t.id == "OWNER"
            )
    return found


class DashboardWorkflowTests(unittest.TestCase):
    def test_no_hardcoded_owner(self):
        workflows = sorted((ROOT / ".github/workflows").glob("*.yml"))
        modules = sorted((ROOT / "src").rglob("*.py"))
        self.assertTrue(workflows)
        self.assertTrue(modules)
        for path in workflows:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertEqual(workflow_owner_violations(path.read_text()), [])
        for path in modules:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertEqual(module_owner_constants(path.read_text()), [])

    def test_owner_checks_flag_hardcoded_samples(self):
        workflow = (
            "jobs:\n  j:\n    steps:\n"
            "      - uses: x\n        with:\n          owner: someone\n"
        )
        self.assertEqual(workflow_owner_violations(workflow), ["someone"])
        good = workflow.replace("someone", REPOSITORY_OWNER_EXPRESSION)
        self.assertEqual(workflow_owner_violations(good), [])
        self.assertEqual(module_owner_constants('OWNER = "someone"\n'), ["OWNER"])
        self.assertEqual(module_owner_constants('OWNER: str = "someone"\n'), ["OWNER"])
        self.assertEqual(module_owner_constants("OWNER = get()\nx = 'a'\n"), [])

    def test_publisher_has_separate_repository_write_scope(self):
        for name, source_job, report in (
            ("monitor", "monitor", "latest.json"),
            ("sync", "sync", "sync.json"),
        ):
            with self.subTest(name=name):
                workflow = yaml.load(
                    (ROOT / f".github/workflows/{name}.yml").read_text(),
                    Loader=yaml.BaseLoader,
                )
                self.assertEqual(workflow["permissions"]["contents"], "read")
                self.assertNotIn("contents", workflow["jobs"][source_job].get("permissions", {}))
                publisher = workflow["jobs"]["publish_inventory"]
                self.assertEqual(publisher["needs"], source_job)
                self.assertEqual(publisher["permissions"]["contents"], "write")
                self.assertEqual(publisher["permissions"]["actions"], "read")
                self.assertIn("github.ref == 'refs/heads/main'", publisher["if"])
                self.assertEqual(
                    publisher["concurrency"]["group"],
                    "fork-updater-inventory-publish",
                )
                self.assertEqual(publisher["concurrency"]["cancel-in-progress"], "false")
                steps = publisher["steps"]
                self.assertEqual(steps[0]["with"]["ref"], "main")
                self.assertTrue(any(
                    "actions/download-artifact@" in step.get("uses", "")
                    for step in steps
                ))
                self.assertTrue(any(
                    f"--report reports/{report}" in step.get("run", "")
                    for step in steps
                ))
                publish = next(
                    step for step in steps
                    if step.get("name") == "Publish dashboard from completed report"
                )
                self.assertNotIn("GH_APP_TOKEN", str(publish))
                self.assertIn("fork-inventory.json", publish["run"])
                self.assertIn("assets/fork-overview.svg", publish["run"])
                self.assertIn("assets/fork-inventory.svg", publish["run"])

    def test_publish_skips_missing_dashboard_files(self):
        """A fresh copy has no fork-inventory.json yet; staging must not fail."""
        for name in ("monitor", "sync"):
            with self.subTest(name=name):
                workflow = yaml.load(
                    (ROOT / f".github/workflows/{name}.yml").read_text(),
                    Loader=yaml.BaseLoader,
                )
                publish = next(
                    step for step in workflow["jobs"]["publish_inventory"]["steps"]
                    if step.get("name") == "Publish dashboard from completed report"
                )
                lines = publish["run"].splitlines()
                marker = next(
                    i for i, line in enumerate(lines)
                    if line.rstrip().endswith('--conclusion "$SOURCE_CONCLUSION"')
                )
                staging = lines[marker + 1:]
                end = next(
                    i for i, line in enumerate(staging)
                    if line.startswith("if git diff --cached --quiet")
                )
                script = "\n".join(staging[:end]) + "\n"
                with tempfile.TemporaryDirectory() as tmp:
                    def git(*args):
                        return subprocess.run(
                            ["git", *args], cwd=tmp, check=True,
                            capture_output=True, text=True,
                        ).stdout

                    git("init", "-q")
                    git("config", "user.name", "Test")
                    git("config", "user.email", "test@example.invalid")
                    (Path(tmp) / "assets").mkdir()
                    for svg in ("fork-overview.svg", "fork-inventory.svg"):
                        (Path(tmp) / "assets" / svg).write_text("<svg/>\n")
                    result = subprocess.run(
                        ["bash", "-e", "-c", script], cwd=tmp,
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        sorted(git("diff", "--cached", "--name-only").split()),
                        ["assets/fork-inventory.svg", "assets/fork-overview.svg"],
                    )
                    git("reset", "-q")
                    (Path(tmp) / "fork-inventory.json").write_text("{}\n")
                    result = subprocess.run(
                        ["bash", "-e", "-c", script], cwd=tmp,
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        sorted(git("diff", "--cached", "--name-only").split()),
                        ["assets/fork-inventory.svg", "assets/fork-overview.svg",
                         "fork-inventory.json"],
                    )

    def test_read_only_discovery_token_stays_read_only(self):
        monitor = yaml.load(
            (ROOT / ".github/workflows/monitor.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        self.assertEqual(monitor["on"]["push"]["branches"], ["main"])
        self.assertIn("src/fork_updater/**", monitor["on"]["push"]["paths"])
        self.assertIn("repositories.yml", monitor["on"]["push"]["paths"])
        self.assertIn("dashboard.yml", monitor["on"]["push"]["paths"])
        token = next(step for step in monitor["jobs"]["monitor"]["steps"]
                     if step.get("id") == "private_app")
        self.assertEqual(token["with"]["permission-contents"], "read")

    def test_sync_app_token_remains_scoped_to_eligible_forks(self):
        sync = yaml.load(
            (ROOT / ".github/workflows/sync.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        token = next(step for step in sync["jobs"]["sync"]["steps"]
                     if step.get("id") == "app")
        self.assertEqual(token["with"]["repositories"], "${{ steps.scope.outputs.repositories }}")
        self.assertEqual(token["with"]["permission-contents"], "write")


if __name__ == "__main__":
    unittest.main()
