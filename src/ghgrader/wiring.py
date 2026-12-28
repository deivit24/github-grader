"""Composition root: build the object graph from settings.

Kept separate from both the CLI and the future API layer so each entry point wires
dependencies the same way and neither reaches for globals.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ghgrader.cache import FileSnapshotStore
from ghgrader.collect.collector import CandidateCollector
from ghgrader.collect.git_reader import GitRepoReader
from ghgrader.collect.github_api import GitHubClient
from ghgrader.config import Settings
from ghgrader.judge.client import LiteLLMJudgeClient
from ghgrader.judge.service import JudgeService


@asynccontextmanager
async def build_collector(settings: Settings) -> AsyncIterator[CandidateCollector]:
    """Yield a fully wired collector, closing the HTTP client on exit."""
    store = FileSnapshotStore(settings.resolved_cache_dir)
    reader = GitRepoReader(
        clone_mode=settings.clone_mode,
        max_commits=settings.max_commits_per_repo,
        timeout_seconds=settings.git_timeout_seconds,
    )

    async with GitHubClient(
        settings.github_token.get_secret_value(),
        timeout_seconds=settings.http_timeout_seconds,
    ) as api:
        yield CandidateCollector(
            api=api,
            repo_reader=reader,
            store=store,
            max_repos=settings.max_repos,
            max_repo_size_kb=settings.max_repo_size_kb,
            max_readme_chars=settings.max_readme_chars,
            clone_concurrency=settings.clone_concurrency,
            contribution_years=settings.contribution_years,
        )


class JudgeNotConfiguredError(RuntimeError):
    """The LLM stage was requested without a configured model endpoint."""


def build_judge(settings: Settings) -> JudgeService:
    """Build the judging service, or explain exactly what is missing."""
    missing = [
        name
        for name, value in (
            ("GHGRADER_LITELLM_BASE_URL", settings.litellm_base_url),
            ("GHGRADER_LITELLM_API_KEY", settings.litellm_api_key),
        )
        if not value
    ]
    if missing:
        raise JudgeNotConfiguredError(
            "LLM judging needs " + " and ".join(missing) + " in your .env"
        )

    client = LiteLLMJudgeClient(
        model=settings.judge_model,
        base_url=settings.litellm_base_url,
        api_key=settings.litellm_api_key.get_secret_value() if settings.litellm_api_key else None,
        temperature=settings.judge_temperature,
        max_tokens=settings.judge_max_output_tokens,
        timeout_seconds=settings.judge_timeout_seconds,
    )
    return JudgeService(
        client=client,
        max_repos=settings.judge_max_repos,
        concurrency=settings.judge_concurrency,
    )
