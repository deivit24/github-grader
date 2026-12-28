"""Markdown report, for pasting into Slack, Notion, or a hiring document."""

from __future__ import annotations

from ghgrader.scoring.models import GradeReport

_SEVERITY_MARK = {"review": "🔴", "warn": "🟠", "info": "⚪"}


def render(report: GradeReport) -> str:
    """Render the report as Markdown."""
    percent = report.percentage_of_total if report.is_complete else report.percentage_of_assessed
    lines = [
        f"# GitHub assessment — {report.username}",
        "",
        f"**{report.awarded_points:.1f} / {report.total_points:g} ({percent:.0f}%)**  ",
        f"{report.rubric_name} v{report.rubric_version} · graded {report.graded_at:%d %b %Y}",
        "",
    ]
    if not report.is_complete:
        lines += ["> Partial assessment: some criteria could not be scored.", ""]

    lines += ["| Criterion | Score | Of | Method |", "| --- | ---: | ---: | --- |"]
    for score in report.scores:
        value = f"{score.awarded:g}" if score.scored else "—"
        lines.append(
            f"| {score.name} | {value} | {score.max_points:g} | {score.method} |"
        )

    if report.flags:
        lines += ["", "## Flags for human review", ""]
        order = {"review": 0, "warn": 1, "info": 2}
        for flag in sorted(report.flags, key=lambda f: order.get(f.severity.value, 9)):
            mark = _SEVERITY_MARK.get(flag.severity.value, "")
            lines.append(f"- {mark} **`{flag.code}`** — {flag.message}")
            if flag.repos:
                lines.append(f"  - Repositories: {', '.join(flag.repos)}")

    lines += ["", "## Evidence", ""]
    for score in report.scores:
        if not score.scored:
            continue
        lines.append(f"### {score.name} — {score.awarded:g}/{score.max_points:g}")
        lines += [f"- {line}" for line in score.evidence]
        lines.append("")

    lines += [
        "---",
        "",
        "*Decision support, not a decision. Every score is traceable to the evidence "
        "listed with it, and is intended to be checked by a human reviewer before any "
        "hiring decision.*",
    ]
    return "\n".join(lines) + "\n"
