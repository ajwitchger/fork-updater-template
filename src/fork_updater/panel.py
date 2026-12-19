"""Fork control panel: render the issue body, parse it back, and apply edits."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

import yaml

from .config import Config, ConfigError, load_config
from .owner import resolve_owner

PANEL_TITLE = "Fork control panel"
PANEL_LABEL = "fork-control-panel"
MAX_BODY = 60000

_HEADER_RE = re.compile(r"^<!-- fork-control-panel v1 config=([0-9a-f]{12}) forks=(\d+) -->$")
_DEFAULT_RE = re.compile(
    r"^- \[( |x|X)\] Auto-sync new public forks by default <!-- panel:default -->$")
_MARKER_RE = re.compile(r"<!-- fork:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+) -->\s*$")
_AUTO_RE = re.compile(r"^\s+- \[( |x|X)\] Auto-sync\s*$")
_IGNORE_RE = re.compile(r"^\s+- \[( |x|X)\] Ignore\s*$")

_INTRO = (
    "Tick a box to change how a fork is handled. Leave both boxes clear to monitor "
    "only. Changes are saved to `repositories.yml` and confirmed in a comment, usually "
    "within two minutes. Only the repository owner's edits are applied.")
_PRIVATE_WARNING = (
    "> [!WARNING]\n"
    "> Ticking Auto-sync on a private fork lets your GitHub App write to that "
    "private repository.")
_PLAIN_STATUSES = frozenset(
    {"identical", "ignored", "unavailable", "unrelated", "blocked", "error"})


class PanelError(ValueError):
    pass


@dataclass(frozen=True)
class Row:
    name: str
    visibility: str
    policy: str
    status: str


@dataclass(frozen=True)
class PanelState:
    config_sha: str
    fork_count: int
    default_auto_sync: bool
    rows: dict[str, tuple[str, bool, bool]]


def config_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _status_text(monitor) -> str:
    if not isinstance(monitor, dict):
        return "not checked yet"
    status = monitor.get("status")
    behind = monitor.get("behind_by", 0)
    ahead = monitor.get("ahead_by", 0)
    if status == "behind":
        return f"behind {behind}"
    if status == "ahead":
        return f"ahead {ahead}"
    if status == "diverged":
        return f"diverged (ahead {ahead}, behind {behind})"
    if status in _PLAIN_STATUSES:
        return status
    return "unknown"


def _key_spellings(config_text: str | None) -> dict[str, str]:
    """Map lowercased repository keys to their spelling in repositories.yml."""
    if not config_text:
        return {}
    try:
        raw = yaml.safe_load(config_text)
    except yaml.YAMLError:
        return {}
    entries = raw.get("repositories") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        return {}
    return {key.lower(): key for key in entries if isinstance(key, str)}


def panel_rows(config: Config, inventory: dict, *, owner: str, instance_public: bool,
               config_text: str | None = None) -> list[Row]:
    """Rows for the panel. `config_text` (optional) recovers the yml spelling of
    config-only entries; without it they use the lowercased key."""
    spelling = _key_spellings(config_text)
    public: dict[str, Row] = {}
    private: dict[str, Row] = {}
    for item in inventory.get("repositories", []):
        name = item["repository"]
        key = name.lower()
        status = _status_text(item.get("monitor"))
        if item.get("visibility") == "public":
            if name.split("/")[0].lower() == owner.lower():
                public[key] = Row(name, "public", config.for_repo(name).policy, status)
        elif item.get("visibility") == "private":
            policy = config.policies.get(key)
            effective = policy.policy if policy and policy.private else "monitor"
            private[key] = Row(name, "private", effective, status)
    for key, policy in config.policies.items():
        if key in public or key in private:
            continue
        name = spelling.get(key, key)
        if policy.private:
            private[key] = Row(name, "private", policy.policy, "not checked yet")
        else:
            public[key] = Row(name, "public", policy.policy, "not checked yet")
    rows = sorted(public.values(), key=lambda row: row.name.lower())
    if not instance_public:
        rows += sorted(private.values(), key=lambda row: row.name.lower())
    return rows


def _row_lines(row: Row) -> list[str]:
    auto = "x" if row.policy == "auto-sync" else " "
    ignore = "x" if row.policy == "ignore" else " "
    return [f"- **{row.name}** · {row.status} <!-- fork:{row.name} -->",
            f"  - [{auto}] Auto-sync",
            f"  - [{ignore}] Ignore"]


def _section(rows: list[Row]) -> list[str]:
    if not rows:
        return ["_No forks yet._"]
    lines: list[str] = []
    for row in rows:
        lines.extend(_row_lines(row))
    return lines


def render_panel(config: Config, inventory: dict, *, owner: str, instance_public: bool,
                 config_text: str) -> str:
    rows = panel_rows(config, inventory, owner=owner, instance_public=instance_public,
                      config_text=config_text)
    default = "x" if config.default_policy == "auto-sync" else " "
    lines = [
        f"<!-- fork-control-panel v1 config={config_sha(config_text)} forks={len(rows)} -->",
        _INTRO,
        "",
        f"- [{default}] Auto-sync new public forks by default <!-- panel:default -->",
        "",
        "### Public forks",
        "",
        *_section([row for row in rows if row.visibility == "public"]),
    ]
    if not instance_public:
        lines += ["", "### Private forks", "", _PRIVATE_WARNING, "",
                  *_section([row for row in rows if row.visibility == "private"])]
    body = "\n".join(lines) + "\n"
    if len(body) > MAX_BODY:
        raise PanelError(
            f"panel body is {len(body)} characters; the limit is {MAX_BODY} "
            f"({len(rows)} forks)")
    return body


def parse_panel(body: str) -> PanelState:
    lines = body.replace("\r\n", "\n").split("\n")
    header = _HEADER_RE.match(lines[0]) if lines else None
    if not header:
        raise PanelError("missing or malformed panel header")
    default_auto_sync = None
    rows: dict[str, tuple[str, bool, bool]] = {}
    index = 1
    while index < len(lines):
        line = lines[index]
        index += 1
        default = _DEFAULT_RE.match(line)
        if default:
            default_auto_sync = default.group(1) in "xX"
            continue
        if "<!-- fork:" not in line:
            continue
        marker = _MARKER_RE.search(line)
        if not marker:
            raise PanelError(f"malformed row marker: {line.strip()}")
        name = marker.group(1)
        key = name.lower()
        if key in rows:
            raise PanelError(f"duplicate row: {name}")
        boxes = []
        for pattern in (_AUTO_RE, _IGNORE_RE):
            while index < len(lines) and not lines[index].strip():
                index += 1
            match = pattern.match(lines[index]) if index < len(lines) else None
            if not match:
                raise PanelError(f"row {name} is missing its Auto-sync and Ignore checkboxes")
            boxes.append(match.group(1) in "xX")
            index += 1
        rows[key] = (name, boxes[0], boxes[1])
    if default_auto_sync is None:
        raise PanelError("missing the default-policy checkbox")
    fork_count = int(header.group(2))
    if len(rows) != fork_count:
        raise PanelError(f"header says {fork_count} forks but the body has {len(rows)}")
    return PanelState(header.group(1), fork_count, default_auto_sync, rows)


_STALE_ERROR = "the panel was out of date because repositories.yml changed after it was drawn"
_PRIVATE_WRITE_ERROR = "this repository is public, so the panel cannot change private forks"


@dataclass(frozen=True)
class ApplyResult:
    new_text: str | None
    changes: list[str]
    error: str | None


def _load_text(text: str, *, owner: str) -> Config:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "repositories.yml")
        path.write_text(text, encoding="utf-8")
        return load_config(path, owner=owner)


def _serialize(config_text: str, defaults: dict, default: str, entries: dict) -> str:
    header = []
    for line in config_text.splitlines():
        if line.strip() and not line.startswith("#"):
            break
        header.append(line + "\n")
    ordered = dict(sorted(entries.items(), key=lambda item: item[0].lower()))
    body = yaml.safe_dump({"defaults": {**defaults, "policy": default},
                           "repositories": ordered},
                          sort_keys=False, default_flow_style=False)
    return "".join(header) + body


def apply_panel(body: str, config_text: str, inventory: dict, *, owner: str,
                instance_public: bool) -> ApplyResult:
    """Compute the new repositories.yml from an edited panel body.

    Raises ConfigError when the current `config_text` is invalid."""
    config = _load_text(config_text, owner=owner)
    try:
        state = parse_panel(body)
    except PanelError as exc:
        return ApplyResult(None, [], str(exc))
    if state.config_sha != config_sha(config_text):
        return ApplyResult(None, [], _STALE_ERROR)
    known = {row.name.lower(): row for row in panel_rows(
        config, inventory, owner=owner, instance_public=instance_public,
        config_text=config_text)}
    changed: dict[str, str] = {}
    for key, (display, auto, ignore) in state.rows.items():
        if key not in known:
            return ApplyResult(None, [], f"{display} is not a fork this panel knows about")
        if auto and ignore:
            return ApplyResult(None, [], f"{display} has both Auto-sync and Ignore ticked")
        desired = "auto-sync" if auto else "ignore" if ignore else "monitor"
        if desired != known[key].policy:
            changed[key] = desired
    old_default = config.default_policy
    new_default = "auto-sync" if state.default_auto_sync else "monitor"
    if not changed and new_default == old_default:
        return ApplyResult(None, [], None)

    raw = yaml.safe_load(config_text)
    entries = dict(raw["repositories"])
    spelling = {name.lower(): name for name in entries}

    def write(key: str, policy: str, *, removable: bool, private: bool = False) -> None:
        """Set only the entry's policy; drop the entry only when nothing else is in it."""
        name = spelling.get(key, known[key].name)
        entry = dict(entries.get(name) or {})
        if removable and not set(entry) - ({"policy", "private"} if private else {"policy"}):
            entries.pop(name, None)
            return
        entry["policy"] = policy
        if private:
            entry["private"] = True
        entries[name] = entry

    for key, row in known.items():
        if row.visibility != "public":
            continue
        policy = changed.get(key)
        if policy is None:
            if new_default == old_default:
                continue
            policy = row.policy
        write(key, policy, removable=policy == new_default)
    for key, policy in changed.items():
        if known[key].visibility != "private":
            continue
        if policy == "monitor":
            write(key, policy, removable=True, private=True)
            continue
        if instance_public:
            return ApplyResult(None, [], _PRIVATE_WRITE_ERROR)
        write(key, policy, removable=False, private=True)

    new_text = _serialize(config_text, raw["defaults"], new_default, entries)
    try:
        _load_text(new_text, owner=owner)
    except ConfigError as exc:
        return ApplyResult(None, [], str(exc))
    changes = []
    if new_default != old_default:
        changes.append(f"default for new public forks: {old_default} → {new_default}")
    changes += [f"{known[key].name}: {known[key].policy} → {policy}"
                for key, policy in changed.items()]
    return ApplyResult(new_text, changes, None)


