"""Regression tests for persistent inventory and generated SVG dashboard."""
import contextlib
import copy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree

from fixtures import OWNER
from fork_updater.dashboard import (
    empty_inventory, main, merge_inventory, render_inventory, render_overview,
)


def sample_report(*, kind="monitor", time="2026-11-01T13:23:00+00:00",
                  records=None, halted=None):
    if records is None:
        records = [
            {
                "repository": "example-user/public-fork",
                "visibility": "public",
                "policy": "auto-sync",
                "status": "behind",
                "ahead_by": 0,
                "behind_by": 3,
            },
            {
                "repository": "example-user/private-fork",
                "visibility": "private",
                "policy": "monitor",
                "status": "unavailable",
                "reason": "upstream comparison unavailable",
            },
        ]
    return {
        "owner": "example-user",
        "checked_at": time,
        "apply_sync": kind == "sync",
        "repositories": records,
        "halted": halted,
    }


class InventoryTests(unittest.TestCase):
    def test_monitor_persists_private_without_ever_authorizing_writes(self):
        result = merge_inventory(
            empty_inventory(OWNER), sample_report(), kind="monitor",
            run_id=101, conclusion="success",
        )
        self.assertEqual(len(result["repositories"]), 2)
        by_name = {record["repository"]: record for record in result["repositories"]}
        private = by_name["example-user/private-fork"]
        self.assertEqual(private["visibility"], "private")
        self.assertEqual(private["monitor"]["policy"], "monitor")
        self.assertIsNone(private["sync"])
        self.assertEqual(result["monitor"]["review_needed"], 1)
        self.assertNotIn("sync_authorized", str(result))

    def test_sync_preserves_monitor_snapshot_and_private_monitor_only(self):
        monitor = merge_inventory(
            empty_inventory(OWNER), sample_report(), kind="monitor",
            run_id=101, conclusion="success",
        )
        sync = sample_report(
            kind="sync", time="2026-11-01T13:43:00+00:00",
            records=[{
                "repository": "example-user/public-fork",
                "visibility": "public",
                "policy": "auto-sync",
                "status": "synced",
                "ahead_by": 0,
                "behind_by": 3,
            }],
        )
        updated = merge_inventory(monitor, sync, kind="sync", run_id=102,
                                  conclusion="failure")
        by_name = {r["repository"]: r for r in updated["repositories"]}
        self.assertEqual(by_name["example-user/public-fork"]["monitor"]["status"],
                         "behind")
        self.assertEqual(by_name["example-user/public-fork"]["sync"]["status"],
                         "synced")
        self.assertIsNone(by_name["example-user/private-fork"]["sync"])
        self.assertEqual(updated["sync"]["conclusion"], "failure")
        self.assertEqual(updated["sync"]["counts"]["synced"], 1)

    def test_preview_does_not_overwrite_last_apply(self):
        previous = merge_inventory(
            empty_inventory(OWNER), sample_report(kind="sync"),
            kind="sync", run_id=102, conclusion="failure",
        )
        preview = sample_report(kind="sync", time="2026-11-02T13:43:00+00:00")
        preview["apply_sync"] = False
        self.assertIs(merge_inventory(previous, preview, kind="sync",
                                      run_id=103, conclusion="success"), previous)

    def test_older_monitor_cannot_erase_newer_data(self):
        latest = merge_inventory(
            empty_inventory(OWNER),
            sample_report(time="2026-11-02T13:23:00+00:00"),
            kind="monitor", run_id=202, conclusion="success",
        )
        older = sample_report(records=[],
                              time="2026-11-01T13:23:00+00:00")
        self.assertIs(merge_inventory(latest, older, kind="monitor",
                                      run_id=101, conclusion="success"), latest)

    def test_incomplete_monitor_preserves_last_complete_inventory(self):
        old = merge_inventory(
            empty_inventory(OWNER), sample_report(), kind="monitor",
            run_id=101, conclusion="success",
        )
        broken = sample_report(time="2026-11-02T13:23:00+00:00", records=[],
                               halted="discovery failed")
        new = merge_inventory(old, broken, kind="monitor",
                              run_id=202, conclusion="failure")
        self.assertEqual(new["repositories"], old["repositories"])
        self.assertEqual(new["monitor"]["halted"], "discovery failed")

    def test_new_complete_monitor_removes_missing_forks_but_keeps_sync_state(self):
        old = merge_inventory(
            empty_inventory(OWNER), sample_report(), kind="monitor",
            run_id=101, conclusion="success",
        )
        old = merge_inventory(
            old, sample_report(kind="sync", records=[{
                "repository": "example-user/public-fork", "visibility": "public",
                "status": "synced", "policy": "auto-sync",
            }]), kind="sync", run_id=102, conclusion="success",
        )
        reduced = sample_report(
            time="2026-11-02T13:23:00+00:00",
            records=[{"repository": "example-user/public-fork",
                      "visibility": "public", "policy": "auto-sync",
                      "status": "identical"}],
        )
        new = merge_inventory(old, reduced, kind="monitor",
                              run_id=201, conclusion="success")
        self.assertEqual(len(new["repositories"]), 1)
        self.assertEqual(new["repositories"][0]["sync"]["status"], "synced")
        self.assertIn("UP TO DATE", render_inventory(new))
        self.assertNotIn("RECENTLY SYNCHRONIZED", render_inventory(new))

    def test_rejects_wrong_owner_duplicate_or_unexpected_status(self):
        for changed in (
            {"owner": "another-account"},
            {"repositories": [
                {"repository": "example-user/x", "status": "identical"},
                {"repository": "EXAMPLE-USER/X", "status": "identical"},
            ]},
            {"repositories": [
                {"repository": "example-user/x", "status": "magically-synced"},
            ]},
            {"repositories": [
                {"repository": "../not-a-fork", "status": "identical"},
            ]},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                report = sample_report()
                report.update(changed)
                merge_inventory(empty_inventory(OWNER), report, kind="monitor",
                                run_id=101, conclusion="success")

    def test_owner_case_insensitive_merge(self):
        inventory = empty_inventory("Example-User")
        result = merge_inventory(inventory, sample_report(), kind="monitor",
                                 run_id=101, conclusion="success")
        self.assertEqual(len(result["repositories"]), 2)
        self.assertEqual(result["owner"], "Example-User")

    def test_inventory_owner_mismatch(self):
        with self.assertRaisesRegex(ValueError, "inventory owner mismatch"):
            merge_inventory(empty_inventory("someone-else"), sample_report(),
                            kind="monitor", run_id=101, conclusion="success")

    def test_repository_must_belong_to_owner(self):
        report = sample_report(records=[
            {"repository": "other/x", "status": "identical"},
        ])
        with self.assertRaisesRegex(ValueError, "unexpected repository identity"):
            merge_inventory(empty_inventory(OWNER), report, kind="monitor",
                            run_id=101, conclusion="success")

    def test_repository_owner_is_regex_escaped(self):
        report = sample_report(records=[
            {"repository": "exampleXuser/x", "status": "identical"},
        ])
        with self.assertRaisesRegex(ValueError, "unexpected repository identity"):
            merge_inventory(empty_inventory("example.user"),
                            {**report, "owner": "example.user"},
                            kind="monitor", run_id=101, conclusion="success")

    def _cli(self, directory, *extra, env=None):
        base = Path(directory)
        report = base / "report.json"
        report.write_text(json.dumps(sample_report()), encoding="utf-8")
        argv = ["--kind", "monitor", "--report", str(report), "--run-id", "7",
                "--conclusion", "success",
                "--inventory", str(base / "inventory.json"),
                "--overview", str(base / "overview.svg"),
                "--detail", str(base / "detail.svg"), *extra]
        return argv, base / "inventory.json"

    def test_cli_new_inventory_uses_resolved_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            argv, inventory = self._cli(directory, "--owner", OWNER)
            self.assertEqual(main(argv), 0)
            written = json.loads(inventory.read_text(encoding="utf-8"))
            self.assertEqual(written["owner"], OWNER)

    def test_cli_resolves_owner_from_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            argv, inventory = self._cli(directory)
            with mock.patch.dict(os.environ,
                                 {"GITHUB_REPOSITORY_OWNER": OWNER.upper()}):
                self.assertEqual(main(argv), 0)
            written = json.loads(inventory.read_text(encoding="utf-8"))
            self.assertEqual(written["owner"], OWNER.upper())

    def test_cli_without_owner_exits_2(self):
        with tempfile.TemporaryDirectory() as directory:
            argv, inventory = self._cli(directory)
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True), \
                    contextlib.redirect_stderr(stderr):
                self.assertEqual(main(argv), 2)
            self.assertIn("cannot determine owner: pass --owner or set "
                          "GITHUB_REPOSITORY_OWNER", stderr.getvalue())
            self.assertFalse(inventory.exists())

    def test_cli_refuses_inventory_of_another_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            argv, inventory = self._cli(directory, "--owner", OWNER)
            original = json.dumps(empty_inventory("someone-else"))
            inventory.write_text(original, encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(main(argv), 2)
            self.assertIn("inventory owner mismatch", stderr.getvalue())
            self.assertEqual(inventory.read_text(encoding="utf-8"), original)
            self.assertFalse((Path(directory) / "overview.svg").exists())

    def test_cli_merges_existing_inventory_with_different_owner_case(self):
        with tempfile.TemporaryDirectory() as directory:
            argv, inventory = self._cli(directory, "--owner", OWNER)
            inventory.write_text(json.dumps(empty_inventory(OWNER.upper())),
                                 encoding="utf-8")
            self.assertEqual(main(argv), 0)
            written = json.loads(inventory.read_text(encoding="utf-8"))
            self.assertEqual(len(written["repositories"]), 2)

    def test_svg_is_valid_escaped_and_deterministic(self):
        report = sample_report(records=[{
            "repository": "example-user/public-fork",
            "visibility": "public",
            "policy": "auto-sync",
            "status": "blocked",
            "reason": 'a <script>alert("x")</script> & "unsafe" <message>',
        }])
        inventory = merge_inventory(
            empty_inventory(OWNER), report, kind="monitor", run_id=101,
            conclusion="success",
        )
        for render in (render_overview, render_inventory):
            image = render(inventory)
            self.assertEqual(image, render(copy.deepcopy(inventory)))
            root = ElementTree.fromstring(image)
            self.assertTrue(root.tag.endswith("svg"))
            self.assertNotIn("<script>", image)
        self.assertIn("&lt;script&gt;", render_inventory(inventory))

    def test_overview_subcounts_use_latest_unique_repository_status(self):
        report = sample_report(records=[
            {"repository": "example-user/public-behind", "visibility": "public",
             "policy": "auto-sync", "status": "behind"},
            {"repository": "example-user/public-current", "visibility": "public",
             "policy": "auto-sync", "status": "identical"},
            {"repository": "example-user/public-diverged", "visibility": "public",
             "policy": "auto-sync", "status": "diverged"},
            {"repository": "example-user/public-ahead", "visibility": "public",
             "policy": "auto-sync", "status": "ahead"},
            {"repository": "example-user/public-ignored", "visibility": "public",
             "policy": "auto-sync", "status": "ignored"},
            {"repository": "example-user/private-unavailable", "visibility": "private",
             "policy": "monitor", "status": "unavailable"},
        ])
        inventory = merge_inventory(empty_inventory(OWNER), report, kind="monitor",
                                    run_id=101, conclusion="success")
        root = ElementTree.fromstring(render_overview(inventory))
        nodes = [node for node in root.iter() if node.tag.endswith("text")]
        by_text = {node.text: node.get("fill") for node in nodes}
        for label in ("Discovered forks", "Public", "Private", "Needs attention"):
            self.assertIn(label, by_text)
        self.assertNotIn("Monitor: review", by_text)
        expected = {
            "1 monitoring": "#a78bfa",
            "2 other": "#94a3b8",
            "1 behind": "#fbbf24",
            "1 up to date": "#34d399",
            "0 behind": "#94a3b8",
            "1 needs check": "#fb923c",
            "1 diverged": "#fb923c",
            "1 unavailable/blocked": "#fb923c",
        }
        for label, color in expected.items():
            self.assertEqual(by_text[label], color, label)
        values = [node.text for node in nodes]
        self.assertEqual(values.count("2"), 1)  # Needs attention
        self.assertEqual(values.count("1"), 1)  # Private
        self.assertEqual(values.count("5"), 1)  # Public
        self.assertEqual(values.count("6"), 1)  # Discovered

    def test_private_actions_are_counted_without_guessing_and_sorted_first(self):
        report = sample_report(records=[
            {"repository": "example-user/public-behind", "visibility": "public",
             "policy": "auto-sync", "status": "behind", "behind_by":12},
            {"repository": "example-user/private-behind", "visibility": "private",
             "policy": "monitor", "status": "behind", "behind_by":2},
            {"repository": "example-user/private-unknown", "visibility": "private",
             "policy": "monitor", "status": "unavailable",
             "reason": "upstream comparison unavailable"},
            {"repository": "example-user/public-blocked", "visibility": "public",
             "policy": "auto-sync", "status": "blocked"},
            {"repository": "example-user/public-diverged", "visibility": "public",
             "policy": "auto-sync", "status": "diverged"},
            {"repository": "example-user/private-current", "visibility": "private",
             "policy": "monitor", "status": "identical"},
            {"repository": "example-user/public-current", "visibility": "public",
             "policy": "auto-sync", "status": "identical"},
        ])
        inventory = merge_inventory(empty_inventory(OWNER), report, kind="monitor",
                                    run_id=101, conclusion="success")
        overview = render_overview(inventory)
        detail = render_inventory(inventory)
        overview_root = ElementTree.fromstring(overview)
        detail_root = ElementTree.fromstring(detail)

        def text_node(root, text):
            return next(node for node in root.iter()
                        if node.tag.endswith("text") and node.text == text)

        self.assertEqual(text_node(overview_root, "1 behind").get("fill"), "#fbbf24")
        self.assertEqual(text_node(overview_root, "1 needs check").get("fill"),
                         "#fb923c")
        sections = [
            "PRIVATE / MANUAL SYNC", "PRIVATE / NEEDS CHECK",
            "REVIEW REQUIRED", "DIVERGED / NEEDS REVIEW",
            "BEHIND UPSTREAM", "PRIVATE / MONITOR ONLY", "UP TO DATE",
        ]
        positions = [detail.index(section) for section in sections]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(
            text_node(detail_root, "PRIVATE / MANUAL SYNC  ·  1").get("fill"),
            "#fbbf24",
        )
        for title in ("PRIVATE / NEEDS CHECK", "REVIEW REQUIRED",
                      "DIVERGED / NEEDS REVIEW"):
            self.assertEqual(
                text_node(detail_root, f"{title}  ·  1").get("fill"),
                "#fb923c",
            )
        self.assertEqual(
            text_node(detail_root, "BEHIND UPSTREAM  ·  1").get("fill"),
            "#fbbf24",
        )
        self.assertEqual(
            text_node(detail_root, "UP TO DATE  ·  1").get("fill"),
            "#34d399",
        )
        self.assertEqual(inventory["monitor"]["review_needed"], 2)

    def test_unknown_private_is_not_counted_as_behind(self):
        inventory = merge_inventory(
            empty_inventory(OWNER),
            sample_report(records=[{
                "repository": "example-user/private-app",
                "visibility": "private", "policy": "monitor",
                "status": "unavailable",
                "reason": "upstream comparison unavailable",
            }]),
            kind="monitor", run_id=101, conclusion="success",
        )
        overview = render_overview(inventory)
        detail = render_inventory(inventory)
        self.assertIn("0 behind", overview)
        self.assertIn("1 needs check", overview)
        self.assertIn("PRIVATE / NEEDS CHECK", detail)
        self.assertNotIn("PRIVATE / MANUAL SYNC", detail)

    def test_empty_inventory_has_an_explicit_pending_state(self):
        image = render_inventory(empty_inventory(OWNER))
        self.assertIn("Awaiting the first published monitor report", image)
        ElementTree.fromstring(image)


if __name__ == "__main__":
    unittest.main()
