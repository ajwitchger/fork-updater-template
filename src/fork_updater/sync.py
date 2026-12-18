"""Opt-in, no-force Git synchronization. Never executes upstream code."""
import os
import subprocess
import tempfile

from .github import GitHubError


class SyncBlocked(GitHubError):
    pass


def _remote_url(full_name: str) -> str:
    return f"https://github.com/{full_name}.git"


def _git(directory, *args, authenticated=False, token=""):
    # The token is only in an environment variable, never argv or the remote URL.
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    command = ["git", "-C", directory, "-c", "core.hooksPath=/dev/null"]
    if authenticated:
        if not token:
            raise SyncBlocked("missing GitHub App installation token")
        env["FORK_UPDATER_APP_TOKEN"] = token
        command += ["-c", 'credential.helper=!f() { if [ "$1" = get ]; then printf "username=x-access-token\npassword=%s\n" "$FORK_UPDATER_APP_TOKEN"; fi; }; f']
    command += list(args)
    try:
        result = subprocess.run(command, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, check=False,
                                timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SyncBlocked(f"git {args[0]} could not complete") from exc
    if result.returncode:
        raise SyncBlocked(f"git {args[0]} failed (exit {result.returncode})")
    return result.stdout


def fast_forward(fork: dict, parent: dict, *, token: str, api) -> str:
    """Push only if fork HEAD is an ancestor of upstream HEAD.

    Return 'synced' or raise SyncBlocked. An intervening remote update is
    rejected by a normal (non-force) Git push. No checkout or hooks execute.
    """
    full_name = fork["full_name"]
    fork_branch = fork["default_branch"]
    parent_name = parent["full_name"]
    parent_branch = parent["default_branch"]
    with tempfile.TemporaryDirectory(prefix="fork-updater-") as directory:
        _git(directory, "init", "--bare")
        upstream_url = _remote_url(parent_name)
        fork_url = _remote_url(full_name)
        _git(directory, "fetch", "--no-tags", upstream_url,
             f"refs/heads/{parent_branch}:refs/sync/upstream",
             authenticated=bool(parent.get("private")), token=token)
        _git(directory, "fetch", "--no-tags", fork_url,
             f"refs/heads/{fork_branch}:refs/sync/fork",
             authenticated=True, token=token)
        upstream_sha = _git(directory, "rev-parse", "refs/sync/upstream").strip()
        fork_sha = _git(directory, "rev-parse", "refs/sync/fork").strip()
        if upstream_sha == fork_sha:
            return "current"
        try:
            _git(directory, "merge-base", "--is-ancestor", fork_sha, upstream_sha)
        except SyncBlocked as exc:
            raise SyncBlocked("fork HEAD is not an ancestor of upstream; refusing non-fast-forward") from exc
        files = _git(directory, "diff", "--name-only", "-z", fork_sha,
                     upstream_sha, "--", ".github/workflows").split("\0")
        if any(files):
            # Fail closed if Actions status cannot be inspected.
            try:
                enabled = api.actions_enabled(full_name)
            except GitHubError as exc:
                raise SyncBlocked("cannot verify whether GitHub Actions are enabled") from exc
            if enabled:
                raise SyncBlocked(
                    "upstream changes GitHub Actions workflows while Actions "
                    "are enabled; manual review required"
                )
        _git(directory, "push", fork_url,
             f"{upstream_sha}:refs/heads/{fork_branch}",
             authenticated=True, token=token)
        return "synced"
