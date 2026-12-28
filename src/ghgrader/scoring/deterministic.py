"""Deterministic scorers: measured facts in, points and evidence out.

Each scorer returns a CriterionScore whose `evidence` explains the award in a
reviewer's terms and whose `metrics` carry the raw numbers behind it. Flags are
raised separately: they mark things a human should look at, and never subtract
points automatically.
"""

from __future__ import annotations

import statistics

from ghgrader.models import CandidateSnapshot
from ghgrader.rubric import Method, Rubric, Tier
from ghgrader.scoring.metrics import SnapshotMetrics
from ghgrader.scoring.models import CriterionScore, Flag, FlagSeverity


def _score(
    rubric: Rubric, key: str, awarded: float, evidence: list[str], metrics: dict
) -> CriterionScore:
    criterion = rubric.by_key[key]
    available = criterion.deterministic_budget
    return CriterionScore(
        key=key,
        name=criterion.name,
        category=criterion.category,
        awarded=round(min(max(awarded, 0.0), available), 2),
        available=available,
        max_points=criterion.max_points,
        method=criterion.method.value,
        evidence=evidence,
        metrics=metrics,
    )


def _band(value: float, bands: list[tuple[float, float]]) -> float:
    """Map a value to a share via descending (threshold, share) bands."""
    for threshold, share in bands:
        if value >= threshold:
            return share
    return 0.0


# ---------------------------------------------------------------------------
# Compliance Readiness (5)
# ---------------------------------------------------------------------------


def score_compliance(rubric: Rubric, metrics: SnapshotMetrics) -> tuple[CriterionScore, list[Flag]]:
    """LICENSE, .gitignore, version tagging, and secret hygiene."""
    budget = rubric.budget("compliance")
    repos = metrics.compliance
    if not repos:
        return _score(rubric, "compliance", 0, ["No analysable repositories."], {}), []

    total = len(repos)
    gitignore_share = sum(r.has_gitignore for r in repos) / total
    license_share = sum(r.has_license for r in repos) / total
    tagged_share = sum(r.has_tags_or_releases for r in repos) / total

    with_secrets = [r for r in repos if r.secret_files or r.secret_files_in_history]
    clean_share = 1.0 - len(with_secrets) / total

    # .gitignore is basic hygiene and weighted heaviest; tagging is rarer and worth
    # less; the secret-hygiene slice is small because its real output is the flag.
    awarded = budget * (
        0.40 * gitignore_share + 0.30 * license_share + 0.20 * tagged_share + 0.10 * clean_share
    )

    evidence = [
        f"{sum(r.has_gitignore for r in repos)}/{total} repositories have a .gitignore",
        f"{sum(r.has_license for r in repos)}/{total} have a LICENSE",
        f"{sum(r.has_tags_or_releases for r in repos)}/{total} use tags or releases",
    ]

    flags: list[Flag] = []
    if with_secrets:
        named = sorted(r.name for r in with_secrets)
        examples = sorted(
            {f for r in with_secrets for f in (r.secret_files + r.secret_files_in_history)}
        )[:5]
        evidence.append(f"{len(with_secrets)} repositories contain secret-bearing filenames")
        flags.append(
            Flag(
                code="secret_files_committed",
                severity=FlagSeverity.REVIEW,
                message=(
                    "Files that commonly hold credentials are committed "
                    f"({', '.join(examples)}). Open them and confirm whether real secrets "
                    "are present before proceeding; template files are already excluded."
                ),
                repos=named,
            )
        )

    return (
        _score(
            rubric,
            "compliance",
            awarded,
            evidence,
            {
                "gitignore_share": round(gitignore_share, 3),
                "license_share": round(license_share, 3),
                "tagged_share": round(tagged_share, 3),
                "repos_with_secret_files": len(with_secrets),
            },
        ),
        flags,
    )


# ---------------------------------------------------------------------------
# Recency of Activity (1)
# ---------------------------------------------------------------------------


def score_recency(rubric: Rubric, metrics: SnapshotMetrics) -> CriterionScore:
    """Recent activity, weighted toward a sustained rather than momentary history."""
    budget = rubric.budget("recency")
    days = metrics.days_since_last_activity

    if days is None:
        return _score(rubric, "recency", 0, ["No contribution activity visible."], {})

    # The rubric asks for activity within the past year, preferring a longer history.
    recency_share = _band(-days, [(-90, 1.0), (-365, 0.7), (-730, 0.3)])
    depth_share = _band(metrics.active_years, [(3, 1.0), (2, 0.6), (1, 0.3)])
    awarded = budget * (0.6 * recency_share + 0.4 * depth_share)

    return _score(
        rubric,
        "recency",
        awarded,
        [
            f"Last contribution {days} days ago",
            f"Contributions in {metrics.active_years} of the last 3 years",
        ],
        {"days_since_last_activity": days, "active_years": metrics.active_years},
    )


