"""Service layer: assemble a CandidateSnapshot from GitHub and local clones.

Depends only on the GitHubApi, RepoReader, and SnapshotStore protocols, so the whole
pipeline can be exercised in tests with fakes and no network access.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from ghgrader.cache import SnapshotStore
from ghgrader.collect import mapping, parsing
from ghgrader.collect.git_reader import RepoReader
from ghgrader.collect.github_api import GitHubApi, GitHubError
from ghgrader.models import (
    CandidateSnapshot,
    CollectionWarning,
    RepoMetadata,
    Repository,
)

logger = logging.getLogger(__name__)

#: Repositories excluded before cloning, with the reason recorded in the snapshot.
#: Forks are excluded because the rubric says to ignore them; mirrors because their
#: commit history belongs to someone else and would corrupt the hygiene score.
_EXCLUSION_RULES: tuple[tuple[str, str], ...] = (
    ("is_fork", "fork"),
    ("is_mirror", "mirror"),
    ("is_empty", "empty"),
)


class CandidateCollector:
    """Collects everything the grader needs about one GitHub user."""

    def __init__(
        self,
        *,
        api: GitHubApi,
        repo_reader: RepoReader,
        store: SnapshotStore,
        max_repos: int = 30,
        max_repo_size_kb: int = 250_000,
        max_readme_chars: int = 20_000,
        max_manifest_chars: int = 20_000,
        max_source_chars: int = 8_000,
        source_samples_per_repo: int = 5,
        clone_concurrency: int = 4,
        contribution_years: int = 5,
        starred_limit: int = 100,
    ) -> None:
        self._api = api
        self._reader = repo_reader
        self._store = store
        self._max_repos = max_repos
        self._max_repo_size_kb = max_repo_size_kb
        self._max_readme_chars = max_readme_chars
        self._max_manifest_chars = max_manifest_chars
        self._max_source_chars = max_source_chars
        self._source_samples_per_repo = source_samples_per_repo
        self._clone_semaphore = asyncio.Semaphore(clone_concurrency)
        self._contribution_years = contribution_years
        self._starred_limit = starred_limit

    async def collect(self, username: str) -> CandidateSnapshot:
        """Fetch profile, activity, collaboration, and repository history."""
        warnings: list[CollectionWarning] = []

        profile_payload = await self._api.fetch_profile(username)
        profile = mapping.map_profile(profile_payload)
        # Use the canonical login so cache paths are stable regardless of input casing.
        login = profile.login or username

        repo_nodes, activity, starred_result, collaboration = await self._gather_metadata(
            login, warnings
        )

        all_metadata = [mapping.map_repo_metadata(node) for node in repo_nodes]
        selected, excluded = self._select_repositories(all_metadata)

        repositories = await asyncio.gather(
            *(self._collect_repository(login, meta, warnings) for meta in selected)
        )

        starred, starred_total = starred_result
        return CandidateSnapshot(
            username=login,
            collected_at=datetime.now(UTC),
            profile=profile,
            activity=activity,
            collaboration=collaboration,
            repositories=list(repositories),
            starred=starred,
            starred_total_count=starred_total,
            excluded_repos=excluded,
            warnings=warnings,
        )

    async def collect_cached(self, username: str, *, refresh: bool = False) -> CandidateSnapshot:
        """Return a cached snapshot when available, otherwise collect and store one."""
        if not refresh:
            cached = self._store.load(username)
            if cached is not None:
                logger.info("using cached snapshot for %s", username)
                return cached

        snapshot = await self.collect(username)
        self._store.save(snapshot)
        return snapshot

    # -- metadata ------------------------------------------------------------

    async def _gather_metadata(self, login: str, warnings: list[CollectionWarning]):
        """Fetch repos, activity, stars, and collaboration; degrade on partial failure.

        A failure in any one of these should downgrade the affected criterion, not
        abort the run, so each result is unpacked with its own fallback.
        """
        results = await asyncio.gather(
            self._api.fetch_repositories(login),
            self._api.fetch_contributions(login, self._contribution_years),
            self._api.fetch_starred(login, self._starred_limit),
            self._api.fetch_collaboration(login),
            return_exceptions=True,
        )
        repos_raw, activity_raw, starred_raw, collab_raw = results

        repo_nodes = _unwrap(repos_raw, [], "repositories", warnings)
        activity = mapping.map_activity(_unwrap(activity_raw, {}, "activity", warnings))
        starred_edges, starred_total = _unwrap(starred_raw, ([], 0), "starred", warnings)
        collaboration = mapping.map_collaboration(
            _unwrap(collab_raw, {}, "collaboration", warnings)
        )
        starred = (mapping.map_starred(starred_edges), starred_total)
        return repo_nodes, activity, starred, collaboration

    def _select_repositories(
        self, metadata: list[RepoMetadata]
    ) -> tuple[list[RepoMetadata], dict[str, str]]:
        """Drop forks/mirrors/empties, then cap at max_repos by most recent push."""
        excluded: dict[str, str] = {}
        keepers: list[RepoMetadata] = []

        for meta in metadata:
            reason = next(
                (label for attr, label in _EXCLUSION_RULES if getattr(meta, attr, False)), None
            )
            if reason:
                excluded[meta.name_with_owner] = reason
            else:
                keepers.append(meta)

        keepers.sort(key=lambda m: (m.pushed_at is None, m.pushed_at), reverse=True)
        for meta in keepers[self._max_repos :]:
            excluded[meta.name_with_owner] = f"beyond max_repos={self._max_repos}"
        return keepers[: self._max_repos], excluded

    # -- per-repository ------------------------------------------------------

    async def _collect_repository(
        self, login: str, meta: RepoMetadata, warnings: list[CollectionWarning]
    ) -> Repository:
        repository = Repository(metadata=meta)

        if meta.disk_usage_kb > self._max_repo_size_kb:
            repository.history.skip_reason = (
                f"repository is {meta.disk_usage_kb}KB, over the "
                f"{self._max_repo_size_kb}KB clone limit"
            )
            return repository

        repo_dir = self._store.repo_dir(login, meta.name)
        clone_url = f"https://github.com/{meta.name_with_owner}.git"

        async with self._clone_semaphore:
            repository.history = await self._reader.read(clone_url, repo_dir, meta.default_branch)

        if not repository.history.cloned:
            warnings.append(
                CollectionWarning(
                    scope=meta.name_with_owner,
                    message=repository.history.skip_reason or "clone failed",
                )
            )
            return repository

        if not repository.history.working_tree_complete:
            warnings.append(
                CollectionWarning(
                    scope=meta.name_with_owner,
                    message=(
                        "checkout incomplete; commit history was analysed but some file "
                        "contents at HEAD may be missing"
                    ),
                )
            )

        self._attach_files(repository, repo_dir)
        return repository

    def _attach_files(self, repository: Repository, repo_dir) -> None:
        """Read the README, manifests, and doc paths from the checked-out HEAD."""
        paths = repository.history.tracked_paths

        if readme_path := parsing.find_readme(paths):
            repository.readme = self._reader.read_text_file(
                repo_dir, readme_path, self._max_readme_chars
            )

        repository.manifests = [
            manifest
            for manifest_path in parsing.find_manifests(paths)
            if (
                manifest := self._reader.read_text_file(
                    repo_dir, manifest_path, self._max_manifest_chars
                )
            )
            is not None
        ]
        repository.source_samples = [
            sample
            for sample_path in parsing.find_source_samples(
                paths, repository.metadata.primary_language, self._source_samples_per_repo
            )
            if (
                sample := self._reader.read_text_file(repo_dir, sample_path, self._max_source_chars)
            )
            is not None
        ]
        repository.doc_files = parsing.find_doc_files(paths)


def _unwrap(result, fallback, scope: str, warnings: list[CollectionWarning]):
    """Return a gathered result, or record a warning and fall back on failure."""
    if isinstance(result, BaseException):
        if not isinstance(result, (GitHubError, OSError)):
            raise result
        logger.warning("failed to collect %s: %s", scope, result)
        warnings.append(CollectionWarning(scope=scope, message=str(result)))
        return fallback
    return result
