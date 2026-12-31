"""Merge a template repository into a local `template-update` branch.

All work is git plumbing (`merge-tree --write-tree`, `commit-tree`): it never
touches the working tree, the index, or `main`. The user's own files are pinned
to their version before merging, so template changes to them never show up.
The workflow decides what to do with the branch; this module never pushes.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .github import GitHub, GitHubError

USER_OWNED_PATHS: tuple[str, ...] = (
    "repositories.yml",
    "dashboard.yml",
    "fork-inventory.json",
    "assets/fork-overview.svg",
    "assets/fork-inventory.svg",
)
UPDATE_BRANCH = "template-update"
RECIPE_ANCHOR = "update-from-the-template-by-hand"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
BOT_ENV = {
    "GIT_AUTHOR_NAME": BOT_NAME,
    "GIT_AUTHOR_EMAIL": BOT_EMAIL,
    "GIT_COMMITTER_NAME": BOT_NAME,
    "GIT_COMMITTER_EMAIL": BOT_EMAIL,
}
TEMPLATE_PATTERN = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
SHA_PATTERN = re.compile(r"^[0-9a-f]{7,40}$")
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+")


class TemplateUpdateError(Exception):
    pass


@dataclass(frozen=True)
class UpdateResult:
    status: str  # "up-to-date" | "ready" | "conflict"
    template_sha: str
    base_kind: str  # "history" | "copied-from" | "explicit" | "none"
    conflicts: tuple[str, ...] = ()
    base_sha: str = ""  # the merge base used; empty when none was needed or found


def _git(repo, *args, env=None, check=True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})})
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise TemplateUpdateError(f"git {args[0]} failed: {detail}")
    return result


def _out(repo, *args, env=None) -> str:
    return _git(repo, *args, env=env).stdout.strip()


def resolve_template(api, repository: str, requested: str) -> str:
    requested = requested.strip()
    if requested:
        template = requested
    else:
        try:
            info = api.repository(repository)
        except GitHubError as exc:
            raise TemplateUpdateError(f"Could not read {repository}: {exc}") from exc
        source = info.get("template_repository")
        template = source.get("full_name") if isinstance(source, dict) else None
        if not template:
            raise TemplateUpdateError(
                "This repository wasn't created from a template. "
                "Run again and set the template input to owner/name.")
    if not TEMPLATE_PATTERN.match(template):
        raise TemplateUpdateError("template must look like owner/name")
    if template.lower() == repository.lower():
        raise TemplateUpdateError("template can't be this repository")
    return template


def fetch_template(repo: Path, url: str) -> str:
    _git(repo, "fetch", "--no-tags", "--quiet", url, "HEAD")
    return _out(repo, "rev-parse", "FETCH_HEAD")


def _commit_tree(repo, tree: str, parents: list[str], message: str) -> str:
    args = ["commit-tree", tree, "-m", message]
    for parent in parents:
        args += ["-p", parent]
    return _out(repo, *args, env=BOT_ENV)


def _is_ancestor(repo, ancestor: str, descendant: str) -> bool:
    result = _git(repo, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    if result.returncode > 1:
        raise TemplateUpdateError(f"git merge-base failed: {result.stderr.strip()}")
    return result.returncode == 0


def _explicit_base(repo, merge_base: str, template_sha: str) -> str:
    if not SHA_PATTERN.match(merge_base):
        raise TemplateUpdateError("merge_base must be a commit SHA (7 to 40 hex characters)")
    resolved = _git(repo, "rev-parse", "--verify", "--quiet", f"{merge_base}^{{commit}}",
                    check=False)
    if resolved.returncode != 0:
        raise TemplateUpdateError(f"merge_base {merge_base} is not a commit here")
    sha = resolved.stdout.strip()
    if not _is_ancestor(repo, sha, template_sha):
        raise TemplateUpdateError(f"merge_base {merge_base} is not part of the template's history")
    return sha


def _choose_base(repo, ours: str, template_sha: str, merge_base: str) -> tuple[str, str]:
    if merge_base:
        return _explicit_base(repo, merge_base, template_sha), "explicit"
    shared = _git(repo, "merge-base", ours, template_sha, check=False)
    if shared.returncode == 0 and shared.stdout.strip():
        return shared.stdout.strip().splitlines()[0], "history"
    if shared.returncode > 1:
        raise TemplateUpdateError(f"git merge-base failed: {shared.stderr.strip()}")
    roots = _out(repo, "rev-list", "--max-parents=0", ours).split()
    root_trees = {_out(repo, "rev-parse", f"{root}^{{tree}}") for root in roots}
    for commit in _out(repo, "rev-list", template_sha).split():
        if _out(repo, "rev-parse", f"{commit}^{{tree}}") in root_trees:
            return commit, "copied-from"
    empty = _out(repo, "hash-object", "-t", "tree", "/dev/null")
    return _commit_tree(repo, empty, [], "empty base"), "none"


def _pin_user_owned(repo, template_sha: str, base: str) -> str:
    """Commit the template tree with user-owned paths set to the base's version."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(repo, "read-tree", template_sha, env=env)
        for path in USER_OWNED_PATHS:
            entry = _out(repo, "ls-tree", base, "--", path)
            if entry:
                mode, _kind, blob = entry.split("\t")[0].split()
                _git(repo, "update-index", "--add", "--cacheinfo",
                     f"{mode},{blob},{path}", env=env)
            else:
                _git(repo, "update-index", "--force-remove", "--", path, env=env)
        tree = _out(repo, "write-tree", env=env)
    return _commit_tree(repo, tree, [template_sha], "template with user-owned paths pinned")


