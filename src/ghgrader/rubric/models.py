"""Validated models for a rubric definition.

The rubric is data, not code: point values, the stack table, and every threshold live
in a YAML file that a non-Python user can edit. These models are the contract that
file must satisfy, and they fail loudly on a malformed edit rather than silently
grading everyone against a broken rubric.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Method(StrEnum):
    """How a criterion is scored."""

    DETERMINISTIC = "deterministic"
    LLM = "llm"
    HYBRID = "hybrid"


class Scope(StrEnum):
    """What a judged criterion is assessed against.

    REPOSITORY criteria are judged once per repository and then aggregated; PROFILE
    criteria are judged once for the whole account.
    """

    REPOSITORY = "repository"
    PROFILE = "profile"


class Aggregation(StrEnum):
    """How per-repository judgements combine into one criterion score.

    MEAN treats the criterion as a habit: consistency across repositories is the
    signal. BEST treats it as a capability: the question is whether the candidate CAN
    do the thing, so their strongest work answers it and weak old repositories should
    not drag it down.
    """

    MEAN = "mean"
    BEST = "best"


class Tier(StrEnum):
    """How closely a technology matches the job's stack."""

    CORE = "core"
    ADJACENT = "adjacent"
    OTHER = "other"


class _Strict(BaseModel):
    # Reject unknown keys: a typo in a hand-edited rubric should be an error, not a
    # silently ignored setting.
    model_config = ConfigDict(extra="forbid")


class Criterion(_Strict):
    """One row of the rubric."""

    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: str = ""
    max_points: float = Field(gt=0)
    method: Method
    deterministic_points: float = Field(default=0.0, ge=0)
    llm_points: float = Field(default=0.0, ge=0)
    aggregation: Aggregation = Field(
        default=Aggregation.MEAN,
        description="How per-repository judgements combine. Ignored for profile-level criteria.",
    )
    #: Repositories averaged when aggregation is BEST.
    best_of: int = Field(default=3, ge=1)

    scope: Scope | None = Field(
        default=None,
        description="Required when the criterion has LLM points: repository or profile.",
    )
    guidance: str = Field(
        default="",
        description=(
            "Band anchors the judge applies. Written inline, or loaded from "
            "`guidance_file` at load time. Required when the criterion has LLM points."
        ),
    )
    guidance_file: str | None = Field(
        default=None,
        description="Path to a markdown file holding the band anchors, relative to the rubric.",
    )

    @model_validator(mode="after")
    def _check_split(self) -> Criterion:
        if self.method is Method.HYBRID:
            total = self.deterministic_points + self.llm_points
            if abs(total - self.max_points) > 1e-6:
                raise ValueError(
                    f"criterion '{self.key}': deterministic_points + llm_points "
                    f"({total:g}) must equal max_points ({self.max_points:g})"
                )
        elif self.deterministic_points or self.llm_points:
            raise ValueError(f"criterion '{self.key}': only hybrid criteria may set a point split")
        return self

    @model_validator(mode="after")
    def _check_judgeable(self) -> Criterion:
        """A criterion the judge is asked to score must be scoreable.

        Without a scope the judging stage cannot tell whether to assess it per
        repository or per profile; without band anchors the model has no scale to
        apply. Either gap would leave the criterion permanently unscored, so this
        fails at load rather than silently at grading time.
        """
        if self.llm_budget <= 0:
            return self

        missing = []
        if self.scope is None:
            missing.append("`scope: repository` or `scope: profile`")
        if not self.guidance.strip():
            missing.append("`guidance` text or a `guidance_file` path")
        if missing:
            raise ValueError(
                f"criterion '{self.key}' has {self.llm_budget:g} LLM points, so it needs "
                + " and ".join(missing)
            )
        return self

    @property
    def deterministic_budget(self) -> float:
        """Points the deterministic stage may award."""
        if self.method is Method.DETERMINISTIC:
            return self.max_points
        return self.deterministic_points

    @property
    def llm_budget(self) -> float:
        """Points the LLM stage may award."""
        if self.method is Method.LLM:
            return self.max_points
        return self.llm_points


class TechSignal(_Strict):
    """A technology and the evidence that demonstrates it."""

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    tier: Tier
    #: GitHub language names, compared case-insensitively.
    languages: frozenset[str] = Field(default_factory=frozenset)
    #: Dependency names, matched on word boundaries inside manifest contents.
    packages: frozenset[str] = Field(default_factory=frozenset)
    #: Filename globs matched against tracked paths.
    files: frozenset[str] = Field(default_factory=frozenset)
    #: Topic or description keywords.
    keywords: frozenset[str] = Field(default_factory=frozenset)

    @model_validator(mode="after")
    def _lowercase_and_require_evidence(self) -> TechSignal:
        object.__setattr__(self, "languages", frozenset(s.lower() for s in self.languages))
        object.__setattr__(self, "packages", frozenset(s.lower() for s in self.packages))
        object.__setattr__(self, "keywords", frozenset(s.lower() for s in self.keywords))
        if not (self.languages or self.packages or self.files or self.keywords):
            raise ValueError(
                f"technology '{self.key}': needs at least one of languages, packages, "
                "files, or keywords, otherwise it can never be detected"
            )
        return self