# ---------------------------------------------------------------------------
# Collaboration Practices (7)
# ---------------------------------------------------------------------------


def score_collaboration(rubric: Rubric, snapshot: CandidateSnapshot) -> CriterionScore:
    """PR, review, and issue activity, weighted toward work on others' repositories."""
    budget = rubric.budget("collaboration")
    collab = snapshot.collaboration

    # Contributing to a repository you do not own is the strongest teamwork evidence:
    # it means review by people with no obligation to accept your work.
    external_share = _band(
        collab.prs_merged_to_external_repos, [(20, 1.0), (8, 0.8), (3, 0.5), (1, 0.25)]
    )
    review_share = _band(collab.prs_reviewed, [(25, 1.0), (10, 0.8), (3, 0.5), (1, 0.25)])
    issue_share = _band(collab.issues_opened, [(20, 1.0), (8, 0.7), (2, 0.4)])
    merged_share = _band(collab.prs_merged, [(50, 1.0), (20, 0.8), (5, 0.5), (1, 0.25)])

    awarded = budget * (
        0.40 * external_share + 0.30 * review_share + 0.15 * issue_share + 0.15 * merged_share
    )

    evidence = [
        f"{collab.prs_authored} pull requests authored, {collab.prs_merged} merged",
        f"{collab.prs_merged_to_external_repos} merged into repositories they do not own",
        f"{collab.prs_reviewed} pull requests reviewed for others",
        f"{collab.issues_opened} issues opened",
    ]
    if collab.external_pr_sample:
        repos = sorted({pr.repository for pr in collab.external_pr_sample if pr.repository})[:5]
        if repos:
            evidence.append(f"External contributions include: {', '.join(repos)}")

    return _score(
        rubric,
        "collaboration",
        awarded,
        evidence,
        {
            "prs_authored": collab.prs_authored,
            "prs_merged": collab.prs_merged,
            "prs_merged_external": collab.prs_merged_to_external_repos,
            "prs_reviewed": collab.prs_reviewed,
            "issues_opened": collab.issues_opened,
        },
    )


# ---------------------------------------------------------------------------
# Language / Framework Proficiency (15)
# ---------------------------------------------------------------------------


def score_stack(rubric: Rubric, metrics: SnapshotMetrics) -> CriterionScore:
    """Transferable-credit scoring against the job's stack table."""
    budget = rubric.budget("stack_proficiency")
    found = metrics.technologies
    if not found:
        return _score(rubric, "stack_proficiency", 0, ["No recognised technologies detected."], {})

    core_credit = 0.0
    adjacent_credit = 0.0
    other_credit = 0.0
    matched: list[str] = []

    for evidence in found.values():
        weight = rubric.stack.weight_for(evidence.tier)
        # Incidental presence earns half of what demonstrated depth earns.
        credit = weight * (1.0 if evidence.is_strong else 0.5)
        if evidence.tier is Tier.CORE:
            core_credit += credit
        elif evidence.tier is Tier.ADJACENT:
            adjacent_credit += credit
        else:
            other_credit += credit
        matched.append(
            f"{evidence.label} ({'strong' if evidence.is_strong else 'present'}, "
            f"{len(evidence.repos)} repo{'s' if len(evidence.repos) != 1 else ''})"
        )

    other_credit = min(other_credit, rubric.stack.max_other_credit)

    # Core coverage and breadth are scored separately, so a wide periphery can never
    # fully compensate for a missing core technology.
    core_share = min(1.0, core_credit / rubric.stack.core_target)
    breadth_share = min(1.0, (adjacent_credit + other_credit) / rubric.stack.breadth_target)
    awarded = budget * (
        rubric.stack.core_weight * core_share + rubric.stack.breadth_weight * breadth_share
    )

    core_hits = sorted(e.label for e in found.values() if e.tier is Tier.CORE)
    missing = sorted(
        s.label for s in rubric.stack.technologies if s.tier is Tier.CORE and s.key not in found
    )

    evidence_lines = [
        f"Core stack demonstrated: {', '.join(core_hits) if core_hits else 'none'}",
    ]
    if missing:
        evidence_lines.append(f"Core stack not evidenced: {', '.join(missing)}")
    evidence_lines.append("Detected: " + "; ".join(sorted(matched)))

    return _score(
        rubric,
        "stack_proficiency",
        awarded,
        evidence_lines,
        {
            "core_credit": round(core_credit, 2),
            "adjacent_credit": round(adjacent_credit, 2),
            "other_credit": round(other_credit, 2),
            "core_share": round(core_share, 3),
            "breadth_share": round(breadth_share, 3),
            "core_technologies_matched": len(core_hits),
        },
    )


