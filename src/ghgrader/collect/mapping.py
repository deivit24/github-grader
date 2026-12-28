"""Pure mapping from GitHub API payloads to domain models.

Every function here takes a plain dict and returns a model. No I/O, so these can be
tested against recorded fixtures without a token.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ghgrader.collect.parsing import parse_datetime
from ghgrader.models import (
    ActivityHistory,
    Collaboration,
    LicenseInfo,
    PinnedRepo,
    Profile,
    PullRequestRef,
    RepoMetadata,
    SocialAccount,
    StarredRepo,
    YearContributions,
)


def _topics(node: dict[str, Any]) -> list[str]:
    topics = node.get("repositoryTopics") or {}
    return [
        entry["topic"]["name"]
        for entry in topics.get("nodes") or []
        if entry and entry.get("topic", {}).get("name")
    ]


def _count(node: dict[str, Any], key: str) -> int:
    value = node.get(key) or {}
    return value.get("totalCount", 0) if isinstance(value, dict) else 0


def _nested_name(node: dict[str, Any], key: str) -> str | None:
    value = node.get(key)
    return value.get("name") if isinstance(value, dict) else None


def map_profile(payload: dict[str, Any]) -> Profile:
    pinned = payload.get("pinnedItems") or {}
    socials = payload.get("socialAccounts") or {}

    return Profile(
        login=payload.get("login", ""),
        name=payload.get("name"),
        bio=payload.get("bio"),
        company=payload.get("company"),
        location=payload.get("location"),
        email=payload.get("email") or None,
        website_url=payload.get("websiteUrl"),
        avatar_url=payload.get("avatarUrl", ""),
        is_hireable=payload.get("isHireable"),
        created_at=parse_datetime(payload.get("createdAt") or ""),
        followers=_count(payload, "followers"),
        following=_count(payload, "following"),
        public_repo_count=_count(payload, "repositories"),
        social_accounts=[
            SocialAccount(provider=node.get("provider", ""), url=node.get("url", ""))
            for node in socials.get("nodes") or []
            if node
        ],
        pinned_repos=[
            PinnedRepo(
                name_with_owner=node.get("nameWithOwner", ""),
                description=node.get("description"),
                primary_language=_nested_name(node, "primaryLanguage"),
                stargazer_count=node.get("stargazerCount", 0),
                topics=_topics(node),
                is_fork=node.get("isFork", False),
            )
            for node in pinned.get("nodes") or []
            if node
        ],
    )


def map_repo_metadata(node: dict[str, Any]) -> RepoMetadata:
    languages = node.get("languages") or {}
    language_bytes = {
        edge["node"]["name"]: edge.get("size", 0)
        for edge in languages.get("edges") or []
        if edge and edge.get("node", {}).get("name")
    }

    license_node = node.get("licenseInfo")
    default_branch = node.get("defaultBranchRef") or {}

    return RepoMetadata(
        name=node.get("name", ""),
        name_with_owner=node.get("nameWithOwner", ""),
        description=node.get("description"),
        url=node.get("url", ""),
        homepage_url=node.get("homepageUrl"),
        is_fork=node.get("isFork", False),
        is_archived=node.get("isArchived", False),
        is_mirror=node.get("isMirror", False),
        is_template=node.get("isTemplate", False),
        is_empty=node.get("isEmpty", False),
        parent_name_with_owner=(node.get("parent") or {}).get("nameWithOwner"),
        created_at=parse_datetime(node.get("createdAt") or ""),
        pushed_at=parse_datetime(node.get("pushedAt") or ""),
        updated_at=parse_datetime(node.get("updatedAt") or ""),
        disk_usage_kb=node.get("diskUsage") or 0,
        stargazer_count=node.get("stargazerCount", 0),
        fork_count=node.get("forkCount", 0),
        watcher_count=_count(node, "watchers"),
        open_issues_count=_count(node, "openIssues"),
        total_issues_count=_count(node, "allIssues"),
        total_pull_requests_count=_count(node, "pullRequests"),
        release_count=_count(node, "releases"),
        branch_count=_count(node, "branchRefs"),
        primary_language=_nested_name(node, "primaryLanguage"),
        languages=language_bytes,
        license=(
            LicenseInfo(key=license_node.get("key", ""), name=license_node.get("name", ""))
            if license_node
            else None
        ),
        topics=_topics(node),
        default_branch=default_branch.get("name", "") if default_branch else "",
    )


def map_starred(edges: list[dict[str, Any]]) -> list[StarredRepo]:
    starred: list[StarredRepo] = []
    for edge in edges:
        node = edge.get("node") or {}
        if not node:
            continue
        starred.append(
            StarredRepo(
                name_with_owner=node.get("nameWithOwner", ""),
                description=node.get("description"),
                primary_language=_nested_name(node, "primaryLanguage"),
                stargazer_count=node.get("stargazerCount", 0),
                topics=_topics(node),
                starred_at=parse_datetime(edge.get("starredAt") or ""),
            )
        )
    return starred


def map_activity(payload: dict[str, Any]) -> ActivityHistory:
    """Convert per-year aliased contributionsCollection fields into ActivityHistory.

    Only non-zero days are retained: a full calendar is 365 entries per year, and the
    zeros carry no information the active-day count does not already provide.
    """
    years: list[YearContributions] = []
    for key, node in payload.items():
        if not key.startswith("y") or not isinstance(node, dict):
            continue
        try:
            year = int(key[1:])
        except ValueError:
            continue

        calendar = node.get("contributionCalendar") or {}
        daily: dict[date, int] = {}
        for week in calendar.get("weeks") or []:
            for day in week.get("contributionDays") or []:
                count = day.get("contributionCount", 0)
                if count <= 0:
                    continue
                try:
                    daily[date.fromisoformat(day["date"])] = count
                except (KeyError, ValueError):
                    continue

        years.append(
            YearContributions(
                year=year,
                total_contributions=calendar.get("totalContributions", 0),
                commit_contributions=node.get("totalCommitContributions", 0),
                pull_request_contributions=node.get("totalPullRequestContributions", 0),
                review_contributions=node.get("totalPullRequestReviewContributions", 0),
                issue_contributions=node.get("totalIssueContributions", 0),
                restricted_contributions=node.get("restrictedContributionsCount", 0),
                active_days=len(daily),
                daily_counts=daily,
            )
        )

    years.sort(key=lambda item: item.year, reverse=True)
    return ActivityHistory(years=years)


def map_collaboration(payload: dict[str, Any]) -> Collaboration:
    counts = payload.get("counts", {})
    sample = [
        PullRequestRef(
            title=item.get("title", ""),
            url=item.get("html_url", ""),
            repository=_repo_from_issue_url(item.get("repository_url", "")),
            state=item.get("state", ""),
            is_merged=bool((item.get("pull_request") or {}).get("merged_at")),
            created_at=parse_datetime(item.get("created_at") or ""),
            comment_count=item.get("comments", 0),
        )
        for item in payload.get("external_pr_sample", [])
        if item
    ]

    return Collaboration(
        prs_authored=counts.get("prs_authored", 0),
        prs_merged=counts.get("prs_merged", 0),
        prs_to_external_repos=counts.get("prs_to_external_repos", 0),
        prs_merged_to_external_repos=counts.get("prs_merged_to_external_repos", 0),
        issues_opened=counts.get("issues_opened", 0),
        prs_reviewed=counts.get("prs_reviewed", 0),
        external_pr_sample=sample,
    )


def _repo_from_issue_url(repository_url: str) -> str:
    """Turn 'https://api.github.com/repos/owner/name' into 'owner/name'."""
    marker = "/repos/"
    _, _, tail = repository_url.partition(marker)
    return tail
