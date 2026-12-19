import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from fork_updater.config import ConfigError, load_config
from fork_updater.panel import (
    ApplyResult, apply_panel, format_comment, lost_ticks, main, render_panel,
)
from fixtures import OWNER


def entry(name, visibility="public"):
    return {"repository": f"{OWNER}/{name}", "visibility": visibility}


def inventory(*entries):
    return {"owner": OWNER, "repositories": list(entries)}


def config_text(default="monitor", entries=None, header="", defaults_extra=None):
    data = {"defaults": {"policy": default, **(defaults_extra or {})},
            "repositories": entries or {}}
    return header + yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def load_text(text):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "repositories.yml")
        path.write_text(text, encoding="utf-8")
        return load_config(path, owner=OWNER)


def render(text, inv, *, instance_public=False):
    return render_panel(load_text(text), inv, owner=OWNER,
                        instance_public=instance_public, config_text=text)


def tick(body, name, *, auto=None, ignore=None):
    """Set the Auto-sync and/or Ignore boxes for one row in a rendered body."""
    lines = body.split("\n")
    index = next(i for i, line in enumerate(lines)
                 if f"<!-- fork:{OWNER}/{name} -->" in line)
    if auto is not None:
        lines[index + 1] = f"  - [{'x' if auto else ' '}] Auto-sync"
    if ignore is not None:
        lines[index + 2] = f"  - [{'x' if ignore else ' '}] Ignore"
    return "\n".join(lines)


def tick_default(body, value):
    mark = "x" if value else " "
    lines = [f"- [{mark}] Auto-sync new public forks by default <!-- panel:default -->"
             if line.endswith("<!-- panel:default -->") else line
             for line in body.split("\n")]
    return "\n".join(lines)


def apply(body, text, inv, *, instance_public=False):
    return apply_panel(body, text, inv, owner=OWNER, instance_public=instance_public)


def repositories(result):
    return yaml.safe_load(result.new_text)["repositories"]


