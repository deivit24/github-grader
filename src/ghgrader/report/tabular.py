"""CSV export for comparing candidates across a cohort.

Deliberately one row per candidate with one column per criterion: this is the shape
you sort, filter, and paste into a tracker. Evidence does not survive a spreadsheet
cell and is not included -- the HTML report carries it, and this file links back.
"""

from __future__ import annotations

import csv
import io

from ghgrader.rubric import Rubric
from ghgrader.scoring.models import FlagSeverity, GradeReport

_BASE_COLUMNS = [
    "username",
    "total_awarded",
    "total_possible",
    "percent",
    "complete",
    "review_flags",
    "warn_flags",
    "flag_codes",
    "graded_at",
    "collected_at",
    "rubric",
    "judge_model",
]


def to_csv(reports: list[GradeReport], rubric: Rubric) -> str:
    """Render one row per candidate, ordered by score, highest first."""
    columns = _BASE_COLUMNS + [c.key for c in rubric.criteria]

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for report in sorted(reports, key=lambda r: r.awarded_points, reverse=True):
        writer.writerow(_row(report))
    return buffer.getvalue()


def _row(report: GradeReport) -> dict[str, object]:
    by_key = {score.key: score for score in report.scores}
    row: dict[str, object] = {
        "username": report.username,
        "total_awarded": round(report.awarded_points, 2),
        "total_possible": report.total_points,
        "percent": round(report.percentage_of_total, 1),
        "complete": "yes" if report.is_complete else "no",
        "review_flags": sum(1 for f in report.flags if f.severity is FlagSeverity.REVIEW),
        "warn_flags": sum(1 for f in report.flags if f.severity is FlagSeverity.WARN),
        # Codes rather than messages: a cell should stay scannable, and the codes are
        # what you filter a shortlist on.
        "flag_codes": ";".join(sorted({f.code for f in report.flags})),
        "graded_at": f"{report.graded_at:%Y-%m-%d}",
        "collected_at": f"{report.snapshot_collected_at:%Y-%m-%d}",
        "rubric": f"{report.rubric_name} v{report.rubric_version}",
        "judge_model": report.judge_model,
    }
    for key, score in by_key.items():
        # An unscored criterion is blank, not zero: a zero would read as "assessed and
        # found wanting" when nothing was actually assessed.
        row[key] = round(score.awarded, 2) if score.scored else ""
    return row
