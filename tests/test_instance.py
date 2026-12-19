"""Instance visibility probe: fails closed to public."""
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fork_updater.github import GitHubError
from fork_updater.instance import instance_is_private, main


class FakeAPI:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.paths = []

    def get(self, path):
        self.paths.append(path)
        if self.error:
            raise self.error
        return self.response


class InstanceVisibilityTests(unittest.TestCase):
    def test_private_repo_is_private(self):
        api = FakeAPI({"private": True})
        self.assertTrue(instance_is_private(api, "example-user/fork-updater"))
        self.assertEqual(api.paths, ["/repos/example-user/fork-updater"])

    def test_public_repo_is_public(self):
        self.assertFalse(instance_is_private(FakeAPI({"private": False}), "example-user/x"))

    def test_errors_fail_closed_to_public(self):
        self.assertFalse(instance_is_private(FakeAPI(error=GitHubError("boom")), "example-user/x"))
        self.assertFalse(instance_is_private(FakeAPI([]), "example-user/x"))
        self.assertFalse(instance_is_private(FakeAPI({}), "example-user/x"))
        self.assertFalse(instance_is_private(FakeAPI({"private": "true"}), "example-user/x"))
        api = FakeAPI({"private": True})
        self.assertFalse(instance_is_private(api, ""))
        self.assertEqual(api.paths, [])

    def test_cli_writes_step_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            env = {"GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": "example-user/x",
                   "GITHUB_TOKEN": "t"}
            buffer = StringIO()
            with patch.dict(os.environ, env), \
                    patch("fork_updater.instance.instance_is_private", return_value=True), \
                    redirect_stdout(buffer):
                code = main([])
            self.assertEqual(code, 0)
            self.assertEqual(output.read_text(), "private=true\n")
        self.assertEqual(buffer.getvalue(), "private=true\n")

    def test_cli_marks_probe_failure_in_step_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            env = {"GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": "example-user/x",
                   "GITHUB_TOKEN": "t"}
            with patch.dict(os.environ, env), \
                    patch("fork_updater.instance.GitHub",
                          return_value=FakeAPI(error=GitHubError("x"))), \
                    redirect_stdout(StringIO()):
                self.assertEqual(main([]), 0)
            self.assertEqual(output.read_text(), "private=false\nprobe_failed=true\n")

    def test_cli_public_repo_is_not_a_probe_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            env = {"GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": "example-user/x",
                   "GITHUB_TOKEN": "t"}
            with patch.dict(os.environ, env), \
                    patch("fork_updater.instance.GitHub",
                          return_value=FakeAPI({"private": False})), \
                    redirect_stdout(StringIO()):
                self.assertEqual(main([]), 0)
            self.assertEqual(output.read_text(), "private=false\n")

    def test_cli_warns_when_probe_fails(self):
        env = {"GITHUB_REPOSITORY": "example-user/x", "GITHUB_TOKEN": "t"}
        buffer = StringIO()
        with patch.dict(os.environ, env), \
                patch("fork_updater.instance.GitHub", return_value=FakeAPI(error=GitHubError("x"))), \
                redirect_stdout(buffer):
            os.environ.pop("GITHUB_OUTPUT", None)
            code = main([])
        self.assertEqual(code, 0)
        self.assertIn("private=false\n", buffer.getvalue())
        self.assertIn("::warning::Could not read this repository's visibility; "
                      "treating it as public", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
