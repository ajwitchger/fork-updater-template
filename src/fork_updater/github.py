"""Small GitHub REST client. Never retries requests."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


class GitHubError(RuntimeError):
    pass


class NoCommonAncestor(GitHubError):
    """GitHub Compare API cannot find a shared commit history."""
    pass


class GitHubNotFound(GitHubError):
    """GitHub returned 404 without the explicit no-common-ancestor message."""
    pass


class CompareUnavailable(GitHubError):
    """Upstream comparison cannot be resolved; never assume a safe update."""
    pass


class RateLimited(GitHubError):
    pass


class GitHub:
    def __init__(self, token: str = ""):
        self.token = token

    def get(self, path: str):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "fork-updater/0.1",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(f"https://api.github.com{path}", headers=headers)
        try:
            with urlopen(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            message = exc.read(1024).decode("utf-8", errors="replace")
            limited = (exc.code == 429 or
                       (exc.code == 403 and (
                           exc.headers.get("x-ratelimit-remaining") == "0" or
                           "rate limit" in message.lower() or
                           "secondary limit" in message.lower())))
            if limited:
                raise RateLimited(f"GitHub rate limit ({exc.code}); stopping all API requests") from exc
            if exc.code == 404:
                try:
                    detail = json.loads(message)
                except ValueError:
                    detail = None
                if (isinstance(detail, dict) and
                        str(detail.get("message", "")).startswith("No common ancestor between ")):
                    raise NoCommonAncestor("upstream and fork branches have no common ancestor") from exc
                raise GitHubNotFound(f"GitHub HTTP 404: {message[:180]}") from exc
            raise GitHubError(f"GitHub HTTP {exc.code}: {message[:180]}") from exc
        except (URLError, TimeoutError, ValueError) as exc:
            raise GitHubError(f"GitHub request failed: {exc}") from exc

    def public_forks(self, owner: str):
        """List the owner's public forks, including every page."""
        page = 1
        while True:
            items = self.get(f"/users/{quote(owner)}/repos?type=owner&per_page=100&page={page}")
            if not isinstance(items, list):
                raise GitHubError("unexpected repository listing response")
            for repo in items:
                if (repo.get("fork") and not repo.get("private") and
                        repo.get("owner", {}).get("login", "").lower() == owner.lower()):
                    yield repo
            if len(items) < 100:
                break
            page += 1

    def private_forks(self, owner: str):
        """List private forks available to this App installation, including every page.

        This is used only for read-only monitoring. Never authorizes sync.
        """
        if not self.token:
            raise GitHubError("private fork discovery requires a GitHub App token")
        page = 1
        while True:
            result = self.get(f"/installation/repositories?per_page=100&page={page}")
            if not isinstance(result, dict) or not isinstance(result.get("repositories"), list):
                raise GitHubError("unexpected installation repository listing response")
            items = result["repositories"]
            for repo in items:
                if (repo.get("fork") and repo.get("private") and
                        repo.get("owner", {}).get("login", "").lower() == owner.lower()):
                    yield repo
            if len(items) < 100:
                break
            page += 1

    def repository(self, full_name: str):
        return self.get(f"/repos/{quote(full_name, safe='/')}")

    def compare(self, parent: str, parent_branch: str, fork_owner: str, fork_branch: str):
        # HEAD=fork relative to BASE=upstream: 'behind' means fast-forward eligible.
        base = quote(f"{parent.split('/')[0]}:{parent_branch}", safe=":")
        head = quote(f"{fork_owner}:{fork_branch}", safe=":")
        try:
            result = self.get(f"/repos/{quote(parent, safe='/')}/compare/{base}...{head}?per_page=1")
        except GitHubNotFound as exc:
            raise CompareUnavailable(
                "upstream comparison unavailable (GitHub 404: repository, branch, or access missing)"
            ) from exc
        return {
            "status": result["status"],
            "ahead_by": result["ahead_by"],
            "behind_by": result["behind_by"],
        }

    def actions_enabled(self, full_name: str) -> bool:
        # Requires Administration:read for this selected repository.
        response = self.get(f"/repos/{quote(full_name, safe='/')}/actions/permissions")
        if type(response.get("enabled")) is not bool:
            raise GitHubError("Actions enablement was not verifiable")
        return response["enabled"]
