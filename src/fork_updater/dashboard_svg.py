"""Deterministic, GitHub-friendly SVG drawings of the inventory.

Colors, text sizes, columns, titles, labels, and order come from Settings
(see dashboard_settings.py). Positions below are derived from the text sizes.
"""
from html import escape

from .dashboard_settings import DEFAULT_SETTINGS
from .inventory import latest_snapshot
from .statuses import NEEDS_REVIEW, REVIEW_STATUSES


ALLOW_ICON = "\u2605"  # star beside forks that allow workflow changes
PLACEHOLDER_TEXT = "No observations yet — run the Daily fork monitor"
# GitHub shows a repository README in a column about 840 px wide. Drawing the
# images at that width keeps one SVG pixel close to one CSS pixel, so text sizes
# match the text around the image.
WIDTH = 840
MARGIN = 24
PADDING = 16
CARD_GAP = 18
FORK_GAP = 12
FONTS = "-apple-system,BlinkMacSystemFont,Segoe UI,Arial,sans-serif"
# Which color role (a Colors field) each status and inventory section uses.
STATUS_ROLES = {
    "identical": "up_to_date", "synced": "up_to_date", "current": "up_to_date",
    "behind": "behind", "ahead": "ahead", "diverged": "attention",
    "unrelated": "attention", "unavailable": "attention", "blocked": "attention",
    "error": "error", "ignored": "muted", NEEDS_REVIEW: "needs_review",
}
SECTION_ROLES = {
    "private_manual_sync": "behind",
    "private_needs_check": "attention",
    "review_required": "attention",
    "diverged": "attention",
    "behind": "behind",
    "ahead": "ahead",
    "recently_synced": "up_to_date",
    "private_monitor_only": "private",
    "up_to_date": "up_to_date",
    "other": "muted",
}


def _char_width(char):
    """Upper-bound glyph width in ems for the sans-serif fonts in the stack."""
    if char in " .,:;'|!()[]/-ijltfrI\u00a0\u00b7":
        return 0.4
    if char in "mwMW@%" or ord(char) > 127:
        return 1.0
    return 0.76 if char.isupper() else 0.62


def _wrap(value, width, size):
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


def _fit(value, width, size):
    """Keep text that fits at typical glyph widths as written; wrap the rest."""
    if not value.strip():
        return []
    if sum(map(_char_width, value)) * size * 0.85 <= width:
        return [value]
    return _wrap(value, width, size)


class _Canvas:
    """Collects SVG elements drawn in the colors and sizes of one Settings."""

    def __init__(self, settings):
        self.colors = settings.colors
        self.sizes = settings.text_sizes
        self.line_height = round(self.sizes.body * 1.5)
        self.pieces = []

    def text(self, x, y, value, *, size=None, color=None, weight=400,
             anchor="start", suffix=""):
        self.pieces.append(
            f'<text x="{x}" y="{y}" font-size="{size or self.sizes.body}" '
            f'fill="{color or self.colors.text}" '
            f'font-weight="{weight}" text-anchor="{anchor}" '
            f'font-family="{FONTS}">'
            f'{escape(str(value), quote=True)}{suffix}</text>')

    def lines(self, x, y, lines, *, size=None, **style):
        """Draw lines downward from baseline y; return the last baseline used."""
        step = round(size * 1.5) if size else self.line_height
        for number, line in enumerate(lines):
            self.text(x, y + number * step, line, size=size, **style)
        return y + max(len(lines) - 1, 0) * step

    def card(self, x, y, width, height, *, radius, border=False):
        stroke = f' stroke="{self.colors.border}"' if border else ""
        self.pieces.append(f'<rect x="{x}" y="{y}" width="{width}" height="{height}" '
                           f'rx="{radius}" fill="{self.colors.card}"{stroke}/>')

    def header(self, title, subtitle):
        """Draw the title and muted subtitle; return the last baseline used."""
        size, room = self.sizes.title, WIDTH - 2 * MARGIN
        y = self.lines(MARGIN, 20 + size, _fit(title, room, size), size=size, weight=600)
        lines = _fit(subtitle, room, self.sizes.body)
        if not lines:
            return y
        return self.lines(MARGIN, y + 14 + self.sizes.body, lines, color=self.colors.muted)

    def svg(self, height, title):
        content = "\n".join(self.pieces)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
            f'width="{WIDTH}" height="{height}" role="img" '
            f'aria-label="{escape(title, quote=True)}">\n'
            f'<rect width="{WIDTH}" height="{height}" rx="18" '
            f'fill="{self.colors.background}"/>\n'
            f'<rect x="1" y="1" width="{WIDTH - 2}" height="{height - 2}" '
            f'rx="17" fill="none" stroke="{self.colors.border}"/>\n'
            f'{content}\n</svg>\n'
        )


