"""Pure aggregation of judge verdicts into per-criterion shares.

Separated from the model calls so the combining rules can be tested exactly, without
a network round trip and without depending on what a model happened to say.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from ghgrader.judge.models import JudgeResult
from ghgrader.rubric import Aggregation, Criterion


@dataclass
class AggregatedCriterion:
    """One criterion's judged share, with the evidence behind it."""

    key: str
    share: float
    evidence: list[str] = field(default_factory=list)
    per_repo: dict[str, float] = field(default_factory=dict)


def aggregate(result: JudgeResult, criterion: Criterion) -> AggregatedCriterion | None:
    """Combine every verdict for one criterion. Returns None if it was never judged."""
    profile_verdict = (
        result.profile_verdict.by_key().get(criterion.key) if result.profile_verdict else None
    )
    if profile_verdict is not None:
        return AggregatedCriterion(
            key=criterion.key,
            share=profile_verdict.score,
            evidence=_render(profile_verdict.reasoning, profile_verdict.evidence),
        )

    scored: dict[str, tuple[float, list[str], str]] = {}
    for repo_verdict in result.repo_verdicts:
        verdict = repo_verdict.by_key().get(criterion.key)
        if verdict is not None:
            scored[repo_verdict.repository] = (
                verdict.score,
                verdict.evidence,
                verdict.reasoning,
            )

    if not scored:
        return None

    shares = {name: value[0] for name, value in scored.items()}
    if criterion.aggregation is Aggregation.BEST:
        chosen = sorted(shares.items(), key=lambda kv: kv[1], reverse=True)[: criterion.best_of]
        share = statistics.fmean(value for _, value in chosen)
        summary = (
            f"Best {len(chosen)} of {len(shares)} repositories "
            f"({', '.join(f'{n} {v:.0%}' for n, v in chosen)})."
        )
    else:
        share = statistics.fmean(shares.values())
        summary = f"Mean across {len(shares)} repositories judged."

    # Quote the strongest and weakest repositories: a reviewer checking a score wants
    # the range, not an average with no examples behind it.
    ordered = sorted(shares.items(), key=lambda kv: kv[1], reverse=True)
    evidence = [summary]
    for label, (name, value) in (("Strongest", ordered[0]), ("Weakest", ordered[-1])):
        if len(ordered) == 1 and label == "Weakest":
            continue
        _, repo_evidence, reasoning = scored[name]
        detail = reasoning or (repo_evidence[0] if repo_evidence else "")
        evidence.append(f"{label}: {name} ({value:.0%}) — {detail}")

    return AggregatedCriterion(key=criterion.key, share=share, evidence=evidence, per_repo=shares)


def _render(reasoning: str, evidence: list[str]) -> list[str]:
    lines = [reasoning] if reasoning else []
    lines.extend(evidence[:4])
    return lines


def collect_concerns(result: JudgeResult) -> list[tuple[str, str]]:
    """Return (scope, concern) pairs raised anywhere in the judging stage."""
    concerns: list[tuple[str, str]] = []
    for repo_verdict in result.repo_verdicts:
        concerns.extend((repo_verdict.repository, c) for c in repo_verdict.concerns)
    if result.profile_verdict:
        concerns.extend(("profile", c) for c in result.profile_verdict.concerns)
    return concerns
