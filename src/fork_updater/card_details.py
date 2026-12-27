"""Short card text for one fork in the dashboard inventory.

A card says only what its section heading does not. Known reasons get a short
summary; any other reason is shown in full, so a new failure is never hidden.
Full reasons stay in fork-inventory.json and the run reports.
"""
from .inventory import latest_snapshot
from .statuses import REVIEW_STATUSES

POLICY_NAMES = {"auto-sync": "Auto-sync", "monitor": "Monitor only", "ignore": "Ignored"}
CURRENT_STATUSES = frozenset({"identical", "current", "synced"})
# Sections whose heading already names the policy, or the direction of the count.
POLICY_SECTIONS = frozenset({"private_manual_sync", "private_monitor_only"})
DIRECTION_SECTIONS = frozenset({"behind", "ahead"})
# Text found in a reason, and the summary shown instead; the first match wins.
SUMMARIES = (
    ("fork held for review", "Held: upstream changes workflow files"),
    ("upstream changes GitHub Actions workflows while Actions",
     "Blocked: upstream changes workflow files and Actions are enabled"),
    ("App lacks Workflows: write", "Push refused: App lacks Workflows: write"),
    ("upstream comparison unavailable (GitHub 404",
     "Upstream not found or no access"),
    ("fork HEAD is not an ancestor of upstream",
     "Cannot fast-forward: fork has its own commits"),
)
_GENERIC_GIT_HINT = ". re-run later; if it persists"


def _summary(status, reason):
    """Shorten a known reason; keep an unknown one whole, led by its status."""
    reason = " ".join(str(reason or "").split())
    label = str(status or "unknown").replace("-", " ").capitalize()
    if not reason:
        return label
    for text, summary in SUMMARIES:
        if text in reason:
            return summary
    if reason.startswith("git ") and " failed (exit " in reason:
        # sync.py writes "git … failed: reason. hint. Git said: …".
        end = _GENERIC_GIT_HINT if _GENERIC_GIT_HINT in reason else ". "
        reason = reason.split(end)[0]
    if label.lower() in reason.lower():
        return reason[0].upper() + reason[1:]
    return f"{label}: {reason}"


def _counts(repo, newest, section):
    """Return commit counts, unless the fork has caught up since the comparison."""
    if newest.get("status") in CURRENT_STATUSES:
        return []
    source = newest if "behind_by" in newest else repo.get("monitor") or {}
    counts = [(source.get(key) or 0, word)
              for key, word in (("ahead_by", "ahead"), ("behind_by", "behind"))]
    counts = [(number, word) for number, word in counts if number]
    if section in DIRECTION_SECTIONS and len(counts) == 1:
        number = counts[0][0]
        return [f'{number:,} commit{"" if number == 1 else "s"}']
    return [f"{number:,} {word}" for number, word in counts]


def card_details(repo, section):
    """Return (facts, note) for a fork; either can be empty."""
    newest, sync = latest_snapshot(repo), repo.get("sync") or {}
    status, policy = newest.get("status"), newest.get("policy") or "monitor"
    facts = []
    if repo.get("visibility") == "private" and not section.startswith("private_"):
        facts.append("Private")
    if status == "ignored":
        facts.append(POLICY_NAMES["ignore"])
        if newest.get("reason"):
            facts.append(" ".join(str(newest["reason"]).split()))
    elif section not in POLICY_SECTIONS:
        facts.append(POLICY_NAMES.get(policy, policy))
    if section == "private_monitor_only" and status in CURRENT_STATUSES:
        facts.append("Up to date")
    facts += _counts(repo, newest, section)
    note = ""
    if status in REVIEW_STATUSES:
        note = _summary(status, newest.get("reason"))
    elif status != "ignored" and (newest.get("reason") or section == "other"):
        note = _summary(status, newest.get("reason"))
    elif status == "behind" and sync.get("status") in REVIEW_STATUSES:
        # A later monitor run must not hide why the last sync left it behind.
        note = _summary(sync["status"], sync.get("reason"))
    return " · ".join(facts), note
