"""Pure fact extraction from a snapshot.

Computes *what is true* about a candidate; deciding what it is worth belongs to the
scorers. Keeping the two apart means thresholds can be retuned without touching the
measurement code, and every metric can be unit-tested against known input.
"""

from __future__ import annotations

import fnmatch
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ghgrader.collect.parsing import is_vendored_path
from ghgrader.models import CandidateSnapshot, CommitRecord, Repository
from ghgrader.rubric import Rubric, TechSignal, Thresholds, Tier

_PUNCT = re.compile(r"[^\w\s]")
_CONVENTIONAL = re.compile(
    r"^(feat|fix|chore|docs|refactor|test|perf|build|ci|style|revert)(\([^)]*\))?!?:",
    re.IGNORECASE,
)


def _normalise_subject(subject: str) -> str:
    return _PUNCT.sub("", subject.strip().lower()).strip()


# ---------------------------------------------------------------------------
# Repository history
# ---------------------------------------------------------------------------


@dataclass
class RepoHistoryMetrics:
    """Measured properties of one repository's commit history."""

    name: str
    commit_count: int = 0
    total_commit_count: int = 0
    tracked_file_count: int = 0
    branch_count: int = 0
    tag_count: int = 0

    # cadence
    active_days: int = 0
    active_months: int = 0
    span_days: int = 0
    burst_ratio: float = 0.0

    # granularity
    median_files_per_commit: float = 0.0
    mean_files_per_commit: float = 0.0
    max_files_in_commit: int = 0
    big_dump_commits: list[tuple[str, str, int]] = field(default_factory=list)
    initial_commit_files: int = 0
    is_single_dump: bool = False

    # messages
    generic_message_ratio: float = 0.0
    short_message_ratio: float = 0.0
    duplicate_message_ratio: float = 0.0
    conventional_ratio: float = 0.0
    body_ratio: float = 0.0
    merge_count: int = 0

    @property
    def has_history(self) -> bool:
        return self.commit_count > 0


def repo_history_metrics(repo: Repository, thresholds: Thresholds) -> RepoHistoryMetrics:
    """Measure one repository's commit history."""
    history = repo.history
    metrics = RepoHistoryMetrics(
        name=repo.metadata.name,
        total_commit_count=history.total_commit_count,
        tracked_file_count=len(history.tracked_paths),
        branch_count=len(history.branches),
        tag_count=len(history.tags),
    )

    # Merges carry no authored content and would distort granularity statistics.
    commits = [c for c in history.commits if not c.is_merge]
    metrics.merge_count = len(history.commits) - len(commits)
    metrics.commit_count = len(commits)
    if not commits:
        return metrics

    _measure_cadence(metrics, commits)
    _measure_granularity(metrics, commits, thresholds)
    _measure_messages(metrics, commits, thresholds)
    return metrics


def _measure_cadence(metrics: RepoHistoryMetrics, commits: list[CommitRecord]) -> None:
    dates = sorted(c.authored_at for c in commits if c.authored_at)
    if not dates:
        return

    metrics.active_days = len({d.date() for d in dates})
    metrics.active_months = len({(d.year, d.month) for d in dates})
    metrics.span_days = (dates[-1] - dates[0]).days
    metrics.burst_ratio = _max_window_share(dates, timedelta(hours=24))


def _max_window_share(dates: list[datetime], window: timedelta) -> float:
    """Largest share of commits falling inside any window of the given width."""
    if len(dates) < 2:
        return 1.0

    best = 0
    start = 0
    for end in range(len(dates)):
        while dates[end] - dates[start] > window:
            start += 1
        best = max(best, end - start + 1)
    return best / len(dates)


