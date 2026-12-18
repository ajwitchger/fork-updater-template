import unittest

from fork_updater.config import Config, RepoPolicy
from fork_updater.panel import (
    MAX_BODY, PANEL_LABEL, PANEL_TITLE, PanelError, Row, config_sha, panel_rows,
    parse_panel, render_panel,
)
from fixtures import OWNER


def entry(name, visibility="public", monitor="missing"):
    result = {"repository": f"{OWNER}/{name}", "visibility": visibility}
    if monitor != "missing":
        result["monitor"] = monitor
    return result


def inventory(*entries):
    return {"owner": OWNER, "repositories": list(entries)}


def config(default="auto-sync", **policies):
    return Config(default, {f"{OWNER}/{name}": policy
                            for name, policy in policies.items()})


TEXT = "defaults:\n  policy: auto-sync\nrepositories: {}\n"


def render(cfg, inv, *, instance_public=False, text=TEXT):
    return render_panel(cfg, inv, owner=OWNER, instance_public=instance_public,
                        config_text=text)


class PanelTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(PANEL_TITLE, "Fork control panel")
        self.assertEqual(PANEL_LABEL, "fork-control-panel")
        self.assertEqual(MAX_BODY, 60000)

    def test_render_round_trips_through_parse(self):
        cfg = config(**{"one": RepoPolicy("auto-sync"), "two": RepoPolicy("monitor"),
                        "three": RepoPolicy("ignore")})
        inv = inventory(entry("One"), entry("two"), entry("three"))
        state = parse_panel(render(cfg, inv))
        self.assertEqual(state.fork_count, 3)
        self.assertEqual(state.config_sha, config_sha(TEXT))
        self.assertEqual(len(state.config_sha), 12)
        self.assertTrue(state.default_auto_sync)
        self.assertEqual(state.rows, {
            f"{OWNER}/one": (f"{OWNER}/One", True, False),
            f"{OWNER}/three": (f"{OWNER}/three", False, True),
            f"{OWNER}/two": (f"{OWNER}/two", False, False),
        })

    def test_config_sha_is_twelve_hex_of_sha256(self):
        import hashlib
        self.assertEqual(config_sha("x"), hashlib.sha256(b"x").hexdigest()[:12])

    def test_default_checkbox_tracks_default_policy(self):
        for default, expected in (("auto-sync", True), ("monitor", False)):
            with self.subTest(default=default):
                state = parse_panel(render(config(default), inventory()))
                self.assertEqual(state.default_auto_sync, expected)

    def test_status_text(self):
        cases = (
            ({"status": "behind", "behind_by": 3}, "· behind 3 <!--"),
            ({"status": "ahead", "ahead_by": 2}, "· ahead 2 <!--"),
            ({"status": "diverged", "ahead_by": 1, "behind_by": 2},
             "· diverged (ahead 1, behind 2) <!--"),
            ({"status": "identical"}, "· identical <!--"),
            ({"status": "unrelated"}, "· unrelated <!--"),
            ({"status": "weird"}, "· unknown <!--"),
            ("missing", "· not checked yet <!--"),
        )
        for monitor, expected in cases:
            with self.subTest(monitor=monitor):
                body = render(config(), inventory(entry("a", monitor=monitor)))
                self.assertIn(expected, body)

    def test_config_only_entries_render_as_rows(self):
        cfg = config(**{"mixed-case": RepoPolicy("ignore")})
        text = ("defaults:\n  policy: auto-sync\nrepositories:\n"
                f"  {OWNER}/Mixed-Case:\n    policy: ignore\n")
        body = render(cfg, inventory(), text=text)
        self.assertIn(f"**{OWNER}/Mixed-Case** · not checked yet "
                      f"<!-- fork:{OWNER}/Mixed-Case -->", body)
        rows = panel_rows(cfg, inventory(), owner=OWNER, instance_public=False,
                          config_text=text)
        self.assertEqual(rows, [Row(f"{OWNER}/Mixed-Case", "public", "ignore",
                                    "not checked yet")])

    def test_config_only_entry_falls_back_to_lowercase_key(self):
        cfg = config(**{"fork": RepoPolicy("monitor")})
        rows = panel_rows(cfg, inventory(), owner=OWNER, instance_public=False)
        self.assertEqual([row.name for row in rows], [f"{OWNER}/fork"])

    def test_config_entry_in_inventory_is_not_duplicated(self):
        cfg = config(**{"fork": RepoPolicy("monitor")})
        rows = panel_rows(cfg, inventory(entry("Fork")), owner=OWNER,
                          instance_public=False)
        self.assertEqual([row.name for row in rows], [f"{OWNER}/Fork"])

    def test_rows_order_and_effective_policy(self):
        cfg = config(**{
            "priv-sync": RepoPolicy("auto-sync", private=True),
            "cfg-private": RepoPolicy("auto-sync", private=True),
        })
        inv = inventory(entry("zed"), entry("Alpha"), entry("priv-sync", "private"),
                        entry("priv-plain", "private"))
        rows = panel_rows(cfg, inv, owner=OWNER, instance_public=False)
        self.assertEqual([(r.name, r.visibility, r.policy) for r in rows], [
            (f"{OWNER}/Alpha", "public", "auto-sync"),
            (f"{OWNER}/zed", "public", "auto-sync"),
            (f"{OWNER}/cfg-private", "private", "auto-sync"),
            (f"{OWNER}/priv-plain", "private", "monitor"),
            (f"{OWNER}/priv-sync", "private", "auto-sync"),
        ])

    def test_other_owner_public_entries_are_skipped(self):
        inv = inventory({"repository": "someone-else/fork", "visibility": "public"})
        self.assertEqual(panel_rows(config(), inv, owner=OWNER,
                                    instance_public=False), [])

    def test_public_instance_omits_private_section(self):
        cfg = config(**{"cfg-private": RepoPolicy("auto-sync", private=True)})
        inv = inventory(entry("pub"), entry("secret-fork", "private"))
        body = render(cfg, inv, instance_public=True)
        for text in ("Private forks", "WARNING", "secret-fork", "cfg-private"):
            self.assertNotIn(text, body)
        self.assertIn("forks=1 ", body)
        self.assertEqual(parse_panel(body).fork_count, 1)

    def test_private_section_has_warning(self):
        inv = inventory(entry("pub"), entry("secret-fork", "private"))
        body = render(config(), inv)
        self.assertIn("### Private forks", body)
        self.assertLess(body.index("> [!WARNING]"), body.index("secret-fork"))
        self.assertIn("forks=2 ", body)

    def test_empty_sections_say_no_forks_yet(self):
        body = render(config(), inventory())
        self.assertEqual(body.count("_No forks yet._"), 2)
        body = render(config(), inventory(), instance_public=True)
        self.assertEqual(body.count("_No forks yet._"), 1)

    def test_exact_layout(self):
        inv = inventory(entry("a", monitor={"status": "behind", "behind_by": 3}))
        body = render(config(), inv, instance_public=True)
        expected_head = (
            f"<!-- fork-control-panel v1 config={config_sha(TEXT)} forks=1 -->\n")
        self.assertTrue(body.startswith(expected_head))
        self.assertIn("\n\n- [x] Auto-sync new public forks by default "
                      "<!-- panel:default -->\n\n### Public forks\n\n", body)
        self.assertIn(f"- **{OWNER}/a** · behind 3 <!-- fork:{OWNER}/a -->\n"
                      "  - [x] Auto-sync\n  - [ ] Ignore\n", body)
        self.assertTrue(body.endswith("\n"))

    def test_parse_accepts_uppercase_x_and_crlf(self):
        body = render(config("monitor"), inventory(entry("a")))
        body = body.replace("- [ ] Auto-sync new", "- [X] Auto-sync new")
        body = body.replace("  - [ ] Ignore", "  - [X] Ignore").replace("\n", "\r\n")
        state = parse_panel(body)
        self.assertTrue(state.default_auto_sync)
        self.assertEqual(state.rows[f"{OWNER}/a"], (f"{OWNER}/a", False, True))

    def test_parse_rejects(self):
        good = render(config(), inventory(entry("a"), entry("b")))
        marker = f"<!-- fork:{OWNER}/a -->"
        cases = {
            "missing header": "\n".join(good.split("\n")[1:]),
            "missing default": good.replace(" <!-- panel:default -->", ""),
            "missing checkboxes": good.replace(
                f"{marker}\n  - [x] Auto-sync\n  - [ ] Ignore", marker),
            "missing ignore line": good.replace(
                f"{marker}\n  - [x] Auto-sync\n  - [ ] Ignore\n",
                f"{marker}\n  - [x] Auto-sync\n"),
            "duplicate marker": good.replace(f"fork:{OWNER}/b", f"fork:{OWNER}/A"),
            "row count differs": good.replace("forks=2", "forks=3"),
            "bad marker name": good.replace(f"fork:{OWNER}/a", "fork:not-a-repo"),
            "extra slash": good.replace(f"fork:{OWNER}/a", f"fork:{OWNER}/a/b"),
        }
        for label, body in cases.items():
            with self.subTest(label), self.assertRaises(PanelError):
                parse_panel(body)

    def test_render_refuses_oversized_body(self):
        names = [f"n{i:03d}" + "x" * 100 for i in range(400)]
        inv = inventory(*(entry(name) for name in names))
        with self.assertRaises(PanelError) as caught:
            render(config(), inv)
        self.assertIn("60000", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
