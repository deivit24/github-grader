"""CLI wiring tests. No network: these only exercise argument parsing."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from ghgrader.cli import app

runner = CliRunner()


class TestCommandStructure:
    def test_collect_is_a_subcommand(self) -> None:
        """Typer collapses a single-command app unless a callback is registered.

        Without the callback, `ghgrader collect <user>` parses `collect` as the
        username and rejects the real one as an extra argument.
        """
        result = runner.invoke(app, ["--help"])

        assert result.exit_code == 0
        assert "collect" in result.stdout

    def test_collect_help_declares_username_argument(self) -> None:
        result = runner.invoke(app, ["collect", "--help"])

        assert result.exit_code == 0
        assert "username" in result.stdout.lower()

    def test_missing_username_is_a_usage_error(self) -> None:
        result = runner.invoke(app, ["collect"])
        assert result.exit_code != 0

    def test_missing_token_exits_with_config_error(self, monkeypatch, tmp_path) -> None:
        """A missing token should be a clean message, not a traceback."""
        monkeypatch.delenv("GHGRADER_GITHUB_TOKEN", raising=False)
        # Settings reads .env from the working directory; point it somewhere empty.
        monkeypatch.chdir(tmp_path)

        result = runner.invoke(app, ["collect", "someone"])

        assert result.exit_code == 2
        assert "Configuration error" in result.stdout


class TestOutputNaming:
    """Grading one candidate against two role rubrics must produce two files.

    Before the rubric was part of the default filename, the second run silently
    overwrote the first and only the last rubric's report survived.
    """

    def test_slug_is_filename_safe(self) -> None:
        from ghgrader.cli import _slug

        assert _slug("Full-Stack AI Engineer") == "full-stack-ai-engineer"
        assert _slug("Frontend Engineer") == "frontend-engineer"
        assert _slug("C# / .NET  Rubric!") == "c-net-rubric"

    def test_slug_never_returns_an_empty_name(self) -> None:
        from ghgrader.cli import _slug

        assert _slug("") == "rubric"
        assert _slug("!!!") == "rubric"

    def test_different_rubric_names_produce_different_slugs(self) -> None:
        from ghgrader.cli import _slug
        from ghgrader.rubric import load_rubric
        from ghgrader.rubric.loader import packaged_rubric_dir

        slugs = [_slug(load_rubric(p).name) for p in packaged_rubric_dir().glob("*.yaml")]
        assert len(slugs) == len(set(slugs)), (
            f"shipped rubrics share a filename slug: {slugs}. Reports would overwrite "
            "one another."
        )


class TestRubricConsistency:
    """`score` and `report` are separate commands with separate --rubric flags.

    Scoring against one rubric and then reporting without repeating the flag
    silently produced a report for a different rubric. `score --report` exists so
    one invocation cannot mix them.
    """

    def test_score_accepts_a_report_flag(self) -> None:
        result = runner.invoke(app, ["score", "--help"])

        assert result.exit_code == 0
        assert "--report" in result.stdout

    def test_report_and_score_both_expose_rubric(self) -> None:
        """Both must accept --rubric, since either can be run standalone."""
        for command in ("score", "report"):
            result = runner.invoke(app, [command, "--help"])
            assert "--rubric" in result.stdout, command

    def test_write_report_rejects_an_unknown_format(self) -> None:
        import typer

        from ghgrader.cli import _write_report
        from ghgrader.rubric import default_rubric

        with pytest.raises(typer.Exit):
            _write_report(None, None, None, default_rubric(), "pdf", None)
