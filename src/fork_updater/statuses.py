"""Report status values shared by the run report and the dashboard."""

NEEDS_REVIEW = "needs-review"

# Statuses that need an owner decision; the dashboard counts the same set.
REVIEW_STATUSES = frozenset({"unrelated", "unavailable", "blocked", "error", NEEDS_REVIEW})
