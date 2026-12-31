import re
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from fork_updater.inventory import VALID_STATUSES
from fork_updater.template_update import RECIPE_ANCHOR, USER_OWNED_PATHS

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
HOW = (ROOT / "docs" / "HOW-IT-WORKS.md").read_text(encoding="utf-8")
OWNER_NOTES = ROOT / "docs" / "owner-instance.md"  # absent from the exported template
CHECK_NAMES = [
    "App client ID variable",
    "App private key secret",
    "App token (read)",
    "App permissions",
    "Repository visibility",
    "Issues enabled",
    "Forks discovered",
    "Update permissions",
    "Workflow sync permission",
]
FORM_KEYS = {"name", "description", "url", "public", "webhook_active"}


def timezone_examples(text: str) -> set[str]:
    """Zone names shown as `timezone: <zone>` examples in a document."""
    return set(re.findall(r"timezone:\s*([A-Za-z_]+/[A-Za-z_]+)", text))


def app_links() -> list[dict[str, list[str]]]:
    links = re.findall(r"https://github\.com/settings/apps/new\?[^\s)>\"]+", DOC)
    assert links, "docs/SETUP.md has no GitHub App creation link"
    return [parse_qs(urlparse(link).query) for link in links]


def app_link_params() -> dict[str, list[str]]:
    return app_links()[0]


