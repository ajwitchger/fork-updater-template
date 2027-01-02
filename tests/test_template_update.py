import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fork_updater import template_update
from fork_updater.github import GitHubError
from fork_updater.template_update import (
    USER_OWNED_PATHS, TemplateUpdateError, UpdateResult, fetch_template,
    prepare_update, render_pr_body, render_summary, resolve_template)
from fixtures import OWNER

REPO = f"{OWNER}/fork-updater"
TEMPLATE = f"{OWNER}/fork-updater-template"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}
BASE_FILES = {
    "README.md": "line one\nline two\nline three\n",
    ".github/workflows/monitor.yml": "timezone: UTC\n",
    "repositories.yml": "forks: []\n",
    "dashboard.yml": "colors:\n",
    "fork-inventory.json": "[]\n",
    "assets/fork-overview.svg": "<svg>overview</svg>\n",
    "assets/fork-inventory.svg": "<svg>inventory</svg>\n",
}


def git(cwd, *args, check=True):
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args], cwd=cwd,
        capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        raise AssertionError(f"git {args}: {result.stderr}")
    return result.stdout.strip()


def write(repo, rel, text):
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class RepoCase(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.template = self.init_repo("template", BASE_FILES)
        # "Use this template": same first tree, no shared history.
        # (A different message keeps the first commit's hash from matching.)
        self.copy = self.init_repo("copy", BASE_FILES, "Initial commit")

    def init_repo(self, name, files, message="initial"):
        repo = self.root / name
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for rel, text in files.items():
            write(repo, rel, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
        return repo

    def edit(self, repo, files, message="edit"):
        for rel, text in files.items():
            write(repo, rel, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)

    def delete(self, repo, rel):
        git(repo, "rm", "-q", rel)
        git(repo, "commit", "-q", "-m", f"delete {rel}")

    def fetch(self):
        return fetch_template(self.copy, str(self.template))

    def update(self, **kwargs):
        return prepare_update(self.copy, self.fetch(), template=TEMPLATE, **kwargs)

    def show(self, ref, rel):
        return git(self.copy, "show", f"{ref}:{rel}")

    def branches(self):
        return git(self.copy, "branch", "--list", "template-update")


class PrepareUpdateTests(RepoCase):
    def test_first_update_uses_copied_template_commit_as_base(self):
        self.edit(self.copy, {".github/workflows/monitor.yml": "timezone: UTC+9\n"})
        self.edit(self.template, {"README.md": "line one\nline two\nline three\nmore\n"})
        head = git(self.copy, "rev-parse", "main")
        result = self.update()
        self.assertEqual(result.status, "ready")
        self.assertEqual(result.base_kind, "copied-from")
        self.assertEqual(self.show("template-update", ".github/workflows/monitor.yml"),
                         "timezone: UTC+9")
        self.assertIn("more", self.show("template-update", "README.md"))
        parents = git(self.copy, "rev-list", "--parents", "-n1", "template-update").split()[1:]
        self.assertEqual(parents, [head, result.template_sha])
        self.assertEqual(git(self.copy, "rev-parse", "main"), head)

    def test_merge_commit_message_and_bot_identity(self):
        self.edit(self.template, {"README.md": "changed\n"})
        result = self.update()
        self.assertEqual(
            git(self.copy, "log", "-1", "--format=%s|%an|%ae|%cn|%ce", "template-update"),
            f"chore: update from template {TEMPLATE}@{result.template_sha[:7]}|"
            "github-actions[bot]|41898282+github-actions[bot]@users.noreply.github.com|"
            "github-actions[bot]|41898282+github-actions[bot]@users.noreply.github.com")

    def test_second_update_uses_history_base(self):
        self.edit(self.copy, {".github/workflows/monitor.yml": "timezone: UTC+9\n"})
        self.edit(self.template, {"README.md": "second\n"})
        self.assertEqual(self.update().status, "ready")
        git(self.copy, "merge", "-q", "--ff-only", "template-update")
        self.edit(self.template, {"NEW.md": "third\n"})
        result = self.update()
        self.assertEqual(result.base_kind, "history")
        self.assertEqual(result.status, "ready")
        self.assertEqual(self.show("template-update", "NEW.md"), "third")
        self.assertEqual(self.show("template-update", ".github/workflows/monitor.yml"),
                         "timezone: UTC+9")

    def test_user_owned_paths_keep_user_version(self):
        self.edit(self.copy, {"repositories.yml": "forks: [mine]\n"})
        self.edit(self.template, {
            "repositories.yml": "forks: [theirs]\n",
            "assets/fork-overview.svg": "<svg>new</svg>\n",
            "README.md": "template change\n",
        })
        result = self.update()
        self.assertEqual(result.status, "ready")
        self.assertEqual(self.show("template-update", "repositories.yml"), "forks: [mine]")
        self.assertEqual(self.show("template-update", "assets/fork-overview.svg"),
                         BASE_FILES["assets/fork-overview.svg"].strip())
        self.assertEqual(self.show("template-update", "README.md"), "template change")

    def test_user_deleted_owned_file_stays_deleted(self):
        self.delete(self.copy, "fork-inventory.json")
        self.edit(self.template, {"fork-inventory.json": "[1]\n", "README.md": "x\n"})
        self.assertEqual(self.update().status, "ready")
        files = git(self.copy, "ls-tree", "-r", "--name-only", "template-update").splitlines()
        self.assertNotIn("fork-inventory.json", files)
        self.assertIn("README.md", files)

    def test_all_owned_files_deleted_stay_deleted(self):
        for rel in USER_OWNED_PATHS:
            self.delete(self.copy, rel)
            self.delete(self.template, rel)
        self.edit(self.template, {"repositories.yml": "forks: []\n", "README.md": "x\n"})
        self.assertEqual(self.update().status, "ready")
        files = git(self.copy, "ls-tree", "-r", "--name-only", "template-update").splitlines()
        self.assertNotIn("repositories.yml", files)

    def test_only_user_owned_changes_is_up_to_date(self):
        self.edit(self.template, {"repositories.yml": "forks: [theirs]\n"})
        head = git(self.copy, "rev-parse", "main")
        result = self.update()
        self.assertEqual(result.status, "up-to-date")
        self.assertEqual(self.branches(), "")
        self.assertEqual(git(self.copy, "rev-parse", "main"), head)

    def test_already_merged_is_up_to_date(self):
        self.edit(self.template, {"README.md": "changed\n"})
        self.assertEqual(self.update().status, "ready")
        git(self.copy, "merge", "-q", "--ff-only", "template-update")
        self.assertEqual(self.update().status, "up-to-date")

    def test_conflict_creates_no_branch_and_lists_files(self):
        self.edit(self.copy, {"README.md": "line one\nmine\nline three\n"})
        self.edit(self.template, {"README.md": "line one\ntheirs\nline three\n"})
        result = self.update()
        self.assertEqual(result.status, "conflict")
        self.assertEqual(result.conflicts, ("README.md",))
        self.assertEqual(self.branches(), "")
        self.assertEqual(git(self.copy, "status", "--porcelain"), "")

    def readme_repos(self):
        lines = [f"line {n}\n" for n in range(1, 21)]
        files = dict(BASE_FILES, **{"README.md": "".join(lines)})
        self.template = self.init_repo("readme-template", files)
        self.copy = self.init_repo("readme-copy", files, "Initial commit")
        return lines

    def test_restructured_readme_merges_when_copy_did_not_edit_it(self):
        lines = self.readme_repos()
        restructured = "# Title\n\n" + "".join(reversed(lines))
        self.edit(self.template, {"README.md": restructured})
        self.edit(self.copy, {"NOTES.md": "mine\n"})
        result = self.update()
        self.assertEqual(result.status, "ready")
        self.assertEqual(self.show("template-update", "README.md") + "\n", restructured)

    def test_non_overlapping_readme_edits_merge(self):
        lines = self.readme_repos()
        self.edit(self.copy, {"README.md": "".join(["mine\n", *lines[1:]])})
        self.edit(self.template, {"README.md": "".join([*lines[:-1], "theirs\n"])})
        result = self.update()
        self.assertEqual(result.status, "ready")
        merged = self.show("template-update", "README.md").splitlines()
        self.assertEqual((merged[0], merged[-1]), ("mine", "theirs"))

    def test_overlapping_readme_edits_stop_without_branch(self):
        lines = self.readme_repos()
        self.edit(self.copy, {"README.md": "".join([*lines[:9], "mine\n", *lines[10:]])})
        self.edit(self.template, {"README.md": "".join([*lines[:9], "theirs\n", *lines[10:]])})
        result = self.update()
        self.assertEqual(result.status, "conflict")
        self.assertEqual(result.conflicts, ("README.md",))
        self.assertEqual(self.branches(), "")

    def test_no_base_found_falls_back_to_empty_tree(self):
        files = dict(BASE_FILES, **{"README.md": "mine\n",
                                    ".github/workflows/monitor.yml": "mine\n",
                                    "repositories.yml": "forks: [mine]\n"})
        self.copy = self.init_repo("other-copy", files, "Initial commit")
        self.edit(self.template, {"README.md": "theirs\n",
                                  ".github/workflows/monitor.yml": "theirs\n",
                                  "repositories.yml": "forks: [theirs]\n"})
        result = self.update()
        self.assertEqual(result.status, "conflict")
        self.assertEqual(result.base_kind, "none")
        self.assertEqual(result.conflicts,
                         (".github/workflows/monitor.yml", "README.md"))
        self.assertEqual(self.branches(), "")

    def test_explicit_merge_base(self):
        t1 = git(self.template, "rev-parse", "HEAD")
        self.edit(self.template, {"README.md": "changed\n"})
        result = self.update(merge_base=t1)
        self.assertEqual((result.status, result.base_kind), ("ready", "explicit"))

    def test_explicit_merge_base_must_be_template_ancestor(self):
        self.edit(self.template, {"README.md": "changed\n"})
        sha = self.fetch()
        copy_sha = git(self.copy, "rev-parse", "HEAD")
        for bad in (copy_sha, "main", "deadbeef", "ABCDEF1"):
            with self.subTest(bad=bad), self.assertRaises(TemplateUpdateError):
                prepare_update(self.copy, sha, template=TEMPLATE, merge_base=bad)
        self.assertEqual(self.branches(), "")

    def test_git_failure_becomes_update_error(self):
        with self.assertRaises(TemplateUpdateError):
            fetch_template(self.copy, str(self.root / "missing"))


class FakeAPI:
    def __init__(self, repo=None, error=None):
        self.repo = repo
        self.error = error
        self.calls = []

    def repository(self, name):
        self.calls.append(name)
        if self.error:
            raise self.error
        return self.repo


class ResolveTemplateTests(unittest.TestCase):
    def test_resolve_template_from_api(self):
        api = FakeAPI({"template_repository": {"full_name": "someone/tpl"}})
        self.assertEqual(resolve_template(api, REPO, ""), "someone/tpl")
        self.assertEqual(api.calls, [REPO])

    def test_explicit_input_is_stripped_and_skips_api(self):
        api = FakeAPI({})
        self.assertEqual(resolve_template(api, REPO, "  a-b/c.d_e  "), "a-b/c.d_e")
        self.assertEqual(api.calls, [])

    def test_resolve_template_requires_input_when_not_from_template(self):
        for repo in ({}, {"template_repository": None}, {"template_repository": {}}):
            with self.subTest(repo=repo), self.assertRaises(TemplateUpdateError) as ctx:
                resolve_template(FakeAPI(repo), REPO, "")
            self.assertEqual(
                str(ctx.exception),
                "This repository wasn't created from a template. "
                "Run again and set the template input to owner/name.")

    def test_resolve_template_rejects_self_and_malformed(self):
        with self.assertRaisesRegex(TemplateUpdateError, "can't be this repository"):
            resolve_template(FakeAPI({}), REPO, REPO.upper())
        api = FakeAPI({"template_repository": {"full_name": REPO}})
        with self.assertRaisesRegex(TemplateUpdateError, "can't be this repository"):
            resolve_template(api, REPO, "")
        for bad in ("name", "a/b/c", "a b/c", "-x/../y;z", "/a", "a/"):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                    TemplateUpdateError, "template must look like owner/name"):
                resolve_template(FakeAPI({}), REPO, bad)

    def test_api_failure_becomes_update_error(self):
        with self.assertRaises(TemplateUpdateError):
            resolve_template(FakeAPI(error=GitHubError("boom")), REPO, "")


class RenderTests(unittest.TestCase):
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def test_conflict_summary_links_manual_recipe(self):
        result = UpdateResult("conflict", self.SHA, "history", ("README.md", "a/b.yml"))
        text = render_summary(result, template=TEMPLATE, server_url="https://github.com",
                              repository=REPO)
        self.assertIn("## Update from template stopped: conflicts", text)
        self.assertIn("These files changed both here and in the template, "
                      "so no pull request was opened:", text)
        self.assertIn("- `README.md`", text)
        self.assertIn("- `a/b.yml`", text)
        self.assertIn(f"Merge them by hand: https://github.com/{REPO}/blob/main/"
                      "docs/SETUP.md#update-from-the-template-by-hand", text)
        self.assertNotIn("starting point", text)

    def test_conflict_summary_explains_missing_base(self):
        result = UpdateResult("conflict", self.SHA, "none", ("README.md",))
        text = render_summary(result, template=TEMPLATE, server_url="https://github.com",
                              repository=REPO)
        self.assertIn("Your copy's starting point in the template wasn't found, so every "
                      "file that differs counts as a conflict. Run again with merge_base "
                      "set to the template commit you started from.", text)

    BASE = "fedcba9876543210fedcba9876543210fedcba98"

    def test_ready_and_up_to_date_summaries(self):
        kwargs = dict(template=TEMPLATE, server_url="https://github.com", repository=REPO)
        self.assertEqual(
            render_summary(UpdateResult("ready", self.SHA, "history", (), self.BASE),
                           **kwargs).strip(),
            f"Prepared branch `template-update` from {TEMPLATE} (0123456).\n\n"
            f"Merge base: `{self.BASE}` (history)")
        self.assertEqual(
            render_summary(UpdateResult("up-to-date", self.SHA, "history"), **kwargs).strip(),
            f"Already up to date with {TEMPLATE} (0123456).")

    def test_summary_names_the_base_kind_and_sha(self):
        kwargs = dict(template=TEMPLATE, server_url="https://github.com", repository=REPO)
        for kind, label in (("history", "history"), ("copied-from", "copied-from"),
                            ("explicit", "input")):
            text = render_summary(UpdateResult("ready", self.SHA, kind, (), self.BASE), **kwargs)
            self.assertIn(f"Merge base: `{self.BASE}` ({label})", text)
        conflict = render_summary(
            UpdateResult("conflict", self.SHA, "copied-from", ("README.md",), self.BASE),
            **kwargs)
        self.assertIn(f"Merge base: `{self.BASE}` (copied-from)", conflict)
        self.assertIn("merge_base", conflict)
        none = render_summary(UpdateResult("conflict", self.SHA, "none", ("README.md",)),
                              **kwargs)
        self.assertIn("Merge base: none", none)

    def test_pr_body_lists_kept_paths(self):
        body = render_pr_body(UpdateResult("ready", self.SHA, "history", (), self.BASE),
                              template=TEMPLATE, server_url="https://github.com")
        for path in USER_OWNED_PATHS:
            self.assertIn(f"`{path}`", body)
        self.assertIn(f"https://github.com/{TEMPLATE}/commit/{self.SHA}", body)
        self.assertIn(f"Template commit: `{self.SHA}`", body)
        self.assertIn("These files are yours and were left as they are:", body)
        self.assertIn("Running the workflow again replaces this branch.", body)
        self.assertIn("Review the changes, then merge this pull request yourself.", body)

    def test_pr_body_requires_a_merge_commit(self):
        body = render_pr_body(UpdateResult("ready", self.SHA, "history", (), self.BASE),
                              template=TEMPLATE, server_url="https://github.com")
        self.assertIn("**Create a merge commit**", body)
        self.assertIn("not squash or rebase", body)
        self.assertIn(f"`merge_base` set to `{self.SHA}`", body)

    def test_pr_body_shows_the_version_change(self):
        def body(old, new):
            return render_pr_body(
                UpdateResult("ready", self.SHA, "history", (), self.BASE), template=TEMPLATE,
                server_url="https://github.com", old_version=old, new_version=new)
        link = f"([changelog](https://github.com/{TEMPLATE}/blob/{self.SHA}/CHANGELOG.md))"
        self.assertIn(f"Template version: 1.0.0 → 1.1.0 {link}", body("1.0.0", "1.1.0"))
        self.assertIn(f"Template version: 1.1.0 {link}", body("1.1.0", "1.1.0"))
        self.assertIn(f"Template version: 1.0.0 {link}", body("", "1.0.0"))
        self.assertNotIn("Template version", body("", ""))


class MainTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.out = self.root / "output.txt"
        self.summary = self.root / "summary.md"
        self.body = self.root / "pr.md"
        env = patch.dict(os.environ, {
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_OUTPUT": str(self.out),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "GITHUB_TOKEN": "token",
        })
        env.start()
        self.addCleanup(env.stop)
        api = FakeAPI({"template_repository": {"full_name": TEMPLATE}})
        gh = patch.object(template_update, "GitHub", return_value=api)
        gh.start()
        self.addCleanup(gh.stop)

    def run_main(self, *extra):
        argv = ["--template-url", str(self.template), "--repo-dir", str(self.copy),
                "--pr-body", str(self.body), *extra]
        stream = StringIO()
        with redirect_stdout(stream):
            code = template_update.main(argv)
        return code, stream.getvalue()

    def outputs(self):
        return dict(line.split("=", 1) for line in
                    self.out.read_text(encoding="utf-8").splitlines())

    def test_ready(self):
        self.edit(self.template, {"README.md": "changed\n"})
        code, _ = self.run_main()
        self.assertEqual(code, 0)
        outputs = self.outputs()
        self.assertEqual(outputs["result"], "ready")
        self.assertEqual(outputs["template"], TEMPLATE)
        self.assertEqual(outputs["template_sha"], git(self.template, "rev-parse", "HEAD"))
        self.assertIn("merge this pull request yourself", self.body.read_text(encoding="utf-8"))
        self.assertIn("Prepared branch", self.summary.read_text(encoding="utf-8"))

    def test_pr_body_reads_released_versions(self):
        for version, expected in (("0.0.0", None), ("[x](y)", None),
                                  ("1.0.0", "Template version: 1.0.0 (")):
            with self.subTest(version=version):
                self.edit(self.template, {"version.txt": f"{version}\n"})
                self.assertEqual(self.run_main()[0], 0)
                body = self.body.read_text(encoding="utf-8")
                if expected:
                    self.assertIn(expected, body)
                else:
                    self.assertNotIn("Template version", body)

    def test_up_to_date_writes_no_pr_body(self):
        self.edit(self.template, {"repositories.yml": "forks: [theirs]\n"})
        code, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.outputs()["result"], "up-to-date")
        self.assertFalse(self.body.exists())

    def test_conflict(self):
        self.edit(self.copy, {"README.md": "line one\nmine\nline three\n"})
        self.edit(self.template, {"README.md": "line one\ntheirs\nline three\n"})
        code, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(self.outputs()["result"], "conflict")
        self.assertFalse(self.body.exists())
        self.assertIn("`README.md`", self.summary.read_text(encoding="utf-8"))

    def test_bad_template_is_exit_2(self):
        code, out = self.run_main("--template", "not valid")
        self.assertEqual(code, 2)
        self.assertIn("::error::template must look like owner/name", out)
        self.assertFalse(self.body.exists())

    def test_fetch_failure_is_exit_2(self):
        argv = ["--template-url", str(self.root / "missing"), "--repo-dir", str(self.copy),
                "--pr-body", str(self.body)]
        stream = StringIO()
        with redirect_stdout(stream):
            self.assertEqual(template_update.main(argv), 2)
        self.assertIn("::error::", stream.getvalue())


if __name__ == "__main__":
    unittest.main()
