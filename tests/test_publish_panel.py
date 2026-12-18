"""scripts/publish-panel.sh creates, refreshes, and pins the control panel issue."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from fork_updater.config import load_config
from fork_updater.panel import render_panel
from fixtures import OWNER


REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "publish-panel.sh"

# Fake gh: logs one JSON record per call (argv plus any --body-file content)
# and prints canned output chosen by environment variables.
FAKE_GH = f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
record = {{"argv": args}}
if "--body-file" in args:
    with open(args[args.index("--body-file") + 1], encoding="utf-8") as handle:
        record["body_file"] = handle.read()
with open(os.environ["GH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\\n")
command = " ".join(args[:2])
if command == os.environ.get("FAKE_FAIL"):
    sys.stderr.write("HTTP 502\\n")
    sys.exit(1)
if command == "issue list":
    sys.stdout.write(os.environ.get("FAKE_ISSUE_LIST", ""))
elif command == "issue create":
    sys.stdout.write(os.environ.get("FAKE_ISSUE_CREATE", ""))
elif command == "issue view":
    with open(os.environ["FAKE_ISSUE_VIEW_FILE"], encoding="utf-8") as handle:
        sys.stdout.write(handle.read())
elif command == "issue pin":
    sys.exit(int(os.environ.get("FAKE_PIN_EXIT", "0")))
"""


def config_text(default="monitor", entries=None):
    return yaml.safe_dump({"defaults": {"policy": default},
                           "repositories": entries or {}}, sort_keys=False)


def inventory(*entries):
    return {"owner": OWNER, "repositories": [
        {"repository": f"{OWNER}/{name}", "visibility": visibility}
        for name, visibility in entries]}


class PublishPanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.work = self.tmp / "work"
        self.bin = self.tmp / "bin"
        self.runner_temp = self.tmp / "runner"
        for path in (self.work, self.bin, self.runner_temp):
            path.mkdir()
        (self.work / "scripts").mkdir()
        shutil.copy2(SCRIPT, self.work / "scripts" / "publish-panel.sh")
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(0o755)
        self.log = self.tmp / "gh.log"
        self.config = config_text()
        self.inventory = inventory(("a", "public"), ("b", "public"))

    def write_inputs(self):
        (self.work / "repositories.yml").write_text(self.config, encoding="utf-8")
        (self.work / "fork-inventory.json").write_text(json.dumps(self.inventory),
                                                      encoding="utf-8")

    def run_script(self, **env):
        self.write_inputs()
        full_env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "GH_TOKEN": "fake",
            "GH_LOG": str(self.log),
            "GITHUB_REPOSITORY_OWNER": OWNER,
            "INSTANCE_PRIVATE": "true",
            "PANEL_PYTHON": sys.executable,
            "PYTHONPATH": str(REPO / "src"),
            "RUNNER_TEMP": str(self.runner_temp),
        }
        full_env.update(env)
        result = subprocess.run(["bash", "scripts/publish-panel.sh"], cwd=self.work,
                                env=full_env, capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in
                self.log.read_text(encoding="utf-8").splitlines()]

    def commands(self):
        return [" ".join(call["argv"][:2]) for call in self.calls()]

    def call(self, command):
        matches = [call for call in self.calls()
                   if " ".join(call["argv"][:2]) == command]
        self.assertTrue(matches, f"no gh {command} in {self.commands()}")
        return matches[0]

    def rendered(self, config, inv):
        path = self.tmp / "render.yml"
        path.write_text(config, encoding="utf-8")
        return render_panel(load_config(path, owner=OWNER), inv, owner=OWNER,
                            instance_public=False, config_text=config)

    def test_creates_labels_and_pins_new_issue(self):
        self.run_script(FAKE_ISSUE_LIST="",
                        FAKE_ISSUE_CREATE="https://github.com/example-user/fork-updater/issues/7\n")
        label = self.call("label create")
        self.assertEqual(label["argv"][2], "fork-control-panel")
        create = self.call("issue create")
        argv = create["argv"]
        self.assertEqual(argv[argv.index("--title") + 1], "Fork control panel")
        self.assertEqual(argv[argv.index("--label") + 1], "fork-control-panel")
        self.assertIn("fork-control-panel v1", create["body_file"])
        self.assertEqual(self.call("issue pin")["argv"][2], "7")
        self.assertNotIn("issue edit", self.commands())

    def test_edits_existing_issue_without_pinning(self):
        view = self.tmp / "view.md"
        view.write_text(self.rendered(self.config, self.inventory), encoding="utf-8")
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        edit = self.call("issue edit")
        self.assertEqual(edit["argv"][2:4], ["7", "--body-file"])
        self.assertNotIn("issue pin", self.commands())
        self.assertNotIn("issue create", self.commands())
        self.assertNotIn("issue comment", self.commands())

    def test_panel_issue_skips_lookup_and_notice(self):
        self.run_script(PANEL_ISSUE="9")
        self.assertNotIn("issue list", self.commands())
        self.assertNotIn("issue view", self.commands())
        self.assertEqual(self.call("issue edit")["argv"][2], "9")

    def expected_body(self, issue_body, expected):
        view = self.tmp / "view.md"
        view.write_text(issue_body, encoding="utf-8")
        saved = self.runner_temp / "edited.md"
        saved.write_text(expected, encoding="utf-8")
        return {"PANEL_ISSUE": "9", "FAKE_ISSUE_VIEW_FILE": str(view),
                "PANEL_EXPECTED_BODY": str(saved)}

    def test_changed_panel_is_not_overwritten(self):
        body = self.rendered(self.config, self.inventory)
        result = self.run_script(**self.expected_body(
            body.replace("[ ] Auto-sync", "[x] Auto-sync", 1), body))
        self.assertIn("::warning::Fork control panel changed during this run",
                      result.stdout)
        self.assertIn("issue view", self.commands())
        self.assertNotIn("issue edit", self.commands())

    def test_unchanged_panel_is_refreshed(self):
        body = self.rendered(self.config, self.inventory)
        result = self.run_script(**self.expected_body(body + "\n\n", body.rstrip()))
        self.assertNotIn("::warning::", result.stdout)
        self.assertEqual(self.call("issue edit")["argv"][2], "9")
        self.assertNotIn("issue comment", self.commands())

    def test_pin_failure_warns_and_exits_zero(self):
        result = self.run_script(
            FAKE_ISSUE_LIST="",
            FAKE_ISSUE_CREATE="https://github.com/example-user/fork-updater/issues/7\n",
            FAKE_PIN_EXIT="1")
        self.assertIn("::warning::Could not pin", result.stdout)

    def test_render_failure_warns_and_exits_zero(self):
        self.config = "defaults: [not, a, mapping\n"
        result = self.run_script(FAKE_ISSUE_LIST="7\n")
        self.assertIn("::warning::Fork control panel not updated", result.stdout)
        self.assertNotIn("issue edit", self.commands())
        self.assertNotIn("issue create", self.commands())

    def test_gh_failure_warns_and_exits_zero(self):
        result = self.run_script(FAKE_FAIL="issue edit", PANEL_ISSUE="9")
        self.assertIn("::warning::", result.stdout)
        self.assertIn("gh issue edit", result.stdout)

    def test_public_instance_renders_without_private_section(self):
        self.inventory = inventory(("a", "public"), ("hidden-thing", "private"))
        self.run_script(INSTANCE_PRIVATE="false", FAKE_ISSUE_LIST="",
                        FAKE_ISSUE_CREATE="https://github.com/example-user/fork-updater/issues/7\n")
        body = self.call("issue create")["body_file"]
        self.assertIn(f"{OWNER}/a", body)
        self.assertNotIn("hidden-thing", body)

    def test_unapplied_ticks_get_a_notice(self):
        body = self.rendered(self.config, self.inventory)
        marker = f"<!-- fork:{OWNER}/a -->\n  - [ ] Auto-sync"
        self.assertIn(marker, body)
        view = self.tmp / "view.md"
        view.write_text(body.replace(marker, marker.replace("[ ]", "[x]")),
                        encoding="utf-8")
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        comment = self.call("issue comment")
        argv = comment["argv"]
        self.assertEqual(argv[2], "7")
        text = argv[argv.index("--body") + 1]
        self.assertIn("were not applied", text)
        self.assertIn(f"- {OWNER}/a: monitor → auto-sync", text)
        self.assertEqual(self.config, (self.work / "repositories.yml")
                         .read_text(encoding="utf-8"))
        self.assertIn("issue edit", self.commands())

    def test_stale_panel_with_a_tick_gets_a_notice_before_the_edit(self):
        old = self.rendered(self.config, self.inventory)
        marker = f"<!-- fork:{OWNER}/a -->\n  - [ ] Auto-sync"
        self.assertIn(marker, old)
        view = self.tmp / "view.md"
        view.write_text(old.replace(marker, marker.replace("[ ]", "[x]")),
                        encoding="utf-8")
        # repositories.yml changed after this panel was drawn.
        self.config = config_text(entries={f"{OWNER}/b": {"policy": "ignore"}})
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        commands = self.commands()
        self.assertIn("issue comment", commands)
        self.assertLess(commands.index("issue comment"), commands.index("issue edit"))
        argv = self.call("issue comment")["argv"]
        self.assertEqual(argv[2], "7")
        text = argv[argv.index("--body") + 1]
        self.assertIn("were not saved", text)
        self.assertIn("out of date", text)
        self.assertIn("tick them again", text)

    def test_stale_panel_without_a_tick_gets_no_notice(self):
        old = self.rendered(self.config, self.inventory)
        view = self.tmp / "view.md"
        view.write_text(old, encoding="utf-8")
        self.config = config_text(entries={f"{OWNER}/b": {"policy": "monitor"}})
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        self.assertNotIn("issue comment", self.commands())
        self.assertIn("issue edit", self.commands())

    def stale_view(self, new_entries, *, tick_a=False, newline="\n", new_default="monitor"):
        """Write the issue body drawn from the old config, then change the config."""
        old = self.rendered(self.config, self.inventory)
        if tick_a:
            marker = f"<!-- fork:{OWNER}/a -->\n  - [ ] Auto-sync"
            self.assertIn(marker, old)
            old = old.replace(marker, marker.replace("[ ]", "[x]"))
        view = self.tmp / "view.md"
        view.write_bytes(old.replace("\n", newline).encode("utf-8"))
        self.config = config_text(default=new_default, entries=new_entries)
        return view

    def test_hand_edit_that_adds_ticked_rows_gets_no_notice(self):
        view = self.stale_view({f"{OWNER}/a": {"policy": "auto-sync"}})
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        self.assertNotIn("issue comment", self.commands())
        self.assertIn("issue edit", self.commands())

    def test_hand_edit_that_flips_the_default_gets_no_notice(self):
        view = self.stale_view({}, new_default="auto-sync")
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        self.assertNotIn("issue comment", self.commands())

    def test_tick_on_a_different_row_than_the_fresh_tick_gets_a_notice(self):
        # One tick on each side, so the counts match, but on different forks.
        view = self.stale_view({f"{OWNER}/b": {"policy": "auto-sync"}}, tick_a=True)
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        commands = self.commands()
        self.assertLess(commands.index("issue comment"), commands.index("issue edit"))

    def test_crlf_body_without_ticks_gets_no_notice(self):
        view = self.stale_view({f"{OWNER}/a": {"policy": "auto-sync"}}, newline="\r\n")
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        self.assertNotIn("issue comment", self.commands())

    def test_crlf_body_with_a_tick_gets_a_notice(self):
        view = self.stale_view({f"{OWNER}/b": {"policy": "ignore"}}, tick_a=True,
                               newline="\r\n")
        self.run_script(FAKE_ISSUE_LIST="7\n", FAKE_ISSUE_VIEW_FILE=str(view))
        self.assertIn("issue comment", self.commands())


if __name__ == "__main__":
    unittest.main()
