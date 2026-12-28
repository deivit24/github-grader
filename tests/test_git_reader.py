"""Integration tests for GitRepoReader against a real local repository.

These run actual git commands, which is the point: the log format string and the
parser have to agree, and only real git output proves that.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ghgrader.collect.git_reader import GitError, GitRepoReader
from ghgrader.config import CloneMode


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "GIT_AUTHOR_NAME": "Ada Lovelace",
            "GIT_AUTHOR_EMAIL": "ada@example.com",
            "GIT_COMMITTER_NAME": "Ada Lovelace",
            "GIT_COMMITTER_EMAIL": "ada@example.com",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        },
    )


@pytest.fixture
def source_repo(tmp_path: Path) -> Path:
    """A small repo with a multi-file initial commit, a feature branch, and a tag."""
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "--quiet", "--initial-branch=main")

    (repo / "README.md").write_text("# Demo\n\nA demo project.\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def main() -> None:\n    print('hi')\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "initial commit: project scaffold")

    (repo / "src" / "auth.py").write_text("def login() -> bool:\n    return True\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "add login endpoint", "-m", "Why: needed for the API.")
    _git(repo, "tag", "v0.1.0")

    _git(repo, "checkout", "--quiet", "-b", "feature/logout")
    (repo / "src" / "logout.py").write_text("def logout() -> None:\n    pass\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "add logout handler")
    _git(repo, "checkout", "--quiet", "main")

    return repo


class TestGitRepoReader:
    async def test_reads_history_from_a_real_clone(self, source_repo: Path, tmp_path: Path) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        history = await reader.read(str(source_repo), tmp_path / "clone", "main")

        assert history.cloned is True
        assert history.skip_reason is None
        # All three commits, including the one only reachable from the feature branch.
        assert history.total_commit_count == 3
        subjects = {c.subject for c in history.commits}
        assert subjects == {
            "initial commit: project scaffold",
            "add login endpoint",
            "add logout handler",
        }

    async def test_parses_files_bodies_and_parents(self, source_repo: Path, tmp_path: Path) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        history = await reader.read(str(source_repo), tmp_path / "clone", "main")
        by_subject = {c.subject: c for c in history.commits}

        scaffold = by_subject["initial commit: project scaffold"]
        assert scaffold.is_initial is True
        assert scaffold.file_count == 3
        assert "src/app.py" in {f.path for f in scaffold.files}

        login = by_subject["add login endpoint"]
        assert login.body == "Why: needed for the API."
        assert login.author_email == "ada@example.com"
        assert login.files[0].path == "src/auth.py"
        assert login.files[0].status == "A"

    async def test_collects_branches_tags_and_tracked_paths(
        self, source_repo: Path, tmp_path: Path
    ) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        history = await reader.read(str(source_repo), tmp_path / "clone", "main")

        assert {b.name for b in history.branches} == {"main", "feature/logout"}
        assert [t.name for t in history.tags] == ["v0.1.0"]
        assert "src/app.py" in history.tracked_paths
        assert "README.md" in history.tracked_paths

    async def test_max_commits_marks_truncation(self, source_repo: Path, tmp_path: Path) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=1)
        history = await reader.read(str(source_repo), tmp_path / "clone", "main")

        assert len(history.commits) == 1
        assert history.total_commit_count == 3
        assert history.commits_truncated is True

    async def test_reads_text_file_from_checkout(self, source_repo: Path, tmp_path: Path) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        clone_dir = tmp_path / "clone"
        await reader.read(str(source_repo), clone_dir, "main")

        readme = reader.read_text_file(clone_dir, "README.md", max_chars=1000)
        assert readme is not None
        assert readme.content.startswith("# Demo")
        assert readme.truncated is False

        truncated = reader.read_text_file(clone_dir, "README.md", max_chars=6)
        assert truncated is not None
        assert truncated.truncated is True
        assert truncated.content == "# Demo"

        assert reader.read_text_file(clone_dir, "nope.txt", max_chars=10) is None

    async def test_failed_clone_is_reported_not_raised(self, tmp_path: Path) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=10)
        history = await reader.read(str(tmp_path / "does-not-exist"), tmp_path / "clone", "main")

        assert history.cloned is False
        assert history.skip_reason is not None

    async def test_run_raises_git_error_on_bad_command(self, tmp_path: Path) -> None:
        reader = GitRepoReader()
        with pytest.raises(GitError):
            await reader._run(["rev-list", "--all", "--count"], cwd=tmp_path)

    async def test_incomplete_clone_is_recloned_not_reused(
        self, source_repo: Path, tmp_path: Path
    ) -> None:
        """A clone left without the completion marker must not be trusted."""
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        clone_dir = tmp_path / "clone"
        await reader.read(str(source_repo), clone_dir, "main")

        marker = clone_dir / ".git" / "ghgrader-complete"
        assert marker.exists()

        # Simulate an earlier run that died mid-checkout, then re-read.
        marker.unlink()
        (clone_dir / "src" / "app.py").unlink()
        history = await reader.read(str(source_repo), clone_dir, "main")

        assert history.cloned is True
        assert (clone_dir / "src" / "app.py").exists()
        assert marker.exists()


class TestCheckoutResilience:
    """A failed checkout must degrade the repository, never discard it.

    Observed in the wild: a repo using Git LFS whose account exceeded its LFS budget.
    The clone succeeded with all four commits present, but the smudge filter failed
    the checkout and git exited 128 -- previously losing the entire repository.
    """

    async def test_reads_file_from_object_store_without_a_working_tree(
        self, source_repo: Path, tmp_path: Path
    ) -> None:
        """read_text_file falls back to `git show` when the working tree lacks a file."""
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        clone_dir = tmp_path / "clone"
        await reader.read(str(source_repo), clone_dir, "main")

        # Removing the file mimics a checkout that never wrote it.
        (clone_dir / "README.md").unlink()

        readme = reader.read_text_file(clone_dir, "README.md", max_chars=1000)
        assert readme is not None
        assert readme.content.startswith("# Demo")
        assert readme.size_bytes > 0

    async def test_tracked_paths_come_from_head_not_the_working_tree(
        self, source_repo: Path, tmp_path: Path
    ) -> None:
        reader = GitRepoReader(clone_mode=CloneMode.FULL, max_commits=100)
        clone_dir = tmp_path / "clone"
        await reader.read(str(source_repo), clone_dir, "main")

        (clone_dir / "src" / "app.py").unlink()
        history = await reader.read(str(source_repo), clone_dir, "main")

        # ls-tree reads HEAD, so the deleted working-tree file is still listed.
        assert "src/app.py" in history.tracked_paths


class TestErrorExtraction:
    def test_prefers_the_fatal_line_over_trailing_advice(self) -> None:
        """Git's remediation advice comes last and hides the real cause."""
        from ghgrader.collect.git_reader import _extract_error

        stderr = (
            "Downloading airbnb/seeds/seed_full_moon_dates.csv (3.0 KB)\n"
            "error: external filter 'git-lfs filter-process' failed\n"
            "fatal: seed_full_moon_dates.csv: smudge filter lfs failed\n"
            "warning: Clone succeeded, but checkout failed.\n"
            "You can inspect what was checked out with 'git status'\n"
            "and retry with 'git restore --source=HEAD :/'\n"
        )
        assert _extract_error(stderr, 128) == (
            "fatal: seed_full_moon_dates.csv: smudge filter lfs failed"
        )

    def test_falls_back_to_last_line_then_exit_code(self) -> None:
        from ghgrader.collect.git_reader import _extract_error

        assert _extract_error("something odd happened\n", 1) == "something odd happened"
        assert _extract_error("   \n\n", 3) == "exit code 3"
