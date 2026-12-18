"""Strict policies: public forks use the configured default; private opt-in is explicit."""
from dataclasses import dataclass
from pathlib import Path
import re

import yaml


POLICIES = frozenset({"monitor", "auto-sync", "ignore"})


class ConfigError(ValueError):
    pass


class _UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise ConfigError(f"duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


_UniqueLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping
)


@dataclass(frozen=True)
class RepoPolicy:
    policy: str = "monitor"
    private: bool = False


@dataclass(frozen=True)
class Config:
    default_policy: str
    policies: dict[str, RepoPolicy]

    def for_repo(self, full_name: str) -> RepoPolicy:
        return self.policies.get(full_name.lower(), RepoPolicy(self.default_policy))

    def private_auto_sync_repositories(self) -> tuple[str, ...]:
        return tuple(sorted(name for name, policy in self.policies.items()
                            if policy.private and policy.policy == "auto-sync"))


def load_config(path: str | Path, *, owner: str) -> Config:
    try:
        raw = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_UniqueLoader)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(str(exc)) from exc
    if not isinstance(raw, dict) or set(raw) != {"defaults", "repositories"}:
        raise ConfigError("expected only 'defaults' and 'repositories' mappings")
    defaults = raw["defaults"]
    if (not isinstance(defaults, dict) or set(defaults) != {"policy"} or
            defaults["policy"] not in {"monitor", "auto-sync"}):
        raise ConfigError("default public-fork policy must be 'monitor' or 'auto-sync'")
    entries = raw["repositories"]
    if not isinstance(entries, dict):
        raise ConfigError("'repositories' must be a mapping")
    policies: dict[str, RepoPolicy] = {}
    for full_name, entry in entries.items():
        if not isinstance(full_name, str) or full_name.count("/") != 1:
            raise ConfigError(f"invalid repository name: {full_name!r}")
        repository_owner, name = full_name.split("/")
        if repository_owner.lower() != owner.lower() or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise ConfigError(f"repository must belong to {owner}: {full_name}")
        if not isinstance(entry, dict) or set(entry) - {"policy", "private"}:
            raise ConfigError(f"invalid configuration for {full_name}")
        policy = entry.get("policy")
        private = entry.get("private", False)
        if policy not in POLICIES or type(private) is not bool:
            raise ConfigError(f"invalid policy or private flag for {full_name}")
        key = full_name.lower()
        if key in policies:
            raise ConfigError(f"duplicate repository (case-insensitive): {full_name}")
        policies[key] = RepoPolicy(policy=policy, private=private)
    return Config(default_policy=defaults["policy"], policies=policies)
