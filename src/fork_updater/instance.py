"""Read whether the instance repository is private. Fails closed to public."""
import os
import sys

from .github import GitHub, GitHubError


def instance_is_private(api, repository, *, failures=None):
    """True only when the API says this repository is private.

    Any failure to learn the answer returns False, so callers treat the
    instance as public and keep private forks out of reach. When ``failures``
    is a list, a failed probe appends a reason to it.
    """
    try:
        if not repository:
            raise KeyError("repository")
        return api.get(f"/repos/{repository}")["private"] is True
    except (GitHubError, KeyError, TypeError) as exc:
        if failures is not None:
            failures.append(str(exc))
        return False


def main(argv=None):
    failures = []
    private = instance_is_private(GitHub(os.getenv("GITHUB_TOKEN", "")),
                                  os.getenv("GITHUB_REPOSITORY", ""),
                                  failures=failures)
    line = f"private={'true' if private else 'false'}"
    if failures:
        # A failed probe is reported apart from a genuinely public repo.
        line += "\nprobe_failed=true"
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    print(line)
    if failures:
        print("::warning::Could not read this repository's visibility; "
              "treating it as public")
    return 0


if __name__ == "__main__":
    sys.exit(main())
