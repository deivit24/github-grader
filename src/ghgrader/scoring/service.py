"""Grading service: snapshot in, GradeReport out.

Pure and synchronous -- no I/O, no network. The CLI and the future API endpoint both
call `grade()`, which makes grading cheap to re-run whenever the rubric is retuned.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ghgrader.judge.aggregate import aggregate, collect_concerns
from ghgrader.judge.models import JudgeResult
from ghgrader.models import CandidateSnapshot
from ghgrader.rubric import Method, Rubric, default_rubric
from ghgrader.scoring import deterministic
from ghgrader.scoring import metrics as metrics_module
from ghgrader.scoring.models import CriterionScore, Flag, FlagSeverity, GradeReport

#: Criterion key -> the scorer that produces it. Scorers whose key is absent from the
#: loaded rubric are skipped, so deleting a criterion from the YAML simply drops it.
_SCORERS: dict[str, str] = {
    "repo_organization": "snapshot",
    "commit_hygiene": "measured+flags",
    "stack_proficiency": "measured",
    "collaboration": "snapshot",
    "compliance": "measured+flags",
    "internal_docs": "snapshot",
    "profile_presentation": "snapshot",
    "recency": "measured",
    "starred_projects": "snapshot",
}


def grade(
    snapshot: CandidateSnapshot,
    rubric: Rubric | None = None,
    *,
    judge_result: JudgeResult | None = None,
    now: datetime | None = None,
) -> GradeReport:
    """Score the rubric. Criteria needing the LLM stage stay pending without one."""
    rubric = rubric or default_rubric()
    now = now or datetime.now(UTC)
    measured = metrics_module.measure(snapshot, rubric, now=now)

    scores: list[CriterionScore] = []
    flags: list[Flag] = []

    # (key, callable) pairs. Only run a scorer if its criterion exists in the rubric.
    plain: list[tuple[str, Callable[[], CriterionScore]]] = [
        ("repo_organization", lambda: deterministic.score_repo_organization(rubric, snapshot)),
        ("stack_proficiency", lambda: deterministic.score_stack(rubric, measured)),
        ("collaboration", lambda: deterministic.score_collaboration(rubric, snapshot)),
        ("internal_docs", lambda: deterministic.score_internal_docs(rubric, snapshot)),
        (
            "profile_presentation",
            lambda: deterministic.score_profile_presentation(rubric, snapshot),
        ),
        ("recency", lambda: deterministic.score_recency(rubric, measured)),
        ("starred_projects", lambda: deterministic.score_starred_projects(rubric, snapshot)),
    ]
    flagging: list[tuple[str, Callable[[], tuple[CriterionScore, list[Flag]]]]] = [
        ("compliance", lambda: deterministic.score_compliance(rubric, measured)),
        ("commit_hygiene", lambda: deterministic.score_commit_hygiene(rubric, measured)),
    ]

    for key, scorer in plain:
        if rubric.get(key):
            scores.append(scorer())

    for key, scorer in flagging:
        if rubric.get(key):
            score, raised = scorer()
            scores.append(score)
            flags.extend(raised)

    scores.extend(deterministic.pending_scores(rubric, {s.key for s in scores}))
    if judge_result is not None:
        _apply_judgements(rubric, scores, judge_result, flags)
    else:
        _annotate_partial_hybrids(rubric, scores)

    # Preserve rubric order so the report reads like the source document.
    order = {criterion.key: index for index, criterion in enumerate(rubric.criteria)}
    scores.sort(key=lambda score: order.get(score.key, len(order)))

    return GradeReport(
        username=snapshot.username,
        graded_at=now,
        snapshot_collected_at=snapshot.collected_at,
        rubric_name=rubric.name,
        rubric_version=rubric.version,
        rubric_total_points=rubric.total_points,
        judge_model=judge_result.model if judge_result else "",
        scores=scores,
        flags=flags,
        notes=_build_notes(snapshot, measured, judge_result),
    )


def _annotate_partial_hybrids(rubric: Rubric, scores: list[CriterionScore]) -> None:
    """Make clear that a hybrid criterion is only half-scored so far."""
    for score in scores:
        criterion = rubric.get(score.key)
        if score.scored and criterion and criterion.method is Method.HYBRID:
            score.evidence.append(
                f"Deterministic half only: {score.available:g} of "
                f"{criterion.max_points:g} points assessable before the LLM stage."
            )


def _apply_judgements(
    rubric: Rubric,
    scores: list[CriterionScore],
    result: JudgeResult,
    flags: list[Flag],
) -> None:
    """Fold LLM verdicts into the score rows, merging hybrid halves into one row."""
    by_key = {score.key: score for score in scores}

    for criterion in rubric.criteria:
        if criterion.llm_budget <= 0:
            continue
        score = by_key.get(criterion.key)
        if score is None:
            continue

        judged = aggregate(result, criterion)
        if judged is None:
            # No verdict came back. A hybrid criterion keeps the deterministic half it
            # already earned -- dropping its availability while keeping its points is
            # what made totals exceed 100%. A pure-LLM criterion has nothing to keep,
            # so it stays visibly unscored rather than being awarded a silent zero.
            if criterion.method is Method.HYBRID and criterion.deterministic_budget > 0:
                score.evidence.append(
                    f"LLM half unavailable: the judge returned no verdict, so only "
                    f"{criterion.deterministic_budget:g} of {criterion.max_points:g} "
                    "points were assessable."
                )
            else:
                score.scored = False
                score.evidence.append("The LLM stage returned no verdict for this criterion.")
            continue

        # The row was created as pending; that note is no longer true.
        score.evidence = [e for e in score.evidence if e != deterministic.PENDING_NOTE]

        awarded = criterion.llm_budget * judged.share
        deterministic_part = score.awarded if score.scored else 0.0

        score.awarded = round(deterministic_part + awarded, 2)
        score.available = criterion.max_points
        score.scored = True
        score.metrics["llm_share"] = round(judged.share, 3)
        if judged.per_repo:
            score.metrics["repositories_judged"] = len(judged.per_repo)
        if criterion.method is Method.HYBRID:
            score.evidence.append(f"LLM half: {awarded:.2f}/{criterion.llm_budget:g} points.")
        score.evidence.extend(judged.evidence)

    for scope, concern in collect_concerns(result):
        flags.append(
            Flag(
                code="llm_authorship_concern",
                severity=FlagSeverity.REVIEW,
                message=concern,
                repos=[scope] if scope != "profile" else [],
            )
        )


def _build_notes(
    snapshot: CandidateSnapshot,
    measured: metrics_module.SnapshotMetrics,
    judge_result: JudgeResult | None = None,
) -> list[str]:
    notes = [
        f"{measured.analysable_repos} repositories analysed; "
        f"{len(snapshot.excluded_repos)} excluded (forks, mirrors, empty, or over the cap)."
    ]
    if truncated := [r for r in snapshot.repositories if r.history.commits_truncated]:
        notes.append(
            f"{len(truncated)} repositories exceeded the commit limit; hygiene metrics "
            "use the most recent commits only."
        )
    if snapshot.warnings:
        notes.append(f"{len(snapshot.warnings)} collection warning(s) recorded.")
    if judge_result:
        notes.append(
            f"LLM stage judged {len(judge_result.judged_repositories)} repositories with "
            f"{judge_result.model} "
            f"({judge_result.prompt_tokens:,} prompt / "
            f"{judge_result.completion_tokens:,} completion tokens)."
        )
        if judge_result.errors:
            notes.append(f"{len(judge_result.errors)} judging call(s) failed.")
    return notes
