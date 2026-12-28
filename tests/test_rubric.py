"""Tests for rubric loading, validation, and customisation.

The rubric is data a non-Python user edits, so these tests cover both that a valid
edit takes effect and that an invalid one fails with a message that says what to fix.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ghgrader.rubric import (
    RubricError,
    Tier,
    default_rubric,
    default_rubric_text,
    load_rubric,
    parse_rubric,
)
from ghgrader.rubric.loader import packaged_rubric_dir
from ghgrader.scoring.metrics import detect_technologies
from ghgrader.scoring.service import grade
from tests.test_scoring import NOW, repository, snapshot


def edited_rubric(**changes) -> dict:
    """The default rubric as a mutable dict, for tests that tweak one thing."""
    raw = yaml.safe_load(default_rubric_text())
    raw.update(changes)
    return raw


def rubric_from(raw: dict):
    """Parse an edited copy of the packaged rubric.

    base_dir points at the package so `guidance_file` paths resolve exactly as they do
    for the shipped rubric.
    """
    return parse_rubric(yaml.safe_dump(raw), base_dir=packaged_rubric_dir())


class TestDefaultRubric:
    """Assertions about internal consistency, not about specific point values.

    The shipped rubric is meant to be re-weighted, so tests that hardcode its totals
    break every time someone tunes it -- which is the tool working, not failing.
    """

    def test_packaged_default_is_valid(self) -> None:
        rubric = default_rubric()

        assert rubric.criteria
        assert rubric.total_points == sum(c.max_points for c in rubric.criteria)

    def test_stage_budgets_account_for_every_point(self) -> None:
        rubric = default_rubric()

        assert rubric.deterministic_points + rubric.llm_points == rubric.total_points

    def test_every_judged_criterion_is_scoreable(self) -> None:
        for criterion in default_rubric().criteria:
            if criterion.llm_budget > 0:
                assert criterion.scope is not None
                assert criterion.guidance.strip()

    def test_every_hybrid_split_sums_to_its_total(self) -> None:
        for criterion in default_rubric().criteria:
            if criterion.method.value == "hybrid":
                assert (
                    criterion.deterministic_points + criterion.llm_points
                    == criterion.max_points
                )

    def test_total_is_derived_from_criteria_not_hard_coded(self) -> None:
        default = default_rubric()
        dropped = default.get("solution_complexity")

        raw = edited_rubric()
        raw["criteria"] = [c for c in raw["criteria"] if c["key"] != "solution_complexity"]

        assert rubric_from(raw).total_points == default.total_points - dropped.max_points


class TestCustomisation:
    def test_removing_a_core_technology_rescales_the_core_target(self) -> None:
        """Dropping a core technology must not make full marks unreachable.

        Deliberately generic: which technologies are core is a configuration choice
        the shipped rubric expects to be edited, so this asserts the mechanism rather
        than naming a technology that may not be there tomorrow.
        """
        default = default_rubric()
        victim = next(t for t in default.stack.technologies if t.tier is Tier.CORE)
        weight = default.stack.weight_for(Tier.CORE)

        raw = edited_rubric()
        raw["stack"]["technologies"] = [
            t for t in raw["stack"]["technologies"] if t["key"] != victim.key
        ]
        trimmed = rubric_from(raw)

        assert trimmed.stack.core_target == pytest.approx(default.stack.core_target - weight)
        assert not any(t.key == victim.key for t in trimmed.stack.technologies)

    def test_removing_an_unevidenced_core_technology_raises_a_candidate_score(self) -> None:
        """A candidate scores higher once a core technology they cannot evidence is gone."""
        repos = [
            repository(name="py", primary="Python", languages={"Python": 200_000}),
            repository(name="js", primary="JavaScript", languages={"JavaScript": 200_000}),
        ]
        candidate = snapshot(repos)
        default = default_rubric()

        # Drop a core technology this candidate demonstrably does not have.
        detected = set(detect_technologies(candidate, default))
        victim = next(
            t for t in default.stack.technologies if t.tier is Tier.CORE and t.key not in detected
        )

        raw = edited_rubric()
        raw["stack"]["technologies"] = [
            t for t in raw["stack"]["technologies"] if t["key"] != victim.key
        ]

        before = grade(candidate, default, now=NOW)
        after = grade(candidate, rubric_from(raw), now=NOW)

        def stack_score(report):
            return next(s.awarded for s in report.scores if s.key == "stack_proficiency")

        assert stack_score(after) > stack_score(before)

    def test_moving_a_technology_to_adjacent_changes_its_weight(self) -> None:
        default = default_rubric()
        victim = next(t for t in default.stack.technologies if t.tier is Tier.CORE)

        raw = edited_rubric()
        for tech in raw["stack"]["technologies"]:
            if tech["key"] == victim.key:
                tech["tier"] = "adjacent"
        moved = rubric_from(raw)

        assert moved.stack.core_target == pytest.approx(
            default.stack.core_target - default.stack.weight_for(Tier.CORE)
        )

    def test_changing_a_point_value_flows_through_to_scoring(self) -> None:
        default = default_rubric()
        before = default.get("collaboration").max_points

        raw = edited_rubric()
        for criterion in raw["criteria"]:
            if criterion["key"] == "collaboration":
                criterion["max_points"] = 20
        rubric = rubric_from(raw)

        report = grade(snapshot(), rubric, now=NOW)
        collaboration = next(s for s in report.scores if s.key == "collaboration")

        assert collaboration.max_points == 20
        assert collaboration.available == 20
        assert rubric.total_points == default.total_points - before + 20

    def test_deleting_a_criterion_removes_it_from_the_report(self) -> None:
        default = default_rubric()
        dropped = default.get("collaboration").max_points

        raw = edited_rubric()
        raw["criteria"] = [c for c in raw["criteria"] if c["key"] != "collaboration"]

        report = grade(snapshot(), rubric_from(raw), now=NOW)

        assert not any(s.key == "collaboration" for s in report.scores)
        assert report.total_points == default.total_points - dropped

    def test_thresholds_are_configurable(self) -> None:
        raw = edited_rubric()
        raw["thresholds"]["big_dump_file_count"] = 2
        rubric = rubric_from(raw)

        assert rubric.thresholds.big_dump_file_count == 2

    def test_adding_a_technology_makes_it_detectable(self) -> None:
        raw = edited_rubric()
        raw["stack"]["technologies"].append(
            {"key": "zig", "label": "Zig", "tier": "other", "languages": ["zig"]}
        )
        rubric = rubric_from(raw)

        assert any(t.key == "zig" for t in rubric.stack.technologies)


class TestValidation:
    def test_hybrid_split_must_sum_to_max_points(self) -> None:
        raw = edited_rubric()
        for criterion in raw["criteria"]:
            if criterion["key"] == "commit_hygiene":
                criterion["deterministic_points"] = 5  # llm_points is still 13

        with pytest.raises(RubricError, match="must equal max_points"):
            rubric_from(raw)

    def test_duplicate_criterion_keys_are_rejected(self) -> None:
        raw = edited_rubric()
        raw["criteria"].append(dict(raw["criteria"][0]))

        with pytest.raises(RubricError, match="duplicate criterion keys"):
            rubric_from(raw)

    def test_duplicate_technology_keys_are_rejected(self) -> None:
        raw = edited_rubric()
        raw["stack"]["technologies"].append(dict(raw["stack"]["technologies"][0]))

        with pytest.raises(RubricError, match="duplicate technology"):
            rubric_from(raw)

    def test_unknown_field_is_rejected_so_typos_fail_loudly(self) -> None:
        raw = edited_rubric()
        raw["criteria"][0]["max_pointz"] = 10

        with pytest.raises(RubricError, match="max_pointz"):
            rubric_from(raw)

    def test_technology_with_no_detection_rule_is_rejected(self) -> None:
        raw = edited_rubric()
        raw["stack"]["technologies"].append({"key": "ghost", "label": "Ghost", "tier": "core"})

        with pytest.raises(RubricError, match="never be detected"):
            rubric_from(raw)

    def test_stack_weights_must_sum_to_one(self) -> None:
        raw = edited_rubric()
        raw["stack"]["core_weight"] = 0.9
        raw["stack"]["breadth_weight"] = 0.5

        with pytest.raises(RubricError, match="must equal 1.0"):
            rubric_from(raw)

    def test_non_hybrid_criterion_cannot_declare_a_split(self) -> None:
        raw = edited_rubric()
        for criterion in raw["criteria"]:
            if criterion["key"] == "collaboration":
                criterion["llm_points"] = 3

        with pytest.raises(RubricError, match="only hybrid criteria"):
            rubric_from(raw)

    def test_invalid_yaml_reports_the_source(self) -> None:
        with pytest.raises(RubricError, match="invalid YAML"):
            parse_rubric("criteria: [unclosed", source="my-rubric.yaml")

    def test_non_mapping_top_level_is_rejected(self) -> None:
        with pytest.raises(RubricError, match="mapping"):
            parse_rubric("- just\n- a list\n")

    def test_error_message_names_the_offending_field(self) -> None:
        raw = edited_rubric()
        raw["criteria"][0]["max_points"] = -5

        with pytest.raises(RubricError) as exc:
            rubric_from(raw)
        assert "criteria.0.max_points" in str(exc.value)


class TestLoading:
    def test_loads_from_a_file_with_its_guidance(self, tmp_path: Path) -> None:
        """A rubric and its guidance travel together; paths resolve beside the YAML."""
        from ghgrader.rubric import default_guidance_files

        path = tmp_path / "custom.yaml"
        path.write_text(default_rubric_text(), encoding="utf-8")
        guidance = tmp_path / "guidance"
        guidance.mkdir()
        for name, text in default_guidance_files().items():
            (guidance / name).write_text(text, encoding="utf-8")

        loaded = load_rubric(path)
        assert loaded.total_points == default_rubric().total_points
        assert all(c.guidance.strip() for c in loaded.criteria if c.llm_budget > 0)

    def test_missing_guidance_file_names_the_criterion(self, tmp_path: Path) -> None:
        path = tmp_path / "custom.yaml"
        path.write_text(default_rubric_text(), encoding="utf-8")  # no guidance/ dir

        with pytest.raises(RubricError, match="guidance file"):
            load_rubric(path)

    def test_missing_file_is_a_clear_error(self, tmp_path: Path) -> None:
        with pytest.raises(RubricError, match="not found"):
            load_rubric(tmp_path / "nope.yaml")

    def test_none_path_falls_back_to_the_packaged_default(self) -> None:
        assert load_rubric(None).name == default_rubric().name


class TestShippedRubrics:
    """Every rubric shipped in the package must load and be internally coherent.

    These files are edited by hand, so a broken one should fail here rather than
    part-way through grading a candidate.
    """

    def _shipped(self):
        from ghgrader.rubric.loader import packaged_rubric_dir

        return sorted(packaged_rubric_dir().glob("*.yaml"))

    def test_at_least_the_default_is_shipped(self) -> None:
        assert any(p.name == "default.yaml" for p in self._shipped())

    def test_all_shipped_rubrics_load(self) -> None:
        for path in self._shipped():
            rubric = load_rubric(path)
            assert rubric.total_points == sum(c.max_points for c in rubric.criteria)

    def test_all_shipped_rubrics_can_award_full_marks_on_stack(self) -> None:
        """core_target must be reachable: a core entry nobody can evidence would
        make full marks impossible for every candidate."""
        for path in self._shipped():
            stack = load_rubric(path).stack
            if stack.technologies:
                assert stack.core_target > 0, f"{path.name} has no core technologies"

    def test_all_shipped_rubrics_have_judgeable_llm_criteria(self) -> None:
        for path in self._shipped():
            for criterion in load_rubric(path).criteria:
                if criterion.llm_budget > 0:
                    assert criterion.scope is not None, f"{path.name}:{criterion.key}"
                    assert criterion.guidance.strip(), f"{path.name}:{criterion.key}"

    def test_technology_detection_rules_are_usable(self) -> None:
        """Every technology must be detectable by at least one rule."""
        for path in self._shipped():
            for tech in load_rubric(path).stack.technologies:
                assert tech.languages or tech.packages or tech.files or tech.keywords, (
                    f"{path.name}:{tech.key} has no detection rule"
                )

    def test_directory_scoped_patterns_actually_match(self) -> None:
        """A pattern with a directory is matched against the full path."""
        from ghgrader.scoring.metrics import _file_matches

        assert _file_matches(".github/workflows/deploy.yml", ".github/workflows/*")
        assert not _file_matches("src/app.py", ".github/workflows/*")
        # A bare pattern still matches at any depth.
        assert _file_matches("services/api/Dockerfile", "Dockerfile")
