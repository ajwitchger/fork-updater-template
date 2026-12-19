"""Read-only checks that explain what is missing from a fork-updater setup.

The workflow supplies facts it can only learn from its own context (is the
variable set, was a token minted, did the permission probe succeed). This
module adds live read-only API calls and renders pass/warn/fail lines for the
job summary. It never writes to a repository.
"""
import argparse
import os
import sys
from dataclasses import dataclass
from typing import Literal

from .config import ConfigError
from .github import GitHub, GitHubError
from .owner import resolve_owner
from .panel import PANEL_LABEL

State = Literal["pass", "warn", "fail"]
MARKS = {"pass": "✅", "warn": "⚠️", "fail": "❌"}
SKIPPED = "skipped: missing credentials"
SETTINGS = "Settings > Secrets and variables > Actions"


@dataclass(frozen=True)
class Check:
    name: str
    state: State
    detail: str
    fix: str = ""


def _repository(api, repository: str):
    try:
        return api.repository(repository), ""
    except GitHubError as exc:
        return None, str(exc)


def _forks(owner, repository_is_private, public_api, app_api) -> Check:
    name = "Forks discovered"
    try:
        detail = f"{sum(1 for _ in public_api.public_forks(owner))} public"
        if repository_is_private and app_api is not None:
            private = sum(1 for _ in app_api.private_forks(owner))
            detail += f", {private} private"
    except GitHubError as exc:
        return Check(name, "fail", f"could not list forks: {exc}",
                     "Wait a few minutes and run Check setup again. If it "
                     "keeps failing, confirm the App installation is active.")
    return Check(name, "pass", detail)


def _update_permissions(credentials: bool, probe_ok: bool,
                        update_app: str) -> Check:
    name = "Update permissions"
    if update_app == "partial":
        return Check(
            name, "fail",
            "only one of UPDATE_APP_CLIENT_ID and UPDATE_APP_PRIVATE_KEY "
            "is set",
            "Set both the UPDATE_APP_CLIENT_ID variable and the "
            "UPDATE_APP_PRIVATE_KEY secret for the separate update App, or "
            "remove both to use the main App.")
    if not credentials and update_app != "both":
        return Check(name, "fail", SKIPPED,
                     "Fix the two checks above, then run Check setup again.")
    if probe_ok:
        detail = "the update workflow can open pull requests"
        if update_app == "both":
            detail += " (using the separate update App)"
        return Check(name, "pass", detail)
    return Check(
        name, "fail",
        "the App cannot get Workflows and Pull requests permissions on "
        "this repository",
        "In the App's settings under Permissions, set Workflows: read & "
        "write and Pull requests: read & write. If you set the App up "
        "before these were added, open the App's installation page and "
        "accept the new permissions; until you do, the old ones stay in "
        "effect.")


def _workflow_allow(credentials: bool, sync_allow: bool,
                    probe_ok: bool) -> Check:
    name = "Workflow sync permission"
    if not sync_allow:
        return Check(name, "pass",
                     "skipped: no sync target uses workflow_changes allow")
    if not credentials:
        return Check(name, "fail", SKIPPED,
                     "Fix the two checks above, then run Check setup again.")
    if probe_ok:
        return Check(name, "pass",
                     "the App can push workflow file changes to forks")
    return Check(
        name, "fail",
        "workflow_changes allow is configured but the App cannot get the "
        "Workflows permission",
        "In the App's settings under Permissions, set Workflows: Read and "
        "write, then accept the new permissions on the App's installation "
        "page. Or set workflow_changes to review or block.")


