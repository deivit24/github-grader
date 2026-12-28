"""Service-layer tests for CandidateCollector, using fakes for all three I/O ports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghgrader.collect.collector import CandidateCollector
from ghgrader.collect.github_api import GitHubError
from ghgrader.models import CandidateSnapshot, GitHistory, TextFile


def _repo_node(name: str, **overrides: Any) -> dict[str, Any]:
    node = {
        "name": name,
        "nameWithOwner": f"ada/{name}",
        "description": f"{name} description",
        "url": f"https://github.com/ada/{name}",
        "isFork": False,
        "isArchived": False,
        "isMirror": False,
        "isEmpty": False,
        "createdAt": "2025-01-01T00:00:00Z",
        "pushedAt": "2026-06-01T00:00:00Z",
        "diskUsage": 500,
        "stargazerCount": 3,
        "forkCount": 1,
        "watchers": {"totalCount": 2},
        "openIssues": {"totalCount": 1},
        "allIssues": {"totalCount": 4},
        "pullRequests": {"totalCount": 6},
        "releases": {"totalCount": 1},
        "primaryLanguage": {"name": "Python"},
        "languages": {"edges": [{"size": 9000, "node": {"name": "Python"}}]},
        "licenseInfo": {"key": "mit", "name": "MIT License"},
        "repositoryTopics": {"nodes": [{"topic": {"name": "fastapi"}}]},
        "defaultBranchRef": {"name": "main"},
        "branchRefs": {"totalCount": 2},
        "parent": None,
    }
    node.update(overrides)
    return node


class FakeApi:
    """In-memory GitHubApi. Records calls and can be told to fail a given endpoint."""

    def __init__(self, repos: list[dict[str, Any]], fail: set[str] | None = None) -> None:
        self._repos = repos
        self._fail = fail or set()

    async def fetch_profile(self, login: str) -> dict[str, Any]:
        return {
            "login": "ada",
            "name": "Ada Lovelace",
            "bio": "Data engineer",
            "avatarUrl": "https://avatars.githubusercontent.com/u/1?v=4",
            "createdAt": "2019-04-02T00:00:00Z",
            "followers": {"totalCount": 42},
            "following": {"totalCount": 7},
            "repositories": {"totalCount": len(self._repos)},
            "socialAccounts": {"nodes": [{"provider": "LINKEDIN", "url": "https://li/ada"}]},
            "pinnedItems": {
                "nodes": [
                    {
                        "nameWithOwner": "ada/pipeline",
                        "description": "ELT pipeline",
                        "stargazerCount": 12,
                        "isFork": False,
                        "primaryLanguage": {"name": "Python"},
                        "repositoryTopics": {"nodes": [{"topic": {"name": "airflow"}}]},
                    }
                ]
            },
        }

    async def fetch_repositories(self, login: str) -> list[dict[str, Any]]:
        if "repositories" in self._fail:
            raise GitHubError("boom")
        return self._repos

    async def fetch_contributions(self, login: str, years: int) -> dict[str, Any]:
        if "activity" in self._fail:
            raise GitHubError("boom")
        return {
            "y2026": {
                "totalCommitContributions": 120,
                "totalPullRequestContributions": 14,
                "totalPullRequestReviewContributions": 9,
                "totalIssueContributions": 3,
                "restrictedContributionsCount": 5,
                "contributionCalendar": {
                    "totalContributions": 146,
                    "weeks": [
                        {
                            "contributionDays": [
                                {"date": "2026-08-10", "contributionCount": 4},
                                {"date": "2026-08-11", "contributionCount": 0},
                                {"date": "2026-08-12", "contributionCount": 2},
                            ]
                        }
                    ],
                },
            }
        }

    async def fetch_starred(self, login: str, limit: int) -> tuple[list[dict[str, Any]], int]:
        return (
            [
                {
                    "starredAt": "2026-05-01T00:00:00Z",
                    "node": {
                        "nameWithOwner": "dbt-labs/dbt-core",
                        "description": "dbt",
                        "stargazerCount": 9000,
                        "primaryLanguage": {"name": "Python"},
                        "repositoryTopics": {"nodes": [{"topic": {"name": "elt"}}]},
                    },
                }
            ],
            57,
        )

    async def fetch_collaboration(self, login: str) -> dict[str, Any]:
        return {
            "counts": {
                "prs_authored": 30,
                "prs_merged": 24,
                "prs_to_external_repos": 8,
                "prs_merged_to_external_repos": 6,
                "issues_opened": 11,
                "prs_reviewed": 15,
            },
            "external_pr_sample": [
                {
                    "title": "Fix connection leak",
                    "html_url": "https://github.com/apache/airflow/pull/1",
                    "repository_url": "https://api.github.com/repos/apache/airflow",
                    "state": "closed",
                    "pull_request": {"merged_at": "2026-04-01T00:00:00Z"},
                    "created_at": "2026-03-20T00:00:00Z",
                    "comments": 5,
                }
            ],
        }


class FakeReader:
    """RepoReader that fabricates history without touching git."""

    def __init__(self, fail_for: set[str] | None = None) -> None:
        self.cloned: list[str] = []
        self._fail_for = fail_for or set()

    async def read(self, clone_url: str, dest: Path, default_branch: str) -> GitHistory:
        self.cloned.append(clone_url)
        if any(name in clone_url for name in self._fail_for):
            return GitHistory(cloned=False, skip_reason="repository not found")
        return GitHistory(
            cloned=True,
            default_branch=default_branch,
            total_commit_count=2,
            tracked_paths=["README.md", "pyproject.toml", "src/app.py", "node_modules/x/p.json"],
        )

    def read_text_file(self, repo_dir: Path, relative_path: str, max_chars: int) -> TextFile | None:
        return TextFile(path=relative_path, content=f"contents of {relative_path}", size_bytes=10)


class FakeStore:
    def __init__(self, tmp_path: Path) -> None:
        self.saved: list[CandidateSnapshot] = []
        self._tmp = tmp_path
        self.cached: CandidateSnapshot | None = None

    def load(self, username: str) -> CandidateSnapshot | None:
        return self.cached

    def save(self, snapshot: CandidateSnapshot) -> Path:
        self.saved.append(snapshot)
        return self._tmp / "snapshot.json"

    def repo_dir(self, username: str, repo_name: str) -> Path:
        return self._tmp / username / repo_name


@pytest.fixture
def build(tmp_path: Path):
    def _build(repos: list[dict[str, Any]], reader: FakeReader | None = None, **kwargs: Any):
        store = FakeStore(tmp_path)
        collector = CandidateCollector(
            api=FakeApi(repos, fail=kwargs.pop("fail", None)),
            repo_reader=reader or FakeReader(),
            store=store,
            **kwargs,
        )
        return collector, store

    return _build


class TestRepositorySelection:
    async def test_forks_mirrors_and_empties_are_excluded(self, build) -> None:
        repos = [
            _repo_node("real-project"),
            _repo_node("someones-fork", isFork=True, parent={"nameWithOwner": "upstream/x"}),
            _repo_node("a-mirror", isMirror=True),
            _repo_node("blank", isEmpty=True),
        ]
        collector, _ = build(repos)
        snapshot = await collector.collect("ada")

        assert [r.metadata.name for r in snapshot.repositories] == ["real-project"]
        assert snapshot.excluded_repos == {
            "ada/someones-fork": "fork",
            "ada/a-mirror": "mirror",
            "ada/blank": "empty",
        }

    async def test_max_repos_keeps_most_recently_pushed(self, build) -> None:
        repos = [
            _repo_node("old", pushedAt="2024-01-01T00:00:00Z"),
            _repo_node("newest", pushedAt="2026-08-01T00:00:00Z"),
            _repo_node("middle", pushedAt="2025-06-01T00:00:00Z"),
        ]
        collector, _ = build(repos, max_repos=2)
        snapshot = await collector.collect("ada")

        assert [r.metadata.name for r in snapshot.repositories] == ["newest", "middle"]
        assert snapshot.excluded_repos["ada/old"] == "beyond max_repos=2"

    async def test_oversized_repo_is_kept_but_not_cloned(self, build) -> None:
        reader = FakeReader()
        collector, _ = build([_repo_node("huge", diskUsage=999_999)], reader, max_repo_size_kb=1000)
        snapshot = await collector.collect("ada")

        assert reader.cloned == []
        repo = snapshot.repositories[0]
        assert repo.history.cloned is False
        assert "over the" in (repo.history.skip_reason or "")


class TestSnapshotAssembly:
    async def test_maps_profile_activity_and_collaboration(self, build) -> None:
        collector, _ = build([_repo_node("real-project")])
        snapshot = await collector.collect("ADA")

        # The canonical login from the API wins over the caller's casing.
        assert snapshot.username == "ada"
        assert snapshot.profile.name == "Ada Lovelace"
        assert snapshot.profile.pinned_repos[0].name_with_owner == "ada/pipeline"

        year = snapshot.activity.years[0]
        assert year.year == 2026
        assert year.total_contributions == 146
        # Zero-contribution days are dropped from the calendar.
        assert year.active_days == 2
        assert str(snapshot.activity.last_active_day) == "2026-08-12"

        collab = snapshot.collaboration
        assert collab.prs_merged_to_external_repos == 6
        assert collab.external_pr_sample[0].repository == "apache/airflow"
        assert collab.external_pr_sample[0].is_merged is True

        assert snapshot.starred_total_count == 57
        assert snapshot.starred[0].name_with_owner == "dbt-labs/dbt-core"

    async def test_repo_metadata_and_files_are_attached(self, build) -> None:
        collector, _ = build([_repo_node("real-project")])
        repo = (await collector.collect("ada")).repositories[0]

        assert repo.metadata.license is not None
        assert repo.metadata.license.key == "mit"
        assert repo.metadata.languages == {"Python": 9000}
        assert repo.metadata.topics == ["fastapi"]
        assert repo.readme is not None
        assert repo.readme.path == "README.md"
        # Vendored manifests must never be picked up.
        assert [m.path for m in repo.manifests] == ["pyproject.toml"]
        assert repo.doc_files == ["README.md"]


class TestFailureHandling:
    async def test_clone_failure_becomes_a_warning(self, build) -> None:
        reader = FakeReader(fail_for={"broken"})
        collector, _ = build([_repo_node("broken"), _repo_node("fine")], reader)
        snapshot = await collector.collect("ada")

        assert len(snapshot.repositories) == 2
        assert [w.scope for w in snapshot.warnings] == ["ada/broken"]
        assert "not found" in snapshot.warnings[0].message

    async def test_activity_failure_degrades_without_aborting(self, build) -> None:
        collector, _ = build([_repo_node("real-project")], fail={"activity"})
        snapshot = await collector.collect("ada")

        assert snapshot.activity.years == []
        assert any(w.scope == "activity" for w in snapshot.warnings)
        # The rest of the snapshot still collected.
        assert snapshot.repositories[0].metadata.name == "real-project"


class TestCaching:
    async def test_cached_snapshot_short_circuits_collection(self, build, tmp_path: Path) -> None:
        reader = FakeReader()
        collector, store = build([_repo_node("real-project")], reader)
        store.cached = CandidateSnapshot(
            username="ada",
            collected_at="2026-08-01T00:00:00Z",
            profile={"login": "ada"},
        )

        snapshot = await collector.collect_cached("ada")

        assert snapshot.repositories == []
        assert reader.cloned == []

    async def test_refresh_bypasses_the_cache_and_saves(self, build) -> None:
        collector, store = build([_repo_node("real-project")])
        store.cached = CandidateSnapshot(
            username="ada",
            collected_at="2026-08-01T00:00:00Z",
            profile={"login": "ada"},
        )

        snapshot = await collector.collect_cached("ada", refresh=True)

        assert len(snapshot.repositories) == 1
        assert store.saved == [snapshot]
