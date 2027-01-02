"""Tests for dashboard.yml, the settings-driven drawing, and the local preview."""
import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from xml.etree import ElementTree

from fixtures import OWNER
from fork_updater import dashboard, dashboard_preview
from fork_updater.config import ConfigError
from fork_updater.dashboard_settings import (
    CARD_LABELS, DEFAULT_SETTINGS, SECTION_LABELS, Colors, load_settings, parse_settings,
)
from fork_updater.dashboard_preview import sample_inventory
from fork_updater.dashboard_svg import (
    SECTION_ROLES, STATUS_ROLES, render_inventory, render_overview,
)
from fork_updater.inventory import VALID_STATUSES, empty_inventory
from fork_updater.main import main as cli_main

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "template/dashboard.yml"


def texts(image):
    return [node.text for node in ElementTree.fromstring(image).iter()
            if node.tag.endswith("}text")]


def boxes(image):
    """Return (card rectangles, text nodes, image height)."""
    root = ElementTree.fromstring(image)
    cards = [tuple(int(node.get(key)) for key in ("x", "y", "width", "height"))
             for node in root.iter()
             if node.tag.endswith("}rect") and node.get("rx") in {"7", "12"}]
    return cards, [n for n in root.iter() if n.tag.endswith("}text")], int(root.get("height"))