def _measure_granularity(
    metrics: RepoHistoryMetrics, commits: list[CommitRecord], thresholds: Thresholds
) -> None:
    counts = [c.file_count for c in commits]
    metrics.median_files_per_commit = statistics.median(counts)
    metrics.mean_files_per_commit = statistics.fmean(counts)
    metrics.max_files_in_commit = max(counts)

    initial = [c for c in commits if c.is_initial]
    if initial:
        metrics.initial_commit_files = max(c.file_count for c in initial)

    # An initial commit is expected to be large; later ones are not.
    metrics.big_dump_commits = [
        (c.sha[:8], c.subject[:60], c.file_count)
        for c in commits
        if not c.is_initial and c.file_count > thresholds.big_dump_file_count
    ]

    # Code uploaded wholesale rather than developed: nearly the whole tree lands in
    # the first commit and little follows it.
    tree = metrics.tracked_file_count
    metrics.is_single_dump = bool(
        tree
        and metrics.initial_commit_files >= tree * thresholds.single_dump_tree_share
        and metrics.total_commit_count <= thresholds.single_dump_max_commits
    )


def _measure_messages(
    metrics: RepoHistoryMetrics, commits: list[CommitRecord], thresholds: Thresholds
) -> None:
    total = len(commits)
    subjects = [c.subject for c in commits]
    normalised = [_normalise_subject(s) for s in subjects]

    metrics.generic_message_ratio = (
        sum(1 for s in normalised if s in thresholds.generic_messages) / total
    )
    metrics.short_message_ratio = (
        sum(1 for s in subjects if len(s.strip()) < thresholds.min_descriptive_subject_chars)
        / total
    )
    metrics.conventional_ratio = sum(1 for s in subjects if _CONVENTIONAL.match(s)) / total
    metrics.body_ratio = sum(1 for c in commits if c.body.strip()) / total

    repeats = Counter(n for n in normalised if n)
    duplicated = sum(count for count in repeats.values() if count > 1)
    metrics.duplicate_message_ratio = duplicated / total


# ---------------------------------------------------------------------------
# Compliance
# ---------------------------------------------------------------------------


@dataclass
class RepoComplianceMetrics:
    name: str
    has_gitignore: bool = False
    has_license: bool = False
    has_tags_or_releases: bool = False
    secret_files: list[str] = field(default_factory=list)
    secret_files_in_history: list[str] = field(default_factory=list)


def repo_compliance_metrics(repo: Repository, thresholds: Thresholds) -> RepoComplianceMetrics:
    """Check compliance artefacts at HEAD, and secret-like files across all history."""
    paths = repo.history.tracked_paths
    lowered = [p.lower() for p in paths]

    metrics = RepoComplianceMetrics(
        name=repo.metadata.name,
        has_gitignore=any(p == ".gitignore" or p.endswith("/.gitignore") for p in lowered),
        has_license=any(
            _basename(p).startswith(("license", "licence", "copying")) for p in lowered
        ),
        has_tags_or_releases=bool(repo.history.tags) or repo.metadata.release_count > 0,
    )

    metrics.secret_files = sorted({p for p in paths if _looks_like_secret(p, thresholds)})

    # A secret deleted later is still in the history and still leaked.
    historical = {
        change.path
        for commit in repo.history.commits
        for change in commit.files
        if _looks_like_secret(change.path, thresholds)
    }
    metrics.secret_files_in_history = sorted(historical - set(metrics.secret_files))
    return metrics


def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _looks_like_secret(path: str, thresholds: Thresholds) -> bool:
    """True if a tracked path matches a secret-bearing filename pattern.

    Template files (.env.example and friends) are explicitly exempt: publishing them
    is good practice, and flagging them would bury the real findings in noise.
    """
    name = _basename(path).lower()
    if name.endswith(thresholds.secret_file_exempt_suffixes):
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in thresholds.secret_file_patterns)


# ---------------------------------------------------------------------------
# Technology detection
# ---------------------------------------------------------------------------


@dataclass
class TechEvidence:
    """Where a technology was demonstrated, and how strongly."""

    key: str
    label: str
    tier: Tier
    repos: set[str] = field(default_factory=set)
    primary_language_repos: set[str] = field(default_factory=set)
    language_bytes: int = 0
    sources: set[str] = field(default_factory=set)

    @property
    def is_strong(self) -> bool:
        """Demonstrated as real working knowledge rather than incidental presence."""
        return bool(
            self.primary_language_repos or len(self.repos) >= 3 or self.language_bytes >= 100_000
        )