def evaluate(*, owner: str, repository: str, has_client_id: bool,
             has_private_key: bool, read_token: str, probe_ok: bool,
             public_api, app_api, update_probe_ok: bool = False,
             update_app: str = "none", sync_allow: bool = False,
             allow_probe_ok: bool = False) -> list[Check]:
    checks = [
        Check("App client ID variable",
              "pass" if has_client_id else "fail",
              "FORK_SYNC_APP_CLIENT_ID is set" if has_client_id
              else "FORK_SYNC_APP_CLIENT_ID is not set",
              "" if has_client_id else
              f"Open {SETTINGS} > Variables > New repository variable. Name "
              "it FORK_SYNC_APP_CLIENT_ID and paste the Client ID from your "
              "GitHub App's settings page."),
        Check("App private key secret",
              "pass" if has_private_key else "fail",
              "FORK_SYNC_APP_PRIVATE_KEY is set" if has_private_key
              else "FORK_SYNC_APP_PRIVATE_KEY is not set",
              "" if has_private_key else
              "On your GitHub App's settings page, generate a private key "
              f"and download the .pem file. Open {SETTINGS} > Secrets > New "
              "repository secret. Name it FORK_SYNC_APP_PRIVATE_KEY and "
              "paste the whole file contents."),
    ]
    credentials = has_client_id and has_private_key
    if not credentials:
        checks.append(Check(
            "App token (read)", "fail", SKIPPED,
            "Fix the two checks above, then run Check setup again."))
        checks.append(Check(
            "App permissions", "fail", SKIPPED,
            "Fix the two checks above, then run Check setup again."))
    else:
        checks.append(
            Check("App token (read)", "pass", "a read-only token was created")
            if read_token else Check(
                "App token (read)", "fail",
                "the App could not create a token",
                "Install the App on your account: open the App's page, choose "
                "Install App, and select your account. Then confirm the "
                "Client ID and private key match this App."))
        checks.append(
            Check("App permissions", "pass",
                  "the App can act on this repository") if probe_ok
            else Check(
                "App permissions", "fail",
                "the App cannot get the permissions this repository needs",
                "In the App's settings under Permissions, set Contents: read "
                "& write and Administration: read. Under Install App, make "
                "sure this repository is included in the installation, then "
                "accept the updated permissions on the installation page."))

    checks.append(_update_permissions(credentials, update_probe_ok, update_app))
    checks.append(_workflow_allow(credentials, sync_allow, allow_probe_ok))

    repo, error = _repository(public_api, repository)
    if repo is None:
        failed = Check(
            "Repository visibility", "fail",
            f"could not read {repository}: {error}",
            "Run Check setup again from the main branch of this repository.")
        checks.append(failed)
        checks.append(Check(
            "Issues enabled", "fail", f"could not read {repository}: {error}",
            failed.fix))
    else:
        if repo.get("private"):
            checks.append(Check("Repository visibility", "pass", "private"))
        else:
            checks.append(Check(
                "Repository visibility", "warn",
                "public: private forks will not be monitored",
                "To monitor private forks, make this repository private: "
                "Settings > General > Danger Zone > Change visibility."))
        if repo.get("has_issues"):
            checks.append(Check("Issues enabled", "pass", "Issues are on"))
        else:
            checks.append(Check(
                "Issues enabled", "warn", "Issues are off",
                "Turn on Issues under Settings > General > Features. The "
                "control panel needs them."))
    private = bool(repo and repo.get("private"))
    checks.append(_forks(owner, private, public_api, app_api))
    return checks


def render_summary(checks: list[Check], *, repository: str = "") -> str:
    lines = ["## Check setup", ""]
    for check in checks:
        lines.append(f"- {MARKS[check.state]} **{check.name}**: {check.detail}")
        if check.state != "pass" and check.fix:
            lines.append(f"  - Fix: {check.fix}")
    if repository:
        lines += ["", "Fork control panel: https://github.com/"
                  f"{repository}/issues?q=is%3Aissue+is%3Aopen+label%3A"
                  f"{PANEL_LABEL}"]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", help="Account that owns the forks "
                        "(default: GITHUB_REPOSITORY_OWNER)")
    args = parser.parse_args(argv)
    try:
        owner = resolve_owner(args.owner)
    except ConfigError as exc:
        print(f"Configuration invalid: {exc}", file=sys.stderr)
        return 2
    read_token = os.getenv("GH_APP_TOKEN", "")
    repository = os.getenv("GITHUB_REPOSITORY", "")
    checks = evaluate(
        owner=owner,
        repository=repository,
        has_client_id=os.getenv("HAS_CLIENT_ID") == "true",
        has_private_key=os.getenv("HAS_PRIVATE_KEY") == "true",
        read_token=read_token,
        probe_ok=os.getenv("PROBE_OK") == "success",
        update_probe_ok=os.getenv("UPDATE_PROBE_OK") == "success",
        update_app=os.getenv("UPDATE_APP", "none"),
        sync_allow=os.getenv("SYNC_ALLOW") == "true",
        allow_probe_ok=os.getenv("ALLOW_PROBE_OK") == "success",
        public_api=GitHub(os.getenv("GITHUB_TOKEN", "")),
        app_api=GitHub(read_token) if read_token else None,
    )
    summary = render_summary(checks, repository=repository)
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(summary)
    print(summary)
    return 1 if any(c.state == "fail" for c in checks) else 0


if __name__ == "__main__":
    raise SystemExit(main())