class SetupDocTests(unittest.TestCase):
    def test_link_is_private_without_webhook(self):
        params = app_link_params()
        self.assertEqual(params["public"], ["false"])
        self.assertEqual(params["webhook_active"], ["false"])

    def test_link_requests_only_the_needed_permissions(self):
        params = app_link_params()
        self.assertEqual(params["contents"], ["write"])
        self.assertEqual(params["administration"], ["read"])
        self.assertEqual(params["workflows"], ["write"])
        self.assertEqual(params["pull_requests"], ["write"])
        self.assertEqual(set(params) - FORM_KEYS,
                         {"contents", "administration", "workflows",
                          "pull_requests"})

    def test_stricter_update_app_link(self):
        links = app_links()
        self.assertGreaterEqual(len(links), 2)
        params = links[1]
        self.assertEqual(params["contents"], ["write"])
        self.assertEqual(params["workflows"], ["write"])
        self.assertEqual(params["pull_requests"], ["write"])
        self.assertNotIn("administration", params)
        self.assertEqual(params["public"], ["false"])
        self.assertEqual(params["webhook_active"], ["false"])

    def test_link_prefills_a_name_to_extend(self):
        self.assertTrue(app_link_params()["name"][0].startswith("fork-updater-"))

    def test_doc_names_the_setup_pieces(self):
        for text in ("FORK_SYNC_APP_CLIENT_ID", "FORK_SYNC_APP_PRIVATE_KEY",
                     "Check setup"):
            self.assertIn(text, DOC)

    def test_troubleshooting_covers_every_check(self):
        for name in CHECK_NAMES:
            self.assertIn(f"| {name} |", DOC)

    def test_troubleshooting_covers_inventory_owner_mismatch(self):
        self.assertIn("inventory owner mismatch", DOC)

    def test_setup_explains_control_panel(self):
        for text in ("Fork control panel", "fork-control-panel", "Auto-sync",
                     "Ignore"):
            self.assertIn(text, DOC)

    def test_setup_warns_about_going_public(self):
        section = DOC.split("## 1. Use this template")[1].split("## 2.")[0]
        self.assertIn("history", section)
        self.assertIn("fresh repository", section)
        self.assertIn("edit history and comments", section)

    def test_setup_mentions_inactivity(self):
        self.assertIn("60 days", DOC)

    def test_troubleshooting_covers_panel_problems(self):
        for text in ("panel says it was out of date",
                     "panel change not applied", "panel not pinned"):
            self.assertIn(text, DOC.lower())

    def test_readme_links_panel_relatively(self):
        self.assertIn(
            "../../issues?q=is%3Aissue+is%3Aopen+label%3Afork-control-panel",
            README)

    def test_setup_explains_template_update(self):
        for text in ("Update from template", "template-update",
                     "## 11. Update from the template",
                     "### Update from the template by hand",
                     "UPDATE_APP_CLIENT_ID", "UPDATE_APP_PRIVATE_KEY",
                     "every repository the App is installed on"):
            self.assertIn(text, DOC)
        step = DOC.split("## 11. Update from the template")[1].split("\n### ")[0]
        for path in USER_OWNED_PATHS:
            self.assertIn(path, step)

    def test_setup_requires_merge_commit_and_warns_about_workflows(self):
        flat = lambda text: " ".join(text.split())
        step = flat(DOC.split("## 11. Update from the template")[1].split("\n### ")[0])
        self.assertIn("**Create a merge commit**", step)
        self.assertIn("not squash or rebase", step)
        self.assertIn("trusting the template's owner", step)
        self.assertIn("trusting the template's owner", flat(DOC.split("## 3.")[0]))
        self.assertIn("trust", README)
        self.assertIn("**Create a merge commit**", flat(README))
        self.assertIn("squash- or rebase-merged", flat(DOC.split("## Troubleshooting")[1]))

    def test_setup_documents_workflow_modes(self):
        flat = " ".join(DOC.split())
        for text in ("workflow_changes", "`review` (the default)", "`allow`",
                     "`block`", "needs-review", "Workflows: write first",
                     "The code, not the token, enforces `review` and `block`",
                     "A workflow-file push needs the App to have Workflows: write",
                     "App lacks Workflows: write", "Administration: read stays",
                     "that fork's secrets", "preview-fetch",
                     "README in your copy can conflict"):
            self.assertIn(text, flat)

    def test_troubleshooting_covers_sync_results(self):
        section = DOC.split("### Sync results")[1]
        for text in ("`needs-review`", "workflow update refused", "GH006",
                     "fetch first", "non-fast-forward", "authentication failed",
                     "repository not found", "git push failed"):
            self.assertIn(text, section)

    def test_stricter_setup_does_not_ask_to_accept_after_removing(self):
        stricter = DOC.split("### Stricter setup")[1].split("\n## ")[0]
        self.assertNotIn("accept the change", stricter)

    def test_setup_explains_utc_schedule(self):
        step = DOC.split("## 6. Optional: set your time zone")[1]
        step = step.split("\n## 7.")[0]
        for needed in ("UTC", "timezone:", ".github/workflows/monitor.yml",
                       ".github/workflows/sync.yml",
                       "https://en.wikipedia.org/wiki/List_of_tz_database_time_zones"):
            self.assertIn(needed, step)
        self.assertEqual(timezone_examples(step), {"America/Chicago"})

    def test_recipe_heading_matches_conflict_summary_anchor(self):
        self.assertEqual(RECIPE_ANCHOR, "update-from-the-template-by-hand")
        self.assertIn("### Update from the template by hand", DOC)

    def recipe_block(self) -> str:
        recipe = DOC.split("### Update from the template by hand")[1].split("\n## ")[0]
        return re.search(r"```bash\n(.*?)```", recipe, re.S).group(1)

    def test_recipe_restores_owned_files_before_committing(self):
        block = self.recipe_block()
        self.assertIn("--no-commit", block)
        for path in USER_OWNED_PATHS:
            self.assertIn(path, block)

    def test_recipe_grafts_a_shared_start_and_removes_it_before_commit(self):
        block = self.recipe_block()
        self.assertIn("git replace --graft", block)
        self.assertIn("git replace -d", block)
        self.assertNotIn("--allow-unrelated-histories", DOC)
        self.assertLess(block.index("git replace --graft"), block.index("--no-commit"))
        self.assertLess(block.index("--no-commit"), block.index("git replace -d"))
        self.assertNotIn("git commit", block)
        self.assertNotIn("git push", block)

    def test_troubleshooting_covers_template_update(self):
        for name in ("Update from template stopped: conflicts",
                     "Update from template: not created from a template"):
            self.assertIn(f"| {name} |", DOC)

    def test_readme_states_update_risk(self):
        self.assertIn("Update from template", README)
        self.assertIn("every repository the App is installed on", README)

    def test_readme_leads_with_the_dashboard(self):
        self.assertLess(README.index("## Fork dashboard"), README.index("## What it does"))
        self.assertLess(README.index("<img"), README.index("## What it does"))

    def test_readme_is_for_template_users(self):
        for heading in ("## What it does", "## Why it's safe",
                        "## Set up your own copy", "### Update from template",
                        "## Fork dashboard", "## Learn more"):
            self.assertIn(f"\n{heading}\n", README)
        self.assertIn("(docs/SETUP.md)", README)
        self.assertIn("(docs/HOW-IT-WORKS.md)", README)
        for text in ("owner-instance", "Deployment state"):
            self.assertNotIn(text, README)
        self.assertEqual(timezone_examples(README), set())
        self.assertIn("No observations yet", README)

    def test_readme_names_no_configured_owner(self):
        config = yaml.safe_load(
            (ROOT / "repositories.yml").read_text(encoding="utf-8")) or {}
        keys = (config.get("repositories") or {}).keys()
        owners = {key.split("/")[0] for key in keys}
        for owner in owners:
            self.assertNotIn(owner, README)
            self.assertNotIn(owner, HOW)

    def test_how_it_works_keeps_reference_material(self):
        for text in ("Synchronization safety", "Never force-push",
                     "observational only",
                     "uv run --locked python -m unittest discover -s tests -v",
                     "your-username/", "policy: monitor"):
            self.assertIn(text, HOW)
        reports = HOW.split("## Reports")[1]
        for status in VALID_STATUSES:
            self.assertIn(f"| `{status}` |", reports)
        example = HOW.split("~~~yaml")[1].split("~~~")[0]
        self.assertIn("defaults:\n  policy: monitor", example)
        self.assertLessEqual(timezone_examples(HOW), {"America/Chicago"})

    @unittest.skipUnless(OWNER_NOTES.exists(), "owner notes are not exported")
    def test_owner_instance_doc_exists(self):
        doc = OWNER_NOTES.read_text(encoding="utf-8")
        self.assertIn("Deployment state", doc)

    @unittest.skipUnless(OWNER_NOTES.exists(), "owner notes are not exported")
    def test_owner_instance_documents_publishing(self):
        doc = OWNER_NOTES.read_text(encoding="utf-8")
        for text in ("python -m fork_updater.export_template", "--run-tests",
                     "merge_base", "Create a merge commit",
                     "Template repository"):
            self.assertIn(text, doc)
        self.assertIn("--owner <owner>", doc)
        for command in re.findall(r"fork_updater\.export_template[^\n]*", doc):
            self.assertIn("--owner <owner>", command)
        publish = doc.split("## Publishing the template")[1].split("\n## ")[0]
        create = publish.index("gh repo create")
        self.assertNotIn("--push", publish[create:].split("\n")[0])
        disable = publish.index("actions/permissions")
        self.assertIn("enabled=false", publish[disable:disable + 120])
        push = publish.index("git push")
        self.assertLess(create, disable)
        self.assertLess(disable, push)
        self.assertLess(publish.index("--template"), push)
        for name in ("monitor.yml", "sync.yml"):
            self.assertIn(f"gh workflow disable {name}", publish)
        self.assertNotIn('gh workflow disable "', publish)
        self.assertIn("gh run list", publish)
        self.assertIn("run needs the **template** input; only **merge_base** is first-run-only", doc)

    def test_relative_links_resolve(self):
        for name, base, text in (("README.md", ROOT, README),
                                 ("docs/HOW-IT-WORKS.md", ROOT / "docs", HOW)):
            for target in re.findall(r"\]\(([^)#]*)", text):
                if not target or "://" in target or target.startswith(("../../", "mailto:")):
                    continue
                path = target.split("?")[0]
                if path == "fork-inventory.json":
                    continue  # generated by the first monitor run
                self.assertTrue((base / path).exists(), f"{name}: {target}")

    def test_no_owner_or_repo_specific_github_urls(self):
        self.assertIsNone(re.search(
            r"https://github\.com/(?!settings/)[A-Za-z0-9-]+/[A-Za-z0-9._-]+",
            DOC))


if __name__ == "__main__":
    unittest.main()
