"""Deterministic merge of workflow reports into the persistent inventory.

The inventory is observational data only. Synchronization authorization remains
exclusively in repositories.yml and the guarded live-discovery path. Nothing
here depends on how the dashboard looks.
"""
from collections import Counter
from datetime import datetime, timezone
import json
import re

from .statuses import NEEDS_REVIEW, REVIEW_STATUSES


SCHEMA_VERSION = 1
VALID_STATUSES = {
    "identical", "behind", "ahead", "diverged", "unrelated", "unavailable",
    "synced", "current", "ignored", "blocked", "error", NEEDS_REVIEW,
}
WORKFLOW_MODES = ("review", "allow", "block")


def empty_inventory(owner):
    return {
        "schema_version": SCHEMA_VERSION,
        "owner": owner,
        "monitor": None,
        "sync": None,
        "repositories": [],
    }


def _time(value):
    if not isinstance(value, str):
        raise ValueError("missing or invalid report timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("report timestamp must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def same_owner(left, right):
    return (isinstance(left, str) and isinstance(right, str)
            and left.casefold() == right.casefold())


def _validate_report(report, kind, owner):
    if not isinstance(report, dict) or not same_owner(report.get("owner"), owner):
        raise ValueError("report owner mismatch")
    identity = re.compile(rf"{re.escape(owner)}/[A-Za-z0-9_.-]+", re.IGNORECASE)
    if not isinstance(report.get("repositories"), list) or len(report["repositories"]) > 5000:
        raise ValueError("report repositories must be a bounded list")
    _time(report.get("checked_at"))
    if kind == "monitor" and report.get("apply_sync") is not False:
        raise ValueError("monitor report unexpectedly allows synchronization")
    if kind == "sync" and type(report.get("apply_sync")) is not bool:
        raise ValueError("sync report lacks apply_sync flag")
    if report.get("halted") is not None and not isinstance(report["halted"], str):
        raise ValueError("invalid report halt reason")
    seen = set()
    for entry in report["repositories"]:
        if not isinstance(entry, dict):
            raise ValueError("invalid repository record")
        name = entry.get("repository")
        if not isinstance(name, str) or not identity.fullmatch(name):
            raise ValueError("unexpected repository identity")
        if name.casefold() in seen:
            raise ValueError("duplicate repository in report")
        seen.add(name.casefold())
        if entry.get("status") not in VALID_STATUSES:
            raise ValueError("unknown repository status")
        if entry.get("visibility", "unknown") not in {"public", "private", "unknown"}:
            raise ValueError("invalid visibility")
        if "workflow_changes" in entry and entry["workflow_changes"] not in WORKFLOW_MODES:
            raise ValueError("invalid workflow_changes mode")


def _snapshot(entry, checked_at):
    allowed = {
        "status", "policy", "reason", "upstream", "upstream_branch",
        "fork_branch", "ahead_by", "behind_by", "sync", "workflow_changes",
    }
    snapshot = {key: entry[key] for key in sorted(allowed) if key in entry}
    snapshot["checked_at"] = checked_at
    return snapshot


def merge_inventory(inventory, report, *, kind, run_id, conclusion):
    """Merge a completed report without allowing older runs to overwrite newer ones."""
    if kind not in {"monitor", "sync"}:
        raise ValueError("unknown report type")
    if not isinstance(inventory, dict) or inventory.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported inventory schema")
    if (not isinstance(inventory.get("owner"), str) or not inventory["owner"]
            or not isinstance(inventory.get("repositories"), list)):
        raise ValueError("invalid existing inventory")
    _validate_report(report, kind, inventory["owner"])
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("invalid GitHub run ID")
    if conclusion not in {"success", "failure", "cancelled", "timed_out"}:
        raise ValueError("invalid workflow conclusion")

    # Manual preview is not an unattended synchronization result.
    if kind == "sync" and not report["apply_sync"]:
        return inventory

    previous = inventory.get(kind)
    checked_at = report["checked_at"]
    if previous is not None and _time(checked_at) <= _time(previous["checked_at"]):
        return inventory

    updated = json.loads(json.dumps(inventory))
    counts = Counter(entry["status"] for entry in report["repositories"])
    updated[kind] = {
        "run_id": run_id,
        "checked_at": checked_at,
        "conclusion": conclusion,
        "counts": dict(sorted(counts.items())),
        "review_needed": sum(entry["status"] in REVIEW_STATUSES
                             for entry in report["repositories"]),
        "halted": report.get("halted"),
    }

    # Incomplete discovery never erases a previously complete inventory.
    if kind == "monitor" and report.get("halted"):
        return updated

    prior = {entry["repository"].casefold(): entry
             for entry in updated["repositories"]}
    if kind == "monitor":
        replacement = {}
        for entry in report["repositories"]:
            key = entry["repository"].casefold()
            replacement[key] = {
                "repository": entry["repository"],
                "visibility": entry.get("visibility", "unknown"),
                "monitor": _snapshot(entry, checked_at),
                "sync": prior.get(key, {}).get("sync"),
            }
        prior = replacement
    else:
        for entry in report["repositories"]:
            key = entry["repository"].casefold()
            item = prior.get(key)
            if item is None:
                item = {
                    "repository": entry["repository"],
                    "visibility": entry.get("visibility", "unknown"),
                    "monitor": None,
                    "sync": None,
                }
                prior[key] = item
            elif item.get("visibility") == "unknown":
                item["visibility"] = entry.get("visibility", "unknown")
            item["sync"] = _snapshot(entry, checked_at)

    updated["repositories"] = sorted(
        prior.values(), key=lambda entry: entry["repository"].casefold()
    )
    return updated


def latest_snapshot(repo):
    """Return the newest observation without hiding later monitoring changes."""
    monitor = repo.get("monitor")
    sync = repo.get("sync")
    if monitor and sync:
        return monitor if _time(monitor["checked_at"]) >= _time(sync["checked_at"]) else sync
    return monitor or sync or {}
