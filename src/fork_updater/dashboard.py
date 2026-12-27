"""Merge a workflow report into the inventory and redraw the dashboard images.

To change how the dashboard looks, edit dashboard.yml; to try a change first,
run fork_updater.dashboard_preview. The pieces live in inventory.py (data),
dashboard_settings.py (look), and dashboard_svg.py (drawing).
"""
import argparse
import json
from pathlib import Path
import sys

from .config import ConfigError
from .dashboard_settings import SETTINGS_FILE, load_settings
from .dashboard_svg import render_inventory, render_overview
from .inventory import empty_inventory, merge_inventory, same_owner
from .owner import resolve_owner


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", required=True, choices=("monitor", "sync"))
    parser.add_argument("--report", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--conclusion", required=True)
    parser.add_argument("--inventory", default="fork-inventory.json")
    parser.add_argument("--overview", default="assets/fork-overview.svg")
    parser.add_argument("--detail", default="assets/fork-inventory.svg")
    parser.add_argument("--settings",
                        help=f"Look and feel (default: {SETTINGS_FILE}, if present)")
    parser.add_argument("--owner", help="Account that owns the forks "
                        "(default: GITHUB_REPOSITORY_OWNER)")
    args = parser.parse_args(argv)

    try:
        owner = resolve_owner(args.owner)
        settings = load_settings(args.settings)
    except ConfigError as exc:
        print(f"Configuration invalid: {exc}", file=sys.stderr)
        return 2
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    destination = Path(args.inventory)
    if destination.exists():
        current = json.loads(destination.read_text(encoding="utf-8"))
        if (not isinstance(current, dict)
                or not same_owner(current.get("owner"), owner)):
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
        Path(args.overview): render_overview(updated, settings),
        Path(args.detail): render_inventory(updated, settings),
    }
    for path, data in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
    print(f"Dashboard updated from {args.kind} run {args.run_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
