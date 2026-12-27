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
# GitHub shows a repository README in a column about 840 px wide. Drawing the
# images at that width keeps one SVG pixel close to one CSS pixel, so these sizes
# match GitHub's own headings (h1-h3) and body text.
WIDTH = 840
MARGIN = 24
PADDING = 16
TITLE_SIZE = 24
SECTION_SIZE = 20
BODY_SIZE = 16
VALUE_SIZE = 32
LINE_HEIGHT = 24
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


def _text(x, y, value, *, size=BODY_SIZE, color="#e2e8f0", weight=400, anchor="start",
          suffix=""):
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
            f'font-weight="{weight}" text-anchor="{anchor}" '
            'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Arial,sans-serif">'
            f'{_txt(value)}{suffix}</text>')


def _char_width(char):
    """Upper-bound glyph width in ems for the sans-serif fonts in the stack."""
    if char in " .,:;'|!()[]/-ijltfrI\u00a0\u00b7":
        return 0.4
    if char in "mwMW@%" or ord(char) > 127:
        return 1.0
    return 0.76 if char.isupper() else 0.62


def _wrap(value, width, *, size=BODY_SIZE):
    """Split text into lines that fit width, without dropping any words.

    SVG text does not wrap by itself, and the viewer's font is unknown, so
    widths are estimated conservatively. Words wider than a line are split.
    """
    limit = width / size
    lines, line, used = [], "", 0.0
    # Keep each separator dot at the end of a line, never at the start.
    for word in str(value).replace(" \u00b7 ", "\u00a0\u00b7 ").split(" "):
        if not word:
            continue
        needed = sum(map(_char_width, word))
        gap = _char_width(" ") if line else 0.0
        if used + gap + needed <= limit:
            line += (" " if line else "") + word
            used += gap + needed
            continue
        if line:
            lines.append(line)
        line, used = "", 0.0
        for char in word:
            if line and used + _char_width(char) > limit:
                lines.append(line)
                line, used = "", 0.0
            line += char
            used += _char_width(char)
    if line:
        lines.append(line)
    return lines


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
        _text(MARGIN, 44, "FORK UPDATER  /  STATUS", size=TITLE_SIZE, weight=600),
        _text(MARGIN, 74, "Automatically discovered · guarded fast-forward synchronization",
              color="#94a3b8"),
    ]
    columns, gap = 3, 18
    card_width = (WIDTH - 2 * MARGIN - (columns - 1) * gap) // columns
    y = 98
    for start in range(0, len(cards), columns):
        row = cards[start:start + columns]
        card_height = 92 + LINE_HEIGHT * max(len(card[3]) for card in row)
        for column, (label, value, color, subcounts) in enumerate(row):
            x = MARGIN + column * (card_width + gap)
            pieces.append(f'<rect x="{x}" y="{y}" width="{card_width}" '
                          f'height="{card_height}" '
                          'rx="12" fill="#172337" stroke="#334155"/>')
            pieces.append(_text(x + PADDING, y + 30, label, color="#94a3b8"))
            pieces.append(_text(x + PADDING, y + 70, value, size=VALUE_SIZE,
                                color=color, weight=600))
            for j, (caption, count, subcolor) in enumerate(subcounts):
                pieces.append(_text(
                    x + PADDING, y + 98 + j * LINE_HEIGHT,
                    f'{count if observed else "—"} {caption}',
                    color=subcolor if count and observed else "#94a3b8",
                    weight=600,
                ))
        y += card_height + gap
    y += 18
    pieces.extend([
        _text(MARGIN, y, f'Monitor: {_date(monitor)}'),
        _text(MARGIN, y + LINE_HEIGHT, f'Sync: {_date(sync)}'),
    ])
    if sync:
        result = sync["conclusion"].upper()
        color = COLORS["synced"] if result == "SUCCESS" else COLORS["unavailable"]
        pieces.append(_text(WIDTH - MARGIN, y + LINE_HEIGHT, f'Last sync job: {result}',
                            color=color, weight=600, anchor="end"))
    y += 2 * LINE_HEIGHT + 12
    pieces.append(_text(
        MARGIN, y,
        "An inventory is informational. Private synchronization always requires explicit policy opt-in.",
        color="#94a3b8",
    ))
    return _svg(WIDTH, y + 28, "Fork updater overview", "\n".join(pieces))


