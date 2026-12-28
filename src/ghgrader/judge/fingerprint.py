"""Detecting when cached verdicts no longer match the rubric that produced them.

Verdicts are stored as 0.0-1.0 shares, so most rubric edits reuse them for free:
changing a criterion's points, its hybrid split, or how repositories aggregate all
happen at scoring time. What a share cannot survive is a change to the question the
model was asked -- its band anchors or the scope it was judged at.

Fingerprinting exactly those inputs means a stale verdict is detected rather than
silently rescored against anchors it never saw.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from ghgrader.rubric import Rubric


def criterion_fingerprints(rubric: Rubric) -> dict[str, str]:
    """Hash the judging-relevant definition of every judged criterion.

    Deliberately excludes point values, hybrid splits, and aggregation: those are
    applied to the share after the fact, so changing them does not invalidate a
    verdict.
    """
    fingerprints = {}
    for criterion in rubric.criteria:
        if criterion.llm_budget <= 0:
            continue
        payload = "\n".join(
            [
                criterion.key,
                criterion.scope.value if criterion.scope else "",
                criterion.guidance.strip(),
            ]
        )
        fingerprints[criterion.key] = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return fingerprints


def verdict_cache_key(rubric: Rubric) -> str:
    """A cache key for verdicts produced under this rubric.

    Derived from the judged criteria rather than the rubric's name, so two rubrics
    that ask the model exactly the same questions share one set of verdicts, while a
    rubric with its own band anchors gets its own. Grading a candidate against several
    role rubrics therefore judges each distinct question set once, instead of
    repeatedly overwriting a single cache.
    """
    fingerprints = criterion_fingerprints(rubric)
    payload = "\n".join(f"{key}={value}" for key, value in sorted(fingerprints.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


@dataclass
class Staleness:
    """Which judged criteria the cached verdicts no longer cover correctly."""

    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    #: True when verdicts predate fingerprinting, so staleness cannot be ruled out.
    unknown: bool = False

    @property
    def is_stale(self) -> bool:
        return bool(self.added or self.changed or self.unknown)

    def describe(self) -> str:
        parts = []
        if self.unknown:
            parts.append("they were cached before change-tracking existed")
        if self.added:
            parts.append(f"new judged criteria: {', '.join(self.added)}")
        if self.changed:
            parts.append(f"guidance or scope changed for: {', '.join(self.changed)}")
        return "; ".join(parts)


def compare(rubric: Rubric, cached: dict[str, str] | None) -> Staleness:
    """Compare the rubric against the fingerprints stored with cached verdicts."""
    if not cached:
        return Staleness(unknown=True)

    current = criterion_fingerprints(rubric)
    return Staleness(
        added=sorted(key for key in current if key not in cached),
        changed=sorted(
            key for key, value in current.items() if key in cached and cached[key] != value
        ),
        # A criterion removed from the rubric simply stops being scored, so its stale
        # verdict is harmless and is not reported.
    )