class ParseTests(unittest.TestCase):
    def test_empty_file_and_empty_groups_keep_defaults(self):
        for text in ("", "# only a comment\n", "colors:\nstatus:\n  labels:\n"):
            with self.subTest(text=text):
                self.assertEqual(parse_settings(text), DEFAULT_SETTINGS)

    def test_one_setting_leaves_the_rest_alone(self):
        settings = parse_settings(
            'colors:\n  behind: "#ABC"\ninventory:\n  labels:\n    behind: Updates\n')
        self.assertEqual(settings.colors, Colors(behind="#ABC"))
        self.assertEqual(settings.inventory.labels, SECTION_LABELS | {"behind": "Updates"})
        self.assertEqual(settings.status, DEFAULT_SETTINGS.status)

    def test_invalid_settings_name_the_problem(self):
        for text, message in (
            ("colours: {}", r"unknown setting\(s\) in the file: colours"),
            ("- colors", "the file must be a group"),
            ("colors: blue", "colors must be a group"),
            ('colors:\n  backgruond: "#000"', r"in colors: backgruond"),
            ("colors:\n  text: #fff\n", "colors.text must be a hex color in quotes"),
            ("colors:\n  text: red", "colors.text must be a hex color"),
            ("colors:\n  text: '#fff\"/><script>'", "colors.text must be a hex color"),
            ("colors:\n  text: \"#fff\\n\"", "colors.text must be a hex color"),
            ("text_sizes:\n  body: 11", "text_sizes.body must be a whole number from 12 to 24"),
            ("text_sizes:\n  body: '16'", "text_sizes.body must be a whole number"),
            ("status:\n  columns: true", "status.columns must be a whole number from 1 to 4"),
            ("inventory:\n  columns: 0", "inventory.columns must be a whole number from 1 to 3"),
            ("status:\n  title: ''", "status.title must not be blank"),
            ("status:\n  title: yes", "status.title must be text"),
            ("status:\n  title: \"a\\x07\"", r"status.title contains an unsupported hidden character \(U\+0007\)"),
            ("status:\n  title: \"a\\u202Eb\"", r"hidden character \(U\+202E\)"),
            ("status:\n  title: \"a\\nb\"", "status.title must be on one line"),
            ("status:\n  title: \"\\u200D\"", "status.title must not be blank"),
            ("status:\n  title: " + "x" * 201, "status.title must be at most 200 characters, not 201"),
            ("status:\n  cards: []", "status.cards must be a list with at least one"),
            ("status:\n  cards: public", "status.cards must be a list"),
            ("status:\n  cards: [publik]", "unknown name in status.cards: publik"),
            ("status:\n  cards: [[public]]", "unknown name in status.cards"),
            ("status:\n  cards: [public, public]", "status.cards lists a name twice"),
            ("inventory:\n  labels:\n    nope: x", r"in inventory.labels: nope"),
            ("colors: {}\ncolors: {}", "duplicate YAML key: colors"),
            ("colors: [", "dashboard.yml: "),
            ("? [a]\n: b", "dashboard.yml: "),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(ConfigError, message) as ctx:
                parse_settings(text)
            self.assertTrue(str(ctx.exception).startswith("dashboard.yml: "))

    def test_text_may_use_joined_emoji_and_non_breaking_spaces(self):
        title = "\U0001f469\u200d\U0001f4bb My\u00a0forks \u2b50"
        settings = parse_settings(json.dumps({"status": {"title": title}}, ensure_ascii=False))
        self.assertEqual(settings.status.title, title)
        self.assertIn(title, texts(render_overview(sample_inventory(), settings)))

    def test_only_the_default_file_may_be_missing(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            self.assertEqual(load_settings(), DEFAULT_SETTINGS)
            with self.assertRaisesRegex(ConfigError, "cannot read nope.yml"):
                load_settings("nope.yml")

    def test_every_status_and_section_has_a_color(self):
        self.assertEqual(set(STATUS_ROLES), VALID_STATUSES)
        self.assertEqual(set(SECTION_ROLES), set(SECTION_LABELS))
        for role in (*STATUS_ROLES.values(), *SECTION_ROLES.values()):
            self.assertTrue(hasattr(DEFAULT_SETTINGS.colors, role), role)

    def test_committed_file_is_valid(self):
        load_settings(ROOT / "dashboard.yml") if (ROOT / "dashboard.yml").exists() else None

    @unittest.skipUnless(STARTER.exists(), "template overlay is removed by the export")
    def test_starter_lists_every_setting_at_its_default(self):
        text = STARTER.read_text(encoding="utf-8")
        self.assertEqual(parse_settings(text), DEFAULT_SETTINGS)
        active = re.sub(r"(?m)^(\s*)#(?=[a-z]|  -)", r"\1", text)
        self.assertEqual(parse_settings(active), DEFAULT_SETTINGS)
        for block, names in (("colors", vars(DEFAULT_SETTINGS.colors)),
                             ("text_sizes", vars(DEFAULT_SETTINGS.text_sizes)),
                             ("status", vars(DEFAULT_SETTINGS.status)),
                             ("inventory", vars(DEFAULT_SETTINGS.inventory))):
            section = active.split(f"\n{block}:\n")[1].split("\n\n")[0]
            for name in names:
                self.assertRegex(section, rf"(?m)^  {name}:")
        for name in (*CARD_LABELS, *SECTION_LABELS):
            self.assertRegex(active, rf"(?m)^    {name}: ")

    def test_documented_example_is_valid(self):
        doc = (ROOT / "docs/HOW-IT-WORKS.md").read_text(encoding="utf-8")
        section = doc.split("### Customize the dashboard")[1].split("\n## ")[0]
        example = re.search(r"~~~yaml\n(.*?)~~~", section, re.S).group(1)
        self.assertNotEqual(parse_settings(example), DEFAULT_SETTINGS)


class DrawingTests(unittest.TestCase):
    def test_theme_replaces_every_default_color(self):
        names = list(vars(Colors()))
        theme = {name: f"#0000{number:02x}" for number, name in enumerate(names)}
        settings = parse_settings(json.dumps({"colors": theme}))
        for render in (render_overview, render_inventory):
            used = set(re.findall(r'(?:fill|stroke)="(#\w+)"',
                                  render(sample_inventory(), settings)))
            self.assertLessEqual(used, set(theme.values()))

    def test_cards_follow_order_labels_and_columns(self):
        settings = parse_settings(
            "status:\n  columns: 2\n  cards: [review, public]\n  subtitle: ''\n  note: ''\n"
            "  title: My <forks>\n  labels:\n    public: Open source\n")
        image = render_overview(sample_inventory(), settings)
        found = texts(image)
        self.assertEqual(found[0], "My <forks>")
        self.assertLess(found.index("Monitor: review"), found.index("Open source"))
        self.assertNotIn("Private", found)
        self.assertNotIn(DEFAULT_SETTINGS.status.subtitle, found)
        self.assertNotIn(DEFAULT_SETTINGS.status.note, found)
        cards, _, _ = boxes(image)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0][1], cards[1][1])

    def test_sections_follow_order_and_hidden_forks_are_counted(self):
        settings = parse_settings(
            "inventory:\n  sections: [up_to_date, behind]\n  labels:\n    behind: Updates\n")
        found = texts(render_inventory(sample_inventory(), settings))
        self.assertLess(found.index("UP TO DATE  ·  2"), found.index("Updates  ·  2"))
        self.assertNotIn("REVIEW REQUIRED  ·  2", found)
        self.assertTrue(any("16 not shown" in line for line in found))
        self.assertFalse(any("not shown" in line
                             for line in texts(render_inventory(sample_inventory()))))

    def test_hiding_every_populated_section_is_not_mistaken_for_no_report(self):
        inventory = sample_inventory()
        inventory["repositories"] = [repo for repo in inventory["repositories"]
                                     if repo["repository"].endswith("/behind-fork")]
        settings = parse_settings("inventory:\n  sections: [other]\n")
        image = render_inventory(inventory, settings)
        self.assertIn("hidden in the dashboard settings", image)
        self.assertNotIn("Awaiting", image)
        self.assertIn("Awaiting", render_inventory(empty_inventory(OWNER), settings))

    def test_sample_fills_both_columns_of_every_section(self):
        found = texts(render_inventory(sample_inventory()))
        for label in SECTION_LABELS.values():
            self.assertIn(f"{label}  ·  2", found)
        self.assertEqual(DEFAULT_SETTINGS.inventory.columns, 2)

    def test_published_sample_images_match_the_sample(self):
        # Redraw them with: python -m fork_updater.dashboard_preview --sample
        for name, render in (("overview", render_overview), ("inventory", render_inventory)):
            image = ROOT / f"assets/readme/sample-{name}.svg"
            self.assertEqual(image.read_text(encoding="utf-8"), render(sample_inventory()), name)

    def test_layout_stays_inside_boxes_at_extreme_sizes(self):
        long = "Several words that need more than one line " * 4
        for sizes in ({"title": 12, "section": 12, "body": 12, "value": 16},
                      {"title": 40, "section": 32, "body": 24, "value": 48}):
            for status_columns, fork_columns in ((1, 1), (2, 2), (3, 3), (4, 3)):
                settings = parse_settings(json.dumps({
                    "text_sizes": sizes,
                    "status": {"columns": status_columns, "title": long, "subtitle": long,
                               "note": long, "labels": {"private": long}},
                    "inventory": {"columns": fork_columns, "title": long,
                                  "labels": {"behind": long}},
                }))
                for render in (render_overview, render_inventory):
                    with self.subTest(sizes=sizes, columns=(status_columns, fork_columns),
                                      render=render.__name__):
                        self.check_layout(render(sample_inventory(), settings))

    def check_layout(self, image):
        cards, nodes, height = boxes(image)
        for number, (x, y, width, tall) in enumerate(cards):
            self.assertLessEqual(x + width, 840 - 24)
            for x2, y2, width2, tall2 in cards[number + 1:]:
                self.assertTrue(x + width < x2 or x2 + width2 < x
                                or y + tall < y2 or y2 + tall2 < y, "cards overlap")
        for node in nodes:
            x, y, size = (int(node.get(key)) for key in ("x", "y", "font-size"))
            self.assertLess(y, height)
            self.assertGreaterEqual(y - size, 0)
            inside = [card for card in cards
                      if card[0] < x < card[0] + card[2] and card[1] < y < card[1] + card[3]]
            if x not in (24, 840 - 24):
                self.assertTrue(inside, node.text)
            for card in inside:
                self.assertGreaterEqual(y - size, card[1])
            if not inside:
                for left, top, width, tall in cards:
                    self.assertFalse(top < y < top + tall, f"{node.text} overlaps a card")


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.enterContext(contextlib.chdir(self.dir))

    def run_main(self, main, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def publish(self):
        Path("report.json").write_text(json.dumps({
            "owner": OWNER, "checked_at": "2026-11-01T13:23:00+00:00",
            "apply_sync": False, "repositories": []}), encoding="utf-8")
        return self.run_main(dashboard.main, "--kind", "monitor", "--report", "report.json",
                             "--run-id", "7", "--conclusion", "success", "--owner", OWNER)

    def test_publishing_uses_dashboard_yml(self):
        Path("dashboard.yml").write_text("status:\n  title: Mine\n", encoding="utf-8")
        self.assertEqual(self.publish()[0], 0)
        self.assertIn("Mine", texts(Path("assets/fork-overview.svg").read_text("utf-8")))

    def test_invalid_settings_stop_publishing_before_any_write(self):
        Path("dashboard.yml").write_text("colors:\n  text: red\n", encoding="utf-8")
        code, _, err = self.publish()
        self.assertEqual(code, 2)
        self.assertIn("Configuration invalid: dashboard.yml: colors.text", err)
        self.assertFalse(Path("fork-inventory.json").exists())
        self.assertFalse(Path("assets").exists())

    def test_check_config_validates_dashboard_settings(self):
        Path("repositories.yml").write_text(
            "defaults:\n  policy: monitor\nrepositories: {}\n", encoding="utf-8")
        argv = ("--check-config", "--owner", OWNER)
        self.assertEqual(self.run_main(cli_main, *argv)[0], 0)
        Path("dashboard.yml").write_text("nope: 1\n", encoding="utf-8")
        code, _, err = self.run_main(cli_main, *argv)
        self.assertEqual(code, 2)
        self.assertIn("nope", err)

    def test_preview_uses_the_inventory_without_changing_it(self):
        inventory = json.dumps(empty_inventory(OWNER))
        Path("fork-inventory.json").write_text(inventory, encoding="utf-8")
        Path("dashboard.yml").write_text("inventory:\n  title: Mine\n", encoding="utf-8")
        code, out, _ = self.run_main(dashboard_preview.main)
        self.assertEqual(code, 0)
        self.assertIn("fork-inventory.json", out)
        image = Path("dashboard-preview/fork-inventory.svg").read_text("utf-8")
        self.assertIn("Mine", image)
        self.assertIn("Awaiting", image)
        self.assertTrue(Path("dashboard-preview/index.html").exists())
        self.assertEqual(Path("fork-inventory.json").read_text("utf-8"), inventory)
        self.assertFalse(Path("assets").exists())

    def test_preview_falls_back_to_or_is_asked_for_sample_forks(self):
        self.assertIn("sample forks", self.run_main(dashboard_preview.main)[1])
        Path("fork-inventory.json").write_text("{}", encoding="utf-8")
        self.assertIn("sample forks", self.run_main(dashboard_preview.main, "--sample")[1])

    def test_preview_reports_bad_input(self):
        for text in ("{", "[]", "{}"):
            Path("fork-inventory.json").write_text(text, encoding="utf-8")
            code, _, err = self.run_main(dashboard_preview.main)
            self.assertEqual(code, 2)
            self.assertIn("Preview failed", err)
        self.assertFalse(Path("dashboard-preview").exists())

    def test_preview_folder_is_ignored_by_git(self):
        self.assertIn("dashboard-preview/",
                      (ROOT / ".gitignore").read_text("utf-8").splitlines())


if __name__ == "__main__":
    unittest.main()