class ApplyPanelTests(unittest.TestCase):
    def test_applies_every_changed_row(self):
        text = config_text()
        inv = inventory(entry("a"), entry("b"), entry("c"))
        body = tick(tick(render(text, inv), "a", auto=True), "b", ignore=True)
        result = apply(body, text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {
            f"{OWNER}/a": {"policy": "auto-sync"},
            f"{OWNER}/b": {"policy": "ignore"},
        })
        self.assertEqual(result.changes, [
            f"{OWNER}/a: monitor → auto-sync",
            f"{OWNER}/b: monitor → ignore",
        ])

    def test_unticking_returns_to_default_and_removes_entry(self):
        text = config_text(entries={f"{OWNER}/a": {"policy": "auto-sync"}})
        inv = inventory(entry("a"))
        body = tick(render(text, inv), "a", auto=False)
        result = apply(body, text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {})
        self.assertIn("repositories: {}", result.new_text)
        self.assertEqual(result.changes, [f"{OWNER}/a: auto-sync → monitor"])

    def test_default_flip_pins_existing_forks(self):
        text = config_text(entries={f"{OWNER}/b": {"policy": "ignore"}})
        inv = inventory(entry("a"), entry("b"))
        body = tick_default(render(text, inv), True)
        result = apply(body, text, inv)
        self.assertIsNone(result.error)
        data = yaml.safe_load(result.new_text)
        self.assertEqual(data["defaults"], {"policy": "auto-sync"})
        self.assertEqual(data["repositories"], {
            f"{OWNER}/a": {"policy": "monitor"},
            f"{OWNER}/b": {"policy": "ignore"},
        })
        self.assertEqual(result.changes,
                         ["default for new public forks: monitor → auto-sync"])

    def test_default_flip_removes_entries_matching_new_default(self):
        text = config_text(default="auto-sync",
                           entries={f"{OWNER}/a": {"policy": "monitor"}})
        inv = inventory(entry("a"), entry("b"))
        result = apply(tick_default(render(text, inv), False), text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {f"{OWNER}/b": {"policy": "auto-sync"}})

    def test_default_flip_with_row_changes_resolves_rows_against_new_default(self):
        text = config_text()
        inv = inventory(entry("a"), entry("b"), entry("c"))
        body = tick(tick(tick_default(render(text, inv), True), "a", auto=True),
                    "b", ignore=True)
        result = apply(body, text, inv)
        self.assertIsNone(result.error)
        data = yaml.safe_load(result.new_text)
        self.assertEqual(data["defaults"], {"policy": "auto-sync"})
        # a matches the new default so it needs no entry; c keeps monitor.
        self.assertEqual(data["repositories"], {
            f"{OWNER}/b": {"policy": "ignore"},
            f"{OWNER}/c": {"policy": "monitor"},
        })
        self.assertEqual(result.changes, [
            "default for new public forks: monitor → auto-sync",
            f"{OWNER}/a: monitor → auto-sync",
            f"{OWNER}/b: monitor → ignore",
        ])

    def test_private_auto_sync_writes_private_true(self):
        text = config_text()
        inv = inventory(entry("p", "private"))
        body = tick(render(text, inv), "p", auto=True)
        result = apply(body, text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result),
                         {f"{OWNER}/p": {"policy": "auto-sync", "private": True}})

    def test_private_back_to_monitor_removes_entry(self):
        text = config_text(entries={f"{OWNER}/p": {"policy": "auto-sync", "private": True}})
        inv = inventory(entry("p", "private"))
        result = apply(tick(render(text, inv), "p", auto=False), text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {})

    def test_stale_panel_changes_nothing(self):
        old = config_text()
        new = config_text(entries={f"{OWNER}/a": {"policy": "ignore"}})
        inv = inventory(entry("a"))
        body = tick(render(old, inv), "a", auto=True)
        result = apply(body, new, inv)
        self.assertIsNone(result.new_text)
        self.assertIn("out of date", result.error)

    def test_both_boxes_is_invalid(self):
        text = config_text()
        inv = inventory(entry("a"))
        body = tick(render(text, inv), "a", auto=True, ignore=True)
        result = apply(body, text, inv)
        self.assertIsNone(result.new_text)
        self.assertEqual(result.error, f"{OWNER}/a has both Auto-sync and Ignore ticked")

    def test_unknown_fork_is_invalid(self):
        text = config_text()
        body = render(text, inventory(entry("a"), entry("ghost")))
        result = apply(body, text, inventory(entry("a")))
        self.assertIsNone(result.new_text)
        self.assertEqual(result.error, f"{OWNER}/ghost is not a fork this panel knows about")

    def test_malformed_body_is_invalid(self):
        result = apply("not a panel", config_text(), inventory())
        self.assertIsNone(result.new_text)
        self.assertEqual(result.error, "missing or malformed panel header")

    def test_public_instance_preserves_private_entries(self):
        secret = {f"{OWNER}/secret": {"policy": "auto-sync", "private": True}}
        text = config_text(entries=secret)
        inv = inventory(entry("a"), entry("secret", "private"))
        body = tick(render(text, inv, instance_public=True), "a", auto=True)
        result = apply(body, text, inv, instance_public=True)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {
            f"{OWNER}/a": {"policy": "auto-sync"},
            **secret,
        })

    def test_public_instance_refuses_private_write(self):
        text = config_text()
        inv = inventory(entry("p", "private"))
        body = tick(render(text, inv, instance_public=False), "p", auto=True)
        result = apply(body, text, inv, instance_public=True)
        self.assertIsNone(result.new_text)
        self.assertTrue(result.error)

    def test_keeps_header_comments_and_key_case(self):
        header = "# first comment\n# second comment\n"
        text = config_text(entries={f"{OWNER}/MixedCase": {"policy": "ignore"},
                                    f"{OWNER}/other": {"policy": "ignore"}},
                           header=header)
        inv = inventory(entry("mixedcase"))
        body = tick(render(text, inv), "mixedcase", auto=True, ignore=False)
        result = apply(body, text, inv)
        self.assertIsNone(result.error)
        self.assertTrue(result.new_text.startswith(header))
        self.assertEqual(repositories(result), {
            f"{OWNER}/MixedCase": {"policy": "auto-sync"},
            f"{OWNER}/other": {"policy": "ignore"},
        })

    def test_defaults_workflow_changes_survives_fork_flip_and_default_flip(self):
        for mode in ("allow", "block"):
            with self.subTest(mode=mode):
                text = config_text(defaults_extra={"workflow_changes": mode})
                inv = inventory(entry("a"))
                flipped = apply(tick(render(text, inv), "a", auto=True), text, inv)
                self.assertIsNone(flipped.error)
                data = yaml.safe_load(flipped.new_text)
                self.assertEqual(data["defaults"],
                                 {"policy": "monitor", "workflow_changes": mode})
                self.assertEqual(data["repositories"], {f"{OWNER}/a": {"policy": "auto-sync"}})
                result = apply(tick_default(render(text, inv), True), text, inv)
                self.assertIsNone(result.error)
                data = yaml.safe_load(result.new_text)
                self.assertEqual(data["defaults"],
                                 {"policy": "auto-sync", "workflow_changes": mode})
                self.assertEqual(data["repositories"], {f"{OWNER}/a": {"policy": "monitor"}})

    def test_fork_flip_keeps_per_fork_workflow_changes(self):
        text = config_text(entries={f"{OWNER}/a": {"policy": "auto-sync",
                                                   "workflow_changes": "block"}})
        inv = inventory(entry("a"))
        result = apply(tick(render(text, inv), "a", auto=False, ignore=True), text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {
            f"{OWNER}/a": {"policy": "ignore", "workflow_changes": "block"}})

    def test_unticking_to_default_keeps_entry_that_has_workflow_changes(self):
        text = config_text(entries={f"{OWNER}/a": {"policy": "auto-sync",
                                                   "workflow_changes": "allow"}})
        inv = inventory(entry("a"))
        result = apply(tick(render(text, inv), "a", auto=False), text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {
            f"{OWNER}/a": {"policy": "monitor", "workflow_changes": "allow"}})

    def test_default_flip_keeps_mode_only_entry_matching_new_default(self):
        text = config_text(entries={f"{OWNER}/a": {"policy": "auto-sync",
                                                   "workflow_changes": "allow"},
                                    f"{OWNER}/b": {"policy": "auto-sync"}})
        inv = inventory(entry("a"), entry("b"), entry("c"))
        result = apply(tick_default(render(text, inv), True), text, inv)
        self.assertIsNone(result.error)
        self.assertEqual(repositories(result), {
            f"{OWNER}/a": {"policy": "auto-sync", "workflow_changes": "allow"},
            f"{OWNER}/c": {"policy": "monitor"},
        })

    def test_private_monitor_fork_keeps_workflow_changes_through_tick_and_untick(self):
        text = config_text(entries={f"{OWNER}/p": {"policy": "monitor", "private": True,
                                                   "workflow_changes": "block"}})
        inv = inventory(entry("p", "private"))
        ticked = apply(tick(render(text, inv), "p", auto=True), text, inv)
        self.assertIsNone(ticked.error)
        self.assertEqual(repositories(ticked), {
            f"{OWNER}/p": {"policy": "auto-sync", "private": True,
                           "workflow_changes": "block"}})
        unticked = apply(tick(render(ticked.new_text, inv), "p", auto=False),
                         ticked.new_text, inv)
        self.assertIsNone(unticked.error)
        self.assertEqual(repositories(unticked), {
            f"{OWNER}/p": {"policy": "monitor", "private": True,
                           "workflow_changes": "block"}})

    def test_keeps_header_with_blank_line_between_comment_blocks(self):
        header = "# first block\n# still first\n\n# second block\n\n"
        text = config_text(header=header)
        inv = inventory(entry("a"))
        result = apply(tick_default(render(text, inv), True), text, inv)
        self.assertIsNone(result.error)
        expected = config_text(default="auto-sync", header=header,
                               entries={f"{OWNER}/a": {"policy": "monitor"}})
        self.assertEqual(result.new_text, expected)

    def test_no_change_returns_none(self):
        text = config_text()
        inv = inventory(entry("a"))
        self.assertEqual(apply(render(text, inv), text, inv), ApplyResult(None, [], None))

    def test_invalid_current_config_raises(self):
        with self.assertRaises(ConfigError):
            apply("", "defaults: nope\n", inventory())


