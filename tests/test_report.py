"""Tests for the report renderers."""

from __future__ import annotations

import csv
import io

from ghgrader.report import html as html_report
from ghgrader.report import markdown as md_report
from ghgrader.report import tabular
from ghgrader.rubric import default_rubric
from ghgrader.scoring.models import CriterionScore, Flag, FlagSeverity, GradeReport
from ghgrader.scoring.service import grade
from tests.test_scoring import NOW, commit, repository, snapshot

RUBRIC = default_rubric()


def graded(**overrides) -> GradeReport:
    candidate = snapshot([repository(name="demo", commits=[commit(sha="a")])])
    report = grade(candidate, RUBRIC, now=NOW)
    for key, value in overrides.items():
        setattr(report, key, value)
    return report


class TestHtml:
    def test_is_self_contained(self) -> None:
        """A report is emailed and opened offline, so it must fetch nothing."""
        page = html_report.render(graded())

        for forbidden in ("<script src", 'link rel="stylesheet"', "https://", "http://"):
            assert forbidden not in page

    def test_includes_print_styles_so_no_pdf_toolchain_is_needed(self) -> None:
        assert "@media print" in html_report.render(graded())

    def test_escapes_untrusted_content(self) -> None:
        """Evidence text comes from an LLM and must never render as markup."""
        report = graded()
        report.scores[0].evidence.append("<script>alert('xss')</script>")
        report.flags.append(
            Flag(
                code="x",
                severity=FlagSeverity.REVIEW,
                message="<img src=x onerror=alert(1)>",
                repos=["<b>evil</b>"],
            )
        )
        page = html_report.render(report)

        assert "<script>alert" not in page
        assert "&lt;script&gt;" in page
        assert "<img src=x" not in page
        assert "<b>evil</b>" not in page

    def test_shows_score_and_identity(self) -> None:
        page = html_report.render(graded())

        assert "ada" in page
        assert RUBRIC.name in page

    def test_flags_render_with_severity(self) -> None:
        report = graded()
        report.flags.append(
            Flag(code="secret_files_committed", severity=FlagSeverity.REVIEW, message="check")
        )
        page = html_report.render(report)

        assert "sev-review" in page
        assert "secret_files_committed" in page

    def test_no_flags_states_so_explicitly(self) -> None:
        report = graded()
        report.flags = []
        assert "No flags raised" in html_report.render(report)

    def test_partial_report_is_labelled(self) -> None:
        page = html_report.render(graded())
        assert "Partial assessment" in page

    def test_carries_the_human_review_disclaimer(self) -> None:
        """The report circulates inside a hiring process; the caveat travels with it."""
        page = html_report.render(graded())

        assert "Decision support, not a decision" in page
        assert "human reviewer" in page

    def test_repository_table_included_when_snapshot_given(self) -> None:
        candidate = snapshot([repository(name="demo", commits=[commit(sha="a")])])
        page = html_report.render(grade(candidate, RUBRIC, now=NOW), candidate)

        assert "Repositories assessed" in page
        assert "demo" in page

    def test_repository_table_omitted_without_snapshot(self) -> None:
        assert "Repositories assessed" not in html_report.render(graded())


class TestMarkdown:
    def test_renders_a_table_of_every_criterion(self) -> None:
        text = md_report.render(graded())

        for criterion in RUBRIC.criteria:
            assert criterion.name in text

    def test_includes_flags_and_disclaimer(self) -> None:
        report = graded()
        report.flags.append(
            Flag(code="single_commit_dump", severity=FlagSeverity.REVIEW, message="check this")
        )
        text = md_report.render(report)

        assert "single_commit_dump" in text
        assert "Decision support, not a decision" in text

    def test_unscored_criteria_show_a_dash_not_a_zero(self) -> None:
        text = md_report.render(graded())
        assert "| — |" in text


class TestCsv:
    def _rows(self, reports) -> list[dict[str, str]]:
        return list(csv.DictReader(io.StringIO(tabular.to_csv(reports, RUBRIC))))

    def test_one_column_per_criterion(self) -> None:
        rows = self._rows([graded()])

        for criterion in RUBRIC.criteria:
            assert criterion.key in rows[0]

    def test_unscored_criteria_are_blank_not_zero(self) -> None:
        """A zero would read as 'assessed and found wanting'."""
        rows = self._rows([graded()])

        assert rows[0]["code_readability"] == ""
        assert rows[0]["collaboration"] != ""

    def test_rows_are_sorted_by_score_descending(self) -> None:
        low = graded()
        low.username = "low"
        high = graded()
        high.username = "high"
        high.scores.append(
            CriterionScore(
                key="bonus",
                name="Bonus",
                category="x",
                awarded=50,
                available=50,
                max_points=50,
                method="deterministic",
            )
        )
        rows = self._rows([low, high])

        assert [r["username"] for r in rows] == ["high", "low"]

    def test_flag_counts_and_codes(self) -> None:
        report = graded()
        report.flags = [
            Flag(code="secret_files_committed", severity=FlagSeverity.REVIEW, message="m"),
            Flag(code="large_commit_dumps", severity=FlagSeverity.WARN, message="m"),
            Flag(code="burst_history", severity=FlagSeverity.INFO, message="m"),
        ]
        row = self._rows([report])[0]

        assert row["review_flags"] == "1"
        assert row["warn_flags"] == "1"
        assert row["flag_codes"] == "burst_history;large_commit_dumps;secret_files_committed"

    def test_completeness_is_recorded(self) -> None:
        assert self._rows([graded()])[0]["complete"] == "no"

    def test_empty_cohort_still_emits_a_header(self) -> None:
        text = tabular.to_csv([], RUBRIC)
        assert text.startswith("username,")
