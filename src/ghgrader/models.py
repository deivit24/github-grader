"""Domain models for a collected candidate snapshot.

These are plain data: no I/O, no behaviour beyond light derived properties. The
snapshot is the single input to every downstream stage (deterministic metrics, LLM
judges, scoring, reporting), so it is versioned — bump SNAPSHOT_VERSION whenever the
shape changes in a way that invalidates cached snapshots.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

SNAPSHOT_VERSION = 3


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ---------------------------------------------------------------------------
# Git history
# ---------------------------------------------------------------------------


class FileChange(_Model):
    """One file touched by one commit."""

    path: str
    status: str = Field(description="Git status letter: A, M, D, R, C, T.")


class CommitRecord(_Model):
    """A single commit's metadata. File contents are never stored here."""

    sha: str
    parents: list[str] = Field(default_factory=list)
    author_name: str = ""
    author_email: str = ""
    authored_at: datetime | None = None
    committer_name: str = ""
    committer_email: str = ""
    committed_at: datetime | None = None
    subject: str = ""
    body: str = ""
    files: list[FileChange] = Field(default_factory=list)

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1

    @property
    def is_initial(self) -> bool:
        return len(self.parents) == 0

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def message(self) -> str:
        return f"{self.subject}\n\n{self.body}".strip()


class BranchRef(_Model):
    name: str
    tip_sha: str = ""
    tip_committed_at: datetime | None = None


class TagRef(_Model):
    name: str
    tagged_at: datetime | None = None


class GitHistory(_Model):
    """Everything read out of a local clone."""

    cloned: bool = False
    skip_reason: str | None = Field(
        default=None, description="Why the clone was skipped or failed, if it was."
    )
    working_tree_complete: bool = Field(
        default=True,
        description=(
            "False when the checkout failed but the object store is intact. History is "
            "still fully analysable; only file contents at HEAD may be unavailable."
        ),
    )
    clone_mode: str = "partial"
    default_branch: str = ""
    commits: list[CommitRecord] = Field(default_factory=list)
    commits_truncated: bool = Field(
        default=False, description="True if history exceeded max_commits_per_repo."
    )
    total_commit_count: int = 0
    branches: list[BranchRef] = Field(default_factory=list)
    tags: list[TagRef] = Field(default_factory=list)
    tracked_paths: list[str] = Field(
        default_factory=list, description="All files tracked at HEAD, repo-relative."
    )


# ---------------------------------------------------------------------------
# GitHub metadata
# ---------------------------------------------------------------------------


class LicenseInfo(_Model):
    key: str = ""
    name: str = ""


class RepoMetadata(_Model):
    """Repository facts from the GitHub API (not from the clone)."""

    name: str
    name_with_owner: str
    description: str | None = None
    url: str = ""
    homepage_url: str | None = None
    is_fork: bool = False
    is_archived: bool = False
    is_mirror: bool = False
    is_template: bool = False
    is_empty: bool = False
    parent_name_with_owner: str | None = None
    created_at: datetime | None = None
    pushed_at: datetime | None = None
    updated_at: datetime | None = None
    disk_usage_kb: int = 0
    stargazer_count: int = 0
    fork_count: int = 0
    watcher_count: int = 0
    open_issues_count: int = 0
    total_issues_count: int = 0
    total_pull_requests_count: int = 0
    release_count: int = 0
    branch_count: int = 0
    primary_language: str | None = None
    languages: dict[str, int] = Field(
        default_factory=dict, description="Language name -> bytes of code."
    )
    license: LicenseInfo | None = None
    topics: list[str] = Field(default_factory=list)
    default_branch: str = ""


class TextFile(_Model):
    """A file's contents read from the checked-out HEAD."""

    path: str
    content: str
    truncated: bool = False
    size_bytes: int = 0


class Repository(_Model):
    """A repository: API metadata + local git history + selected file contents."""

    metadata: RepoMetadata
    history: GitHistory = Field(default_factory=GitHistory)
    readme: TextFile | None = None
    manifests: list[TextFile] = Field(
        default_factory=list, description="Dependency/config manifests read at HEAD."
    )
    source_samples: list[TextFile] = Field(
        default_factory=list,
        description="Representative source files, for the code-readability judge.",
    )
    doc_files: list[str] = Field(default_factory=list, description="Paths of *.md files at HEAD.")