class StackConfig(_Strict):
    """The job-relevant stack table and how it converts to points."""

    tier_weights: dict[Tier, float] = Field(
        default_factory=lambda: {Tier.CORE: 1.0, Tier.ADJACENT: 0.7, Tier.OTHER: 0.3}
    )
    #: Adjacent + breadth credit that saturates the secondary component.
    breadth_target: float = Field(default=2.5, gt=0)
    #: Cap on credit from outside the core and adjacent tiers, so a long tail of
    #: one-off languages cannot outweigh working in the job's actual stack.
    max_other_credit: float = Field(default=0.9, ge=0)
    #: Split between core coverage and breadth. Core dominates so that a missing core
    #: technology always costs points.
    core_weight: float = Field(default=0.75, ge=0, le=1)
    breadth_weight: float = Field(default=0.25, ge=0, le=1)
    technologies: list[TechSignal] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate(self) -> StackConfig:
        if abs(self.core_weight + self.breadth_weight - 1.0) > 1e-6:
            raise ValueError(
                f"stack: core_weight + breadth_weight must equal 1.0, got "
                f"{self.core_weight + self.breadth_weight:g}"
            )
        keys = [t.key for t in self.technologies]
        if len(keys) != len(set(keys)):
            duplicates = sorted({k for k in keys if keys.count(k) > 1})
            raise ValueError(f"stack: duplicate technology keys: {', '.join(duplicates)}")
        for tier in Tier:
            if tier not in self.tier_weights:
                raise ValueError(f"stack: tier_weights is missing '{tier.value}'")
        return self

    @property
    def core_target(self) -> float:
        """Credit required for full marks on core coverage.

        Derived from the table, so removing a core technology automatically rescales
        the criterion instead of making full marks unreachable.
        """
        return sum(self.tier_weights[t.tier] for t in self.technologies if t.tier is Tier.CORE)

    def weight_for(self, tier: Tier) -> float:
        return self.tier_weights[tier]


class Thresholds(_Strict):
    """Tuning knobs for the deterministic scorers."""

    #: A non-initial commit touching more files than this is a candidate "big dump".
    big_dump_file_count: int = Field(default=50, gt=0)
    #: Share of the file tree in the initial commit that reads as a wholesale upload.
    single_dump_tree_share: float = Field(default=0.8, gt=0, le=1)
    single_dump_max_commits: int = Field(default=5, gt=0)
    #: Share of commits inside one 24-hour window before a history reads as a burst.
    burst_ratio_threshold: float = Field(default=0.9, gt=0, le=1)
    min_descriptive_subject_chars: int = Field(default=15, ge=0)
    #: Commit subjects that convey nothing, compared lowercased and depunctuated.
    generic_messages: frozenset[str] = Field(default_factory=frozenset)
    #: Filenames that commonly hold credentials.
    secret_file_patterns: frozenset[str] = Field(default_factory=frozenset)
    #: Suffixes exempt from the secret check because they are templates.
    secret_file_exempt_suffixes: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _lowercase(self) -> Thresholds:
        object.__setattr__(
            self, "generic_messages", frozenset(s.lower() for s in self.generic_messages)
        )
        object.__setattr__(
            self, "secret_file_patterns", frozenset(s.lower() for s in self.secret_file_patterns)
        )
        return self


class Rubric(_Strict):
    """A complete, validated rubric."""

    name: str = "GitHub Scoring Rubric"
    version: str = "1.0"
    criteria: list[Criterion] = Field(min_length=1)
    stack: StackConfig = Field(default_factory=StackConfig)
    thresholds: Thresholds = Field(default_factory=Thresholds)

    @model_validator(mode="after")
    def _unique_keys(self) -> Rubric:
        keys = [c.key for c in self.criteria]
        if len(keys) != len(set(keys)):
            duplicates = sorted({k for k in keys if keys.count(k) > 1})
            raise ValueError(f"duplicate criterion keys: {', '.join(duplicates)}")
        return self

    @property
    def total_points(self) -> float:
        """Derived from the criteria, so edits cannot desynchronise the total."""
        return sum(c.max_points for c in self.criteria)

    @property
    def deterministic_points(self) -> float:
        return sum(c.deterministic_budget for c in self.criteria)

    @property
    def llm_points(self) -> float:
        return sum(c.llm_budget for c in self.criteria)

    @property
    def by_key(self) -> dict[str, Criterion]:
        return {c.key: c for c in self.criteria}

    def get(self, key: str) -> Criterion | None:
        """Look up a criterion, or None if the rubric does not include it.

        Scorers use this so that removing a criterion from the YAML simply skips it
        rather than raising.
        """
        return self.by_key.get(key)

    def budget(self, key: str) -> float:
        criterion = self.get(key)
        return criterion.deterministic_budget if criterion else 0.0

    def judged_criteria(self, scope: Scope) -> list[Criterion]:
        """Criteria with LLM points assessed at the given scope, in rubric order."""
        return [c for c in self.criteria if c.llm_budget > 0 and c.scope is scope]