class CommentTests(unittest.TestCase):
    def test_comment_text(self):
        changed = format_comment(ApplyResult("x", [f"{OWNER}/a: monitor → auto-sync"], None))
        lines = changed.strip().split("\n")
        self.assertEqual(lines[0], "Saved these changes to repositories.yml:")
        self.assertIn(f"- {OWNER}/a: monitor → auto-sync", lines)
        self.assertEqual(lines[-1], "They take effect on the next scheduled run.")
        error = format_comment(ApplyResult(None, [], "boom"))
        self.assertEqual(error, "No changes were made: boom. The panel has been refreshed "
                                "from repositories.yml; please make your change again.")
        self.assertEqual(format_comment(ApplyResult(None, [], None)), "")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        self.text = config_text()
        self.config = self.tmp / "repositories.yml"
        self.config.write_text(self.text, encoding="utf-8")
        self.inv = inventory(entry("a"))
        self.inventory = self.tmp / "fork-inventory.json"
        self.inventory.write_text(json.dumps(self.inv), encoding="utf-8")
        self.body = self.tmp / "body.md"
        self.comment = self.tmp / "comment.md"

    def run_cli(self, *argv):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(list(argv))
        return code, stderr.getvalue()

    def apply_args(self, *extra):
        return ("apply", "--body", str(self.body), "--config", str(self.config),
                "--inventory", str(self.inventory), "--owner", OWNER,
                "--comment-out", str(self.comment), *extra)

    def test_cli_exit_codes(self):
        valid = tick(render(self.text, self.inv), "a", auto=True)
        self.body.write_text(valid, encoding="utf-8")
        self.assertEqual(self.run_cli(*self.apply_args("--dry-run"))[0], 0)
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.text)
        self.assertTrue(self.comment.read_text(encoding="utf-8").startswith("Saved"))

        self.assertEqual(self.run_cli(*self.apply_args())[0], 0)
        self.assertEqual(repositories(ApplyResult(self.config.read_text(), [], None)),
                         {f"{OWNER}/a": {"policy": "auto-sync"}})

        before = self.config.read_bytes()
        self.body.write_text(tick(valid, "a", ignore=True), encoding="utf-8")
        self.assertEqual(self.run_cli(*self.apply_args())[0], 3)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertTrue(self.comment.read_text(encoding="utf-8")
                        .startswith("No changes were made: "))

    def test_cli_apply_invalid_config_exits_2(self):
        self.config.write_text("defaults: nope\n", encoding="utf-8")
        self.body.write_text("", encoding="utf-8")
        code, stderr = self.run_cli(*self.apply_args())
        self.assertEqual(code, 2)
        self.assertIn("Configuration invalid", stderr)

    def test_cli_render(self):
        output = self.tmp / "panel.md"
        self.inventory.unlink()
        code, _ = self.run_cli("render", "--config", str(self.config), "--inventory",
                               str(self.inventory), "--owner", OWNER,
                               "--output", str(output))
        self.assertEqual(code, 0)
        self.assertTrue(output.read_text(encoding="utf-8")
                        .startswith("<!-- fork-control-panel v1 "))

    def test_render_without_inventory_uses_template_defaults(self):
        cfg, out = self.tmp / "template.yml", self.tmp / "template-panel.md"
        cfg.write_text("defaults:\n  policy: monitor\n\nrepositories: {}\n",
                       encoding="utf-8")
        code, _ = self.run_cli("render", "--config", str(cfg), "--inventory",
                               str(self.tmp / "missing.json"), "--owner", OWNER,
                               "--output", str(out))
        self.assertEqual(code, 0)
        self.assertIn("_No forks yet._", out.read_text(encoding="utf-8"))

    def test_cli_render_too_big_exits_1(self):
        many = inventory(*(entry(f"fork-{i:04d}-{'x' * 40}") for i in range(600)))
        self.inventory.write_text(json.dumps(many), encoding="utf-8")
        code, stderr = self.run_cli("render", "--config", str(self.config), "--inventory",
                                    str(self.inventory), "--owner", OWNER,
                                    "--output", str(self.tmp / "panel.md"))
        self.assertEqual(code, 1)
        self.assertIn("limit is 60000", stderr)