def format_comment(result: ApplyResult) -> str:
    if result.error:
        return (f"No changes were made: {result.error}. The panel has been refreshed "
                "from repositories.yml; please make your change again.")
    if result.changes:
        bullets = "\n".join(f"- {change}" for change in result.changes)
        return ("Saved these changes to repositories.yml:\n\n"
                f"{bullets}\n\nThey take effect on the next scheduled run.\n")
    return ""


def _read_inventory(path: str, owner: str) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"owner": owner, "repositories": []}
    return json.loads(text)


def lost_ticks(current_body: str, fresh_body: str) -> bool:
    """True when refreshing the panel could discard a tick in `current_body`.

    A tick is lost when the current body has a box ticked (a row's Auto-sync
    or Ignore, or the default line) that the fresh render lacks for the same
    row or default. Bodies that cannot be parsed count as possibly losing
    ticks."""
    try:
        current = parse_panel(current_body)
        fresh = parse_panel(fresh_body)
    except PanelError:
        return True
    if current.default_auto_sync and not fresh.default_auto_sync:
        return True
    for key, (_, auto, ignore) in current.rows.items():
        if not (auto or ignore):
            continue
        _, fresh_auto, fresh_ignore = fresh.rows.get(key, ("", False, False))
        if (auto and not fresh_auto) or (ignore and not fresh_ignore):
            return True
    return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    lost = commands.add_parser(
        "lost-ticks", help="Exit 0 if refreshing would discard ticks in --body, "
        "else 1")
    lost.add_argument("--body", required=True, help="Current issue body")
    lost.add_argument("--fresh", required=True, help="Freshly rendered panel")
    for name in ("render", "apply"):
        command = commands.add_parser(name)
        command.add_argument("--config", required=True)
        command.add_argument("--inventory", required=True,
                             help="Missing file counts as no forks")
        command.add_argument("--owner", help="Account that owns the forks "
                             "(default: GITHUB_REPOSITORY_OWNER)")
        command.add_argument("--instance-public", action="store_true",
                             help="Treat the instance repo as public: omit private forks")
        if name == "render":
            command.add_argument("--output", required=True)
        else:
            command.add_argument("--body", required=True)
            command.add_argument("--comment-out", required=True)
            command.add_argument("--dry-run", action="store_true",
                                 help="Write the comment but leave --config unchanged")
    args = parser.parse_args(argv)
    if args.command == "lost-ticks":
        try:
            current = Path(args.body).read_text(encoding="utf-8")
            fresh = Path(args.fresh).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Cannot read panel body: {exc}", file=sys.stderr)
            return 0
        return 0 if lost_ticks(current, fresh) else 1
    try:
        owner = resolve_owner(args.owner)
        config_text = Path(args.config).read_text(encoding="utf-8")
        inventory = _read_inventory(args.inventory, owner)
        if args.command == "render":
            config = _load_text(config_text, owner=owner)
            try:
                body = render_panel(config, inventory, owner=owner,
                                    instance_public=args.instance_public,
                                    config_text=config_text)
            except PanelError as exc:
                print(f"Panel render failed: {exc}", file=sys.stderr)
                return 1
            Path(args.output).write_text(body, encoding="utf-8")
            return 0
        body = Path(args.body).read_text(encoding="utf-8")
        result = apply_panel(body, config_text, inventory, owner=owner,
                             instance_public=args.instance_public)
    except (ConfigError, OSError) as exc:
        print(f"Configuration invalid: {exc}", file=sys.stderr)
        return 2
    if result.new_text is not None and not args.dry_run:
        Path(args.config).write_text(result.new_text, encoding="utf-8")
    Path(args.comment_out).write_text(format_comment(result), encoding="utf-8")
    return 3 if result.error else 0


if __name__ == "__main__":
    raise SystemExit(main())