# ---------------------------------------------------------------------------
# Commit Hygiene, deterministic half (12 of 25)
# ---------------------------------------------------------------------------


def score_commit_hygiene(
    rubric: Rubric, metrics: SnapshotMetrics
) -> tuple[CriterionScore, list[Flag]]:
    """Cadence, granularity, dump detection, and message shape.

    Whether a message is genuinely descriptive, and whether its files match it, is
    left to the LLM judge; this half measures only what is countable.
    """
    budget = rubric.budget("commit_hygiene")
    repos = metrics.repos_with_history
    if not repos:
        return _score(rubric, "commit_hygiene", 0, ["No commit history available."], {}), []

    # Weights within the 12-point deterministic half.
    cadence_points = budget * (4 / 12)
    granularity_points = budget * (4 / 12)
    dump_points = budget * (2 / 12)
    message_points = budget * (2 / 12)

    cadence_share = statistics.fmean(_cadence_share(rubric, r) for r in repos)
    granularity_share = statistics.fmean(_granularity_share(r) for r in repos)
    message_share = statistics.fmean(_message_share(r) for r in repos)

    single_dumps = [r for r in repos if r.is_single_dump]
    big_dump_repos = [r for r in repos if r.big_dump_commits]
    dump_share = 1.0 - (len(single_dumps) + 0.5 * len(big_dump_repos)) / len(repos)

    awarded = (
        cadence_points * cadence_share
        + granularity_points * granularity_share
        + dump_points * max(dump_share, 0.0)
        + message_points * message_share
    )

    median_files = statistics.median([r.median_files_per_commit for r in repos])
    evidence = [
        f"{sum(r.commit_count for r in repos)} non-merge commits across {len(repos)} repositories",
        f"Median files per commit: {median_files:.1f}",
        f"Typical history spans {statistics.median([r.active_months for r in repos]):.0f} "
        "active months per repository",
        f"{statistics.fmean([r.generic_message_ratio for r in repos]):.0%} of subjects are "
        'generic ("update", "fix stuff")',
    ]

    flags = _hygiene_flags(rubric, single_dumps, big_dump_repos, repos)
    return (
        _score(
            rubric,
            "commit_hygiene",
            awarded,
            evidence,
            {
                "cadence_share": round(cadence_share, 3),
                "granularity_share": round(granularity_share, 3),
                "message_share": round(message_share, 3),
                "median_files_per_commit": round(median_files, 2),
                "single_dump_repos": len(single_dumps),
                "repos_with_big_dumps": len(big_dump_repos),
            },
        ),
        flags,
    )


def _cadence_share(rubric: Rubric, repo) -> float:
    """Sustained work over time scores higher than a single sitting."""
    if repo.commit_count < 2:
        return 0.0
    months = _band(repo.active_months, [(6, 1.0), (3, 0.75), (2, 0.5), (1, 0.25)])
    # A history entirely inside one day is a dump regardless of how many commits.
    burst_penalty = 0.4 if repo.burst_ratio >= rubric.thresholds.burst_ratio_threshold else 1.0
    return months * burst_penalty


def _granularity_share(repo) -> float:
    """Commits should be small enough to review; huge ones hide their intent."""
    median = repo.median_files_per_commit
    if median <= 0:
        return 0.0
    return _band(-median, [(-5, 1.0), (-10, 0.8), (-20, 0.5), (-40, 0.25)])


def _message_share(repo) -> float:
    """Reward descriptive subjects; penalise generic, terse, and duplicated ones."""
    quality = 1.0 - min(
        1.0,
        0.6 * repo.generic_message_ratio
        + 0.3 * repo.short_message_ratio
        + 0.2 * repo.duplicate_message_ratio,
    )
    # Conventional prefixes and explanatory bodies are a bonus, not a requirement.
    bonus = 0.1 * min(1.0, repo.conventional_ratio + repo.body_ratio)
    return min(1.0, quality + bonus)


