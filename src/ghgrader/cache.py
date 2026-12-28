"""Disk cache for snapshots and repository clones.

Collection is the slow, rate-limited stage; scoring is fast and will be re-run often
as the rubric weights are tuned. Keeping the two separated behind this cache means
re-grading never re-downloads.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

from ghgrader.judge.models import JudgeResult
from ghgrader.models import SNAPSHOT_VERSION, CandidateSnapshot

logger = logging.getLogger(__name__)


class SnapshotStore(Protocol):
    """Persistence for collected snapshots. Faked in tests with an in-memory dict."""

    def load(self, username: str) -> CandidateSnapshot | None: ...
    def save(self, snapshot: CandidateSnapshot) -> Path: ...
    def repo_dir(self, username: str, repo_name: str) -> Path: ...


class FileSnapshotStore:
    """Stores snapshots as JSON under `<cache_dir>/<username>/`."""

    def __init__(self, cache_dir: Path) -> None:
        self._root = cache_dir

    def user_dir(self, username: str) -> Path:
        return self._root / username.lower()

    def snapshot_path(self, username: str) -> Path:
        return self.user_dir(username) / "snapshot.json"

    def repo_dir(self, username: str, repo_name: str) -> Path:
        # Repo names may contain "/" only in name_with_owner form; callers pass the
        # bare name, but normalise defensively so a clone can never escape the cache.
        safe = repo_name.replace("/", "__")
        return self.user_dir(username) / "repos" / safe

    def load(self, username: str) -> CandidateSnapshot | None:
        path = self.snapshot_path(username)
        if not path.is_file():
            return None
        try:
            snapshot = CandidateSnapshot.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("ignoring unreadable snapshot at %s: %s", path, exc)
            return None

        if snapshot.snapshot_version != SNAPSHOT_VERSION:
            logger.info(
                "ignoring snapshot v%s (current is v%s); re-collect to refresh",
                snapshot.snapshot_version,
                SNAPSHOT_VERSION,
            )
            return None
        return snapshot

    def verdict_path(self, username: str, key: str | None = None) -> Path:
        """Where verdicts for a given question set live.

        Keyed by what was asked of the model, so several role rubrics can be graded
        against one candidate without each overwriting the last.
        """
        name = f"verdicts-{key}.json" if key else "verdicts.json"
        return self.user_dir(username) / name

    def load_verdicts(self, username: str, key: str | None = None) -> JudgeResult | None:
        """Load cached LLM verdicts, so re-scoring never re-spends on the model."""
        path = self.verdict_path(username, key)
        if not path.is_file():
            # Fall back to the unkeyed file written before verdicts were keyed.
            legacy = self.verdict_path(username)
            if key is None or not legacy.is_file():
                return None
            path = legacy
        try:
            return JudgeResult.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("ignoring unreadable verdicts at %s: %s", path, exc)
            return None

    def save_verdicts(self, username: str, result: JudgeResult, key: str | None = None) -> Path:
        path = self.verdict_path(username, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)
        return path

    def save(self, snapshot: CandidateSnapshot) -> Path:
        path = self.snapshot_path(snapshot.username)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write via a temp file so an interrupted run cannot leave a corrupt snapshot.
        temp = path.with_suffix(".json.tmp")
        temp.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)
        return path
