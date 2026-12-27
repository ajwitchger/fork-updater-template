"""Template-mode defaults: placeholder dashboard and the template/ overlay."""
from pathlib import Path
import unittest
from xml.etree import ElementTree

from fixtures import OWNER
from fork_updater.config import load_config
from fork_updater.dashboard_svg import (
    PLACEHOLDER_TEXT, render_placeholder_inventory, render_placeholder_overview,
)

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template"
OVERLAY_PATHS = (
    "template/repositories.yml",
    "template/dashboard.yml",
    "template/assets/fork-overview.svg",
    "template/assets/fork-inventory.svg",
)
needs_overlay = unittest.skipUnless(
    TEMPLATE.exists(), "template overlay is removed by the export")


class PlaceholderRenderTests(unittest.TestCase):
    def test_placeholders_are_deterministic_and_neutral(self):
        for render in (render_placeholder_overview, render_placeholder_inventory):
            with self.subTest(render=render.__name__):
                svg = render()
                self.assertEqual(svg, render())
                root = ElementTree.fromstring(svg)
                texts = ["".join(node.itertext()) for node in root.iter(
                    "{http://www.w3.org/2000/svg}text")]
                self.assertIn(PLACEHOLDER_TEXT, texts)
                self.assertFalse([text for text in texts if "/" in text])


@needs_overlay
class TemplateOverlayTests(unittest.TestCase):
    def test_overlay_svgs_match_renderer(self):
        self.assertEqual(
            (TEMPLATE / "assets/fork-overview.svg").read_text(encoding="utf-8"),
            render_placeholder_overview())
        self.assertEqual(
            (TEMPLATE / "assets/fork-inventory.svg").read_text(encoding="utf-8"),
            render_placeholder_inventory())

    def test_overlay_config_is_monitor_only(self):
        path = TEMPLATE / "repositories.yml"
        config = load_config(path, owner=OWNER)
        self.assertEqual(config.default_policy, "monitor")
        self.assertEqual(config.policies, {})
        self.assertEqual(config.default_workflow_changes, "review")
        text = path.read_text(encoding="utf-8")
        for token in ("workflow_changes", "review", "allow", "block", "default"):
            self.assertIn(token, text)
        self.assertIn("control panel", text.lower())
        self.assertIn("docs/SETUP.md", text)

    def test_overlay_has_no_inventory(self):
        self.assertFalse((TEMPLATE / "fork-inventory.json").exists())

    def test_overlay_doc_maps_each_overlay_path(self):
        self.assertFalse((TEMPLATE / "README.md").exists())
        text = (TEMPLATE / "OVERLAY.md").read_text(encoding="utf-8")
        for path in OVERLAY_PATHS:
            with self.subTest(path=path):
                self.assertIn(f"`{path}` | `{path.removeprefix('template/')}`", text)
        self.assertIn("not exported", " ".join(text.split()))


class ExportedTemplateTests(unittest.TestCase):
    @unittest.skipIf((ROOT / "fork-inventory.json").exists(),
                     "this instance has a live inventory")
    def test_root_svgs_are_placeholders_without_inventory(self):
        self.assertEqual(
            (ROOT / "assets/fork-overview.svg").read_text(encoding="utf-8"),
            render_placeholder_overview())
        self.assertEqual(
            (ROOT / "assets/fork-inventory.svg").read_text(encoding="utf-8"),
            render_placeholder_inventory())


if __name__ == "__main__":
    unittest.main()
