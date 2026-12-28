"""Local git I/O: clone a repository and read its history.

This is the only module that shells out to git. All output parsing lives in
`parsing.py`, so the logic here is limited to running commands and handling failure.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Protocol

from ghgrader.collect import parsing
from ghgrader.config import CloneMode
from ghgrader.models import GitHistory, TextFile

logger = logging.getLogger(__name__)

#: Written inside .git once a clone *and* its checkout have both fully succeeded.
#: Its absence marks a clone left incomplete by an earlier run, which is re-cloned
#: rather than silently reused in a broken state.
_COMPLETE_MARKER = "ghgrader-complete"


class GitError(RuntimeError):
    """A git command failed. Carries the stderr tail for the collection warning."""


class RepoReader(Protocol):
    """Reads a repository's history. Implemented by GitRepoReader; faked in tests."""

    async def read(self, clone_url: str, dest: Path, default_branch: str) -> GitHistory: ...

    def read_text_file(
        self, repo_dir: Path, relative_path: str, max_chars: int
    ) -> TextFile | None: ...


class GitRepoReader:
    """Clones repositories and extracts commit history via git plumbing."""

    def __init__(
        self,
        *,
        clone_mode: CloneMode = CloneMode.PARTIAL,
        max_commits: int = 1500,
        timeout_seconds: int = 300,
        git_executable: str = "git",
    ) -> None:
        self._clone_mode = clone_mode
        self._max_commits = max_commits
        self._timeout = timeout_seconds
        self._git = git_executable

    async def read(self, clone_url: str, dest: Path, default_branch: str) -> GitHistory:
        """Clone into `dest` (reusing an existing clone) and return its history."""
        history = GitHistory(clone_mode=self._clone_mode.value, default_branch=default_branch)
        try:
            history.working_tree_complete = await self._ensure_clone(clone_url, dest)
        except GitError as exc:
            history.skip_reason = str(exc)
            return history

        history.cloned = True
        try:
            await self._populate(history, dest)
        except GitError as exc:
            # A partial read still carries value; record why it is incomplete.
            history.skip_reason = f"history read incomplete: {exc}"
        return history

    # -- clone ---------------------------------------------------------------

    async def _ensure_clone(self, clone_url: str, dest: Path) -> bool:
        """Ensure `dest` holds a clone. Returns whether the working tree is complete.

        A clone can succeed while its checkout fails — LFS objects that cannot be
        fetched, filename case collisions on macOS, paths illegal for the filesystem.
        Git exits non-zero in that case, but the object store is fully populated and
        the entire commit history is readable, which is where most of the rubric's
        points come from. So a failed checkout degrades the repository rather than
        discarding it.
        """
        marker = dest / ".git" / _COMPLETE_MARKER
        if (dest / ".git").is_dir() and marker.exists():
            logger.debug("reusing existing clone at %s", dest)
            return True

        # Either no clone, or one left incomplete by an earlier run: start clean.
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)

        args = ["clone", "--quiet"]
        if self._clone_mode is CloneMode.PARTIAL:
            # Trees and the full commit graph arrive; blobs only for the HEAD checkout.
            args.append("--filter=blob:none")
        args += [clone_url, str(dest)]

        try:
            await self._run(args, cwd=None)
        except GitError:
            if not (dest / ".git").is_dir():
                raise
            logger.warning("checkout failed for %s; continuing with history only", clone_url)
            return False

        marker.write_text("")
        return True

    # -- history -------------------------------------------------------------

    async def _populate(self, history: GitHistory, repo_dir: Path) -> None:
        log_output, count_output, branch_output, tag_output, files_output = await asyncio.gather(
            self._run(
                [
                    "-c",
                    "core.quotePath=false",
                    "log",
                    "--all",
                    "--raw",
                    "--no-renames",
                    "--no-abbrev",
                    "--date-order",
                    f"--max-count={self._max_commits}",
                    f"--format={parsing.GIT_LOG_FORMAT}",
                ],
                cwd=repo_dir,
                # Fail loudly rather than silently downloading blobs from the remote:
                # a partial clone must stay partial while reading tree-level history.
                no_lazy_fetch=True,
            ),
            self._run(["rev-list", "--all", "--count"], cwd=repo_dir),
            self._run(
                [
                    "for-each-ref",
                    "--format=%(refname:short)|%(objectname)|%(committerdate:iso-strict)",
                    "refs/remotes/origin",
                ],
                cwd=repo_dir,
            ),
            self._run(
                [
                    "for-each-ref",
                    "--format=%(refname:short)|%(creatordate:iso-strict)",
                    "refs/tags",
                ],
                cwd=repo_dir,
            ),
            # ls-tree reads HEAD from the object store, so the file list is correct
            # even when the working tree was never checked out.
            self._run(["ls-tree", "-r", "--name-only", "HEAD"], cwd=repo_dir),
        )

        history.commits = parsing.parse_git_log(log_output)
        history.total_commit_count = _safe_int(count_output, default=len(history.commits))
        history.commits_truncated = history.total_commit_count > len(history.commits)
        history.branches = parsing.parse_branch_refs(branch_output)
        history.tags = parsing.parse_tag_refs(tag_output)
        history.tracked_paths = [line for line in files_output.splitlines() if line.strip()]

    # -- file contents -------------------------------------------------------

    def read_text_file(self, repo_dir: Path, relative_path: str, max_chars: int) -> TextFile | None:
        """Read a file at HEAD, or None if it cannot be read.

        Prefers the working tree, where the whole checkout was fetched in one batch.
        Falls back to `git show` only when the file is absent, which happens when the
        checkout failed; that path costs a network round trip per file on a partial
        clone, so it must stay the exception rather than the rule.
        """
        path = repo_dir / relative_path
        content: str | None = None
        size = 0

        try:
            if path.is_file():
                size = path.stat().st_size
                content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.debug("could not read %s: %s", path, exc)

        if content is None:
            content = self._show_file(repo_dir, relative_path)
            if content is None:
                return None
            size = len(content.encode("utf-8"))

        return TextFile(
            path=relative_path,
            content=content[:max_chars],
            truncated=len(content) > max_chars,
            size_bytes=size,
        )

    def _show_file(self, repo_dir: Path, relative_path: str) -> str | None:
        """Read a blob straight from the object store via `git show HEAD:<path>`."""
        try:
            result = subprocess.run(
                [self._git, "show", f"HEAD:{relative_path}"],
                cwd=repo_dir,
                capture_output=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("git show failed for %s: %s", relative_path, exc)
            return None

        if result.returncode != 0:
            return None
        return result.stdout.decode("utf-8", errors="replace")

    # -- subprocess ----------------------------------------------------------

    async def _run(self, args: list[str], cwd: Path | None, *, no_lazy_fetch: bool = False) -> str:
        # Never run the LFS smudge filter. LFS payloads are binary assets that carry no
        # grading signal, and fetching them is slow and fails outright when a repo has
        # exhausted its LFS budget -- which takes the whole checkout down with it.
        env = {**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"}
        if no_lazy_fetch:
            env["GIT_NO_LAZY_FETCH"] = "1"

        process = await asyncio.create_subprocess_exec(
            self._git,
            *args,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=self._timeout)
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise GitError(f"git {args[0]} timed out after {self._timeout}s") from exc

        if process.returncode != 0:
            detail = _extract_error(stderr.decode("utf-8", errors="replace"), process.returncode)
            raise GitError(f"git {args[0]} failed: {detail}")

        return stdout.decode("utf-8", errors="replace")


def _extract_error(stderr: str, returncode: int) -> str:
    """Pull the meaningful line out of git's stderr.

    Git often ends with remediation advice ("and retry with 'git restore ...'"), so
    taking the last line yields a fragment that hides the real cause. The `fatal:` or
    `error:` line is the one worth reporting.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return f"exit code {returncode}"

    for prefix in ("fatal:", "error:"):
        for line in lines:
            if line.lower().startswith(prefix):
                return line
    return lines[-1]


def _safe_int(value: str, *, default: int) -> int:
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return default
