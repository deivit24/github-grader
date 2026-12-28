"""Scoring output models.

Every awarded point carries evidence. A reviewer must be able to see why a score was
given without re-reading the candidate's repositories, and a challenged score must be
reconstructable from the report alone.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FlagSeverity(StrEnum):
    """How much attention a smell factor demands from the human reviewer."""

    INFO = "info"
    WARN = "warn"
    #: Requires a human decision before the candidate advances. Never auto-rejects.
    REVIEW = "review"


class Flag(BaseModel):
    """A smell factor: something a reviewer should look at directly."""

    model_config = ConfigDict(extra="ignore")

    code: str
    severity: FlagSeverity
    message: str
    repos: list[str] = Field(default_factory=list)


class CriterionScore(BaseModel):
    """One scored rubric row."""

    model_config = ConfigDict(extra="ignore")

    key: str
    name: str
    category: str
    awarded: float
    #: Points this stage could award. For a hybrid criterion this is the stage's
    #: share, not the rubric's full value -- `max_points` carries that.
    available: float
    max_points: float
    method: str
    scored: bool = Field(default=True, description="False when a stage has not run yet.")
    evidence: list[str] = Field(default_factory=list)
    metrics: dict[str, float | int | str | bool] = Field(default_factory=dict)

    @property
    def share(self) -> float:
        return self.awarded / self.available if self.available else 0.0


class GradeReport(BaseModel):
    """The complete graded result for one candidate."""

    model_config = ConfigDict(extra="ignore")

    username: str
    graded_at: datetime
    snapshot_collected_at: datetime
    rubric_name: str = ""
    rubric_version: str = ""
    judge_model: str = Field(default="", description="Model used for the LLM stage, if run.")
    rubric_total_points: float = Field(
        default=0.0, description="Total the rubric defines, derived from its criteria."
    )
    scores: list[CriterionScore] = Field(default_factory=list)
    flags: list[Flag] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def awarded_points(self) -> float:
        # Only scored rows contribute. Counting an unscored row's points while
        # excluding its availability would report more than 100%.
        return sum(score.awarded for score in self.scores if score.scored)

    @property
    def available_points(self) -> float:
        """Points actually assessable so far, so a partial run reports an honest rate."""
        return sum(score.available for score in self.scores if score.scored)

    @property
    def total_points(self) -> float:
        return self.rubric_total_points

    @property
    def percentage_of_assessed(self) -> float:
        """Percentage of what has been scored. Not the final grade until all stages run."""
        return 100.0 * self.awarded_points / self.available_points if self.available_points else 0.0

    @property
    def percentage_of_total(self) -> float:
        total = self.rubric_total_points
        return 100.0 * self.awarded_points / total if total else 0.0

    @property
    def is_complete(self) -> bool:
        return all(score.scored for score in self.scores)
