"""Models for LLM judging.

A verdict is what the model returns; converting verdicts into rubric points happens in
the service. Every verdict carries its own evidence, because a hiring score that cannot
be traced back to something in the candidate's repositories is not defensible.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CriterionVerdict(BaseModel):
    """The model's judgement on one criterion, as a share of that criterion's points."""

    model_config = ConfigDict(extra="ignore")

    key: str
    #: 0.0-1.0. Multiplied by the criterion's LLM budget to produce points.
    score: float = Field(ge=0.0, le=1.0)
    reasoning: str = ""
    evidence: list[str] = Field(default_factory=list)

    @field_validator("evidence", mode="before")
    @classmethod
    def _coerce_evidence(cls, value: object) -> list[str]:
        # Models occasionally return a single string where a list was asked for.
        if isinstance(value, str):
            return [value]
        return value if value is not None else []


class RepoVerdict(BaseModel):
    """All repo-level criteria judged for one repository."""

    model_config = ConfigDict(extra="ignore")

    repository: str
    verdicts: list[CriterionVerdict] = Field(default_factory=list)
    concerns: list[str] = Field(
        default_factory=list,
        description="Authorship or authenticity doubts, surfaced as flags for a human.",
    )

    def by_key(self) -> dict[str, CriterionVerdict]:
        return {v.key: v for v in self.verdicts}


class ProfileVerdict(BaseModel):
    """Profile-level criteria: presentation, showcased work, starred interests."""

    model_config = ConfigDict(extra="ignore")

    verdicts: list[CriterionVerdict] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)

    def by_key(self) -> dict[str, CriterionVerdict]:
        return {v.key: v for v in self.verdicts}


class JudgeResult(BaseModel):
    """Everything the judging stage produced for one candidate."""

    model_config = ConfigDict(extra="ignore")

    model: str
    repo_verdicts: list[RepoVerdict] = Field(default_factory=list)
    profile_verdict: ProfileVerdict | None = None
    judged_repositories: list[str] = Field(default_factory=list)
    errors: list[str] = Field(
        default_factory=list,
        description="Repositories or stages that failed to judge, so gaps are visible.",
    )
    criterion_fingerprints: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Hash of each judged criterion's scope and band anchors at judging time, so "
            "a later rubric edit can be detected instead of silently reusing verdicts."
        ),
    )
    prompt_tokens: int = 0
    completion_tokens: int = 0
