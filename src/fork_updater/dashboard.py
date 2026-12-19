"""Deterministic, read-only inventory merge and GitHub-friendly SVG rendering.

The inventory is observational data only. Synchronization authorization remains
exclusively in repositories.yml and the guarded live-discovery path.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import sys

from .config import ConfigError
from .owner import resolve_owner
from .statuses import NEEDS_REVIEW, REVIEW_STATUSES


SCHEMA_VERSION = 1
VALID_STATUSES = {
    "identical", "behind", "ahead", "diverged", "unrelated", "unavailable",
    "synced", "current", "ignored", "blocked", "error", NEEDS_REVIEW,
}
WORKFLOW_MODES = ("review", "allow", "block")
ALLOW_ICON = "\u2605"  # star beside forks that allow workflow changes
ALLOW_ICON_COLOR = "#fbbf24"
PLACEHOLDER_TEXT = "No observations yet — run the Daily fork monitor"
COLORS = {
    "identical": "#34d399", "synced": "#34d399", "current": "#34d399", "behind": "#fbbf24",
    "ahead": "#60a5fa", "diverged": "#fb923c", "unrelated": "#fb923c",
    "unavailable": "#fb923c", "blocked": "#fb923c", "error": "#f87171",
    "ignored": "#94a3b8", NEEDS_REVIEW: "#f472b6",
}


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


def _same_owner(left, right):
    return (isinstance(left, str) and isinstance(right, str)
            and left.casefold() == right.casefold())


def _validate_report(report, kind, owner):
    if not isinstance(report, dict) or not _same_owner(report.get("owner"), owner):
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


def _txt(value):
    return escape(str(value), quote=True)


def _svg(width, height, title, content):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{_txt(title)}">\n'
        f'<rect width="{width}" height="{height}" rx="18" fill="#0b1220"/>\n'
        f'<rect x="1" y="1" width="{width-2}" height="{height-2}" '
        'rx="17" fill="none" stroke="#334155"/>\n'
        f'{content}\n</svg>\n'
    )


def _text(x, y, value, *, size=16, color="#e2e8f0", weight=400, anchor="start",
          suffix=""):
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
            f'font-weight="{weight}" text-anchor="{anchor}" '
            'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Arial,sans-serif">'
            f'{_txt(value)}{suffix}</text>')


def _date(metadata):
    if metadata is None:
        return "Awaiting first run"
    return str(metadata["checked_at"]).replace("T", " ")[:16] + " UTC"


def render_overview(inventory):
    repos = inventory["repositories"]
    monitor = inventory.get("monitor")
    sync = inventory.get("sync")
    snapshots = [(repo, _latest_snapshot(repo)) for repo in repos]
    public_repos = [(repo, latest) for repo, latest in snapshots
                    if repo.get("visibility") == "public"]
    private_repos = [(repo, latest) for repo, latest in snapshots
                     if repo.get("visibility") == "private"]
    public = len(public_repos)
    private = len(private_repos)
    public_behind = sum(latest.get("status") == "behind"
                        for _, latest in public_repos)
    public_current = sum(latest.get("status") in {"identical", "current", "synced"}
                         for _, latest in public_repos)
    private_behind = sum(latest.get("status") == "behind"
                         for _, latest in private_repos)
    private_check = sum(latest.get("status") in REVIEW_STATUSES | {"diverged"}
                        for _, latest in private_repos)
    monitoring = sum(latest.get("policy") == "monitor"
                     for _, latest in snapshots)
    other = sum(latest.get("status") in {"ahead", "ignored"}
                for _, latest in snapshots)
    review = (monitor or {}).get("review_needed", 0)
    synced = (sync or {}).get("counts", {}).get("synced", 0)
    sync_ok = bool(sync) and sync.get("conclusion") == "success"
    blocked = (sync or {}).get("counts", {}).get("blocked", 0)
    errors = (sync or {}).get("counts", {}).get("error", 0)
    observed = bool(monitor or sync)
    cards = [
        ("Discovered forks", str(len(repos)) if observed else "—", "#e2e8f0",
         [("monitoring", monitoring, "#a78bfa"),
          ("other", other, COLORS["ignored"])]),
        ("Public", str(public) if observed else "—", "#38bdf8",
         [("behind", public_behind, COLORS["behind"]),
          ("up to date", public_current, COLORS["identical"])]),
        ("Private", str(private) if observed else "—", "#a78bfa",
         [("behind", private_behind, COLORS["behind"]),
          ("needs check", private_check, COLORS["unavailable"])]),
        ("Synced on last run", str(synced) if sync_ok else "—", COLORS["synced"], []),
        ("Sync: blocked/error", str(blocked + errors) if sync else "—",
         COLORS["blocked"], []),
        ("Monitor: review", str(review) if monitor else "—",
         COLORS["unavailable"], []),
    ]
    pieces = [
        _text(32, 48, "FORK UPDATER  /  STATUS", size=23, weight=700),
        _text(32, 74, "Automatically discovered · guarded fast-forward synchronization",
              size=13, color="#94a3b8"),
    ]
    for i, (label, value, color, subcounts) in enumerate(cards):
        x = 28 + i * 175
        pieces.append(f'<rect x="{x}" y="104" width="163" height="112" '
                      'rx="12" fill="#172337" stroke="#334155"/>')
        pieces.append(_text(x + 15, 132, label, size=12, color="#94a3b8"))
        if subcounts:
            pieces.append(_text(x + 15, 176, value, size=34, color=color, weight=700))
            for j, (caption, count, subcolor) in enumerate(subcounts):
                pieces.append(_text(
                    x + 15, 194 + j * 15,
                    f'{count if observed else "—"} {caption}',
                    size=10 if len(caption) > 15 else 11,
                    color=subcolor if count and observed else "#94a3b8",
                    weight=600,
                ))
        else:
            pieces.append(_text(x + 15, 187, value, size=38, color=color, weight=700))
    pieces.extend([
        _text(32, 257, f'Monitor: {_date(monitor)}', size=14),
        _text(32, 284, f'Sync: {_date(sync)}', size=14),
    ])
    if sync:
        result = sync["conclusion"].upper()
        color = COLORS["synced"] if result == "SUCCESS" else COLORS["unavailable"]
        pieces.append(_text(1060, 284, f'Last sync job: {result}',
                            size=13, color=color, weight=700, anchor="end"))
    pieces.append(_text(
        32, 319,
        "An inventory is informational. Private synchronization always requires explicit policy opt-in.",
        size=12, color="#94a3b8",
    ))
    return _svg(1090, 344, "Fork updater overview", "\n".join(pieces))


def _placeholder(width, height, heading, aria_title):
    pieces = [
        _text(32, 48, heading, size=23, weight=700),
        _text(32, 107, PLACEHOLDER_TEXT, size=17, color="#94a3b8"),
    ]
    return _svg(width, height, aria_title, "\n".join(pieces))


def render_placeholder_overview():
    """Neutral overview shown before the first monitor run."""
    return _placeholder(1090, 344, "Fork updater", "Fork updater overview")


def render_placeholder_inventory():
    """Neutral inventory shown before the first monitor run."""
    return _placeholder(1090, 240, "Fork inventory", "Discovered fork inventory")


def _latest_snapshot(repo):
    """Return the newest observation without hiding later monitoring changes."""
    monitor = repo.get("monitor")
    sync = repo.get("sync")
    if monitor and sync:
        return monitor if _time(monitor["checked_at"]) >= _time(sync["checked_at"]) else sync
    return monitor or sync or {}


def _bucket(repo):
    newest = _latest_snapshot(repo)
    status = newest.get("status")
    if repo.get("visibility") == "private":
        if status == "behind" and newest.get("policy") != "auto-sync":
            return "PRIVATE / MANUAL SYNC"
        if status in REVIEW_STATUSES or status == "diverged":
            return "PRIVATE / NEEDS CHECK"
        if status == "synced":
            return "RECENTLY SYNCHRONIZED"
        if status == "behind":
            return "BEHIND UPSTREAM"
        return "PRIVATE / MONITOR ONLY"
    if status in REVIEW_STATUSES:
        return "REVIEW REQUIRED"
    if status == "diverged":
        return "DIVERGED / NEEDS REVIEW"
    if status == "behind":
        return "BEHIND UPSTREAM"
    if status == "ahead":
        return "AHEAD / LOCAL CHANGES"
    if status == "synced":
        return "RECENTLY SYNCHRONIZED"
    if status in {"identical", "current"}:
        return "UP TO DATE"
    return "OTHER / MONITORING"


GROUP_COLORS = {
    "PRIVATE / MANUAL SYNC": COLORS["behind"],
    "PRIVATE / NEEDS CHECK": COLORS["unavailable"],
    "REVIEW REQUIRED": COLORS["unavailable"],
    "DIVERGED / NEEDS REVIEW": COLORS["diverged"],
    "BEHIND UPSTREAM": COLORS["behind"],
    "AHEAD / LOCAL CHANGES": COLORS["ahead"],
    "RECENTLY SYNCHRONIZED": COLORS["synced"],
    "PRIVATE / MONITOR ONLY": "#a78bfa",
    "UP TO DATE": COLORS["identical"],
    "OTHER / MONITORING": COLORS["ignored"],
}


def render_inventory(inventory):
    order = [
        "PRIVATE / MANUAL SYNC", "PRIVATE / NEEDS CHECK",
        "REVIEW REQUIRED", "DIVERGED / NEEDS REVIEW",
        "BEHIND UPSTREAM", "AHEAD / LOCAL CHANGES",
        "RECENTLY SYNCHRONIZED", "PRIVATE / MONITOR ONLY",
        "UP TO DATE", "OTHER / MONITORING",
    ]
    groups = {name: [] for name in order}
    for repo in inventory["repositories"]:
        groups[_bucket(repo)].append(repo)
    populated = [(name, groups[name]) for name in order if groups[name]]
    height = 132 + sum(44 + len(items) * 58 for _, items in populated)
    if not populated:
        height = 240
    pieces = [
        _text(32, 48, "DISCOVERED FORK INVENTORY", size=23, weight=700),
        _text(32, 75, f'{len(inventory["repositories"])} repositories · last monitor: '
              f'{_date(inventory.get("monitor"))}', size=13, color="#94a3b8"),
    ]
    if not populated:
        pieces.append(_text(32, 157, "Awaiting the first published monitor report.",
                            size=17, color="#94a3b8"))
    y = 120
    for title, items in populated:
        pieces.append(_text(32, y, f"{title}  ·  {len(items)}",
                            size=15, color=GROUP_COLORS[title], weight=700))
        y += 18
        for index, repo in enumerate(items):
            mon = repo.get("monitor") or {}
            sync = repo.get("sync") or {}
            newest = _latest_snapshot(repo)
            status = newest.get("status", "unobserved")
            color = COLORS.get(status, "#94a3b8")
            reason = str(newest.get("reason") or "")
            summary = (f'{repo.get("visibility", "unknown")} · '
                       f'{mon.get("policy") or sync.get("policy") or "monitor"} · '
                       f'monitor {mon.get("status", "—")} · sync {sync.get("status", "—")}')
            if "behind_by" in mon:
                summary += f' · {mon["behind_by"]} behind'
            if reason:
                summary += " · " + reason
            if len(summary) > 130:
                summary = summary[:127] + "..."
            pieces.append(
                f'<rect x="28" y="{y}" width="1034" height="51" '
                f'rx="7" fill="{"#172337" if index % 2 == 0 else "#111c2c"}"/>'
            )
            pieces.append(f'<circle cx="46" cy="{y + 20}" r="5" fill="{color}"/>')
            mode = (newest.get("workflow_changes") or sync.get("workflow_changes")
                    or mon.get("workflow_changes"))
            icon = (f'<tspan dx="7" fill="{ALLOW_ICON_COLOR}" font-size="13">'
                    f'{ALLOW_ICON}<title>workflow changes allowed</title></tspan>'
                    if mode == "allow" else "")
            pieces.append(_text(61, y + 23, repo["repository"],
                                size=15, weight=600, suffix=icon))
            pieces.append(_text(61, y + 41, summary, size=11, color="#94a3b8"))
            y += 58
        y += 26
    return _svg(1090, height, "Discovered fork inventory", "\n".join(pieces))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", required=True, choices=("monitor", "sync"))
    parser.add_argument("--report", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--conclusion", required=True)
    parser.add_argument("--inventory", default="fork-inventory.json")
    parser.add_argument("--overview", default="assets/fork-overview.svg")
    parser.add_argument("--detail", default="assets/fork-inventory.svg")
    parser.add_argument("--owner", help="Account that owns the forks "
                        "(default: GITHUB_REPOSITORY_OWNER)")
    args = parser.parse_args(argv)

    try:
        owner = resolve_owner(args.owner)
    except ConfigError as exc:
        print(f"Configuration invalid: {exc}", file=sys.stderr)
        return 2
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    destination = Path(args.inventory)
    if destination.exists():
        current = json.loads(destination.read_text(encoding="utf-8"))
        if (not isinstance(current, dict)
                or not _same_owner(current.get("owner"), owner)):
            print("Dashboard refused: inventory owner mismatch", file=sys.stderr)
            return 2
    else:
        current = empty_inventory(owner)
    updated = merge_inventory(
        current, report, kind=args.kind, run_id=args.run_id,
        conclusion=args.conclusion,
    )
    if updated is current:
        print("Dashboard unchanged: preview or older report")
        return 0
    outputs = {
        destination: json.dumps(updated, indent=2, sort_keys=True) + "\n",
        Path(args.overview): render_overview(updated),
        Path(args.detail): render_inventory(updated),
    }
    for path, data in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
    print(f"Dashboard updated from {args.kind} run {args.run_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
