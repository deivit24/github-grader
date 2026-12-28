"""Prompts and response schemas for the judging stage.

Band anchors live in the rubric, not here: each judged criterion carries `guidance`
inline or points at a markdown file via `guidance_file`. Adding or retuning a judged
criterion therefore needs no Python change, and the loader refuses a rubric whose
judged criteria have no anchors.

The anchors, plus temperature 0 and a required evidence citation, are what make a
score reproducible and challengeable.
"""

from __future__ import annotations

from typing import Any

from ghgrader.rubric import Rubric, Scope

SYSTEM_PROMPT = """\
You are assessing a software engineering candidate's public GitHub work against a \
hiring rubric. Your scores contribute to a real hiring decision that a human reviewer \
will check, so they must be evidence-based, consistent, and defensible.

Rules:
1. Score ONLY what you are shown. Never assume code, tests, or documentation exist \
because a project "probably" has them. Absence of evidence is evidence of absence here.
2. Every score MUST be justified by specific evidence: name the file, the commit \
subject, the directory. "Good structure" is not evidence; "src/ separates handlers \
from models, tests/ mirrors it" is.
3. Judge quality, not volume. A small, careful project beats a large sloppy one. Do \
not reward a candidate for having many repositories or many commits.
4. Use the FULL range of the scale. Most real work is mediocre; reserve scores above \
0.8 for work that genuinely demonstrates the described quality, and do not inflate \
out of politeness.
5. Apply the band anchors literally. Two runs on identical input must produce the \
same score.
6. Raise a concern if anything suggests the code was not written by the candidate: \
a whole framework's file tree in one commit, generated scaffolding presented as \
original work, tutorial code, or README prose that does not match the code's quality. \
Report it as a concern for a human to check. Do not lower scores on suspicion alone.

Return your assessment by calling the provided function. Scores are shares from 0.0 \
to 1.0 of each criterion's available points.

You MUST return a verdict for EVERY criterion in the schema. Be concise so they all \
fit: keep each `reasoning` to one or two sentences, and each `evidence` list to at \
most three short items. A complete set of brief verdicts is worth far more than one \
elaborate verdict with the rest missing."""


def repo_criteria_for(rubric: Rubric) -> list[str]:
    """Repository-scoped criteria with LLM points, in rubric order."""
    return [c.key for c in rubric.judged_criteria(Scope.REPOSITORY)]


def profile_criteria_for(rubric: Rubric) -> list[str]:
    """Profile-scoped criteria with LLM points, in rubric order."""
    return [c.key for c in rubric.judged_criteria(Scope.PROFILE)]


def guidance_for(rubric: Rubric, keys: list[str]) -> list[str]:
    """Band anchors for the given criteria, taken from the rubric."""
    return [
        criterion.guidance.strip()
        for key in keys
        if (criterion := rubric.get(key)) and criterion.guidance.strip()
    ]


def build_schema(rubric: Rubric, keys: list[str]) -> dict[str, Any]:
    """JSON Schema for the judge's response, covering exactly the given criteria.

    The verdicts are an ARRAY with minItems, not one object field per criterion.
    Measured on Haiku through the proxy: sibling objects were filled in for the first
    criterion and then abandoned (2 of 4 repositories complete), while an array with a
    length constraint came back complete every time (5 of 5). A single field with a
    required length is far harder to half-satisfy than six independent ones.
    """
    labels = []
    for key in keys:
        criterion = rubric.get(key)
        labels.append(f"{key} ({criterion.name})" if criterion else key)

    return {
        "type": "object",
        "properties": {
            "verdicts": {
                "type": "array",
                "minItems": len(keys),
                "maxItems": len(keys),
                "description": (
                    f"Exactly {len(keys)} objects, one for each criterion: {', '.join(labels)}."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {
                            "type": "string",
                            "enum": keys,
                            "description": "Which criterion this verdict scores.",
                        },
                        "score": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                            "description": (
                                "Share of this criterion's points, per the band anchors."
                            ),
                        },
                        "reasoning": {
                            "type": "string",
                            "description": "One or two sentences explaining the band chosen.",
                        },
                        "evidence": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": 3,
                            "description": (
                                "One to three short, specific observations naming files, "
                                "directories, or commit subjects."
                            ),
                        },
                    },
                    "required": ["key", "score", "reasoning", "evidence"],
                },
            },
            "concerns": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Authorship or authenticity doubts for a human to check. Empty if none."
                ),
            },
        },
        "required": ["verdicts", "concerns"],
    }


def build_repo_prompt(keys: list[str], guidance_blocks: list[str], repo_text: str) -> str:
    """The user message for judging one repository.

    Takes resolved guidance rather than the rubric, so point values structurally cannot
    reach the judge: verdicts are 0.0-1.0 shares, and telling the model a criterion is
    worth 25 points could only anchor it toward high-value criteria.
    """
    guidance = "\n\n".join(guidance_blocks)
    return (
        "Assess the following repository against these criteria.\n\n"
        f"## Criteria and band anchors\n\n{guidance}\n\n"
        "---\n\n"
        f"{repo_text}\n\n"
        "---\n\n"
        f"Return EXACTLY {len(keys)} verdict objects for THIS repository, one for each "
        f"of: {', '.join(keys)}. Cite specific evidence from what you were shown, and "
        "keep each reasoning to one or two sentences."
    )


def build_profile_prompt(keys: list[str], guidance_blocks: list[str], profile_text: str) -> str:
    """The user message for judging the profile. Takes resolved guidance, as above."""
    guidance = "\n\n".join(guidance_blocks)
    return (
        "Assess the following GitHub profile against these criteria.\n\n"
        f"## Criteria and band anchors\n\n{guidance}\n\n"
        "---\n\n"
        f"{profile_text}\n\n"
        "---\n\n"
        f"Return EXACTLY {len(keys)} verdict objects, one for each of: "
        f"{', '.join(keys)}. Cite specific evidence from the profile."
    )