def _hygiene_flags(rubric: Rubric, single_dumps, big_dump_repos, repos) -> list[Flag]:
    flags: list[Flag] = []

    if single_dumps:
        flags.append(
            Flag(
                code="single_commit_dump",
                severity=FlagSeverity.REVIEW,
                message=(
                    "Nearly the entire file tree arrived in the first commit with little "
                    "development after it. This is the shape of code uploaded wholesale "
                    "rather than written in place. Confirm authorship."
                ),
                repos=sorted(r.name for r in single_dumps),
            )
        )

    if big_dump_repos:
        worst = max((c for r in big_dump_repos for c in r.big_dump_commits), key=lambda c: c[2])
        flags.append(
            Flag(
                code="large_commit_dumps",
                severity=FlagSeverity.WARN,
                message=(
                    "Commits touching more than "
                    f"{rubric.thresholds.big_dump_file_count} files at once. "
                    f'Largest: "{worst[1]}" with {worst[2]} files.'
                ),
                repos=sorted(r.name for r in big_dump_repos),
            )
        )

    bursts = [
        r
        for r in repos
        if r.burst_ratio >= rubric.thresholds.burst_ratio_threshold and r.commit_count >= 5
    ]
    if bursts:
        flags.append(
            Flag(
                code="burst_history",
                severity=FlagSeverity.INFO,
                message=(
                    "Almost all commits fall inside a single 24-hour window, so the history "
                    "shows no sustained development lifecycle."
                ),
                repos=sorted(r.name for r in bursts),
            )
        )

    return flags


# ---------------------------------------------------------------------------
# Repository Organization, deterministic half (4 of 10)
# ---------------------------------------------------------------------------

_SOURCE_DIRS = ("src", "app", "lib", "server", "client", "packages", "cmd", "internal")
_TEST_DIRS = ("tests", "test", "__tests__", "spec", "e2e")
_CONFIG_MARKERS = (".env.example", ".env.sample", "config", "settings", ".github")

#: Files that belong at a repository root. Anything else there counts as clutter.
_EXPECTED_ROOT = {
    "readme.md",
    "readme.rst",
    "readme.txt",
    "license",
    "license.md",
    "licence",
    ".gitignore",
    ".gitattributes",
    ".env.example",
    ".env.sample",
    "makefile",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "uv.lock",
    "poetry.lock",
    "tsconfig.json",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "go.mod",
    "go.sum",
    "cargo.toml",
    "cargo.lock",
    ".pre-commit-config.yaml",
    "contributing.md",
    "changelog.md",
    "dbt_project.yml",
    "index.html",
    ".dockerignore",
    ".editorconfig",
}


def score_repo_organization(rubric: Rubric, snapshot: CandidateSnapshot) -> CriterionScore:
    """Layout conventions: a source root, a test directory, and an uncluttered root.

    Whether the structure genuinely suits the project is left to the LLM judge; this
    half only checks for the conventions the rubric names explicitly.
    """
    budget = rubric.budget("repo_organization")
    repos = [r for r in snapshot.repositories if r.history.cloned and r.history.tracked_paths]
    if not repos:
        return _score(rubric, "repo_organization", 0, ["No analysable repositories."], {})

    source_hits = tests_hits = config_hits = 0
    clutter_shares: list[float] = []

    for repo in repos:
        paths = repo.history.tracked_paths
        top_dirs = {p.split("/", 1)[0].lower() for p in paths if "/" in p}
        root_files = [p.lower() for p in paths if "/" not in p]

        source_hits += any(d in top_dirs for d in _SOURCE_DIRS)
        tests_hits += any(d in top_dirs for d in _TEST_DIRS)
        config_hits += any(marker in top_dirs or marker in root_files for marker in _CONFIG_MARKERS)

        clutter = sum(1 for f in root_files if f not in _EXPECTED_ROOT)
        clutter_shares.append(_band(-clutter, [(-5, 1.0), (-10, 0.7), (-20, 0.4)]))

    total = len(repos)
    awarded = budget * (
        0.35 * (source_hits / total)
        + 0.30 * (tests_hits / total)
        + 0.15 * (config_hits / total)
        + 0.20 * statistics.fmean(clutter_shares)
    )

    return _score(
        rubric,
        "repo_organization",
        awarded,
        [
            f"{source_hits}/{total} repositories use a recognised source directory",
            f"{tests_hits}/{total} have a test directory",
            f"{config_hits}/{total} separate configuration (.env.example, config/, .github/)",
        ],
        {
            "source_dir_share": round(source_hits / total, 3),
            "test_dir_share": round(tests_hits / total, 3),
            "config_share": round(config_hits / total, 3),
            "root_tidiness": round(statistics.fmean(clutter_shares), 3),
        },
    )