def detect_technologies(snapshot: CandidateSnapshot, rubric: Rubric) -> dict[str, TechEvidence]:
    """Find which stack-table technologies the candidate demonstrably used."""
    found: dict[str, TechEvidence] = {}

    for repo in snapshot.repositories:
        languages = {name.lower(): size for name, size in repo.metadata.languages.items()}
        primary = (repo.metadata.primary_language or "").lower()
        manifest_text = "\n".join(m.content for m in repo.manifests).lower()
        haystack = " ".join(
            [*repo.metadata.topics, repo.metadata.description or "", repo.metadata.name]
        ).lower()
        paths = repo.history.tracked_paths

        for signal in rubric.stack.technologies:
            source = _match_signal(signal, languages, manifest_text, haystack, paths)
            if source is None:
                continue

            evidence = found.setdefault(
                signal.key,
                TechEvidence(key=signal.key, label=signal.label, tier=signal.tier),
            )
            evidence.repos.add(repo.metadata.name)
            evidence.sources.add(source)
            for language in signal.languages:
                evidence.language_bytes += languages.get(language, 0)
                if primary == language:
                    evidence.primary_language_repos.add(repo.metadata.name)

    return found


def _match_signal(
    signal: TechSignal,
    languages: dict[str, int],
    manifest_text: str,
    haystack: str,
    paths: list[str],
) -> str | None:
    """Return which kind of evidence matched, or None. Strongest source wins."""
    if any(language in languages for language in signal.languages):
        return "language"
    if signal.packages and any(_package_in(manifest_text, pkg) for pkg in signal.packages):
        return "manifest"
    if signal.files and any(
        _file_matches(path, pattern)
        for pattern in signal.files
        for path in paths
        # A Dockerfile inside node_modules belongs to a dependency, not the candidate.
        if not is_vendored_path(path)
    ):
        return "files"
    if signal.keywords and any(keyword in haystack for keyword in signal.keywords):
        return "keyword"
    return None


def _file_matches(path: str, pattern: str) -> bool:
    """Match a tracked path against a file pattern.

    A pattern containing "/" is matched against the whole repo-relative path, so
    directory-scoped patterns like `.github/workflows/*` work. A bare pattern is
    matched against the file name alone, so `Dockerfile` finds one at any depth.
    """
    if "/" in pattern:
        return fnmatch.fnmatch(path.lower(), pattern.lower())
    return fnmatch.fnmatch(_basename(path).lower(), pattern.lower())


def _package_in(manifest_text: str, package: str) -> bool:
    """Match a dependency name on word boundaries, so 'react' misses 'preact'."""
    return re.search(rf"(?<![\w-]){re.escape(package)}(?![\w-])", manifest_text) is not None


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------


@dataclass
class SnapshotMetrics:
    """Everything the deterministic scorers need, measured once."""

    history: list[RepoHistoryMetrics] = field(default_factory=list)
    compliance: list[RepoComplianceMetrics] = field(default_factory=list)
    technologies: dict[str, TechEvidence] = field(default_factory=dict)
    analysable_repos: int = 0
    days_since_last_activity: int | None = None
    active_years: int = 0

    @property
    def repos_with_history(self) -> list[RepoHistoryMetrics]:
        return [m for m in self.history if m.has_history]


def measure(
    snapshot: CandidateSnapshot, rubric: Rubric, *, now: datetime | None = None
) -> SnapshotMetrics:
    """Measure a snapshot. Only repositories that cloned are analysable."""
    now = now or datetime.now(UTC)
    analysable = [r for r in snapshot.repositories if r.history.cloned]

    last_day = snapshot.activity.last_active_day
    return SnapshotMetrics(
        history=[repo_history_metrics(r, rubric.thresholds) for r in analysable],
        compliance=[repo_compliance_metrics(r, rubric.thresholds) for r in analysable],
        technologies=detect_technologies(snapshot, rubric),
        analysable_repos=len(analysable),
        days_since_last_activity=(now.date() - last_day).days if last_day else None,
        active_years=sum(1 for y in snapshot.activity.years if y.total_contributions > 0),
    )
