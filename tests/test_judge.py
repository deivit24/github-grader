"""Tests for the judging stage: context building, parsing, aggregation, and merging.

All of these run against a fake client, so the suite needs no proxy, no key, and
spends nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghgrader.judge import context, fingerprint, prompts
from ghgrader.judge.aggregate import aggregate, collect_concerns
from ghgrader.judge.client import JudgeError, _extract_payload, _loads
from ghgrader.judge.models import CriterionVerdict, JudgeResult, ProfileVerdict, RepoVerdict
from ghgrader.judge.service import JudgeService, _parse_verdicts
from ghgrader.models import PinnedRepo, Profile, TextFile
from ghgrader.rubric import default_rubric
from ghgrader.scoring.service import grade
from tests.test_scoring import NOW, commit, repository, snapshot

RUBRIC = default_rubric()


class FakeJudgeClient:
    """Returns a fixed score for every criterion, recording what it was asked."""

    def __init__(
        self,
        score: float = 0.5,
        fail: bool = False,
        concerns: list[str] | None = None,
        only_first_criterion: bool = False,
    ):
        self.model = "fake-model"
        self.calls: list[dict[str, Any]] = []
        self._score = score
        self._fail = fail
        self._concerns = concerns or []
        #: Reproduces a truncated reply: valid JSON containing only the first
        #: criterion the model finished before running out of output tokens.
        self._only_first = only_first_criterion

    async def complete(
        self,
        *,
        system: str,
        user: str,
        tool_name: str,
        schema: dict[str, Any],
        required_keys: list[str] | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        self.calls.append(
            {
                "user": user,
                "tool_name": tool_name,
                "schema": schema,
                "required_keys": required_keys,
            }
        )
        if self._fail:
            raise JudgeError("model unavailable")

        keys = list(schema["properties"]["verdicts"]["items"]["properties"]["key"]["enum"])
        if self._only_first:
            keys = keys[:1]
        payload: dict[str, Any] = {
            "verdicts": [
                {
                    "key": key,
                    "score": self._score,
                    "reasoning": f"reasoning for {key}",
                    "evidence": [f"evidence for {key}"],
                }
                for key in keys
            ],
            "concerns": self._concerns,
        }
        return payload, 100, 50


class TestContextSelection:
    def test_pinned_repositories_are_judged_first(self) -> None:
        repos = [
            repository(name="big", commits=[commit(sha=f"c{i}") for i in range(50)]),
            repository(name="pinned", commits=[commit(sha="c1")]),
        ]
        candidate = snapshot(
            repos,
            profile=Profile(login="ada", pinned_repos=[PinnedRepo(name_with_owner="ada/pinned")]),
        )

        selected = context.select_repositories(candidate, limit=2)
        assert [r.metadata.name for r in selected] == ["pinned", "big"]

    def test_falls_back_to_commit_count(self) -> None:
        repos = [
            repository(name="small", commits=[commit(sha="a")]),
            repository(name="large", commits=[commit(sha=f"c{i}") for i in range(20)]),
        ]
        selected = context.select_repositories(snapshot(repos), limit=2)
        assert [r.metadata.name for r in selected] == ["large", "small"]

    def test_repos_without_history_are_not_judged(self) -> None:
        empty = repository(name="empty", commits=[])
        assert context.select_repositories(snapshot([empty]), limit=5) == []

    def test_selection_is_deterministic(self) -> None:
        repos = [repository(name=f"r{i}", commits=[commit(sha="a")]) for i in range(6)]
        candidate = snapshot(repos)

        first = context.select_repositories(candidate, limit=3)
        second = context.select_repositories(candidate, limit=3)
        assert [r.metadata.name for r in first] == [r.metadata.name for r in second]


class TestContextBundle:
    def test_bundle_contains_the_evidence_the_criteria_need(self) -> None:
        repo = repository(
            name="api",
            commits=[commit(sha="a", subject="add login endpoint", body="Why: needed")],
            paths=["README.md", "src/app.py"],
            manifests=[TextFile(path="requirements.txt", content="fastapi")],
        )
        repo.readme = TextFile(path="README.md", content="# API\n\nDoes things.")
        repo.source_samples = [TextFile(path="src/app.py", content="def main(): pass")]

        text = context.build_repo_context(repo).text

        assert "# Repository: api" in text
        assert "add login endpoint" in text
        assert "Why: needed" in text
        assert "requirements.txt" in text
        assert "def main(): pass" in text
        assert "src/app.py" in text

    def test_missing_readme_is_stated_explicitly(self) -> None:
        """Silence would let the judge assume a README exists."""
        text = context.build_repo_context(repository(name="bare")).text
        assert "(no README in this repository)" in text

    def test_commits_are_spread_across_history_not_just_recent(self) -> None:
        commits = [commit(sha=f"c{i}", subject=f"commit {i}", days_ago=i) for i in range(200)]
        text = context.build_repo_context(repository(commits=commits)).text

        assert "commit 0" in text
        assert "commit 199" in text
        assert "spread across the history" in text

    def test_profile_context_includes_pins_and_stars(self) -> None:
        candidate = snapshot(
            profile=Profile(
                login="ada",
                bio="Data engineer",
                pinned_repos=[PinnedRepo(name_with_owner="ada/pipeline", description="ELT")],
            ),
            starred_total=42,
        )
        text = context.build_profile_context(candidate)

        assert "Data engineer" in text
        assert "ada/pipeline" in text
        assert "42 total" in text


class TestSchema:
    def test_schema_covers_exactly_the_rubric_criteria(self) -> None:
        keys = prompts.repo_criteria_for(RUBRIC)
        schema = prompts.build_schema(RUBRIC, keys)
        verdicts = schema["properties"]["verdicts"]

        assert verdicts["items"]["properties"]["key"]["enum"] == keys
        assert verdicts["items"]["required"] == ["key", "score", "reasoning", "evidence"]

    def test_schema_constrains_the_verdict_count(self) -> None:
        """Measured: an array with a length constraint comes back complete; six
        sibling object fields get half-filled and abandoned."""
        keys = prompts.repo_criteria_for(RUBRIC)
        verdicts = prompts.build_schema(RUBRIC, keys)["properties"]["verdicts"]

        assert verdicts["type"] == "array"
        assert verdicts["minItems"] == len(keys)
        assert verdicts["maxItems"] == len(keys)

    def test_criteria_without_llm_points_are_excluded(self) -> None:
        assert "stack_proficiency" not in prompts.repo_criteria_for(RUBRIC)
        assert "recency" not in prompts.profile_criteria_for(RUBRIC)

    def test_every_judged_criterion_has_band_anchors(self) -> None:
        """A criterion without anchors would score inconsistently between runs."""
        keys = prompts.repo_criteria_for(RUBRIC) + prompts.profile_criteria_for(RUBRIC)
        blocks = prompts.guidance_for(RUBRIC, keys)

        assert len(blocks) == len(keys)
        for block in blocks:
            assert "1.0" in block and "0.0" in block


class TestResponseParsing:
    def test_reads_tool_call_arguments(self) -> None:
        class Fn:
            arguments = '{"verdicts": [{"key": "code_readability", "score": 0.8}]}'

        class Call:
            function = Fn()

        class Message:
            tool_calls = [Call()]
            content = None

        class Choice:
            message = Message()

        class Response:
            choices = [Choice()]

        assert _extract_payload(Response()) == {
            "verdicts": [{"key": "code_readability", "score": 0.8}]
        }

    def test_falls_back_to_json_in_the_message_body(self) -> None:
        class Message:
            tool_calls = None
            content = 'Here you go:\n```json\n{"score": 1}\n```'

        class Choice:
            message = Message()

        class Response:
            choices = [Choice()]

        assert _extract_payload(Response()) == {"score": 1}

    def test_loads_handles_prose_around_json(self) -> None:
        assert _loads('blah {"a": 1} trailing') == {"a": 1}
        assert _loads("not json at all") is None
        assert _loads("") is None


class TestJudgeService:
    async def test_judges_each_repository_and_the_profile(self) -> None:
        client = FakeJudgeClient()
        service = JudgeService(client=client, max_repos=2)
        repos = [
            repository(name="a", commits=[commit(sha="a")]),
            repository(name="b", commits=[commit(sha="b")]),
        ]

        result = await service.judge(snapshot(repos), RUBRIC)

        assert len(result.repo_verdicts) == 2
        assert result.profile_verdict is not None
        assert result.prompt_tokens == 300  # 2 repos + 1 profile
        assert {c["tool_name"] for c in client.calls} == {
            "submit_repository_scores",
            "submit_profile_scores",
        }

    async def test_max_repos_limits_calls(self) -> None:
        client = FakeJudgeClient()
        service = JudgeService(client=client, max_repos=1)
        repos = [repository(name=f"r{i}", commits=[commit(sha="a")]) for i in range(5)]

        result = await service.judge(snapshot(repos), RUBRIC)

        assert len(result.repo_verdicts) == 1
        assert len(client.calls) == 2  # one repo + the profile

    async def test_failures_are_recorded_not_raised(self) -> None:
        service = JudgeService(client=FakeJudgeClient(fail=True), max_repos=1)
        result = await service.judge(snapshot(), RUBRIC)

        assert result.repo_verdicts == []
        assert result.errors

    async def test_concerns_are_captured(self) -> None:
        client = FakeJudgeClient(concerns=["Whole framework tree in one commit"])
        service = JudgeService(client=client, max_repos=1)

        result = await service.judge(snapshot(), RUBRIC)
        assert any("framework tree" in c for _, c in collect_concerns(result))


class TestAggregation:
    def _result(self, scores: dict[str, float], key: str = "commit_hygiene") -> JudgeResult:
        return JudgeResult(
            model="fake",
            repo_verdicts=[
                RepoVerdict(
                    repository=name,
                    verdicts=[CriterionVerdict(key=key, score=value, reasoning=f"{name} note")],
                )
                for name, value in scores.items()
            ],
        )

    def test_mean_aggregation_averages_every_repository(self) -> None:
        result = self._result({"a": 1.0, "b": 0.0, "c": 0.5})
        aggregated = aggregate(result, RUBRIC.get("commit_hygiene"))

        assert aggregated.share == pytest.approx(0.5)
        assert "Mean across 3 repositories" in aggregated.evidence[0]

    def test_best_aggregation_uses_only_the_strongest_repositories(self) -> None:
        """Solution complexity asks what the candidate CAN build, not their average."""
        result = self._result({"a": 1.0, "b": 0.9, "c": 0.8, "d": 0.0}, key="solution_complexity")
        aggregated = aggregate(result, RUBRIC.get("solution_complexity"))

        assert aggregated.share == pytest.approx(0.9)
        assert "Best 3 of 4" in aggregated.evidence[0]

    def test_evidence_quotes_strongest_and_weakest(self) -> None:
        aggregated = aggregate(
            self._result({"good": 1.0, "bad": 0.0}), RUBRIC.get("commit_hygiene")
        )
        rendered = " ".join(aggregated.evidence)

        assert "Strongest: good" in rendered
        assert "Weakest: bad" in rendered

    def test_profile_verdict_is_used_directly(self) -> None:
        result = JudgeResult(
            model="fake",
            profile_verdict=ProfileVerdict(
                verdicts=[
                    CriterionVerdict(
                        key="showcased_projects", score=0.75, reasoning="pins are real"
                    )
                ]
            ),
        )
        aggregated = aggregate(result, RUBRIC.get("showcased_projects"))

        assert aggregated.share == 0.75
        assert "pins are real" in aggregated.evidence[0]

    def test_unjudged_criterion_returns_none(self) -> None:
        assert aggregate(JudgeResult(model="fake"), RUBRIC.get("commit_hygiene")) is None


class TestReportMerging:
    async def _report(self, score: float = 0.5, **kwargs):
        service = JudgeService(client=FakeJudgeClient(score=score, **kwargs), max_repos=2)
        candidate = snapshot([repository(name="a", commits=[commit(sha="a")])])
        result = await service.judge(candidate, RUBRIC)
        return grade(candidate, RUBRIC, judge_result=result, now=NOW)

    async def test_report_becomes_complete(self) -> None:
        report = await self._report()

        assert report.is_complete is True
        assert report.available_points == RUBRIC.total_points

    async def test_hybrid_rows_merge_both_halves(self) -> None:
        report = await self._report(score=1.0)
        hygiene = next(s for s in report.scores if s.key == "commit_hygiene")

        assert hygiene.available == 25
        # Full marks on the LLM half means at least its 13 points are present.
        assert hygiene.awarded >= 13
        assert any("LLM half" in line for line in hygiene.evidence)

    async def test_llm_share_is_recorded_for_audit(self) -> None:
        report = await self._report(score=0.5)
        readability = next(s for s in report.scores if s.key == "code_readability")

        assert readability.metrics["llm_share"] == 0.5
        assert readability.awarded == pytest.approx(2.5)

    async def test_concerns_become_review_flags(self) -> None:
        report = await self._report(concerns=["Tutorial code presented as original"])
        codes = {f.code for f in report.flags}

        assert "llm_authorship_concern" in codes
        assert all(f.severity.value == "review" for f in report.flags if f.code.startswith("llm_"))

    async def test_criteria_the_judge_skipped_stay_unscored(self) -> None:
        """A missing verdict must not silently become a zero."""
        candidate = snapshot([repository(name="a", commits=[commit(sha="a")])])
        result = JudgeResult(model="fake")  # judged nothing
        report = grade(candidate, RUBRIC, judge_result=result, now=NOW)

        readability = next(s for s in report.scores if s.key == "code_readability")
        assert readability.scored is False
        assert readability.awarded == 0


class TestTruncationHandling:
    """Regression tests for a truncated judge reply.

    Observed live: max_tokens was too low for six criteria, the model finished only the
    first, and LiteLLM repaired the cut-off JSON into a valid dict holding just that
    one key. The run reported zero errors while five criteria silently vanished.
    """

    async def test_client_is_told_which_criteria_are_required(self) -> None:
        client = FakeJudgeClient()
        service = JudgeService(client=client, max_repos=1)
        await service.judge(snapshot([repository(name="a", commits=[commit(sha="a")])]), RUBRIC)

        repo_call = next(c for c in client.calls if c["tool_name"] == "submit_repository_scores")
        assert repo_call["required_keys"] == prompts.repo_criteria_for(RUBRIC)

    async def test_omitted_criteria_are_recorded_as_errors(self) -> None:
        """A partial judgement must never look like a complete one."""
        client = FakeJudgeClient(only_first_criterion=True)
        service = JudgeService(client=client, max_repos=1)

        result = await service.judge(
            snapshot([repository(name="a", commits=[commit(sha="a")])]), RUBRIC
        )

        assert result.errors, "omitted criteria must be reported"
        assert any("no verdict for" in error for error in result.errors)
        assert any("code_readability" in error for error in result.errors)

    async def test_hybrid_criterion_keeps_its_deterministic_half(self) -> None:
        """The over-100% bug: points kept while availability was dropped."""
        client = FakeJudgeClient(only_first_criterion=True)
        service = JudgeService(client=client, max_repos=1)
        candidate = snapshot([repository(name="a", commits=[commit(sha="a")])])

        result = await service.judge(candidate, RUBRIC)
        report = grade(candidate, RUBRIC, judge_result=result, now=NOW)

        hygiene = next(s for s in report.scores if s.key == "commit_hygiene")
        assert hygiene.scored is True
        assert hygiene.available == 12  # deterministic half only
        assert any("LLM half unavailable" in line for line in hygiene.evidence)

    async def test_totals_never_exceed_one_hundred_percent(self) -> None:
        client = FakeJudgeClient(only_first_criterion=True)
        service = JudgeService(client=client, max_repos=1)
        candidate = snapshot([repository(name="a", commits=[commit(sha="a")])])

        result = await service.judge(candidate, RUBRIC)
        report = grade(candidate, RUBRIC, judge_result=result, now=NOW)

        assert report.awarded_points <= report.available_points
        assert report.percentage_of_assessed <= 100.0

    async def test_pure_llm_criterion_stays_unscored_not_zeroed(self) -> None:
        client = FakeJudgeClient(only_first_criterion=True)
        service = JudgeService(client=client, max_repos=1)
        candidate = snapshot([repository(name="a", commits=[commit(sha="a")])])

        result = await service.judge(candidate, RUBRIC)
        report = grade(candidate, RUBRIC, judge_result=result, now=NOW)

        readability = next(s for s in report.scores if s.key == "code_readability")
        assert readability.scored is False
        assert readability.awarded == 0
        # Unscored rows are excluded from the assessable denominator entirely.
        scored_total = sum(s.available for s in report.scores if s.scored)
        assert report.available_points == scored_total
        assert report.available_points < RUBRIC.total_points


class TestVerdictParsing:
    def test_verdicts_are_returned_in_rubric_order(self) -> None:
        """The model may emit them in any order; the report must not depend on it."""
        keys = ["repo_organization", "commit_hygiene", "code_readability"]
        payload = {
            "verdicts": [
                {"key": "code_readability", "score": 0.3, "reasoning": "", "evidence": []},
                {"key": "repo_organization", "score": 0.9, "reasoning": "", "evidence": []},
                {"key": "commit_hygiene", "score": 0.6, "reasoning": "", "evidence": []},
            ]
        }
        assert [v.key for v in _parse_verdicts(payload, keys)] == keys

    def test_unknown_and_duplicate_keys_are_ignored(self) -> None:
        keys = ["commit_hygiene"]
        payload = {
            "verdicts": [
                {"key": "commit_hygiene", "score": 0.5, "reasoning": "first", "evidence": []},
                {"key": "commit_hygiene", "score": 0.9, "reasoning": "dupe", "evidence": []},
                {"key": "not_a_criterion", "score": 1.0, "reasoning": "", "evidence": []},
            ]
        }
        parsed = _parse_verdicts(payload, keys)

        assert len(parsed) == 1
        assert parsed[0].reasoning == "first"

    def test_out_of_range_scores_are_clamped(self) -> None:
        payload = {
            "verdicts": [{"key": "commit_hygiene", "score": 1.7, "reasoning": "", "evidence": []}]
        }
        assert _parse_verdicts(payload, ["commit_hygiene"])[0].score == 1.0

    def test_missing_verdicts_array_yields_nothing(self) -> None:
        assert _parse_verdicts({}, ["commit_hygiene"]) == []


class TestPromptDependencies:
    def test_prompt_builders_do_not_receive_the_rubric(self) -> None:
        """Point values must not reach the judge.

        Verdicts are 0.0-1.0 shares, so a criterion's point value is irrelevant to the
        model's task and could only anchor it toward high-value criteria.
        """
        import inspect

        for builder in (prompts.build_repo_prompt, prompts.build_profile_prompt):
            assert "rubric" not in inspect.signature(builder).parameters

    def test_point_values_never_appear_in_a_prompt(self) -> None:
        keys = prompts.repo_criteria_for(RUBRIC)
        text = prompts.build_repo_prompt(keys, prompts.guidance_for(RUBRIC, keys), "repo context")

        # Commit hygiene is worth 25 points; that number must not leak into the prompt.
        assert "25 points" not in text
        assert "worth" not in text.lower()

    def test_prompt_names_every_criterion_it_asks_for(self) -> None:
        keys = prompts.repo_criteria_for(RUBRIC)
        text = prompts.build_repo_prompt(keys, prompts.guidance_for(RUBRIC, keys), "ctx")

        assert f"EXACTLY {len(keys)}" in text
        for key in keys:
            assert key in text


class TestRubricDrivenCriteria:
    """Judged criteria and their anchors come from the rubric, not from Python.

    Nothing in the judging stage hardcodes which criteria exist, what scope they are
    judged at, or what their bands mean -- so a hiring team can add or retune a judged
    criterion by editing YAML and markdown.
    """

    def _rubric_with_extra(self, **fields):
        import yaml

        from ghgrader.rubric import default_rubric_text, parse_rubric
        from ghgrader.rubric.loader import packaged_rubric_dir

        raw = yaml.safe_load(default_rubric_text())
        criterion = {
            "key": "team_fit",
            "name": "Team Fit",
            "category": "custom",
            "max_points": 5,
            "method": "llm",
        }
        criterion.update(fields)
        raw["criteria"].append(criterion)
        return parse_rubric(yaml.safe_dump(raw), base_dir=packaged_rubric_dir())

    def test_scope_decides_where_a_criterion_is_judged(self) -> None:
        anchors = "Team Fit\n  1.0 great\n  0.0 poor"

        as_repo = self._rubric_with_extra(scope="repository", guidance=anchors)
        as_profile = self._rubric_with_extra(scope="profile", guidance=anchors)

        assert "team_fit" in prompts.repo_criteria_for(as_repo)
        assert "team_fit" not in prompts.profile_criteria_for(as_repo)
        assert "team_fit" in prompts.profile_criteria_for(as_profile)

    def test_custom_guidance_reaches_the_prompt(self) -> None:
        rubric = self._rubric_with_extra(
            scope="repository", guidance="Team Fit\n  1.0 collaborates\n  0.0 does not"
        )
        keys = prompts.repo_criteria_for(rubric)
        text = prompts.build_repo_prompt(keys, prompts.guidance_for(rubric, keys), "ctx")

        assert "1.0 collaborates" in text

    async def test_a_yaml_only_criterion_is_actually_judged(self) -> None:
        """The end-to-end proof: new criterion, no Python change, real points awarded."""
        rubric = self._rubric_with_extra(
            scope="repository", guidance="Team Fit\n  1.0 great\n  0.0 poor"
        )
        candidate = snapshot([repository(name="a", commits=[commit(sha="a")])])
        service = JudgeService(client=FakeJudgeClient(score=1.0), max_repos=1)

        result = await service.judge(candidate, rubric)
        report = grade(candidate, rubric, judge_result=result, now=NOW)

        team_fit = next(s for s in report.scores if s.key == "team_fit")
        assert team_fit.scored is True
        assert team_fit.awarded == 5.0
        assert result.errors == []


class TestJudgedCriterionValidation:
    """A judged criterion that cannot be scored is rejected at load, not at runtime."""

    def _add(self, **fields):
        import yaml

        from ghgrader.rubric import default_rubric_text, parse_rubric
        from ghgrader.rubric.loader import packaged_rubric_dir

        raw = yaml.safe_load(default_rubric_text())
        criterion = {
            "key": "team_fit",
            "name": "Team Fit",
            "category": "custom",
            "max_points": 5,
            "method": "llm",
        }
        criterion.update(fields)
        raw["criteria"].append(criterion)
        return parse_rubric(yaml.safe_dump(raw), base_dir=packaged_rubric_dir())

    def test_llm_criterion_without_scope_is_rejected(self) -> None:
        from ghgrader.rubric import RubricError

        with pytest.raises(RubricError, match="scope"):
            self._add(guidance="1.0 good\n0.0 bad")

    def test_llm_criterion_without_guidance_is_rejected(self) -> None:
        from ghgrader.rubric import RubricError

        with pytest.raises(RubricError, match="guidance"):
            self._add(scope="repository")

    def test_deterministic_criterion_needs_neither(self) -> None:
        rubric = self._add(method="deterministic")
        assert rubric.get("team_fit").scope is None


class TestVerdictStaleness:
    """Cached verdicts are shares, so most rubric edits reuse them safely.

    What a share cannot survive is a change to the question the model was asked. These
    tests pin down exactly which edits invalidate a cached verdict and which do not.
    """

    def _edited(self, mutate):
        import yaml

        from ghgrader.rubric import default_rubric_text, parse_rubric
        from ghgrader.rubric.loader import packaged_rubric_dir

        raw = yaml.safe_load(default_rubric_text())
        mutate(raw)
        return parse_rubric(yaml.safe_dump(raw), base_dir=packaged_rubric_dir())

    def test_identical_rubric_is_not_stale(self) -> None:
        cached = fingerprint.criterion_fingerprints(RUBRIC)
        assert fingerprint.compare(RUBRIC, cached).is_stale is False

    def test_changing_points_does_not_invalidate_verdicts(self) -> None:
        """Points are applied to the share after judging, so the verdict still holds."""

        def bump(raw):
            for c in raw["criteria"]:
                if c["key"] == "code_readability":
                    c["max_points"] = 25

        cached = fingerprint.criterion_fingerprints(RUBRIC)
        assert fingerprint.compare(self._edited(bump), cached).is_stale is False

    def test_changing_aggregation_does_not_invalidate_verdicts(self) -> None:
        def switch(raw):
            for c in raw["criteria"]:
                if c["key"] == "solution_complexity":
                    c["aggregation"] = "mean"

        cached = fingerprint.criterion_fingerprints(RUBRIC)
        assert fingerprint.compare(self._edited(switch), cached).is_stale is False

    def test_removing_a_criterion_does_not_invalidate_the_rest(self) -> None:
        def drop(raw):
            raw["criteria"] = [c for c in raw["criteria"] if c["key"] != "readme_quality"]

        cached = fingerprint.criterion_fingerprints(RUBRIC)
        assert fingerprint.compare(self._edited(drop), cached).is_stale is False

    def test_changing_guidance_invalidates_that_criterion(self) -> None:
        """The share was produced against anchors the model can no longer be assumed to
        have applied."""

        def rewrite(raw):
            for c in raw["criteria"]:
                if c["key"] == "code_readability":
                    c.pop("guidance_file", None)
                    c["guidance"] = "Totally different anchors\n  1.0 yes\n  0.0 no"

        cached = fingerprint.criterion_fingerprints(RUBRIC)
        staleness = fingerprint.compare(self._edited(rewrite), cached)

        assert staleness.is_stale is True
        assert staleness.changed == ["code_readability"]
        assert "code_readability" in staleness.describe()

    def test_changing_scope_invalidates_that_criterion(self) -> None:
        def rescope(raw):
            for c in raw["criteria"]:
                if c["key"] == "readme_quality":
                    c["scope"] = "profile"

        cached = fingerprint.criterion_fingerprints(RUBRIC)
        assert fingerprint.compare(self._edited(rescope), cached).changed == ["readme_quality"]

    def test_a_new_judged_criterion_is_reported_as_added(self) -> None:
        def add(raw):
            raw["criteria"].append(
                {
                    "key": "team_fit",
                    "name": "Team Fit",
                    "category": "custom",
                    "max_points": 4,
                    "method": "llm",
                    "scope": "repository",
                    "guidance": "Team Fit\n  1.0 good\n  0.0 bad",
                }
            )

        cached = fingerprint.criterion_fingerprints(RUBRIC)
        staleness = fingerprint.compare(self._edited(add), cached)

        assert staleness.added == ["team_fit"]
        assert "new judged criteria" in staleness.describe()

    def test_verdicts_without_fingerprints_are_treated_as_unknown(self) -> None:
        """Verdicts cached before change-tracking cannot be proven current."""
        staleness = fingerprint.compare(RUBRIC, None)

        assert staleness.is_stale is True
        assert staleness.unknown is True

    async def test_judging_stamps_the_fingerprints(self) -> None:
        service = JudgeService(client=FakeJudgeClient(), max_repos=1)
        result = await service.judge(
            snapshot([repository(name="a", commits=[commit(sha="a")])]), RUBRIC
        )

        assert result.criterion_fingerprints == fingerprint.criterion_fingerprints(RUBRIC)
        assert fingerprint.compare(RUBRIC, result.criterion_fingerprints).is_stale is False


class TestVerdictCacheKeying:
    """Verdicts are cached per question set, not per candidate.

    With a single cache file per candidate, grading against several role rubrics
    made each overwrite the last: switching rubrics re-judged every time, and
    switching back re-judged again.
    """

    def _rubric(self, name: str):
        from ghgrader.rubric import load_rubric
        from ghgrader.rubric.loader import packaged_rubric_dir

        return load_rubric(packaged_rubric_dir() / name)

    def test_rubrics_asking_the_same_questions_share_a_key(self) -> None:
        """default and frontend differ only in their stack table, which the judge
        never sees, so their verdicts are interchangeable."""
        a = fingerprint.verdict_cache_key(self._rubric("default.yaml"))
        b = fingerprint.verdict_cache_key(self._rubric("frontend.yaml"))
        assert a == b

    def test_a_rubric_with_its_own_anchors_gets_its_own_key(self) -> None:
        a = fingerprint.verdict_cache_key(self._rubric("default.yaml"))
        c = fingerprint.verdict_cache_key(self._rubric("cloud.yaml"))
        assert a != c

    def test_the_key_ignores_point_values(self) -> None:
        """Re-weighting must not invalidate the cache."""
        import yaml

        from ghgrader.rubric import default_rubric_text, parse_rubric
        from ghgrader.rubric.loader import packaged_rubric_dir

        raw = yaml.safe_load(default_rubric_text())
        for criterion in raw["criteria"]:
            if criterion["key"] == "code_readability":
                criterion["max_points"] = 42
        reweighted = parse_rubric(yaml.safe_dump(raw), base_dir=packaged_rubric_dir())

        assert fingerprint.verdict_cache_key(reweighted) == fingerprint.verdict_cache_key(
            self._rubric("default.yaml")
        )

    def test_keys_are_filename_safe(self) -> None:
        key = fingerprint.verdict_cache_key(self._rubric("cloud.yaml"))
        assert key.isalnum() and len(key) == 12

    def test_store_separates_verdicts_by_key(self, tmp_path) -> None:
        from ghgrader.cache import FileSnapshotStore
        from ghgrader.judge.models import JudgeResult

        store = FileSnapshotStore(tmp_path)
        store.save_verdicts("ada", JudgeResult(model="one"), "aaa")
        store.save_verdicts("ada", JudgeResult(model="two"), "bbb")

        assert store.load_verdicts("ada", "aaa").model == "one"
        assert store.load_verdicts("ada", "bbb").model == "two"
        assert store.load_verdicts("ada", "ccc") is None