# ---------------------------------------------------------------------------
# Internal docs (1 of 3), profile (1 of 3), starred (1 of 2)
# ---------------------------------------------------------------------------


def score_internal_docs(rubric: Rubric, snapshot: CandidateSnapshot) -> CriterionScore:
    """Markdown documentation beyond the README.

    Docstring and inline-comment density needs file contents this stage does not
    collect, so that judgement belongs to the LLM half.
    """
    budget = rubric.budget("internal_docs")
    repos = [r for r in snapshot.repositories if r.history.cloned]
    if not repos:
        return _score(rubric, "internal_docs", 0, ["No analysable repositories."], {})

    with_docs = [r for r in repos if any(not d.lower().startswith("readme") for d in r.doc_files)]
    share = len(with_docs) / len(repos)

    return _score(
        rubric,
        "internal_docs",
        budget * _band(share, [(0.5, 1.0), (0.3, 0.7), (0.1, 0.4)]),
        [f"{len(with_docs)}/{len(repos)} repositories carry markdown docs beyond the README"],
        {"docs_share": round(share, 3)},
    )


def score_profile_presentation(rubric: Rubric, snapshot: CandidateSnapshot) -> CriterionScore:
    """Bio, display name, and pinned repositories.

    Whether the bio reads as AI-written, and whether the avatar is a real photo, are
    left to the LLM half -- neither is reliably computable here.
    """
    budget = rubric.budget("profile_presentation")
    profile = snapshot.profile

    has_bio = bool(profile.bio and profile.bio.strip())
    has_name = bool(profile.name and profile.name.strip())
    has_pinned = len(profile.pinned_repos) >= 3
    has_links = bool(profile.website_url or profile.social_accounts)

    awarded = budget * (0.40 * has_bio + 0.20 * has_name + 0.30 * has_pinned + 0.10 * has_links)

    return _score(
        rubric,
        "profile_presentation",
        awarded,
        [
            f"Bio: {profile.bio.strip() if has_bio else 'none'}",
            f"Display name set: {'yes' if has_name else 'no'}",
            f"{len(profile.pinned_repos)} pinned repositories",
        ],
        {
            "has_bio": has_bio,
            "has_name": has_name,
            "pinned_count": len(profile.pinned_repos),
            "has_links": has_links,
        },
    )


def score_starred_projects(rubric: Rubric, snapshot: CandidateSnapshot) -> CriterionScore:
    """Star count as a signal of engagement.

    What the starred repositories say about the candidate's interests is a reading
    task, so relevance scoring belongs to the LLM half.
    """
    budget = rubric.budget("starred_projects")
    total = snapshot.starred_total_count

    # Very low suggests a newer or disengaged account; a large library is fine but
    # says less per star, so the curve flattens rather than continuing to rise.
    share = _band(total, [(25, 1.0), (10, 0.8), (3, 0.5), (1, 0.25)])

    return _score(
        rubric,
        "starred_projects",
        budget * share,
        [f"{total} repositories starred"],
        {"starred_total": total},
    )


# ---------------------------------------------------------------------------
# Placeholders for stages not yet implemented
# ---------------------------------------------------------------------------


#: Placeholder evidence on an unjudged row, removed once a verdict arrives.
PENDING_NOTE = "Awaiting the LLM judging stage."


def pending_scores(rubric: Rubric, scored_keys: set[str]) -> list[CriterionScore]:
    """Unscored rows, so a partial report still shows the full rubric."""
    pending: list[CriterionScore] = []
    for criterion in rubric.criteria:
        if criterion.key in scored_keys:
            continue
        available = (
            criterion.max_points
            if criterion.method is Method.LLM
            else criterion.llm_points or criterion.max_points
        )
        pending.append(
            CriterionScore(
                key=criterion.key,
                name=criterion.name,
                category=criterion.category,
                awarded=0.0,
                available=available,
                max_points=criterion.max_points,
                method=criterion.method.value,
                scored=False,
                evidence=[PENDING_NOTE],
            )
        )
    return pending