# ---------------------------------------------------------------------------
# Profile, activity, collaboration
# ---------------------------------------------------------------------------


class SocialAccount(_Model):
    provider: str = ""
    url: str = ""


class PinnedRepo(_Model):
    name_with_owner: str
    description: str | None = None
    primary_language: str | None = None
    stargazer_count: int = 0
    topics: list[str] = Field(default_factory=list)
    is_fork: bool = False


class StarredRepo(_Model):
    name_with_owner: str
    description: str | None = None
    primary_language: str | None = None
    stargazer_count: int = 0
    topics: list[str] = Field(default_factory=list)
    starred_at: datetime | None = None


class Profile(_Model):
    login: str
    name: str | None = None
    bio: str | None = None
    company: str | None = None
    location: str | None = None
    email: str | None = None
    website_url: str | None = None
    avatar_url: str = ""
    is_hireable: bool | None = None
    created_at: datetime | None = None
    followers: int = 0
    following: int = 0
    public_repo_count: int = 0
    social_accounts: list[SocialAccount] = Field(default_factory=list)
    pinned_repos: list[PinnedRepo] = Field(default_factory=list)


class YearContributions(_Model):
    """One year of the contribution calendar, already aggregated."""

    year: int
    total_contributions: int = 0
    commit_contributions: int = 0
    pull_request_contributions: int = 0
    review_contributions: int = 0
    issue_contributions: int = 0
    restricted_contributions: int = Field(
        default=0, description="Private-repo activity the token cannot see in detail."
    )
    active_days: int = 0
    daily_counts: dict[date, int] = Field(
        default_factory=dict, description="Non-zero days only, to keep snapshots small."
    )


class ActivityHistory(_Model):
    years: list[YearContributions] = Field(default_factory=list)

    @property
    def last_active_day(self) -> date | None:
        days = [d for year in self.years for d in year.daily_counts]
        return max(days) if days else None

    @property
    def total_contributions(self) -> int:
        return sum(year.total_contributions for year in self.years)


class PullRequestRef(_Model):
    """A sample PR, kept as evidence for the collaboration score."""

    title: str = ""
    url: str = ""
    repository: str = ""
    state: str = ""
    is_merged: bool = False
    created_at: datetime | None = None
    comment_count: int = 0


class Collaboration(_Model):
    """Counts from the GitHub search API, plus a sample for evidence."""

    prs_authored: int = 0
    prs_merged: int = 0
    prs_to_external_repos: int = 0
    prs_merged_to_external_repos: int = 0
    issues_opened: int = 0
    prs_reviewed: int = 0
    external_pr_sample: list[PullRequestRef] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Snapshot root
# ---------------------------------------------------------------------------


class CollectionWarning(_Model):
    """A non-fatal problem, surfaced in the report so scores are never silently wrong."""

    scope: str = Field(description="'profile', 'collaboration', or a repo's name_with_owner.")
    message: str


class CandidateSnapshot(_Model):
    """The complete collected record for one GitHub user."""

    snapshot_version: int = SNAPSHOT_VERSION
    username: str
    collected_at: datetime
    profile: Profile
    activity: ActivityHistory = Field(default_factory=ActivityHistory)
    collaboration: Collaboration = Field(default_factory=Collaboration)
    repositories: list[Repository] = Field(default_factory=list)
    starred: list[StarredRepo] = Field(default_factory=list)
    starred_total_count: int = 0
    excluded_repos: dict[str, str] = Field(
        default_factory=dict,
        description="name_with_owner -> reason it was excluded (fork, archived, empty, too large).",
    )
    warnings: list[CollectionWarning] = Field(default_factory=list)


class ManifestKind(StrEnum):
    """Dependency manifests worth reading at HEAD for the stack-proficiency score."""

    PYTHON_REQUIREMENTS = "requirements.txt"
    PYTHON_PYPROJECT = "pyproject.toml"
    PYTHON_PIPFILE = "Pipfile"
    PYTHON_SETUP = "setup.py"
    NODE_PACKAGE = "package.json"
    DOCKER_COMPOSE = "docker-compose.yml"
    DOCKERFILE = "Dockerfile"
    DBT_PROJECT = "dbt_project.yml"
    TERRAFORM = "main.tf"
    GO_MOD = "go.mod"
    RUST_CARGO = "Cargo.toml"
    JAVA_POM = "pom.xml"
    CSHARP_CSPROJ = ".csproj"
