"""Checks that the rubric reference documents the code as it actually is.

Reference documentation rots silently: a field gets renamed, the doc keeps describing
the old one, and the person editing the rubric is misled. These tests fail instead.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ghgrader.rubric import Rubric, default_rubric
from ghgrader.rubric.models import Criterion, StackConfig, TechSignal, Thresholds

DOC = Path(__file__).resolve().parents[1] / "src/ghgrader/rubric/REFERENCE.md"
TEXT = DOC.read_text(encoding="utf-8")


class TestFieldCoverage:
    @pytest.mark.parametrize(
        "model", [Rubric, Criterion, TechSignal, StackConfig, Thresholds]
    )
    def test_every_field_is_documented(self, model) -> None:
        missing = [name for name in model.model_fields if f"`{name}`" not in TEXT]
        assert not missing, f"{model.__name__} fields absent from REFERENCE.md: {missing}"

    def test_no_fields_are_invented(self) -> None:
        """Every backticked snake_case token should be a real field or a known term."""
        known = set()
        for model in (Rubric, Criterion, TechSignal, StackConfig, Thresholds):
            known |= set(model.model_fields)
        # Derived properties, enum values, and CLI/file names that legitimately appear.
        known |= {
            "core_target", "llm_budget", "total_points", "deterministic_budget",
            "default.yaml", "guidance", "node_modules", "id_rsa", "credentials.json",
            "dbt_project.yml", "package.json", "pyproject.toml", "go.mod",
            "requirements.txt", "Cargo.toml", "docker-compose", "fix stuff",
            "final commit", "single_dump", "stack_proficiency", "testing_discipline",
            "code_readability", "commit_hygiene", "solution_complexity",
            "readme_quality", "internal_docs", "repo_organization",
            "profile_presentation", "showcased_projects", "starred_projects",
            "collaboration", "compliance", "recency", "team_fit",
            "secrets.y", "requirements", "best_of",
        }
        tokens = set(re.findall(r"`([a-z][a-z0-9_]*_[a-z0-9_]+)`", TEXT))
        unknown = {t for t in tokens if t not in known}
        assert not unknown, f"REFERENCE.md mentions unknown identifiers: {sorted(unknown)}"


class TestDocumentedDefaults:
    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            ("big_dump_file_count", "50"),
            ("single_dump_tree_share", "0.8"),
            ("single_dump_max_commits", "5"),
            ("burst_ratio_threshold", "0.9"),
            ("min_descriptive_subject_chars", "15"),
        ],
    )
    def test_threshold_defaults_match_the_model(self, field: str, expected: str) -> None:
        actual = Thresholds.model_fields[field].default
        assert str(actual) == expected, f"{field} default changed; update REFERENCE.md"
        assert f"`{expected}`" in TEXT

    @pytest.mark.parametrize(
        ("field", "expected"),
        [("breadth_target", "2.5"), ("max_other_credit", "0.9"),
         ("core_weight", "0.75"), ("breadth_weight", "0.25")],
    )
    def test_stack_defaults_match_the_model(self, field: str, expected: str) -> None:
        assert str(StackConfig.model_fields[field].default) == expected
        assert f"`{expected}`" in TEXT


class TestDocumentedBehaviour:
    def test_strength_threshold_is_stated_correctly(self) -> None:
        """The doc quotes 3 repositories and 100 000 bytes for a 'strong' signal."""
        from ghgrader.scoring import metrics

        source = Path(metrics.__file__).read_text(encoding="utf-8")
        assert "len(self.repos) >= 3" in source
        assert "100_000" in source
        assert "≥ 3 repositories" in TEXT
        assert "100 000 bytes" in TEXT

    def test_detection_order_matches_the_implementation(self) -> None:
        from ghgrader.scoring import metrics

        source = Path(metrics.__file__).read_text(encoding="utf-8")
        order = re.findall(r'return "(language|manifest|files|keyword)"', source)
        assert order == ["language", "manifest", "files", "keyword"]

    def test_worked_example_arithmetic_is_correct(self) -> None:
        """The example must actually compute to the number it claims."""
        core_share = 1.0 / 2.0
        breadth_share = (0.7 + 0.3) / 2.5
        awarded = 20 * (0.75 * core_share + 0.25 * breadth_share)

        assert awarded == pytest.approx(9.5)
        assert "= 9.5" in TEXT
        # And the stated breadth-only ceiling.
        assert pytest.approx(5.0) == 20 * 0.25

    def test_default_rubric_is_consistent_with_the_doc(self) -> None:
        rubric = default_rubric()
        assert rubric.total_points == sum(c.max_points for c in rubric.criteria)
        for tier_weight in rubric.stack.tier_weights.values():
            assert tier_weight > 0
