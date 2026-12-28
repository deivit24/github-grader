"""Judging service: run the LLM judges over a snapshot.

Orchestration only. It depends on the JudgeClient protocol, so the whole stage runs in
tests against a fake with no network and no spend.
"""

from __future__ import annotations

import asyncio
import logging

from ghgrader.judge import context, prompts
from ghgrader.judge.client import JudgeClient, JudgeError
from ghgrader.judge.fingerprint import criterion_fingerprints
from ghgrader.judge.models import (
    CriterionVerdict,
    JudgeResult,
    ProfileVerdict,
    RepoVerdict,
)
from ghgrader.models import CandidateSnapshot, Repository
from ghgrader.rubric import Rubric

logger = logging.getLogger(__name__)


class JudgeService:
    """Runs repository-level and profile-level judging for one candidate."""

    def __init__(
        self,
        *,
        client: JudgeClient,
        max_repos: int = 10,
        concurrency: int = 4,
    ) -> None:
        self._client = client
        self._max_repos = max_repos
        self._semaphore = asyncio.Semaphore(concurrency)
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._omissions: list[str] = []

    async def judge(self, snapshot: CandidateSnapshot, rubric: Rubric) -> JudgeResult:
        """Judge the selected repositories and the profile."""
        repo_keys = prompts.repo_criteria_for(rubric)
        profile_keys = prompts.profile_criteria_for(rubric)
        repositories = context.select_repositories(snapshot, self._max_repos)

        result = JudgeResult(
            model=self._client.model,
            judged_repositories=[r.metadata.name for r in repositories],
            criterion_fingerprints=criterion_fingerprints(rubric),
        )

        tasks = []
        if repo_keys and repositories:
            tasks += [self._judge_repo(rubric, repo_keys, repo) for repo in repositories]
        if profile_keys:
            tasks.append(self._judge_profile(rubric, profile_keys, snapshot))

        # A failure on one repository must not lose the others' verdicts.
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)

        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, JudgeError):
                    raise outcome
                logger.warning("judging failed: %s", outcome)
                result.errors.append(str(outcome))
            elif isinstance(outcome, RepoVerdict):
                result.repo_verdicts.append(outcome)
            elif isinstance(outcome, ProfileVerdict):
                result.profile_verdict = outcome

        result.errors.extend(self._omissions)
        result.prompt_tokens = self._prompt_tokens
        result.completion_tokens = self._completion_tokens
        return result

    async def _judge_repo(self, rubric: Rubric, keys: list[str], repo: Repository) -> RepoVerdict:
        bundle = context.build_repo_context(repo)
        payload = await self._call(
            rubric,
            keys,
            prompts.build_repo_prompt(keys, prompts.guidance_for(rubric, keys), bundle.text),
            tool_name="submit_repository_scores",
        )
        verdicts = _parse_verdicts(payload, keys)
        self._record_omissions(repo.metadata.name, keys, verdicts)
        return RepoVerdict(
            repository=repo.metadata.name,
            verdicts=verdicts,
            concerns=_string_list(payload.get("concerns")),
        )

    async def _judge_profile(
        self, rubric: Rubric, keys: list[str], snapshot: CandidateSnapshot
    ) -> ProfileVerdict:
        payload = await self._call(
            rubric,
            keys,
            prompts.build_profile_prompt(
                keys,
                prompts.guidance_for(rubric, keys),
                context.build_profile_context(snapshot),
            ),
            tool_name="submit_profile_scores",
        )
        verdicts = _parse_verdicts(payload, keys)
        self._record_omissions("profile", keys, verdicts)
        return ProfileVerdict(
            verdicts=verdicts,
            concerns=_string_list(payload.get("concerns")),
        )

    def _record_omissions(
        self, scope: str, keys: list[str], verdicts: list[CriterionVerdict]
    ) -> None:
        """Note criteria the model never returned, so a gap is never invisible."""
        missing = sorted(set(keys) - {v.key for v in verdicts})
        if missing:
            self._omissions.append(f"{scope}: no verdict for {', '.join(missing)}")

    async def _call(self, rubric: Rubric, keys: list[str], user: str, *, tool_name: str) -> dict:
        async with self._semaphore:
            payload, prompt_tokens, completion_tokens = await self._client.complete(
                system=prompts.SYSTEM_PROMPT,
                user=user,
                tool_name=tool_name,
                schema=prompts.build_schema(rubric, keys),
                required_keys=keys,
            )
        self._prompt_tokens += prompt_tokens
        self._completion_tokens += completion_tokens
        return payload


def _parse_verdicts(payload: dict, keys: list[str]) -> list[CriterionVerdict]:
    """Turn the model's payload into verdicts, skipping anything malformed.

    A missing or unparseable criterion is dropped rather than defaulted to zero: a
    silent zero would look like a judgement the model never made.
    """
    allowed = set(keys)
    seen: dict[str, CriterionVerdict] = {}

    for entry in payload.get("verdicts") or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        score = entry.get("score")
        if key not in allowed or key in seen or not isinstance(score, (int, float)):
            continue
        seen[key] = CriterionVerdict(
            key=key,
            score=min(max(float(score), 0.0), 1.0),
            reasoning=str(entry.get("reasoning") or ""),
            evidence=_string_list(entry.get("evidence")),
        )

    # Preserve rubric order rather than the order the model happened to emit.
    return [seen[key] for key in keys if key in seen]


def _string_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return []
