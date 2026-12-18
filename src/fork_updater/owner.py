import os
import re
from collections.abc import Mapping

from .config import ConfigError

OWNER_ENV = "GITHUB_REPOSITORY_OWNER"
_OWNER_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")


def resolve_owner(
    explicit: str | None = None, env: Mapping[str, str] | None = None
) -> str:
    if explicit is None:
        source = os.environ if env is None else env
        explicit = source.get(OWNER_ENV) or None
    if explicit is None:
        raise ConfigError(f"cannot determine owner: pass --owner or set {OWNER_ENV}")
    if not _OWNER_PATTERN.fullmatch(explicit):
        raise ConfigError(f"invalid owner: {explicit!r}")
    return explicit
