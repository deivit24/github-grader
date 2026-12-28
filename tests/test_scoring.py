"""Tests for the metrics and deterministic scorers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ghgrader.models import (
    ActivityHistory,
    CandidateSnapshot,
    Collaboration,
    CommitRecord,
    FileChange,
    GitHistory,
    Profile,
    RepoMetadata,
    Repository,
    TagRef,
    TextFile,
    YearContributions,
)
from ghgrader.rubric import Tier, default_rubric, parse_rubric
from ghgrader.scoring import deterministic, metrics
from ghgrader.scoring.service import grade

NOW = datetime(2026, 8, 16, tzinfo=UTC)
RUBRIC = default_rubric()
THRESHOLDS = RUBRIC.thresholds

#: Technology keys in the shipped rubric are configuration and change with the role
#: being hired for, so detection tests use their own small table instead.
DETECTION_RUBRIC = parse_rubric(
    """
name: detection fixture
criteria:
  - key: stack_proficiency
    name: Stack
    max_points: 10
    method: deterministic
stack:
  technologies:
    - {key: python, label: Python, tier: core, languages: [python]}
    - {key: web_framework, label: Web framework, tier: core, packages: [fastapi, flask]}
    - {key: datastore, label: Datastore, tier: core, packages: [sqlalchemy, psycopg]}
    - {key: frontend, label: Frontend, tier: adjacent, packages: [react, preact-compat]}
