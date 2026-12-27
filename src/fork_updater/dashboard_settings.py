"""Validated, optional look-and-feel settings for the generated dashboard.

Users personalize the dashboard in dashboard.yml, never in this file, so that
template updates cannot conflict with their choices. Every setting is optional
and falls back to the default below. Settings only affect the drawing: they
never change policies, reports, or the inventory.
"""
from dataclasses import dataclass, field, fields
from pathlib import Path
import re
import unicodedata

import yaml

from .config import ConfigError, _UniqueLoader


SETTINGS_FILE = "dashboard.yml"
MAX_TEXT = 200
EMOJI_JOINER = "\u200d"
_HEX_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")

STATUS_TITLE = "Fork Status"
INVENTORY_TITLE = "Fork Inventory"
CARD_LABELS = {
    "discovered": "Discovered forks",
    "public": "Public",
    "private": "Private",
    "synced": "Synced on last run",
    "blocked": "Sync: blocked/error",
    "review": "Monitor: review",
}
SECTION_LABELS = {
    "private_manual_sync": "PRIVATE / MANUAL SYNC",
    "private_needs_check": "PRIVATE / NEEDS CHECK",
    "review_required": "REVIEW REQUIRED",
    "diverged": "DIVERGED / NEEDS REVIEW",
    "behind": "BEHIND UPSTREAM",
    "ahead": "AHEAD / LOCAL CHANGES",
    "recently_synced": "RECENTLY SYNCHRONIZED",
    "private_monitor_only": "PRIVATE / MONITOR ONLY",
    "up_to_date": "UP TO DATE",
    "other": "OTHER / MONITORING",
}


@dataclass(frozen=True)
class Colors:
    """Each color is defined once, by the role it plays."""
    background: str = "#0b1220"
    card: str = "#172337"
    border: str = "#334155"
    text: str = "#e2e8f0"
    muted: str = "#94a3b8"
    up_to_date: str = "#34d399"
    behind: str = "#fbbf24"
    ahead: str = "#60a5fa"
    attention: str = "#fb923c"
    needs_review: str = "#f472b6"
    error: str = "#f87171"
    public: str = "#38bdf8"
    private: str = "#a78bfa"
    star: str = "#fbbf24"


def _size(default, low, high):
    return field(default=default, metadata={"range": (low, high)})


@dataclass(frozen=True)
class TextSizes:
    """Pixels. The defaults match GitHub's own h1-h3 and body text."""
    title: int = _size(24, 12, 40)
    section: int = _size(20, 12, 32)
    body: int = _size(16, 12, 24)
    value: int = _size(32, 16, 48)


@dataclass(frozen=True)
class StatusBlock:
    columns: int = _size(3, 1, 4)
    title: str = STATUS_TITLE
    subtitle: str = field(
        default="Automatically discovered · guarded fast-forward synchronization",
        metadata={"blank": True})
    note: str = field(
        default="An inventory is informational. Private synchronization always "
                "requires explicit policy opt-in.",
        metadata={"blank": True})
    cards: tuple[str, ...] = tuple(CARD_LABELS)
    labels: dict[str, str] = field(default_factory=lambda: dict(CARD_LABELS))


@dataclass(frozen=True)
class InventoryBlock:
    columns: int = _size(2, 1, 3)
    title: str = INVENTORY_TITLE
    sections: tuple[str, ...] = tuple(SECTION_LABELS)
    labels: dict[str, str] = field(default_factory=lambda: dict(SECTION_LABELS))


@dataclass(frozen=True)
class Settings:
    colors: Colors = field(default_factory=Colors)
    text_sizes: TextSizes = field(default_factory=TextSizes)
    status: StatusBlock = field(default_factory=StatusBlock)
    inventory: InventoryBlock = field(default_factory=InventoryBlock)


DEFAULT_SETTINGS = Settings()


def _mapping(value, where, allowed):
    """Return a mapping with known keys. An empty group means "all defaults"."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a group of 'name: value' lines")
    unknown = sorted(map(str, set(value) - set(allowed)))
    if unknown:
        raise ConfigError(f"unknown setting(s) in {where}: {', '.join(unknown)}; "
                          f"allowed: {', '.join(allowed)}")
    return value


def _color(value, where):
    if not isinstance(value, str) or not _HEX_COLOR.fullmatch(value):
        raise ConfigError(f"{where} must be a hex color in quotes, such as \"#0b1220\"")
    return value


def _integer(value, where, bounds):
    low, high = bounds
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{where} must be a whole number from {low} to {high}")
    return value


def _label(value, where, blank=False):
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be text; put it in quotes")
    if len(value) > MAX_TEXT:
        raise ConfigError(f"{where} must be at most {MAX_TEXT} characters, not {len(value)}")
    if "\n" in value or "\r" in value:
        raise ConfigError(f"{where} must be on one line")
    for char in value:
        # isprintable() also refuses two harmless kinds: non-breaking and other
        # wide or narrow spaces, and the joiner inside emoji such as a family.
        if not (char.isprintable() or char == EMOJI_JOINER
                or unicodedata.category(char) == "Zs"):
            raise ConfigError(f"{where} contains an unsupported hidden character "
                              f"(U+{ord(char):04X}); delete it")
    if not blank and not value.replace(EMOJI_JOINER, "").strip():
        raise ConfigError(f"{where} must not be blank")
    return value


def _names(value, where, allowed):
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where} must be a list with at least one of: {', '.join(allowed)}")
    for name in value:
        if not isinstance(name, str) or name not in allowed:
            raise ConfigError(f"unknown name in {where}: {name}; "
                              f"allowed: {', '.join(allowed)}")
    if len(set(value)) != len(value):
        raise ConfigError(f"{where} lists a name twice")
    return tuple(value)


def _group(kind, raw, where):
    """Build one settings group, checking each value by the type of its default."""
    defaults = kind()
    known = {item.name: item for item in fields(kind)}
    values = {}
    for name, value in _mapping(raw, where, known).items():
        path, default, metadata = f"{where}.{name}", getattr(defaults, name), known[name].metadata
        if kind is Colors:
            values[name] = _color(value, path)
        elif isinstance(default, int):
            values[name] = _integer(value, path, metadata["range"])
        elif isinstance(default, str):
            values[name] = _label(value, path, metadata.get("blank", False))
        elif isinstance(default, tuple):
            values[name] = _names(value, path, default)
        else:
            given = _mapping(value, path, default)
            values[name] = default | {
                key: _label(text, f"{path}.{key}") for key, text in given.items()}
    return kind(**values)


def parse_settings(text):
    try:
        raw = yaml.load(text, Loader=_UniqueLoader)
    except (yaml.YAMLError, TypeError, ValueError) as exc:
        raise ConfigError(f"{SETTINGS_FILE}: {exc}") from exc
    groups = {item.name: item.default_factory for item in fields(Settings)}
    try:
        return Settings(**{name: _group(groups[name], value, name)
                           for name, value in _mapping(raw, "the file", groups).items()})
    except ConfigError as exc:
        raise ConfigError(f"{SETTINGS_FILE}: {exc}") from exc


def load_settings(path=None):
    """Read settings. Only the default file may be missing; a named one may not."""
    source = Path(path or SETTINGS_FILE)
    if path is None and not source.exists():
        return DEFAULT_SETTINGS
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {source}: {exc}") from exc
    return parse_settings(text)
