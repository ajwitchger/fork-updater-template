"""Tests for the short text on each fork's inventory card."""
from pathlib import Path
import re
import unittest

from fork_updater import card_details as module
from fork_updater.card_details import card_details
from fork_updater.sync import _failure_message

MONITOR_TIME = "2026-11-02T07:23:00+00:00"
OLD_SYNC, NEW_SYNC = "2026-11-01T07:43:00+00:00", "2026-11-02T07:43:00+00:00"
HELD = ("fork held for review: upstream changes .github/workflows/ and workflow_changes "
        "is review, so nothing was pushed; set workflow_changes to allow to sync it, "
        "or sync it manually")


def fork(*, visibility="public", sync=None, sync_time=NEW_SYNC, **monitor):
    repo = {"repository": "example-user/x", "visibility": visibility}
    if monitor:
        repo["monitor"] = {"policy": "auto-sync", "checked_at": MONITOR_TIME, **monitor}
    if sync:
        repo["sync"] = {"policy": "auto-sync", "checked_at": sync_time, **sync}
    return repo


class CardDetailsTests(unittest.TestCase):
    def test_facts_do_not_repeat_the_section_heading(self):
        cases = (
            ("behind", fork(status="behind", ahead_by=0, behind_by=1), "Auto-sync · 1 commit"),
            ("ahead", fork(status="ahead", ahead_by=4, behind_by=0), "Auto-sync · 4 commits"),
            ("diverged", fork(status="diverged", ahead_by=3, behind_by=1660),
             "Auto-sync · 3 ahead · 1,660 behind"),
            ("up_to_date", fork(status="identical", policy="monitor"), "Monitor only"),
            ("private_manual_sync",
             fork(visibility="private", policy="monitor", status="behind", behind_by=4),
             "4 behind"),
            ("private_monitor_only",
             fork(visibility="private", policy="monitor", status="identical"), "Up to date"),
            ("behind", fork(visibility="private", status="behind", behind_by=2),
             "Private · Auto-sync · 2 commits"),
            ("other", fork(status="ignored", reason="archived"), "Ignored · archived"),
        )
        for section, repo, facts in cases:
            with self.subTest(section=section, facts=facts):
                self.assertEqual(card_details(repo, section), (facts, ""))

    def test_synced_fork_does_not_show_the_count_from_before_the_sync(self):
        repo = fork(status="behind", behind_by=5, sync={"status": "synced", "behind_by": 5})
        self.assertEqual(card_details(repo, "recently_synced"), ("Auto-sync", ""))

    def test_sync_result_without_counts_keeps_the_monitor_count(self):
        repo = fork(status="behind", behind_by=171,
                    sync={"status": "needs-review", "reason": HELD})
        self.assertEqual(card_details(repo, "review_required"),
                         ("Auto-sync · 171 behind", "Held: upstream changes workflow files"))

    def test_later_monitor_run_keeps_the_reason_the_last_sync_was_held(self):
        repo = fork(status="behind", behind_by=7, sync_time=OLD_SYNC,
                    sync={"status": "needs-review", "reason": HELD})
        self.assertEqual(card_details(repo, "behind"),
                         ("Auto-sync · 7 commits", "Held: upstream changes workflow files"))
        repo["monitor"]["status"] = "identical"
        self.assertEqual(card_details(repo, "up_to_date")[1], "")

    def _note(self, status, reason):
        return card_details(fork(status=status, reason=reason), "review_required")[1]

    def test_unknown_reason_is_shown_in_full_with_its_status(self):
        reason = "GitHub HTTP 500: something new. " + "More detail. " * 20 + "end"
        self.assertEqual(self._note("error", reason), f"Error: {reason}")
        self.assertEqual(self._note("blocked", None), "Blocked")

    def test_git_failures_are_shortened_to_what_went_wrong(self):
        cases = (
            ("remote: error: GH006: Protected branch update failed",
             "Blocked: git push failed (exit 1): protected branch refused the push"),
            ("refusing to allow a GitHub App to update workflow without `workflows` permission",
             "Push refused: App lacks Workflows: write"),
            ("fatal: odd. very odd", "Blocked: git push failed (exit 1): fatal: odd. very odd"),
            ("", "Blocked: git push failed (exit 1)"),
        )
        for stderr, note in cases:
            with self.subTest(stderr=stderr):
                # Reports keep only the first 250 characters of a reason.
                reason = _failure_message("push", 1, stderr, "")[:250]
                self.assertEqual(self._note("blocked", reason), note)

    def test_summaries_match_the_reasons_the_code_writes(self):
        """A reworded reason must not silently bring back the long text."""
        folder = Path(module.__file__).parent
        source = "".join((folder / name).read_text(encoding="utf-8")
                         for name in ("sync.py", "github.py", "main.py"))
        joined = re.sub(r'"\s*\n\s*"', "", source)
        for text, _ in module.SUMMARIES:
            with self.subTest(text=text):
                self.assertIn(text, joined)


if __name__ == "__main__":
    unittest.main()