def _date(metadata):
    if metadata is None:
        return "Awaiting first run"
    return str(metadata["checked_at"]).replace("T", " ")[:16] + " UTC"


def _status_cards(inventory):
    """Return {card name: (value, color role, [(count, caption, color role)])}."""
    monitor = inventory.get("monitor") or {}
    sync = inventory.get("sync") or {}
    observed = bool(monitor or sync)
    forks = [(repo.get("visibility"), latest_snapshot(repo))
             for repo in inventory["repositories"]]

    def count(statuses, visibility=None):
        return sum(latest.get("status") in statuses for seen, latest in forks
                   if visibility in (None, seen))

    def total(visibility):
        return sum(seen == visibility for seen, _ in forks)

    monitoring = sum(latest.get("policy") == "monitor" for _, latest in forks)
    results = sync.get("counts", {})
    failed = results.get("blocked", 0) + results.get("error", 0)
    cards = {
        "discovered": (len(forks) if observed else None, "text", [
            (monitoring, "monitoring", "private"),
            (count({"ahead", "ignored"}), "other", "muted")]),
        "public": (total("public") if observed else None, "public", [
            (count({"behind"}, "public"), "behind", "behind"),
            (count({"identical", "current", "synced"}, "public"), "up to date",
             "up_to_date")]),
        "private": (total("private") if observed else None, "private", [
            (count({"behind"}, "private"), "behind", "behind"),
            (count(REVIEW_STATUSES | {"diverged"}, "private"), "needs check",
             "attention")]),
        "synced": (results.get("synced", 0) if sync.get("conclusion") == "success"
                   else None, "up_to_date", []),
        "blocked": (failed if sync else None, "attention", []),
        "review": (monitor.get("review_needed", 0) if monitor else None, "attention", []),
    }
    return observed, cards


def render_overview(inventory, settings=DEFAULT_SETTINGS):
    canvas, block = _Canvas(settings), settings.status
    colors, sizes, step = canvas.colors, canvas.sizes, canvas.line_height
    observed, data = _status_cards(inventory)
    y = canvas.header(block.title, block.subtitle) + 24
    width = (WIDTH - 2 * MARGIN - (block.columns - 1) * CARD_GAP) // block.columns
    room = width - 2 * PADDING
    for start in range(0, len(block.cards), block.columns):
        row = []
        for name in block.cards[start:start + block.columns]:
            value, role, counts = data[name]
            captions = [
                (line, getattr(colors, caption_role) if number and observed else colors.muted)
                for number, caption, caption_role in counts
                for line in _fit(f'{number if observed else "—"} {caption}', room, sizes.body)
            ]
            row.append((_fit(block.labels[name], room, sizes.body),
                        "—" if value is None else value, getattr(colors, role), captions))
        # Values line up across a row even when one label needs more lines.
        value_y = (y + 14 + sizes.body + step * (max(len(card[0]) for card in row) - 1)
                   + 8 + sizes.value)
        bottom = value_y + 22 + step * max(len(card[3]) for card in row)
        for column, (label, value, color, captions) in enumerate(row):
            left = MARGIN + column * (width + CARD_GAP)
            canvas.card(left, y, width, bottom - y, radius=12, border=True)
            canvas.lines(left + PADDING, y + 14 + sizes.body, label, color=colors.muted)
            canvas.text(left + PADDING, value_y, value, size=sizes.value,
                        color=color, weight=600)
            for number, (line, color) in enumerate(captions, start=1):
                canvas.text(left + PADDING, value_y + 4 + number * step, line,
                            color=color, weight=600)
        y = bottom + CARD_GAP
    y += 2 + sizes.body
    sync = inventory.get("sync")
    canvas.text(MARGIN, y, f'Monitor: {_date(inventory.get("monitor"))}')
    y += step
    canvas.text(MARGIN, y, f'Sync: {_date(sync)}')
    if sync:
        result = sync["conclusion"].upper()
        color = colors.up_to_date if result == "SUCCESS" else colors.attention
        canvas.text(WIDTH - MARGIN, y, f'Last sync job: {result}',
                    color=color, weight=600, anchor="end")
    note = _fit(block.note, WIDTH - 2 * MARGIN, sizes.body)
    if note:
        y = canvas.lines(MARGIN, y + step + 12, note, color=colors.muted)
    return canvas.svg(y + 28, "Fork updater overview")


def _placeholder(heading, aria_title):
    canvas = _Canvas(DEFAULT_SETTINGS)
    canvas.text(MARGIN, 44, heading, size=canvas.sizes.title, weight=600)
    canvas.text(MARGIN, 84, PLACEHOLDER_TEXT, color=canvas.colors.muted)
    return canvas.svg(160, aria_title)


def render_placeholder_overview():
    """Neutral overview shown before the first monitor run."""
    return _placeholder("Fork updater", "Fork updater overview")


