"""Opt-in, no-force Git synchronization. Never executes upstream code."""
import os
import re
import subprocess
import tempfile

from .config import DEFAULT_WORKFLOW_MODE
from .github import GitHubError


class SyncBlocked(GitHubError):
    def __init__(self, message, exit_code=None):
        super().__init__(message)
        self.exit_code = exit_code


class SyncHeld(GitHubError):
    """The whole fork is held for owner review; nothing was pushed."""


# Token-shaped strings are removed even when the exact token is unknown.
_TOKEN_SHAPES = re.compile(
    r"gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|x-access-token(?::[^@\s]*)?")
_MAX_LINES = 3
_CLASSIFIED_EXCERPT = 70
_FALLBACK_EXCERPT = 120

# (pattern on lowercased redacted stderr, reason, fix hint); first match wins.
_CLASSIFIERS = (
    (re.compile(r"without [`'\"]?workflows[`'\"]? permission"),
     "workflow update refused",
     "App lacks Workflows: write (needed for allow and for block on forks "
     "with Actions disabled; otherwise set workflow_changes to review)"),
    (re.compile(r"gh006|protected branch"),
     "protected branch refused the push",
     "let the App bypass branch protection on the fork, or sync it manually"),
    (re.compile(r"fetch first|non-fast-forward|stale info"),
     "fork branch moved during sync",
     "re-run later; sync never force-pushes"),
    (re.compile(r"authentication failed|could not read username|"
                r"invalid username or password|bad credentials|"
                r"returned error: 40[13]|permission to .+ denied"),
     "authentication failed",
     "check the App is installed on this fork with Contents: write"),
    (re.compile(r"repository (?:'[^']*' )?not found"),
     "repository not found",
     "check the repository exists and the App is installed on it"),
)
_GENERIC_HINT = "re-run later; if it persists, sync this fork manually"


def _redact(text: str, token: str) -> str:
    if token:
        text = text.replace(token, "[redacted]")
    return _TOKEN_SHAPES.sub("[redacted]", text)


def _stderr_lines(stderr: str, token: str) -> list:
    lines = [line.strip() for line in _redact(stderr or "", token).splitlines()]
    return [line for line in lines if line]


def _failure_message(command: str, code: int, stderr: str, token: str) -> str:
    """Classify git's stderr into a fixed reason, fix hint and short excerpt."""
    lines = _stderr_lines(stderr, token)
    for pattern, reason, hint in _CLASSIFIERS:
        match = next((line for line in lines if pattern.search(line.lower())), None)
        if match:
            excerpt = match[:_CLASSIFIED_EXCERPT]
            return (f"git {command} failed (exit {code}): {reason}. {hint}. "
                    f"Git said: {excerpt}")
    message = f"git {command} failed (exit {code})"
    excerpt = " | ".join(lines[:_MAX_LINES])[:_FALLBACK_EXCERPT]
    if excerpt:
        message += f": {excerpt}"
    return f"{message}. {_GENERIC_HINT}"


# Answer only a credential request for host=github.com.
_CREDENTIAL_HELPER = (
    'credential.helper=!f() { [ "$1" = get ] || return 0; '
    'found=; while read -r line; do [ "$line" = host=github.com ] && found=1; done; '
    '[ -n "$found" ] && printf "username=x-access-token\\npassword=%s\\n" '
    '"$FORK_UPDATER_APP_TOKEN"; return 0; }; f')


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
        command += ["-c", _CREDENTIAL_HELPER]
    command += list(args)
    try:
        result = subprocess.run(command, text=True, errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, check=False, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SyncBlocked(f"git {args[0]} could not complete") from exc
    if result.returncode:
        raise SyncBlocked(
            _failure_message(args[0], result.returncode, result.stderr, token),
            exit_code=result.returncode)
    return result.stdout


def fast_forward(fork: dict, parent: dict, *, token: str, api,
                 workflow_changes: str = DEFAULT_WORKFLOW_MODE,
                 fetch_only: bool = False) -> str:
    """Push only if fork HEAD is an ancestor of upstream HEAD.

    Return 'synced' or raise SyncBlocked, or SyncHeld in review mode when the
    range touches workflows. An intervening remote update is
    rejected by a normal (non-force) Git push. No checkout or hooks execute.

    With fetch_only, never push: return 'dry-run' where a real run would push.
    Only private repositories are fetched with the token, and the Actions
    check (needs Administration) is skipped.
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
             authenticated=not fetch_only or bool(fork.get("private")), token=token)
        upstream_sha = _git(directory, "rev-parse", "refs/sync/upstream").strip()
        fork_sha = _git(directory, "rev-parse", "refs/sync/fork").strip()
        if upstream_sha == fork_sha:
            return "current"
        try:
            _git(directory, "merge-base", "--is-ancestor", fork_sha, upstream_sha)
        except SyncBlocked as exc:
            if exc.exit_code != 1:
                raise SyncBlocked("could not verify history of fork and upstream") from exc
            raise SyncBlocked("fork HEAD is not an ancestor of upstream; refusing non-fast-forward") from exc
        files = _git(directory, "diff", "--name-only", "-z", fork_sha,
                     upstream_sha, "--", ".github/workflows").split("\0")
        if any(files) and workflow_changes == "review":
            raise SyncHeld(
                "fork held for review: upstream changes .github/workflows/ and "
                "workflow_changes is review, so nothing was pushed; set "
                "workflow_changes to allow to sync it, or sync it manually")
        if fetch_only:
            return "dry-run"
        # allow skips the Actions check: upstream workflow code may then run on forks with Actions enabled.
        if any(files) and workflow_changes != "allow":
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