"""
)



def commit(
    sha: str = "abc",
    subject: str = "add the login endpoint",
    files: int = 3,
    days_ago: int = 0,
    parents: list[str] | None = None,
    body: str = "",
) -> CommitRecord:
    return CommitRecord(
        sha=sha,
        parents=["parent"] if parents is None else parents,
        subject=subject,
        body=body,
        authored_at=NOW - timedelta(days=days_ago),
        files=[FileChange(path=f"src/file{i}.py", status="M") for i in range(files)],
    )


def repository(
    name: str = "demo",
    commits: list[CommitRecord] | None = None,
    paths: list[str] | None = None,
    *,
    languages: dict[str, int] | None = None,
    primary: str | None = "Python",
    manifests: list[TextFile] | None = None,
    tags: list[str] | None = None,
    release_count: int = 0,
    topics: list[str] | None = None,
    doc_files: list[str] | None = None,
) -> Repository:
    commits = commits if commits is not None else [commit()]
    paths = paths if paths is not None else ["README.md", ".gitignore", "src/app.py"]
    return Repository(
        metadata=RepoMetadata(
            name=name,
            name_with_owner=f"ada/{name}",
            primary_language=primary,
            languages=languages or {"Python": 50_000},
            release_count=release_count,
            topics=topics or [],
        ),
        history=GitHistory(
            cloned=True,
            commits=commits,
            total_commit_count=len(commits),
            tracked_paths=paths,
            tags=[TagRef(name=t) for t in (tags or [])],
        ),
        manifests=manifests or [],
        doc_files=doc_files or [],
    )


def snapshot(
    repos: list[Repository] | None = None,
    *,
    collaboration: Collaboration | None = None,
    activity: ActivityHistory | None = None,
    profile: Profile | None = None,
    starred_total: int = 0,
) -> CandidateSnapshot:
    return CandidateSnapshot(
        username="ada",
        collected_at=NOW,
        profile=profile or Profile(login="ada"),
        repositories=repos if repos is not None else [repository()],
        collaboration=collaboration or Collaboration(),
        activity=activity or ActivityHistory(),
        starred_total_count=starred_total,
    )


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


class TestHistoryMetrics:
    def test_merges_are_excluded_from_granularity(self) -> None:
        merge = commit(sha="m", parents=["a", "b"], files=90)
        result = metrics.repo_history_metrics(
            repository(commits=[commit(files=2), merge]), THRESHOLDS
        )

        assert result.merge_count == 1
        assert result.commit_count == 1
        # The 90-file merge must not count as a dump or skew the median.
        assert result.median_files_per_commit == 2
        assert result.big_dump_commits == []

    def test_detects_big_dump_commits_but_not_the_initial_one(self) -> None:
        initial = commit(sha="i", parents=[], files=200, subject="initial commit")
        dump = commit(sha="d", subject="added modules", files=300, days_ago=5)
        result = metrics.repo_history_metrics(repository(commits=[initial, dump]), THRESHOLDS)

        assert [c[0] for c in result.big_dump_commits] == ["d"]
        assert result.initial_commit_files == 200

    def test_single_dump_repo_detection(self) -> None:
        paths = [f"src/f{i}.py" for i in range(20)]
        initial = commit(sha="i", parents=[], files=20, subject="initial commit")
        result = metrics.repo_history_metrics(
            repository(commits=[initial], paths=paths), THRESHOLDS
        )

        assert result.is_single_dump is True

    def test_active_development_is_not_a_single_dump(self) -> None:
        paths = [f"src/f{i}.py" for i in range(20)]
        commits = [commit(sha="i", parents=[], files=6, subject="initial commit")]
        commits += [commit(sha=f"c{i}", files=2, days_ago=i * 7) for i in range(8)]
        result = metrics.repo_history_metrics(repository(commits=commits, paths=paths), THRESHOLDS)

        assert result.is_single_dump is False

    def test_burst_ratio_flags_single_sitting_history(self) -> None:
        burst = [commit(sha=f"c{i}", days_ago=0) for i in range(10)]
        spread = [commit(sha=f"c{i}", days_ago=i * 30) for i in range(10)]

        assert (
            metrics.repo_history_metrics(repository(commits=burst), THRESHOLDS).burst_ratio == 1.0
        )
        assert (
            metrics.repo_history_metrics(repository(commits=spread), THRESHOLDS).burst_ratio < 0.3
        )

    def test_message_quality_ratios(self) -> None:
        commits = [
            commit(sha="a", subject="update"),
            commit(sha="b", subject="fix stuff"),
            commit(sha="c", subject="add pagination to the search endpoint", body="Why: x"),
            commit(sha="d", subject="feat: add rate limiting to the API"),
        ]
        result = metrics.repo_history_metrics(repository(commits=commits), THRESHOLDS)

        assert result.generic_message_ratio == 0.5
        assert result.short_message_ratio == 0.5
        assert result.conventional_ratio == 0.25
        assert result.body_ratio == 0.25

    def test_active_months_counts_distinct_calendar_months(self) -> None:
        commits = [commit(sha=f"c{i}", days_ago=i * 31) for i in range(4)]
        assert (
            metrics.repo_history_metrics(repository(commits=commits), THRESHOLDS).active_months == 4
        )


class TestComplianceMetrics:
    def test_finds_compliance_artefacts(self) -> None:
        repo = repository(paths=["README.md", ".gitignore", "LICENSE"], tags=["v1.0.0"])
        result = metrics.repo_compliance_metrics(repo, THRESHOLDS)

        assert result.has_gitignore is True
        assert result.has_license is True
        assert result.has_tags_or_releases is True

    def test_release_count_counts_as_version_tagging(self) -> None:
        result = metrics.repo_compliance_metrics(repository(release_count=2), THRESHOLDS)
        assert result.has_tags_or_releases is True

    def test_secret_files_detected_and_templates_exempt(self) -> None:
        repo = repository(paths=["README.md", ".env", ".env.example", "config/app.pem"])
        result = metrics.repo_compliance_metrics(repo, THRESHOLDS)

        assert result.secret_files == [".env", "config/app.pem"]

    def test_secrets_deleted_from_head_are_still_found_in_history(self) -> None:
        leaked = CommitRecord(
            sha="x",
            parents=["p"],
            subject="oops",
            authored_at=NOW,
            files=[FileChange(path=".env", status="A")],
        )
        repo = repository(commits=[leaked], paths=["README.md"])
        result = metrics.repo_compliance_metrics(repo, THRESHOLDS)

        assert result.secret_files == []
        assert result.secret_files_in_history == [".env"]


class TestTechnologyDetection:
    def test_detects_language_and_manifest_signals(self) -> None:
        repo = repository(
            languages={"Python": 90_000},
            primary="Python",
            manifests=[TextFile(path="requirements.txt", content="fastapi==0.110\nsqlalchemy")],
        )
        found = metrics.detect_technologies(snapshot([repo]), DETECTION_RUBRIC)

        assert found["python"].is_strong is True
        assert "web_framework" in found
        assert "datastore" in found

    def test_package_matching_respects_word_boundaries(self) -> None:
        """'preact' must not satisfy a 'react' requirement."""
        repo = repository(
            primary="JavaScript",
            languages={"JavaScript": 10_000},
            manifests=[TextFile(path="package.json", content='{"dependencies":{"preact":"^10"}}')],
        )
        assert "frontend" not in metrics.detect_technologies(snapshot([repo]), DETECTION_RUBRIC)

    def test_strength_requires_depth_not_mere_presence(self) -> None:
        weak = repository(name="one", primary="JavaScript", languages={"Go": 200})
        found = metrics.detect_technologies(snapshot([weak]), RUBRIC)
        assert found["go"].is_strong is False


# ---------------------------------------------------------------------------
# Scorers
# ---------------------------------------------------------------------------


class TestStackScoring:
    def _score_for(self, repos: list[Repository]) -> float:
        measured = metrics.measure(snapshot(repos), RUBRIC, now=NOW)
        return deterministic.score_stack(RUBRIC, measured).awarded

    def test_missing_a_core_technology_cannot_reach_full_marks(self) -> None:
        """Breadth must never fully compensate for a gap in the core stack.

        The candidate demonstrates Python, FastAPI and SQL strongly plus substantial
        adjacent experience, but no front-end framework. Expectations are derived from
        the rubric's actual core set rather than a fixed count, because which
        technologies are core is configuration the rubric expects to be edited.
        """
        api_manifest = [TextFile(path="requirements.txt", content="fastapi\nsqlalchemy")]
        broad = [
            repository(
                name=f"api{i}",
                primary="Python",
                languages={"Python": 200_000},
                manifests=api_manifest,
            )
            for i in range(3)
        ]
        broad += [
            repository(name="ts", primary="TypeScript", languages={"TypeScript": 200_000}),
            repository(name="vue", primary="Vue", languages={"Vue": 200_000}),
            repository(name="go", primary="Go", languages={"Go": 200_000}),
        ]
        awarded = self._score_for(broad)
        max_points = RUBRIC.by_key["stack_proficiency"].max_points

        core_total = sum(1 for t in RUBRIC.stack.technologies if t.tier is Tier.CORE)
        demonstrated = 3  # python, fastapi, sql
        assert demonstrated < core_total, "fixture must leave a core gap to be meaningful"

        # Missing core coverage caps the dominant component, so even perfect breadth
        # cannot reach full marks.
        ceiling = RUBRIC.stack.core_weight * (demonstrated / core_total) + (
            RUBRIC.stack.breadth_weight
        )
        assert awarded < max_points * ceiling + 0.01
        assert awarded > max_points * 0.4

    def test_manifest_evidence_in_one_repo_counts_as_present_not_strong(self) -> None:
        """A single dependency line is not proof of depth."""
        one_repo = [
            repository(
                name="api",
                primary="Python",
                languages={"Python": 200_000},
                manifests=[TextFile(path="requirements.txt", content="fastapi")],
            )
        ]
        found = metrics.detect_technologies(snapshot(one_repo), DETECTION_RUBRIC)
        assert found["web_framework"].is_strong is False
        assert found["python"].is_strong is True

    def test_adjacent_experience_still_earns_credit(self) -> None:
        core_only = [repository(name="py", primary="Python", languages={"Python": 200_000})]
        with_adjacent = core_only + [
            repository(name="vue", primary="Vue", languages={"Vue": 200_000}),
            repository(name="ts", primary="TypeScript", languages={"TypeScript": 200_000}),
        ]
        assert self._score_for(with_adjacent) > self._score_for(core_only)

    def test_no_technologies_scores_zero(self) -> None:
        measured = metrics.measure(snapshot([]), RUBRIC, now=NOW)
        assert deterministic.score_stack(RUBRIC, measured).awarded == 0


class TestComplianceScoring:
    def test_secret_files_raise_a_review_flag(self) -> None:
        repo = repository(paths=["README.md", ".env"])
        measured = metrics.measure(snapshot([repo]), RUBRIC, now=NOW)
        score, flags = deterministic.score_compliance(RUBRIC, measured)

        assert [f.code for f in flags] == ["secret_files_committed"]
        assert flags[0].severity.value == "review"
        assert flags[0].repos == ["demo"]
        assert score.metrics["repos_with_secret_files"] == 1

    def test_clean_repo_raises_no_flags(self) -> None:
        repo = repository(paths=["README.md", ".gitignore", "LICENSE"], tags=["v1"])
        measured = metrics.measure(snapshot([repo]), RUBRIC, now=NOW)
        score, flags = deterministic.score_compliance(RUBRIC, measured)

        assert flags == []
        assert score.awarded == score.available


class TestHygieneScoring:
    def test_sustained_granular_history_outscores_a_single_dump(self) -> None:
        good = repository(
            name="good",
            commits=[commit(sha=f"c{i}", files=3, days_ago=i * 20) for i in range(10)],
            paths=[f"src/f{i}.py" for i in range(30)],
        )
        dump = repository(
            name="dump",
            commits=[commit(sha="i", parents=[], files=30, subject="initial commit")],
            paths=[f"src/f{i}.py" for i in range(30)],
        )

        good_score, _ = deterministic.score_commit_hygiene(
            RUBRIC, metrics.measure(snapshot([good]), RUBRIC, now=NOW)
        )
        dump_score, dump_flags = deterministic.score_commit_hygiene(
            RUBRIC, metrics.measure(snapshot([dump]), RUBRIC, now=NOW)
        )

        assert good_score.awarded > dump_score.awarded
        assert "single_commit_dump" in {f.code for f in dump_flags}

    def test_generic_messages_reduce_the_score(self) -> None:
        descriptive = repository(
            name="a",
            commits=[
                commit(sha=f"c{i}", subject=f"add pagination to endpoint {i}", days_ago=i * 20)
                for i in range(6)
            ],
        )
        generic = repository(
            name="b",
            commits=[commit(sha=f"c{i}", subject="update", days_ago=i * 20) for i in range(6)],
        )

        good, _ = deterministic.score_commit_hygiene(
            RUBRIC, metrics.measure(snapshot([descriptive]), RUBRIC, now=NOW)
        )
        bad, _ = deterministic.score_commit_hygiene(
            RUBRIC, metrics.measure(snapshot([generic]), RUBRIC, now=NOW)
        )
        assert good.awarded > bad.awarded

    def test_no_history_scores_zero(self) -> None:
        measured = metrics.measure(snapshot([]), RUBRIC, now=NOW)
        score, flags = deterministic.score_commit_hygiene(RUBRIC, measured)
        assert score.awarded == 0
        assert flags == []


class TestCollaborationScoring:
    def test_external_merged_prs_outweigh_solo_activity(self) -> None:
        solo = snapshot(collaboration=Collaboration(prs_authored=60, prs_merged=60))
        team = snapshot(
            collaboration=Collaboration(
                prs_authored=60,
                prs_merged=60,
                prs_merged_to_external_repos=25,
                prs_reviewed=30,
                issues_opened=25,
            )
        )
        assert (
            deterministic.score_collaboration(RUBRIC, team).awarded
            > deterministic.score_collaboration(RUBRIC, solo).awarded
        )

    def test_no_activity_scores_zero(self) -> None:
        assert deterministic.score_collaboration(RUBRIC, snapshot()).awarded == 0


class TestRecencyScoring:
    @pytest.mark.parametrize(
        ("days_ago", "years", "expect_full"),
        [(10, 3, True), (400, 1, False), (1200, 1, False)],
    )
    def test_recency_bands(self, days_ago: int, years: int, expect_full: bool) -> None:
        active = ActivityHistory(
            years=[
                YearContributions(
                    year=2026 - i,
                    total_contributions=100,
                    daily_counts={(NOW - timedelta(days=days_ago)).date(): 1},
                )
                for i in range(years)
            ]
        )
        measured = metrics.measure(snapshot(activity=active), RUBRIC, now=NOW)
        score = deterministic.score_recency(RUBRIC, measured)
        assert (score.awarded == score.available) is expect_full

    def test_no_activity_scores_zero(self) -> None:
        measured = metrics.measure(snapshot(), RUBRIC, now=NOW)
        assert deterministic.score_recency(RUBRIC, measured).awarded == 0


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class TestGradeReport:
    def test_report_covers_every_rubric_criterion_exactly_once(self) -> None:
        report = grade(snapshot(), now=NOW)

        assert [s.key for s in report.scores] == [c.key for c in RUBRIC.criteria]
        assert sum(s.max_points for s in report.scores) == RUBRIC.total_points

    def test_llm_criteria_are_marked_pending_not_zero_scored(self) -> None:
        report = grade(snapshot(), now=NOW)
        pending = {s.key for s in report.scores if not s.scored}

        assert "code_readability" in pending
        assert "solution_complexity" in pending
        assert report.is_complete is False

    def test_assessable_total_excludes_pending_criteria(self) -> None:
        report = grade(snapshot(), now=NOW)
        expected = sum(s.available for s in report.scores if s.scored)

        assert report.available_points == expected
        assert report.available_points < RUBRIC.total_points

    def test_hybrid_criteria_note_that_only_half_is_scored(self) -> None:
        report = grade(snapshot(), now=NOW)
        hygiene = next(s for s in report.scores if s.key == "commit_hygiene")

        assert hygiene.available == 12
        assert hygiene.max_points == 25
        assert any("Deterministic half only" in line for line in hygiene.evidence)

    def test_awarded_never_exceeds_available(self) -> None:
        strong = snapshot(
            repos=[
                repository(
                    name=f"r{i}",
                    commits=[commit(sha=f"c{j}", days_ago=j * 20) for j in range(10)],
                    paths=["README.md", ".gitignore", "LICENSE", "src/app.py", "tests/test.py"],
                    tags=["v1.0.0"],
                )
                for i in range(5)
            ],
            collaboration=Collaboration(
                prs_authored=200,
                prs_merged=200,
                prs_merged_to_external_repos=50,
                prs_reviewed=50,
                issues_opened=50,
            ),
            starred_total=100,
        )
        report = grade(strong, now=NOW)

        for score in report.scores:
            assert score.awarded <= score.available


class TestVendoredPathDetection:
    """Dependency files must never count as the candidate's own work."""

    def test_vendored_file_does_not_credit_a_technology(self) -> None:
        repo = repository(
            name="vendored",
            primary="JavaScript",
            languages={"JavaScript": 5_000},
            paths=["README.md", "src/app.js", "node_modules/some-pkg/Dockerfile"],
        )
        assert "containers" not in metrics.detect_technologies(snapshot([repo]), RUBRIC)

    def test_the_candidates_own_file_still_credits_it(self) -> None:
        repo = repository(
            name="real",
            primary="JavaScript",
            languages={"JavaScript": 5_000},
            paths=["README.md", "src/app.js", "Dockerfile"],
        )
        assert "containers" in metrics.detect_technologies(snapshot([repo]), RUBRIC)