def render_placeholder_inventory():
    """Neutral inventory shown before the first monitor run."""
    return _placeholder("Fork inventory", "Discovered fork inventory")


def _section(repo):
    """Name the inventory section (a SECTION_ROLES key) that a fork belongs in."""
    newest = latest_snapshot(repo)
    status = newest.get("status")
    if repo.get("visibility") == "private":
        if status == "behind" and newest.get("policy") != "auto-sync":
            return "private_manual_sync"
        if status in REVIEW_STATUSES or status == "diverged":
            return "private_needs_check"
        if status == "synced":
            return "recently_synced"
        if status == "behind":
            return "behind"
        return "private_monitor_only"
    if status in REVIEW_STATUSES:
        return "review_required"
    if status in {"diverged", "behind", "ahead"}:
        return status
    if status == "synced":
        return "recently_synced"
    if status in {"identical", "current"}:
        return "up_to_date"
    return "other"


def _fork_card(repo, room, settings):
    """Return the status color, icon, and wrapped name and detail lines."""
    colors, size = settings.colors, settings.text_sizes.body
    mon = repo.get("monitor") or {}
    sync = repo.get("sync") or {}
    newest = latest_snapshot(repo)
    summary = (f'{repo.get("visibility", "unknown")} · '
               f'{mon.get("policy") or sync.get("policy") or "monitor"} · '
               f'monitor {mon.get("status", "—")} · sync {sync.get("status", "—")}')
    if "behind_by" in mon:
        summary += f' · {mon["behind_by"]} behind'
    if newest.get("reason"):
        summary += " · " + " ".join(str(newest["reason"]).split())
    mode = (newest.get("workflow_changes") or sync.get("workflow_changes")
            or mon.get("workflow_changes"))
    icon = (f'<tspan dx="7" fill="{colors.star}">'
            f'{ALLOW_ICON}<title>workflow changes allowed</title></tspan>'
            if mode == "allow" else "")
    color = getattr(colors, STATUS_ROLES.get(newest.get("status"), "muted"))
    # Leave room for the semibold weight and the icon after the name.
    names = _wrap(repo["repository"], room * 0.9, size)
    return color, icon, names, _wrap(summary, room, size)


def render_inventory(inventory, settings=DEFAULT_SETTINGS):
    canvas, block = _Canvas(settings), settings.inventory
    colors, sizes, step = canvas.colors, canvas.sizes, canvas.line_height
    repos = inventory["repositories"]
    groups = {}
    for repo in repos:
        groups.setdefault(_section(repo), []).append(repo)
    shown = [name for name in block.sections if name in groups]
    hidden = len(repos) - sum(len(groups[name]) for name in shown)
    subtitle = f'{len(repos)} repositories · last monitor: {_date(inventory.get("monitor"))}'
    if hidden:
        # Say so, because a hidden section could hold forks that need attention.
        subtitle += f" · {hidden} not shown"
    y = canvas.header(block.title, subtitle)
    if not shown:
        y = canvas.lines(MARGIN, y + 48, [
            "Every section with forks is hidden in the dashboard settings." if repos
            else "Awaiting the first published monitor report."], color=colors.muted)
        return canvas.svg(y + 38, "Discovered fork inventory")
    width = (WIDTH - 2 * MARGIN - (block.columns - 1) * FORK_GAP) // block.columns
    indent = 36
    y += 28
    for name in shown:
        items = groups[name]
        heading = _fit(f"{block.labels[name]}  ·  {len(items)}",
                       WIDTH - 2 * MARGIN, sizes.section)
        y = canvas.lines(MARGIN, y + sizes.section, heading, size=sizes.section,
                         color=getattr(colors, SECTION_ROLES[name]), weight=600) + 16
        for start in range(0, len(items), block.columns):
            row = [_fork_card(repo, width - indent - PADDING, settings)
                   for repo in items[start:start + block.columns]]
            height = 12 + step - sizes.body + step * max(
                len(names) + len(details) for _, _, names, details in row)
            for column, (color, icon, names, details) in enumerate(row):
                left = MARGIN + column * (width + FORK_GAP)
                canvas.card(left, y, width, height, radius=7)
                baseline = y + 12 + sizes.body
                canvas.pieces.append(
                    f'<circle cx="{left + 18}" cy="{baseline - round(sizes.body * 0.375)}" '
                    f'r="6" fill="{color}"/>')
                for number, line in enumerate(names, start=1):
                    canvas.text(left + indent, baseline, line, weight=600,
                                suffix=icon if number == len(names) else "")
                    baseline += step
                canvas.lines(left + indent, baseline, details, color=colors.muted)
            y += height + FORK_GAP
        bottom = y - FORK_GAP
        y += 12
    return canvas.svg(bottom + MARGIN, "Discovered fork inventory")
