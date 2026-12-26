"""Daily fork inventory and optional guarded synchronization."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from .config import ConfigError, RepoPolicy, load_config
from .github import CompareUnavailable, GitHub, GitHubError, NoCommonAncestor, RateLimited
from .owner import resolve_owner
from .statuses import NEEDS_REVIEW, REVIEW_STATUSES
from .sync import SyncBlocked, SyncHeld, fast_forward


MAX_TOKEN_REPOSITORIES = 500


def sync_targets(config, public_api, owner, *, instance_public=False,
                 instance_repository=""):
    """Discover public auto-sync targets and add only explicit private opt-ins.

    This same selection drives both the App token scope and the guarded run.
    Never select a private repository from automatic public discovery. A public
    instance repo never selects private repositories at all. The instance repo
    itself (``instance_repository``, ``owner/name``) is never a target, even if it
    is a fork, so sync cannot write to it.
    """
    instance = instance_repository.lower()
    selected = {}
    for repo in public_api.public_forks(owner):
        name = repo["full_name"]
        if (not isinstance(name, str) or name.count("/") != 1 or
                name.split("/", 1)[0].lower() != owner.lower()):
            raise GitHubError("unexpected repository in public fork discovery")
        if repo.get("private") or name.lower() == instance:
            continue
        policy = config.for_repo(name)
        if policy.private:
            # Process this explicit entry below, so a visibility mismatch is
            # blocked per repository by inspect rather than halting all forks.
            continue
        if policy.policy == "auto-sync":
            selected[name.lower()] = (name, policy, False)

    private_names = () if instance_public else config.private_auto_sync_repositories()
    for name in private_names:
        if name.lower() == instance:
            continue
        if name in selected:
            raise ConfigError(f"duplicate sync target: {name}")
        selected[name] = (name, config.policies[name], True)

    # The GitHub installation-token API accepts at most 500 named repositories.
    # Fail closed rather than minting a token with unspecified repository scope.
    if len(selected) > MAX_TOKEN_REPOSITORIES:
        raise ConfigError(
            f"{len(selected)} sync targets exceed the {MAX_TOKEN_REPOSITORIES}-repository "
            "App token scope limit"
        )
    return tuple(selected[name] for name in sorted(selected))


def inspect(full_name, policy, api, *, apply_sync=False, monitor_only=False,
            app_api=None, app_token="", fetch_only=False):
    item = {"repository": full_name, "policy": policy.policy,
            "workflow_changes": policy.workflow_changes}
    if policy.policy == "ignore":
        return {**item, "status": "ignored"}
    try:
        fork = api.repository(full_name)
        if fork.get("archived"):
            return {**item, "status": "ignored", "reason": "archived"}
        if not fork.get("fork"):
            return {**item, "status": "error", "reason": "not a GitHub fork"}
        if fork.get("private") and not policy.private:
            return {**item, "status": "blocked",
                    "reason": "private fork requires explicit private: true opt-in"}
        if policy.private and not fork.get("private"):
            return {**item, "status": "blocked",
                    "reason": "configured private fork is now public; review policy"}
        parent = fork.get("parent")
        if not parent or not parent.get("full_name") or not parent.get("default_branch"):
            return {**item, "status": "error", "reason": "upstream parent unavailable"}
        if not fork.get("default_branch"):
            return {**item, "status": "error", "reason": "fork default branch unavailable"}
        item.update({"upstream": parent["full_name"], "upstream_branch": parent["default_branch"],
                     "fork_branch": fork["default_branch"]})
        try:
            info = api.compare(parent["full_name"], parent["default_branch"],
                               fork["owner"]["login"], fork["default_branch"])
        except NoCommonAncestor as exc:
            return {**item,
                    "status": "unrelated" if monitor_only or policy.policy != "auto-sync"
                    else "blocked",
                    "reason": str(exc)}
        except CompareUnavailable as exc:
            reason = str(exc)
            if fork.get("private") and parent.get("private"):
                reason += ("; verify both branches and App access to the private upstream. "
                           "Fork access alone may be insufficient")
            return {**item,
                    "status": "unavailable" if monitor_only or policy.policy != "auto-sync"
                    else "blocked",
                    "reason": reason}
        item.update(info)
        if info["status"] == "behind" and policy.policy == "auto-sync":
            if fetch_only:
                # Fetch-only needs no token for public forks and never pushes.
                result = fast_forward(
                    fork, parent, token=app_token, api=app_api or api,
                    workflow_changes=policy.workflow_changes, fetch_only=True)
                if result == "dry-run":
                    item["sync"] = "dry-run"
                else:
                    item["status"] = result
            elif not apply_sync:
                item["sync"] = "dry-run"
            elif not app_token or app_api is None:
                item.update(status="blocked", reason="GitHub App token not configured")
            else:
                item["status"] = fast_forward(
                    fork, parent, token=app_token, api=app_api,
                    workflow_changes=policy.workflow_changes)
        return item
    except RateLimited:
        raise
    except SyncHeld as exc:
        return {**item, "status": NEEDS_REVIEW, "reason": str(exc)[:250]}
    except SyncBlocked as exc:
        return {**item, "status": "blocked", "reason": str(exc)[:250]}
    except (GitHubError, KeyError, TypeError) as exc:
        return {**item, "status": "error", "reason": str(exc)[:250]}


def run(config_path, *, owner, apply_sync=False, only_auto_sync=False,
        output="reports/latest.json", public_api=None, app_api=None, app_token="",
        instance_public=False, instance_repository="", fetch_only=False,
        instance_probe_failed=False):
    if apply_sync and not only_auto_sync:
        raise ConfigError("--apply-sync requires --only-auto-sync")
    if fetch_only and (apply_sync or not only_auto_sync):
        raise ConfigError("--preview-fetch requires --only-auto-sync and excludes --apply-sync")
    config = load_config(config_path, owner=owner)
    public_api = public_api or GitHub(os.getenv("GITHUB_TOKEN", ""))
    app_api = app_api or (GitHub(app_token) if app_token else None)
    if instance_probe_failed:
        # An unreadable visibility is treated as public for every write path.
        instance_public = True
    if instance_public and (not only_auto_sync or instance_probe_failed):
        # Disable private discovery. A confirmed public instance still needs
        # the scoped client for public pushes. sync_targets excludes private forks.
        app_api = None
    if instance_probe_failed:
        private_blocker = "could not read instance visibility"
    elif instance_public:
        private_blocker = "instance repo is public"
    else:
        private_blocker = "private fork requires GitHub App access"
    report = {
        "owner": owner,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "apply_sync": apply_sync,
        "private_discovery": not only_auto_sync and app_api is not None,
        "repositories": [],
        "halted": None,
    }
    if instance_probe_failed and not only_auto_sync:
        # Without the visibility the inventory is incomplete; keep the prior one.
        report["halted"] = "could not read instance visibility"
    def append_inspection(name, policy, api, *, private=False):
        try:
            record = inspect(name, policy, api, apply_sync=apply_sync,
                             monitor_only=not only_auto_sync,
                             app_api=app_api, app_token=app_token,
                             fetch_only=fetch_only)
        except RateLimited as exc:
            report["repositories"].append({"repository": name, "status": "error",
                                           "workflow_changes": policy.workflow_changes,
                                           "visibility": "private" if private else "public",
                                           "reason": str(exc)})
            raise
        record["visibility"] = "private" if private else "public"
        report["repositories"].append(record)

    try:
        if only_auto_sync:
            # Public forks are discovered automatically; private forks only by opt-in.
            for name, policy, is_private in sync_targets(
                    config, public_api, owner, instance_public=instance_public,
                    instance_repository=instance_repository):
                if is_private and app_api is None:
                    report["repositories"].append({
                        "repository": name, "status": "blocked", "visibility": "private",
                        "workflow_changes": policy.workflow_changes,
                        "reason": private_blocker})
                    continue
                append_inspection(name, policy, app_api if is_private else public_api,
                                  private=is_private)
            if instance_public:
                for name in config.private_auto_sync_repositories():
                    report["repositories"].append({
                        "repository": name, "status": "blocked", "visibility": "private",
                        "workflow_changes": config.policies[name].workflow_changes,
                        "reason": private_blocker})
        else:
            seen = set()
            for repo in public_api.public_forks(owner):
                name = repo["full_name"]
                seen.add(name.lower())
                append_inspection(name, config.for_repo(name), public_api)
            # Read-only App discovery includes private forks without granting
            # them the public auto-sync default. Only explicit private entries
            # can opt them into sync.
            if app_api is not None:
                for repo in app_api.private_forks(owner):
                    name = repo["full_name"]
                    key = name.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    explicit = config.policies.get(key)
                    if explicit is not None and not explicit.private:
                        report["repositories"].append({
                            "repository": name, "policy": "monitor",
                            "status": "blocked", "visibility": "private",
                            "workflow_changes": explicit.workflow_changes,
                            "reason": "private fork override requires private: true"})
                        continue
                    policy = config.discovered_private_policy(name)
                    append_inspection(name, policy, app_api, private=True)
            # Explicit private entries that are not visible to discovery still
            # produce a result rather than being silently omitted.
            for name, policy in config.policies.items():
                if not policy.private or name in seen:
                    continue
                if policy.policy == "ignore":
                    report["repositories"].append({"repository": name, "status": "ignored",
                                                   "workflow_changes": policy.workflow_changes,
                                                   "visibility": "private"})
                elif app_api is None:
                    report["repositories"].append({
                        "repository": name, "status": "blocked", "visibility": "private",
                        "workflow_changes": policy.workflow_changes,
                        "reason": private_blocker})
                else:
                    append_inspection(name, policy, app_api, private=True)
    except RateLimited as exc:
        report["halted"] = "; ".join(filter(None, (report["halted"], str(exc))))
    except (ConfigError, GitHubError, KeyError, TypeError) as exc:
        report["halted"] = "; ".join(filter(None, (report["halted"],
                                                   f"discovery failed: {exc}")))

    counts = {}
    for item in report["repositories"]:
        status = item["status"]
        counts[status] = counts.get(status, 0) + 1
    review_count = sum(item["status"] in REVIEW_STATUSES
                       for item in report["repositories"])
    held_count = counts.get(NEEDS_REVIEW, 0)
    report["review_needed"] = review_count
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
    summary = (f"Checked {len(report['repositories'])} forks; " +
               ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print(summary)
    if not only_auto_sync and review_count:
        print(f"::warning::{review_count} forks require review; see the report")
    if only_auto_sync and held_count:
        print(f"::notice::{held_count} forks held for review: upstream changes "
              "workflows; see the report")
    if report["halted"]:
        print(report["halted"], file=sys.stderr)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write("## Fork updater\n\n")
            stream.write(f"- {summary}\n")
            stream.write(f"- Synchronization: {'enabled' if apply_sync else 'disabled (dry-run)'}\n")
            if report["halted"]:
                stream.write(f"- **Incomplete:** {report['halted']}\n")
            elif not only_auto_sync and review_count:
                stream.write(
                    f"- **Review needed:** {review_count} forks are unavailable, unrelated, "
                    "blocked, or errored. Inventory completed; no writes were attempted.\n"
                )
            elif only_auto_sync and held_count:
                others_failed = any(item["status"] in REVIEW_STATUSES - {NEEDS_REVIEW}
                                    for item in report["repositories"])
                if not apply_sync:
                    outcome = "no writes were attempted"
                elif others_failed:
                    outcome = "nothing was pushed to them; see the table for the other forks"
                else:
                    outcome = "nothing was pushed to them; other forks synced normally"
                stream.write(f"- **Held for review:** {held_count} forks change "
                             f"workflows; {outcome}.\n")
            stream.write("\n| Fork | Status | Ahead | Behind | Detail |\n")
            stream.write("|---|---|---:|---:|---|\n")
            for item in report["repositories"]:
                reason = item.get("reason", item.get("sync", ""))
                reason = str(reason).replace("|", "/").replace("\n", " ")
                stream.write(f"| {item['repository']} | {item['status']} | "
                             f"{item.get('ahead_by', '-')} | {item.get('behind_by', '-')} | {reason} |\n")
    # A completed read-only inventory may have per-fork warnings. Guarded
    # preview/apply remains strict, and global discovery failures always fail.
    if report["halted"]:
        return 1
    if only_auto_sync and any(r["status"] in ("error", "blocked", "unavailable")
                              for r in report["repositories"]):
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="repositories.yml")
    parser.add_argument("--output", default="reports/latest.json")
    parser.add_argument("--owner", help="Account that owns the forks "
                        "(default: GITHUB_REPOSITORY_OWNER)")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--apply-sync", action="store_true",
                        help="Explicitly permit guarded writes to eligible forks")
    parser.add_argument("--only-auto-sync", action="store_true",
                        help="Inspect discovered public auto-sync forks plus private opt-ins")
    parser.add_argument("--preview-fetch", action="store_true",
                        help="Fetch each behind fork and report holds without pushing")
    parser.add_argument("--instance-public", action="store_true",
                        help="Treat the instance repo as public: never touch private forks")
    parser.add_argument("--instance-probe-failed", action="store_true",
                        help="The instance visibility probe failed: treat as public and halt the monitor report")
    parser.add_argument("--list-auto-sync-repositories", action="store_true",
                        help="Print discovered auto-sync target names for scoped GitHub App token")
    parser.add_argument("--print-sync-allow", action="store_true",
                        help="Print true when a sync target uses workflow_changes allow, else false")
    parser.add_argument("--private-only", action="store_true",
                        help="With --list-auto-sync-repositories, print only private targets")
    args = parser.parse_args(argv)
    try:
        owner = resolve_owner(args.owner)
        if args.check_config:
            load_config(args.config, owner=owner)
            print("Configuration valid")
            return 0
        if args.list_auto_sync_repositories:
            config = load_config(args.config, owner=owner)
            api = GitHub(os.getenv("GITHUB_TOKEN", ""))
            targets = sync_targets(
                config, api, owner, instance_public=args.instance_public,
                instance_repository=os.getenv("GITHUB_REPOSITORY", ""))
            print(",".join(name.split("/", 1)[1] for name, _, private in targets
                           if private or not args.private_only))
            return 0
        if args.print_sync_allow:
            config = load_config(args.config, owner=owner)
            api = GitHub(os.getenv("GITHUB_TOKEN", ""))
            targets = sync_targets(
                config, api, owner, instance_public=args.instance_public,
                instance_repository=os.getenv("GITHUB_REPOSITORY", ""))
            print("true" if any(policy.workflow_changes == "allow"
                                for _, policy, _ in targets) else "false")
            return 0
        return run(args.config, owner=owner, apply_sync=args.apply_sync,
                   only_auto_sync=args.only_auto_sync, output=args.output,
                   app_token=os.getenv("GH_APP_TOKEN", ""),
                   instance_public=args.instance_public,
                   instance_repository=os.getenv("GITHUB_REPOSITORY", ""),
                   fetch_only=args.preview_fetch,
                   instance_probe_failed=args.instance_probe_failed)
    except ConfigError as exc:
        print(f"Configuration invalid: {exc}", file=sys.stderr)
        return 2
    except (GitHubError, KeyError, TypeError) as exc:
        print(f"Fork discovery failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