def _placeholder(height, heading, aria_title):
    pieces = [
        _text(MARGIN, 44, heading, size=TITLE_SIZE, weight=600),
        _text(MARGIN, 84, PLACEHOLDER_TEXT, color="#94a3b8"),
    ]
    return _svg(WIDTH, height, aria_title, "\n".join(pieces))


def render_placeholder_overview():
    """Neutral overview shown before the first monitor run."""
    return _placeholder(160, "Fork updater", "Fork updater overview")


def render_placeholder_inventory():
    """Neutral inventory shown before the first monitor run."""
    return _placeholder(160, "Fork inventory", "Discovered fork inventory")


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


def _inventory_card(repo, text_width):
    """Return the status color, icon, and wrapped name and detail lines."""
    mon = repo.get("monitor") or {}
    sync = repo.get("sync") or {}
    newest = _latest_snapshot(repo)
    summary = (f'{repo.get("visibility", "unknown")} · '
               f'{mon.get("policy") or sync.get("policy") or "monitor"} · '
               f'monitor {mon.get("status", "—")} · sync {sync.get("status", "—")}')
    if "behind_by" in mon:
        summary += f' · {mon["behind_by"]} behind'
    if newest.get("reason"):
        summary += " · " + " ".join(str(newest["reason"]).split())
    mode = (newest.get("workflow_changes") or sync.get("workflow_changes")
            or mon.get("workflow_changes"))
    icon = (f'<tspan dx="7" fill="{ALLOW_ICON_COLOR}">'
            f'{ALLOW_ICON}<title>workflow changes allowed</title></tspan>'
            if mode == "allow" else "")
    color = COLORS.get(newest.get("status", "unobserved"), "#94a3b8")
    # Leave room for the semibold weight and the icon after the name.
    names = _wrap(repo["repository"], text_width * 0.9)
    return color, icon, names, _wrap(summary, text_width)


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
    pieces = [
        _text(MARGIN, 44, "DISCOVERED FORK INVENTORY", size=TITLE_SIZE, weight=600),
        _text(MARGIN, 74, f'{len(inventory["repositories"])} repositories · last monitor: '
              f'{_date(inventory.get("monitor"))}', color="#94a3b8"),
    ]
    if not populated:
        pieces.append(_text(MARGIN, 122, "Awaiting the first published monitor report.",
                            color="#94a3b8"))
        return _svg(WIDTH, 160, "Discovered fork inventory", "\n".join(pieces))
    columns, gap = 2, 12
    card_width = (WIDTH - 2 * MARGIN - (columns - 1) * gap) // columns
    indent = 36
    y = 122
    for title, items in populated:
        pieces.append(_text(MARGIN, y, f"{title}  ·  {len(items)}",
                            size=SECTION_SIZE, color=GROUP_COLORS[title], weight=600))
        y += 16
        for start in range(0, len(items), columns):
            row = [_inventory_card(repo, card_width - indent - PADDING)
                   for repo in items[start:start + columns]]
            card_height = 20 + LINE_HEIGHT * max(
                len(names) + len(details) for _, _, names, details in row)
            for column, (color, icon, names, details) in enumerate(row):
                x = MARGIN + column * (card_width + gap)
                pieces.append(f'<rect x="{x}" y="{y}" width="{card_width}" '
                              f'height="{card_height}" rx="7" fill="#172337"/>')
                pieces.append(f'<circle cx="{x + 18}" cy="{y + 22}" r="6" fill="{color}"/>')
                baseline = y + 28
                for number, line in enumerate(names, start=1):
                    pieces.append(_text(x + indent, baseline, line, weight=600,
                                        suffix=icon if number == len(names) else ""))
                    baseline += LINE_HEIGHT
                for line in details:
                    pieces.append(_text(x + indent, baseline, line, color="#94a3b8"))
                    baseline += LINE_HEIGHT
            y += card_height + gap
        y += 32
    return _svg(WIDTH, y - 32 - gap + MARGIN, "Discovered fork inventory", "\n".join(pieces))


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
