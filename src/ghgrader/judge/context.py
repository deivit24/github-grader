"""Pure context building: snapshot -> the evidence text a judge reads.

No I/O and no model calls, so the exact bundle sent for any snapshot can be inspected
and tested. Every cap here is deliberate: the judge must see enough to be fair, and
little enough that cost stays predictable across a hiring pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass

from ghgrader.models import CandidateSnapshot, Repository

# Context budgets. Generous enough to judge honestly, bounded enough to be cheap.
MAX_TREE_PATHS = 120
MAX_README_CHARS = 4_000
MAX_COMMITS = 40
MAX_COMMIT_FILES = 6
MAX_SOURCE_FILES = 3
MAX_SOURCE_CHARS = 3_000
MAX_MANIFEST_CHARS = 1_200
MAX_STARRED = 25


@dataclass(frozen=True)
class RepoContext:
    """One repository rendered for the judge."""

    name: str
    text: str


def select_repositories(snapshot: CandidateSnapshot, limit: int) -> list[Repository]:
    """Choose which repositories to judge.

    Pinned repositories come first because they are what the candidate chose to show,
    then the repositories with the most commits, because those carry the most evidence
    of how someone actually works. Ordering is deterministic so re-running the judge on
    an unchanged snapshot sends the same repositories.
    """
    analysable = [
        repo for repo in snapshot.repositories if repo.history.cloned and repo.history.commits
    ]
    pinned = {p.name_with_owner for p in snapshot.profile.pinned_repos}

    analysable.sort(
        key=lambda r: (
            0 if r.metadata.name_with_owner in pinned else 1,
            -r.history.total_commit_count,
            r.metadata.name,
        )
    )
    return analysable[:limit]


def build_repo_context(repo: Repository) -> RepoContext:
    """Render one repository as the evidence bundle for the repo-level criteria."""
    meta = repo.metadata
    sections: list[str] = [
        f"# Repository: {meta.name}",
        _facts(repo),
        _tree(repo),
        _readme(repo),
        _manifests(repo),
        _commits(repo),
        _sources(repo),
    ]
    return RepoContext(name=meta.name, text="\n\n".join(s for s in sections if s))


def _facts(repo: Repository) -> str:
    meta = repo.metadata
    history = repo.history
    lines = [
        "## Facts",
        f"- Description: {meta.description or '(none)'}",
        f"- Primary language: {meta.primary_language or 'unknown'}",
        f"- Topics: {', '.join(meta.topics) if meta.topics else '(none)'}",
        f"- Stars: {meta.stargazer_count} | Forks: {meta.fork_count}",
        f"- Commits: {history.total_commit_count} | Branches: {len(history.branches)} "
        f"| Tags: {len(history.tags)}",
        f"- Files tracked: {len(history.tracked_paths)}",
        f"- Created: {meta.created_at:%Y-%m} | Last push: {meta.pushed_at:%Y-%m}"
        if meta.created_at and meta.pushed_at
        else "",
        f"- License: {meta.license.name if meta.license else '(none)'}",
    ]
    return "\n".join(line for line in lines if line)


def _tree(repo: Repository) -> str:
    paths = repo.history.tracked_paths
    shown = paths[:MAX_TREE_PATHS]
    body = "\n".join(shown)
    if len(paths) > MAX_TREE_PATHS:
        body += f"\n... and {len(paths) - MAX_TREE_PATHS} more files"
    return f"## File tree\n{body}"


def _readme(repo: Repository) -> str:
    if not repo.readme or not repo.readme.content.strip():
        return "## README\n(no README in this repository)"
    return f"## README ({repo.readme.path})\n{_clip(repo.readme.content, MAX_README_CHARS)}"


def _manifests(repo: Repository) -> str:
    if not repo.manifests:
        return ""
    blocks = [f"### {m.path}\n{_clip(m.content, MAX_MANIFEST_CHARS)}" for m in repo.manifests[:4]]
    return "## Dependency manifests\n" + "\n\n".join(blocks)


def _commits(repo: Repository) -> str:
    """Render a spread of commits: the judge must see the whole lifecycle, not just the end."""
    commits = [c for c in repo.history.commits if not c.is_merge]
    if not commits:
        return ""

    sample = _evenly_spaced(commits, MAX_COMMITS)
    lines = []
    for commit in sample:
        date = f"{commit.authored_at:%Y-%m-%d}" if commit.authored_at else "unknown"
        files = [f.path for f in commit.files[:MAX_COMMIT_FILES]]
        extra = (
            f" (+{commit.file_count - MAX_COMMIT_FILES} more)"
            if commit.file_count > MAX_COMMIT_FILES
            else ""
        )
        lines.append(f"- [{date}] {commit.subject or '(empty subject)'}")
        lines.append(f"    files ({commit.file_count}): {', '.join(files)}{extra}")
        if commit.body.strip():
            lines.append(f"    body: {_clip(commit.body.strip(), 200)}")

    header = f"## Commits ({len(commits)} non-merge"
    if len(sample) < len(commits):
        header += f", showing {len(sample)} spread across the history"
    return header + ")\n" + "\n".join(lines)


def _sources(repo: Repository) -> str:
    if not repo.source_samples:
        return ""
    blocks = [
        f"### {sample.path}\n```\n{_clip(sample.content, MAX_SOURCE_CHARS)}\n```"
        for sample in repo.source_samples[:MAX_SOURCE_FILES]
    ]
    return "## Source samples\n" + "\n\n".join(blocks)


def build_profile_context(snapshot: CandidateSnapshot) -> str:
    """Render the profile-level evidence bundle."""
    profile = snapshot.profile
    lines = [
        "# GitHub profile",
        f"- Login: {profile.login}",
        f"- Display name: {profile.name or '(not set)'}",
        f"- Bio: {profile.bio or '(not set)'}",
        f"- Company: {profile.company or '(not set)'}",
        f"- Location: {profile.location or '(not set)'}",
        f"- Website: {profile.website_url or '(not set)'}",
        f"- Social links: {', '.join(a.provider for a in profile.social_accounts) or '(none)'}",
        f"- Followers: {profile.followers} | Public repos: {profile.public_repo_count}",
        f"- Account created: {profile.created_at:%Y-%m}"
        if profile.created_at
        else "- Account created: unknown",
        "",
        "## Pinned repositories",
    ]

    if profile.pinned_repos:
        for pin in profile.pinned_repos:
            topics = f" [{', '.join(pin.topics)}]" if pin.topics else ""
            lines.append(
                f"- {pin.name_with_owner} ({pin.primary_language or 'unknown'}, "
                f"{pin.stargazer_count} stars){topics}: {pin.description or '(no description)'}"
            )
    else:
        lines.append("(none pinned)")

    lines += ["", f"## Starred repositories ({snapshot.starred_total_count} total)"]
    if snapshot.starred:
        for star in snapshot.starred[:MAX_STARRED]:
            topics = f" [{', '.join(star.topics)}]" if star.topics else ""
            lines.append(
                f"- {star.name_with_owner} ({star.primary_language or 'unknown'})"
                f"{topics}: {_clip(star.description or '(no description)', 120)}"
            )
    else:
        lines.append("(none starred)")

    lines += ["", "## Repositories owned (for judging what is showcased)"]
    for repo in snapshot.repositories[:20]:
        lines.append(
            f"- {repo.metadata.name} ({repo.metadata.primary_language or 'unknown'}, "
            f"{repo.history.total_commit_count} commits): "
            f"{repo.metadata.description or '(no description)'}"
        )

    return "\n".join(lines)


def _evenly_spaced(items: list, limit: int) -> list:
    """Take `limit` items spread across the sequence, always keeping both ends."""
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    picked = {round(i * step) for i in range(limit)}
    return [items[i] for i in sorted(picked)]


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, {len(text) - limit} more characters]"
