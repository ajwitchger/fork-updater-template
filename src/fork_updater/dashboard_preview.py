"""Draw the dashboard locally with your dashboard.yml, without a monitor run.

Reads the committed fork-inventory.json, or sample forks when there is none,
and writes both images and a page that shows them to dashboard-preview/. It
never contacts GitHub and never changes the inventory or the published images.
"""
import argparse
import json
from pathlib import Path
import sys

from .config import ConfigError
from .dashboard_settings import SETTINGS_FILE, load_settings
from .dashboard_svg import render_inventory, render_overview
from .inventory import SCHEMA_VERSION, empty_inventory, merge_inventory

SAMPLE_OWNER = "example-user"
# Two forks for each inventory section, so both default columns show.
# Each has a name, visibility, policy, status, and extras.
SAMPLE_FORKS = (
    ("private-behind", "private", "monitor", "behind", {"behind_by": 4}),
    ("private-behind-too", "private", "monitor", "behind", {"behind_by": 1}),
    ("private-unavailable", "private", "monitor", "unavailable",
     {"reason": "upstream comparison unavailable (GitHub 404: repository, branch, "
                "or access missing); verify both branches and App access"}),
    ("private-diverged", "private", "monitor", "diverged", {"ahead_by": 1, "behind_by": 6}),
    ("held-for-review", "public", "auto-sync", "needs-review",
     {"behind_by": 7, "reason": "fork held for review: upstream changes .github/workflows/"}),
    ("unrelated-fork", "public", "monitor", "unrelated",
     {"reason": "upstream and fork branches have no common ancestor"}),
    ("diverged-fork", "public", "monitor", "diverged", {"ahead_by": 2, "behind_by": 9}),
    ("another-diverged-fork", "public", "monitor", "diverged", {"ahead_by": 1, "behind_by": 30}),
    ("behind-fork", "public", "monitor", "behind", {"behind_by": 12}),
    ("another-behind-fork", "public", "monitor", "behind", {"behind_by": 1}),
    ("ahead-fork", "public", "monitor", "ahead", {"ahead_by": 3}),
    ("another-ahead-fork", "public", "monitor", "ahead", {"ahead_by": 8}),
    ("synced-fork", "public", "auto-sync", "synced", {"workflow_changes": "allow"}),
    ("another-synced-fork", "public", "auto-sync", "synced", {}),
    ("private-current", "private", "monitor", "identical", {}),
    ("private-current-too", "private", "monitor", "identical", {}),
    ("current-fork", "public", "auto-sync", "identical", {}),
    ("another-current-fork", "public", "monitor", "identical", {}),
    ("ignored-fork", "public", "ignore", "ignored", {"reason": "archived"}),
    ("another-ignored-fork", "public", "ignore", "ignored", {}),
)
PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Dashboard preview</title>
<body style="max-width:840px;margin:24px auto;font:16px/1.5 sans-serif">
<p>GitHub body text is this size.</p>
<p><img src="fork-overview.svg" alt="Status overview" width="100%"></p>
<p><img src="fork-inventory.svg" alt="Fork inventory" width="100%"></p>
</body></html>
"""


def sample_inventory():
    forks = [{"repository": f"{SAMPLE_OWNER}/{name}", "visibility": visibility,
              "policy": policy, "status": status, **extras}
             for name, visibility, policy, status, extras in SAMPLE_FORKS]
    inventory = empty_inventory(SAMPLE_OWNER)
    # The monitor ran first, so the sync result is the newest observation.
    runs = (("monitor", "2026-01-01T02:23:00+00:00", forks),
            ("sync", "2026-01-01T02:43:00+00:00",
             [fork for fork in forks if fork["policy"] == "auto-sync"]))
    for run_id, (kind, checked_at, entries) in enumerate(runs, start=1):
        inventory = merge_inventory(
            inventory, {"owner": SAMPLE_OWNER, "checked_at": checked_at,
                        "apply_sync": kind == "sync", "repositories": entries},
            kind=kind, run_id=run_id, conclusion="success")
    return inventory


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", help=f"Look and feel (default: {SETTINGS_FILE}, if present)")
    parser.add_argument("--inventory", default="fork-inventory.json")
    parser.add_argument("--sample", action="store_true",
                        help="Use sample forks that fill every section")
    parser.add_argument("--out", default="dashboard-preview", help="Output directory")
    args = parser.parse_args(argv)
    source = Path(args.inventory)
    try:
        settings = load_settings(args.settings)
        if args.sample or not source.exists():
            inventory, label = sample_inventory(), "sample forks"
        else:
            inventory, label = json.loads(source.read_text(encoding="utf-8")), str(source)
            if (not isinstance(inventory, dict)
                    or inventory.get("schema_version") != SCHEMA_VERSION):
                raise ConfigError(f"{source} is not a supported inventory")
    except (ConfigError, OSError, ValueError) as exc:
        print(f"Preview failed: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in {
        "fork-overview.svg": render_overview(inventory, settings),
        "fork-inventory.svg": render_inventory(inventory, settings),
        "index.html": PAGE,
    }.items():
        (out / name).write_text(data, encoding="utf-8")
    print(f"Preview of {label}: open {out / 'index.html'} in a browser")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