class LostTicksTests(unittest.TestCase):
    def setUp(self):
        self.inv = inventory(entry("a"), entry("b"))
        self.fresh = render(config_text(), self.inv)

    def test_untouched_panel_loses_nothing(self):
        self.assertFalse(lost_ticks(self.fresh, self.fresh))

    def test_ticks_the_fresh_render_already_has_are_not_lost(self):
        text = config_text(entries={f"{OWNER}/a": {"policy": "auto-sync"}})
        fresh = render(text, self.inv)
        self.assertFalse(lost_ticks(fresh, fresh))

    def test_ticks_only_in_the_fresh_render_are_not_lost(self):
        text = config_text(default="auto-sync",
                           entries={f"{OWNER}/b": {"policy": "ignore"}})
        self.assertFalse(lost_ticks(self.fresh, render(text, self.inv)))

    def test_row_tick_missing_from_fresh_is_lost(self):
        self.assertTrue(lost_ticks(tick(self.fresh, "a", auto=True), self.fresh))
        self.assertTrue(lost_ticks(tick(self.fresh, "a", ignore=True), self.fresh))

    def test_tick_on_a_different_row_is_lost(self):
        fresh = render(config_text(entries={f"{OWNER}/b": {"policy": "auto-sync"}}),
                       self.inv)
        self.assertTrue(lost_ticks(tick(self.fresh, "a", auto=True), fresh))

    def test_default_tick_missing_from_fresh_is_lost(self):
        self.assertTrue(lost_ticks(tick_default(self.fresh, True), self.fresh))

    def test_row_absent_from_fresh_is_lost(self):
        fresh = render(config_text(), inventory(entry("b")))
        self.assertTrue(lost_ticks(tick(self.fresh, "a", auto=True), fresh))

    def test_crlf_is_normalized(self):
        self.assertFalse(lost_ticks(self.fresh.replace("\n", "\r\n"), self.fresh))
        self.assertTrue(lost_ticks(
            tick(self.fresh, "a", auto=True).replace("\n", "\r\n"), self.fresh))

    def test_unparseable_body_may_have_lost_ticks(self):
        self.assertTrue(lost_ticks("garbage", self.fresh))
        self.assertTrue(lost_ticks(self.fresh, "garbage"))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as raw:
            current, fresh = Path(raw, "current.md"), Path(raw, "fresh.md")
            fresh.write_text(self.fresh, encoding="utf-8")
            for body, expected in ((self.fresh, 1),
                                   (tick(self.fresh, "a", auto=True), 0),
                                   ("garbage", 0)):
                current.write_text(body, encoding="utf-8")
                self.assertEqual(main(["lost-ticks", "--body", str(current),
                                       "--fresh", str(fresh)]), expected)


if __name__ == "__main__":
    unittest.main()
