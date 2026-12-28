"""Unit tests for the pure parsers."""

from __future__ import annotations

from ghgrader.collect import parsing
from ghgrader.collect.parsing import FIELD_SEP, RECORD_SEP


def _record(
    sha: str = "a" * 40,
    parents: str = "b" * 40,
    subject: str = "add login endpoint",
    body: str = "",
    raw: str = "",
) -> str:
    fields = [
        sha,
        parents,
        "Ada Lovelace",
        "ada@example.com",
        "2026-03-01T10:00:00-07:00",
        "Ada Lovelace",
        "ada@example.com",
        "2026-03-01T10:05:00-07:00",
        subject,
        body,
    ]
    return RECORD_SEP + FIELD_SEP.join(fields) + FIELD_SEP + raw


class TestParseGitLog:
    def test_parses_identity_dates_and_files(self) -> None:
        raw = (
            "\n:100644 100644 1111111 2222222 M\tsrc/app.py\n"
            ":000000 100644 0000000 3333333 A\ttests/test_app.py\n"
        )
        commits = parsing.parse_git_log(_record(raw=raw))

        assert len(commits) == 1
        commit = commits[0]
        assert commit.sha == "a" * 40
        assert commit.author_email == "ada@example.com"
        assert commit.authored_at is not None
        assert commit.authored_at.year == 2026
        assert commit.subject == "add login endpoint"
        assert [f.path for f in commit.files] == ["src/app.py", "tests/test_app.py"]
        assert [f.status for f in commit.files] == ["M", "A"]
        assert commit.file_count == 2

    def test_detects_merge_and_initial_commits(self) -> None:
        merge = _record(parents=f"{'b' * 40} {'c' * 40}", subject="Merge pull request #4")
        initial = _record(sha="d" * 40, parents="", subject="initial commit")
        commits = parsing.parse_git_log(merge + initial)

        assert commits[0].is_merge is True
        assert commits[1].is_initial is True
        assert commits[1].is_merge is False

    def test_multiline_body_is_preserved(self) -> None:
        body = "Why: the old handler leaked connections.\n\nRefs: #12"
        commits = parsing.parse_git_log(_record(body=body))

        assert commits[0].body == body
        assert commits[0].message.startswith("add login endpoint")

    def test_skips_malformed_records_without_raising(self) -> None:
        commits = parsing.parse_git_log(_record() + RECORD_SEP + "garbage" + _record(sha="e" * 40))
        assert len(commits) == 2

    def test_empty_output_yields_no_commits(self) -> None:
        assert parsing.parse_git_log("") == []


class TestParseRawFileChanges:
    def test_ignores_non_raw_lines(self) -> None:
        block = "some stray text\n:100644 100644 111 222 M\tREADME.md\n"
        changes = parsing.parse_raw_file_changes(block)
        assert [c.path for c in changes] == ["README.md"]

    def test_rename_uses_destination_path(self) -> None:
        block = ":100644 100644 111 222 R100\told/name.py\tnew/name.py\n"
        changes = parsing.parse_raw_file_changes(block)
        assert changes[0].path == "new/name.py"
        assert changes[0].status == "R"

    def test_paths_with_spaces(self) -> None:
        block = ":100644 100644 111 222 A\tdocs/my design doc.md\n"
        assert parsing.parse_raw_file_changes(block)[0].path == "docs/my design doc.md"


class TestParseRefs:
    def test_branches_exclude_symbolic_head(self) -> None:
        output = (
            "origin|abc123|2026-08-15T10:56:57-07:00\n"
            "origin/HEAD|abc123|2026-08-15T10:56:57-07:00\n"
            "origin/main|abc123|2026-08-15T10:56:57-07:00\n"
            "origin/feature/login|def456|2026-07-01T09:00:00-07:00\n"
        )
        branches = parsing.parse_branch_refs(output)

        assert [b.name for b in branches] == ["main", "feature/login"]
        assert branches[0].tip_committed_at is not None

    def test_tags(self) -> None:
        tags = parsing.parse_tag_refs("v1.0.0|2026-05-16T09:50:06-07:00\nv1.1.0|\n")
        assert [t.name for t in tags] == ["v1.0.0", "v1.1.0"]
        assert tags[1].tagged_at is None


class TestFileSelection:
    def test_find_readme_prefers_root_markdown(self) -> None:
        paths = ["docs/README.md", "README.md", "src/app.py"]
        assert parsing.find_readme(paths) == "README.md"

    def test_find_readme_is_case_insensitive(self) -> None:
        assert parsing.find_readme(["readme.rst", "src/app.py"]) == "readme.rst"

    def test_find_readme_missing(self) -> None:
        assert parsing.find_readme(["src/app.py"]) is None

    def test_find_manifests_skips_vendored_and_sorts_root_first(self) -> None:
        paths = [
            "node_modules/left-pad/package.json",
            "services/api/pyproject.toml",
            "package.json",
            "src/app.py",
        ]
        assert parsing.find_manifests(paths) == ["package.json", "services/api/pyproject.toml"]

    def test_is_vendored_path(self) -> None:
        assert parsing.is_vendored_path("node_modules/x/index.js") is True
        assert parsing.is_vendored_path(".venv/lib/site-packages/y.py") is True
        assert parsing.is_vendored_path("src/app.py") is False

    def test_find_doc_files(self) -> None:
        paths = ["README.md", "docs/architecture.md", "node_modules/pkg/README.md", "src/app.py"]
        assert parsing.find_doc_files(paths) == ["README.md", "docs/architecture.md"]
