"""GitHub API I/O: GraphQL for profile/repos/activity, REST search for collaboration.

Returns raw response payloads. Converting those payloads into domain models is pure
work and lives in `mapping.py`, so it can be tested against recorded fixtures.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)

GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"

#: GitHub gives each GraphQL query roughly ten seconds of execution time and returns
#: an nginx 502 when a query overruns it. The repository query fans out over several
#: sub-connections per node, so it overruns at 50 nodes for users with many repos;
#: 20 leaves comfortable headroom. `_MIN_REPO_PAGE_SIZE` is the floor the adaptive
#: shrink in `fetch_repositories` will back off to.
_REPO_PAGE_SIZE = 20
_MIN_REPO_PAGE_SIZE = 5
_STARRED_PAGE_SIZE = 50
_MAX_RETRIES = 5
_MAX_BACKOFF_SECONDS = 30.0


class GitHubError(RuntimeError):
    """A GitHub request failed in a way the caller cannot recover from."""


class UserNotFoundError(GitHubError):
    """The requested login does not exist or is not visible to this token."""


class GitHubServerError(GitHubError):
    """GitHub failed to serve the request (5xx). Usually a query that ran too long."""


class GitHubApi(Protocol):
    """The GitHub surface the collector depends on. Faked in tests."""

    async def fetch_profile(self, login: str) -> dict[str, Any]: ...
    async def fetch_repositories(self, login: str) -> list[dict[str, Any]]: ...
    async def fetch_contributions(self, login: str, years: int) -> dict[str, Any]: ...
    async def fetch_starred(self, login: str, limit: int) -> tuple[list[dict[str, Any]], int]: ...
    async def fetch_collaboration(self, login: str) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

_TOPIC_FIELDS = "repositoryTopics(first: 12) { nodes { topic { name } } }"

PROFILE_QUERY = f"""
query($login: String!) {{
  user(login: $login) {{
    login name bio company location email websiteUrl avatarUrl
    isHireable createdAt
    followers {{ totalCount }}
    following {{ totalCount }}
    repositories(privacy: PUBLIC, ownerAffiliations: [OWNER]) {{ totalCount }}
    socialAccounts(first: 10) {{ nodes {{ provider url }} }}
    pinnedItems(first: 6, types: [REPOSITORY]) {{
      nodes {{
        ... on Repository {{
          nameWithOwner description stargazerCount isFork
          primaryLanguage {{ name }}
          {_TOPIC_FIELDS}
        }}
      }}
    }}
  }}
}}
"""

REPOS_QUERY = f"""
query($login: String!, $cursor: String, $pageSize: Int!) {{
  user(login: $login) {{
    repositories(
      first: $pageSize
      after: $cursor
      privacy: PUBLIC
      ownerAffiliations: [OWNER]
      orderBy: {{field: PUSHED_AT, direction: DESC}}
    ) {{
      totalCount
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        name nameWithOwner description url homepageUrl
        isFork isArchived isMirror isTemplate isEmpty
        createdAt pushedAt updatedAt diskUsage
        stargazerCount forkCount
        watchers {{ totalCount }}
        openIssues: issues(states: OPEN) {{ totalCount }}
        allIssues: issues {{ totalCount }}
        pullRequests {{ totalCount }}
        releases {{ totalCount }}
        primaryLanguage {{ name }}
        languages(first: 12, orderBy: {{field: SIZE, direction: DESC}}) {{
          edges {{ size node {{ name }} }}
        }}
        licenseInfo {{ key name }}
        {_TOPIC_FIELDS}
        defaultBranchRef {{ name }}
        branchRefs: refs(refPrefix: "refs/heads/", first: 1) {{ totalCount }}
        parent {{ nameWithOwner }}
      }}
    }}
  }}
}}
"""

STARRED_QUERY = f"""
query($login: String!, $cursor: String) {{
  user(login: $login) {{
    starredRepositories(
      first: {_STARRED_PAGE_SIZE}
      after: $cursor
      orderBy: {{field: STARRED_AT, direction: DESC}}
    ) {{
      totalCount
      pageInfo {{ hasNextPage endCursor }}
      edges {{
        starredAt
        node {{
          nameWithOwner description stargazerCount
          primaryLanguage {{ name }}
          {_TOPIC_FIELDS}
        }}
      }}
    }}
  }}
}}
"""

_CONTRIB_FRAGMENT = """
fragment contribFields on ContributionsCollection {
  totalCommitContributions
  totalPullRequestContributions
  totalPullRequestReviewContributions
  totalIssueContributions
  restrictedContributionsCount
  contributionCalendar {
    totalContributions
    weeks { contributionDays { date contributionCount } }
  }
}
"""

#: Search queries backing the collaboration score. `-user:{login}` isolates work done
#: on repositories the candidate does not own, which is the real teamwork signal.
_COLLABORATION_QUERIES = {
    "prs_authored": "is:pr author:{login}",
    "prs_merged": "is:pr author:{login} is:merged",
    "prs_to_external_repos": "is:pr author:{login} -user:{login}",
    "prs_merged_to_external_repos": "is:pr author:{login} is:merged -user:{login}",
    "issues_opened": "is:issue author:{login}",
    "prs_reviewed": "is:pr reviewed-by:{login} -author:{login}",
}


class GitHubClient:
    """Authenticated GitHub client. Use as an async context manager."""

    def __init__(self, token: str, *, timeout_seconds: int = 30) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ghgrader/0.1",
            },
        )

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- public fetches ------------------------------------------------------

    async def fetch_profile(self, login: str) -> dict[str, Any]:
        data = await self._graphql(PROFILE_QUERY, {"login": login})
        user = data.get("user")
        if user is None:
            raise UserNotFoundError(f"GitHub user '{login}' not found")
        return user

    async def fetch_repositories(self, login: str) -> list[dict[str, Any]]:
        """All public repositories the user owns, newest push first.

        A repository with an unusually large history can still push the query past
        GitHub's execution budget, so a 5xx halves the page size and retries the same
        cursor instead of failing the whole criterion.
        """
        nodes: list[dict[str, Any]] = []
        cursor: str | None = None
        page_size = _REPO_PAGE_SIZE
        while True:
            variables = {"login": login, "cursor": cursor, "pageSize": page_size}
            try:
                data = await self._graphql(REPOS_QUERY, variables)
            except GitHubServerError:
                if page_size <= _MIN_REPO_PAGE_SIZE:
                    raise
                page_size = max(_MIN_REPO_PAGE_SIZE, page_size // 2)
                logger.warning("repository query overran; retrying with %d per page", page_size)
                continue
            connection = _require_user(data, login)["repositories"]
            nodes.extend(node for node in connection.get("nodes", []) if node)
            page = connection.get("pageInfo", {})
            if not page.get("hasNextPage"):
                return nodes
            cursor = page.get("endCursor")

    async def fetch_starred(self, login: str, limit: int) -> tuple[list[dict[str, Any]], int]:
        """Most recently starred repositories, plus the user's total star count."""
        edges: list[dict[str, Any]] = []
        cursor: str | None = None
        total = 0
        while len(edges) < limit:
            data = await self._graphql(STARRED_QUERY, {"login": login, "cursor": cursor})
            connection = _require_user(data, login)["starredRepositories"]
            total = connection.get("totalCount", 0)
            edges.extend(edge for edge in connection.get("edges", []) if edge)
            page = connection.get("pageInfo", {})
            if not page.get("hasNextPage"):
                break
            cursor = page.get("endCursor")
        return edges[:limit], total

    async def fetch_contributions(self, login: str, years: int) -> dict[str, Any]:
        """Contribution calendars for the last `years` calendar years.

        GitHub caps each contributionsCollection at a one-year window, so each year is
        requested as a separate aliased field in a single query.
        """
        now = datetime.now(UTC)
        selections = []
        for offset in range(years):
            year = now.year - offset
            start = datetime(year, 1, 1, tzinfo=UTC)
            end = min(datetime(year, 12, 31, 23, 59, 59, tzinfo=UTC), now)
            if end <= start:
                continue
            selections.append(
                f'y{year}: contributionsCollection(from: "{_iso(start)}", to: "{_iso(end)}")'
                " { ...contribFields }"
            )

        query = (
            f"query($login: String!) {{ user(login: $login) {{ {' '.join(selections)} }} }}"
            f"{_CONTRIB_FRAGMENT}"
        )
        data = await self._graphql(query, {"login": login})
        return _require_user(data, login)

    async def fetch_collaboration(self, login: str) -> dict[str, Any]:
        """Run the collaboration search queries and return counts plus a PR sample.

        Search is rate limited far more tightly than the rest of the API (30 req/min),
        so these run sequentially rather than concurrently.
        """
        result: dict[str, Any] = {"counts": {}, "external_pr_sample": []}
        for key, template in _COLLABORATION_QUERIES.items():
            query = template.format(login=login)
            want_sample = key == "prs_to_external_repos"
            payload = await self._search_issues(query, per_page=20 if want_sample else 1)
            result["counts"][key] = payload.get("total_count", 0)
            if want_sample:
                result["external_pr_sample"] = payload.get("items", [])
        return result

    # -- transports ----------------------------------------------------------

    async def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        response = await self._request(
            "POST", GRAPHQL_URL, json={"query": query, "variables": variables}
        )
        payload = response.json()

        if errors := payload.get("errors"):
            messages = [error.get("message", "") for error in errors]
            if any("Could not resolve to a User" in message for message in messages):
                raise UserNotFoundError(messages[0])
            # NOT_FOUND on a sub-field still returns usable data alongside the error.
            if payload.get("data") is None:
                raise GitHubError(f"GraphQL error: {'; '.join(messages)}")
            logger.warning("partial GraphQL response: %s", "; ".join(messages))

        return payload.get("data") or {}

    async def _search_issues(self, query: str, per_page: int) -> dict[str, Any]:
        response = await self._request(
            "GET",
            f"{REST_URL}/search/issues",
            params={"q": query, "per_page": per_page, "advanced_search": "true"},
        )
        return response.json()

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Issue a request, retrying on rate limits and transient server errors."""
        last_error = ""
        for attempt in range(_MAX_RETRIES):
            response = await self._client.request(method, url, **kwargs)

            if response.status_code < 400:
                return response

            if response.status_code == 401:
                raise GitHubError("GitHub rejected the token (401). Check GHGRADER_GITHUB_TOKEN.")
            if response.status_code == 404:
                raise UserNotFoundError(f"Not found: {url}")

            if response.status_code in (403, 429):
                delay = _rate_limit_delay(response)
                last_error = f"rate limited ({response.status_code})"
                logger.warning("%s; sleeping %.0fs", last_error, delay)
                await asyncio.sleep(delay)
                continue

            if response.status_code >= 500:
                last_error = f"server error {response.status_code}"
                delay = min(2.0**attempt, _MAX_BACKOFF_SECONDS)
                logger.warning("%s from %s; retrying in %.0fs", last_error, url, delay)
                await asyncio.sleep(delay)
                continue

            raise GitHubError(f"GitHub {response.status_code}: {response.text[:300]}")

        raise GitHubServerError(
            f"GitHub request failed after {_MAX_RETRIES} attempts: {last_error}"
        )


def _rate_limit_delay(response: httpx.Response, *, cap: float = 90.0) -> float:
    """Seconds to wait, honouring retry-after or the rate-limit reset header."""
    if retry_after := response.headers.get("retry-after"):
        try:
            return min(float(retry_after), cap)
        except ValueError:
            pass
    if reset := response.headers.get("x-ratelimit-reset"):
        try:
            wait = float(reset) - datetime.now(UTC).timestamp()
            return max(1.0, min(wait, cap))
        except ValueError:
            pass
    return 5.0


def _require_user(data: dict[str, Any], login: str) -> dict[str, Any]:
    user = data.get("user")
    if user is None:
        raise UserNotFoundError(f"GitHub user '{login}' not found")
    return user


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")