def prepare_update(repo: Path, template_sha: str, *, template: str,
                   merge_base: str = "", branch: str = UPDATE_BRANCH) -> UpdateResult:
    ours = _out(repo, "rev-parse", "HEAD")
    if _is_ancestor(repo, template_sha, ours):
        return UpdateResult("up-to-date", template_sha, "history")
    base, kind = _choose_base(repo, ours, template_sha, merge_base)
    theirs = _pin_user_owned(repo, template_sha, base)
    shown = "" if kind == "none" else base  # "none" uses a synthetic empty commit
    merge = _git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                 f"--merge-base={base}", ours, theirs, check=False)
    if merge.returncode == 1:
        paths: set[str] = set()
        for line in merge.stdout.splitlines()[1:]:
            if not line:
                break
            paths.add(line)
        return UpdateResult("conflict", template_sha, kind, tuple(sorted(paths)), shown)
    if merge.returncode != 0:
        raise TemplateUpdateError(f"git merge-tree failed: {merge.stderr.strip()}")
    tree = merge.stdout.splitlines()[0]
    if tree == _out(repo, "rev-parse", f"{ours}^{{tree}}"):
        return UpdateResult("up-to-date", template_sha, kind, (), shown)
    commit = _commit_tree(repo, tree, [ours, template_sha],
                          f"chore: update from template {template}@{template_sha[:7]}")
    _git(repo, "branch", "-f", branch, commit)
    return UpdateResult("ready", template_sha, kind, (), shown)


def read_version(repo: Path, ref: str) -> str:
    """Return the released template version at ref, or "" before the first release."""
    text = _git(repo, "show", f"{ref}:version.txt", check=False).stdout.strip()
    return text if VERSION_PATTERN.fullmatch(text) and text != "0.0.0" else ""


BASE_LABELS = {"history": "history", "copied-from": "copied-from", "explicit": "input",
               "none": "none"}


def _base_line(result: UpdateResult) -> str:
    if result.base_kind == "none" or not result.base_sha:
        return "Merge base: none"
    return f"Merge base: `{result.base_sha}` ({BASE_LABELS[result.base_kind]})"


def render_summary(result: UpdateResult, *, template: str, server_url: str,
                   repository: str) -> str:
    short = result.template_sha[:7]
    if result.status == "up-to-date":
        text = f"Already up to date with {template} ({short}).\n"
    elif result.status == "ready":
        text = f"Prepared branch `{UPDATE_BRANCH}` from {template} ({short}).\n"
    else:
        lines = [
            "## Update from template stopped: conflicts",
            "",
            "These files changed both here and in the template, "
            "so no pull request was opened:",
            "",
            *(f"- `{path}`" for path in result.conflicts),
            "",
            f"Merge them by hand: {server_url}/{repository}/blob/main/docs/SETUP.md#{RECIPE_ANCHOR}",
        ]
        if result.base_kind == "none":
            lines += [
                "",
                "Your copy's starting point in the template wasn't found, so every file "
                "that differs counts as a conflict. Run again with merge_base set to the "
                "template commit you started from.",
            ]
        text = "\n".join(lines) + "\n"
    if result.base_sha or (result.base_kind == "none" and result.status != "up-to-date"):
        text += f"\n{_base_line(result)}\n"
        if result.status == "conflict" and result.base_sha:
            text += ("If that isn't the template commit you last merged, run again "
                     "with merge_base set to that commit.\n")
    return text


def _version_lines(result: UpdateResult, template: str, server_url: str,
                   old: str, new: str) -> list[str]:
    if not new:
        return []
    change = f"{old} → {new}" if old and old != new else new
    changelog = f"{server_url}/{template}/blob/{result.template_sha}/CHANGELOG.md"
    return [f"Template version: {change} ([changelog]({changelog}))", ""]


def render_pr_body(result: UpdateResult, *, template: str, server_url: str,
                   old_version: str = "", new_version: str = "") -> str:
    link = f"{server_url}/{template}/commit/{result.template_sha}"
    return "\n".join([
        f"Updates this repository from [{template}@{result.template_sha[:7]}]({link}).",
        "",
        *_version_lines(result, template, server_url, old_version, new_version),
        f"Template commit: `{result.template_sha}`",
        "",
        "These files are yours and were left as they are:",
        "",
        *(f"- `{path}`" for path in USER_OWNED_PATHS),
        "",
        "Running the workflow again replaces this branch.",
        "",
        "Review the changes, then merge this pull request yourself. "
        "Template workflow changes run on this branch before you merge, "
        "so only update from a template you trust.",
        "",
        "Merge with **Create a merge commit**, not squash or rebase. "
        "The next update uses this merge to know where this one left off. "
        "If you squash or rebase by mistake, run the workflow again with "
        f"`merge_base` set to `{result.template_sha}`.",
        "",
    ])


def _append(path: str, text: str) -> None:
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(text)


def main(argv=None) -> int:
    server_url = os.getenv("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", default="",
                        help="Template as owner/name (default: the template this copy was created from)")
    parser.add_argument("--merge-base", default="",
                        help="Template commit SHA to merge from, overriding detection")
    parser.add_argument("--template-url", default="",
                        help="Git URL to fetch (default: <server>/<template>.git)")
    parser.add_argument("--repo-dir", default=".")
    parser.add_argument("--pr-body", default="template-update-pr.md")
    args = parser.parse_args(argv)
    repository = os.getenv("GITHUB_REPOSITORY", "")
    try:
        if not repository:
            raise TemplateUpdateError("GITHUB_REPOSITORY is not set")
        api = GitHub(os.getenv("GITHUB_TOKEN", ""))
        template = resolve_template(api, repository, args.template)
        repo = Path(args.repo_dir)
        sha = fetch_template(repo, args.template_url or f"{server_url}/{template}.git")
        result = prepare_update(repo, sha, template=template,
                                merge_base=args.merge_base.strip())
    except TemplateUpdateError as exc:
        print(f"::error::{exc}")
        return 2
    summary = render_summary(result, template=template, server_url=server_url,
                             repository=repository)
    print(summary)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        _append(os.environ["GITHUB_STEP_SUMMARY"], summary)
    if os.getenv("GITHUB_OUTPUT"):
        _append(os.environ["GITHUB_OUTPUT"],
                f"result={result.status}\ntemplate={template}\ntemplate_sha={sha}\n")
    if result.status == "ready":
        Path(args.pr_body).write_text(
            render_pr_body(result, template=template, server_url=server_url,
                           old_version=read_version(repo, "HEAD"),
                           new_version=read_version(repo, sha)),
            encoding="utf-8")
    return 1 if result.status == "conflict" else 0


if __name__ == "__main__":
    sys.exit(main())
