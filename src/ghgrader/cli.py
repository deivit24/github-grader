"""Command-line entry point.

A thin handler: parse arguments, call the service, render the result. All logic lives
in the collector, which the future FastAPI layer will call the same way.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from ghgrader.cache import FileSnapshotStore
from ghgrader.collect.github_api import GitHubError, UserNotFoundError
from ghgrader.config import Settings
from ghgrader.judge import fingerprint
from ghgrader.judge.client import JudgeError
from ghgrader.judge.models import JudgeResult
from ghgrader.models import CandidateSnapshot
from ghgrader.report import html as html_report
from ghgrader.report import markdown as md_report
from ghgrader.report import tabular
from ghgrader.rubric import (
    Rubric,
    RubricError,
    default_guidance_files,
    default_rubric_text,
    load_rubric,
)
from ghgrader.scoring.models import GradeReport
from ghgrader.scoring.service import grade
from ghgrader.wiring import JudgeNotConfiguredError, build_collector, build_judge

app = typer.Typer(help="Grade a GitHub profile against the hiring rubric.", no_args_is_help=True)
console = Console()
#: Progress and status go to stderr so `--json` stdout stays machine-readable.
status_console = Console(stderr=True)


@app.callback()
def main() -> None:
    """Grade a GitHub profile against the hiring rubric.

    Registering a callback keeps Typer in sub-command mode. Without it a single
    registered command is collapsed into the top-level app, and `ghgrader collect X`
    parses `collect` as the username.
    """


@app.command()
def collect(
    username: str = typer.Argument(..., help="GitHub login to collect."),
    refresh: bool = typer.Option(False, "--refresh", help="Ignore any cached snapshot."),
    max_repos: int | None = typer.Option(None, help="Override the repository cap."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logging."),
) -> None:
    """Collect a candidate snapshot and cache it for scoring."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    try:
        settings = Settings()
    except Exception as exc:  # pydantic-settings validation
        console.print(f"[red]Configuration error:[/red] {exc}")
        console.print("Copy [cyan].env.example[/cyan] to [cyan].env[/cyan] and set your token.")
        raise typer.Exit(code=2) from exc

    if max_repos is not None:
        settings.max_repos = max_repos

    try:
        snapshot = asyncio.run(_run_collect(settings, username, refresh))
    except UserNotFoundError as exc:
        console.print(f"[red]User not found:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    except GitHubError as exc:
        console.print(f"[red]GitHub error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    _render_summary(snapshot, settings)


async def _run_collect(settings: Settings, username: str, refresh: bool) -> CandidateSnapshot:
    async with build_collector(settings) as collector:
        return await collector.collect_cached(username, refresh=refresh)


def _render_summary(snapshot: CandidateSnapshot, settings: Settings) -> None:
    profile = snapshot.profile
    cloned = [r for r in snapshot.repositories if r.history.cloned]
    total_commits = sum(len(r.history.commits) for r in cloned)

    console.print()
    console.print(f"[bold]{profile.login}[/bold] — {profile.name or 'no display name'}")
    console.print(f"  bio: {profile.bio or '[dim]none[/dim]'}")
    joined = f"{profile.created_at:%Y-%m}" if profile.created_at else "unknown"
    console.print(
        f"  {profile.followers} followers · {profile.public_repo_count} public repos · "
        f"joined {joined}"
    )
    console.print(
        f"  pinned: {len(profile.pinned_repos)} · starred: {snapshot.starred_total_count}"
    )

    table = Table(title="Repositories collected", show_lines=False)
    table.add_column("Repository", style="cyan", no_wrap=True)
    table.add_column("Lang")
    table.add_column("Commits", justify="right")
    table.add_column("Branches", justify="right")
    table.add_column("Files", justify="right")
    table.add_column("README", justify="center")
    table.add_column("Status")

    for repo in snapshot.repositories:
        history = repo.history
        status = (
            "[green]ok[/green]" if history.cloned else f"[yellow]{history.skip_reason}[/yellow]"
        )
        table.add_row(
            repo.metadata.name,
            repo.metadata.primary_language or "-",
            str(history.total_commit_count),
            str(len(history.branches)),
            str(len(history.tracked_paths)),
            "yes" if repo.readme else "[red]no[/red]",
            status,
        )
    console.print(table)

    console.print(
        f"[bold]{len(cloned)}[/bold] repos cloned · "
        f"[bold]{total_commits}[/bold] commits parsed · "
        f"[bold]{len(snapshot.excluded_repos)}[/bold] excluded"
    )
    console.print(
        f"  collaboration: {snapshot.collaboration.prs_authored} PRs authored, "
        f"{snapshot.collaboration.prs_merged_to_external_repos} merged to external repos, "
        f"{snapshot.collaboration.prs_reviewed} reviewed"
    )
    activity = snapshot.activity
    console.print(
        f"  activity: {activity.total_contributions} contributions across "
        f"{len(activity.years)} years · last active {activity.last_active_day or 'unknown'}"
    )

    if snapshot.warnings:
        console.print(f"\n[yellow]{len(snapshot.warnings)} warning(s):[/yellow]")
        for warning in snapshot.warnings[:10]:
            console.print(f"  [yellow]•[/yellow] {warning.scope}: {warning.message}")

    store_path = settings.resolved_cache_dir / snapshot.username.lower() / "snapshot.json"
    console.print(f"\nSnapshot saved to [cyan]{store_path}[/cyan]")


@app.command()
def score(
    username: str = typer.Argument(..., help="GitHub login to grade."),
    json_out: bool = typer.Option(False, "--json", help="Emit the report as JSON."),
    rubric_path: Path | None = typer.Option(
        None, "--rubric", help="Custom rubric YAML. Defaults to the packaged rubric."
    ),
    llm: bool = typer.Option(
        False, "--llm", help="Also run the LLM judges for the remaining criteria."
    ),
    refresh_llm: bool = typer.Option(
        False, "--refresh-llm", help="Re-run the judges instead of reusing cached verdicts."
    ),
    report_fmt: str | None = typer.Option(
        None,
        "--report",
        help="Also write a report with THIS rubric: html or md.",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logging."),
) -> None:
    """Grade a cached snapshot. Run `collect` first."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = Settings()
    except Exception as exc:
        console.print(f"[red]Configuration error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    store = FileSnapshotStore(settings.resolved_cache_dir)
    snapshot = store.load(username)
    if snapshot is None:
        console.print(
            f"[red]No snapshot for '{username}'.[/red] Run "
            f"[cyan]ghgrader collect {username}[/cyan] first."
        )
        raise typer.Exit(code=1)

    try:
        rubric = load_rubric(rubric_path or settings.rubric_path)
    except RubricError as exc:
        console.print(f"[red]Rubric error:[/red] {exc}")
        raise typer.Exit(code=2) from exc

    judge_result: JudgeResult | None = None
    if llm or refresh_llm:
        try:
            judge_result = _obtain_verdicts(settings, store, snapshot, rubric, refresh=refresh_llm)
        except JudgeNotConfiguredError as exc:
            console.print(f"[red]LLM judging not configured:[/red] {exc}")
            raise typer.Exit(code=2) from exc
        except JudgeError as exc:
            console.print(f"[red]Judging failed:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    report = grade(snapshot, rubric, judge_result=judge_result)

    if json_out:
        console.print_json(report.model_dump_json())
        return

    _render_report(report)
    if report_fmt:
        console.print()
        _write_report(report, snapshot, judge_result, rubric, report_fmt, None)


def _obtain_verdicts(
    settings: Settings,
    store: FileSnapshotStore,
    snapshot: CandidateSnapshot,
    rubric: Rubric,
    *,
    refresh: bool,
) -> JudgeResult:
    """Return cached verdicts, or run the judges and cache the result."""
    cache_key = fingerprint.verdict_cache_key(rubric)
    if not refresh:
        cached = store.load_verdicts(snapshot.username, cache_key)
        if cached is not None:
            staleness = fingerprint.compare(rubric, cached.criterion_fingerprints)
            if not staleness.is_stale:
                status_console.print(
                    f"[dim]Using cached verdicts ({cached.model}). "
                    "Pass --refresh-llm to re-judge.[/dim]"
                )
                return cached
            # Scoring a stale share against changed anchors would be silently wrong,
            # which is worse than the cost of judging again.
            status_console.print(
                f"[yellow]Rubric changed since these verdicts were cached[/yellow] "
                f"({staleness.describe()}). Re-judging."
            )

    service = build_judge(settings)
    with status_console.status("[cyan]Judging repositories...[/cyan]"):
        result = asyncio.run(service.judge(snapshot, rubric))

    store.save_verdicts(snapshot.username, result, cache_key)
    return result


def _render_report(report: GradeReport) -> None:
    table = Table(title=f"Rubric scores — {report.username}", show_lines=False)
    table.add_column("Criterion", style="cyan", no_wrap=True)
    table.add_column("Score", justify="right")
    table.add_column("Of", justify="right")
    table.add_column("Rubric", justify="right")
    table.add_column("Method")

    for score in report.scores:
        if score.scored:
            value = f"{score.awarded:g}"
            colour = "green" if score.share >= 0.7 else "yellow" if score.share >= 0.4 else "red"
            value = f"[{colour}]{value}[/{colour}]"
            available = f"{score.available:g}"
        else:
            value, available = "[dim]—[/dim]", "[dim]pending[/dim]"
        table.add_row(score.name, value, available, f"{score.max_points:g}", score.method)

    console.print()
    console.print(table)
    if report.is_complete:
        console.print(
            f"[bold]{report.awarded_points:.1f}[/bold] of "
            f"[bold]{report.total_points:g}[/bold] points "
            f"([bold]{report.percentage_of_total:.0f}%[/bold])"
        )
    else:
        console.print(
            f"[bold]{report.awarded_points:.1f}[/bold] of "
            f"[bold]{report.available_points:g}[/bold] assessable points "
            f"([bold]{report.percentage_of_assessed:.0f}%[/bold]) — "
            f"{report.awarded_points:.1f}/{report.total_points:g} of the full rubric, "
            "with some criteria not yet scored"
        )

    console.print("\n[bold]Evidence[/bold]")
    for score in report.scores:
        if not score.scored:
            continue
        console.print(f"  [cyan]{score.name}[/cyan] — {score.awarded:g}/{score.available:g}")
        for line in score.evidence:
            console.print(f"    • {line}")

    if report.flags:
        console.print("\n[bold]Flags for human review[/bold]")
        palette = {"review": "red", "warn": "yellow", "info": "dim"}
        for flag in report.flags:
            colour = palette.get(flag.severity.value, "white")
            console.print(f"  [{colour}]▲ {flag.code}[/{colour}] ({flag.severity.value})")
            console.print(f"    {flag.message}")
            if flag.repos:
                shown = ", ".join(flag.repos[:6])
                extra = f" (+{len(flag.repos) - 6} more)" if len(flag.repos) > 6 else ""
                console.print(f"    [dim]repos: {shown}{extra}[/dim]")

    if report.notes:
        console.print("\n[dim]" + "  ".join(report.notes) + "[/dim]")


@app.command()
def report(
    username: str = typer.Argument(..., help="GitHub login to report on."),
    out: Path | None = typer.Option(
        None, "--out", "-o", help="Output file. Defaults to <username>-report.<ext>."
    ),
    fmt: str = typer.Option("html", "--format", "-f", help="html or md."),
    rubric_path: Path | None = typer.Option(None, "--rubric", help="Custom rubric YAML."),
) -> None:
    """Write a per-candidate report from cached data. Open the HTML and Cmd+P for a PDF."""
    settings = _settings_or_exit()
    store = FileSnapshotStore(settings.resolved_cache_dir)

    snapshot = store.load(username)
    if snapshot is None:
        console.print(
            f"[red]No snapshot for '{username}'.[/red] Run "
            f"[cyan]ghgrader collect {username}[/cyan] first."
        )
        raise typer.Exit(code=1)

    rubric = _load_rubric_or_exit(rubric_path or settings.rubric_path)
    verdicts = _verdicts_or_warn(store, username, rubric)
    graded = grade(snapshot, rubric, judge_result=verdicts)

    _write_report(graded, snapshot, verdicts, rubric, fmt, out)
    if not graded.is_complete:
        console.print(
            "[yellow]Some criteria are unscored.[/yellow] Run "
            f"[cyan]ghgrader score {username} --llm[/cyan] first for the full rubric."
        )
    if fmt == "html":
        console.print("[dim]Open it and press Cmd+P to save a PDF.[/dim]")


@app.command()
def export(
    usernames: list[str] = typer.Argument(
        None, help="Logins to include. Defaults to every cached candidate."
    ),
    out: Path | None = typer.Option(
        None, "--out", "-o", help="CSV file. Defaults to reports/candidates-<rubric>.csv."
    ),
    rubric_path: Path | None = typer.Option(None, "--rubric", help="Custom rubric YAML."),
) -> None:
    """Export a cohort comparison as CSV: one row per candidate, one column per criterion."""
    settings = _settings_or_exit()
    store = FileSnapshotStore(settings.resolved_cache_dir)
    rubric = _load_rubric_or_exit(rubric_path or settings.rubric_path)

    logins = list(usernames or _cached_usernames(settings.resolved_cache_dir))
    if not logins:
        console.print("[red]No cached candidates.[/red] Run [cyan]ghgrader collect[/cyan] first.")
        raise typer.Exit(code=1)

    reports = []
    for login in logins:
        snapshot = store.load(login)
        if snapshot is None:
            console.print(f"[yellow]Skipping {login}: no cached snapshot.[/yellow]")
            continue
        reports.append(
            grade(snapshot, rubric, judge_result=_verdicts_or_warn(store, login, rubric))
        )

    if not reports:
        console.print("[red]Nothing to export.[/red]")
        raise typer.Exit(code=1)

    destination = out or Path(f"reports/candidates-{_slug(rubric.name)}.csv")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(tabular.to_csv(reports, rubric), encoding="utf-8")
    console.print(
        f"Wrote [cyan]{destination}[/cyan] — {len(reports)} candidate(s) "
        f"scored against [bold]{rubric.name}[/bold]"
    )

    incomplete = [r.username for r in reports if not r.is_complete]
    if incomplete:
        console.print(
            f"[yellow]Partial:[/yellow] {', '.join(incomplete)} "
            "(unscored criteria are left blank, not zero)"
        )


def _verdicts_or_warn(store: FileSnapshotStore, username: str, rubric: Rubric):
    """Load cached verdicts, warning if the rubric has changed since they were made.

    Reporting does not spend money, so it uses what is cached rather than re-judging,
    but it must never present a stale score as current.
    """
    verdicts = store.load_verdicts(username, fingerprint.verdict_cache_key(rubric))
    if verdicts is None:
        return None

    staleness = fingerprint.compare(rubric, verdicts.criterion_fingerprints)
    if staleness.is_stale:
        console.print(
            f"[yellow]Warning:[/yellow] {username}'s cached verdicts predate the current "
            f"rubric ({staleness.describe()}). Run "
            f"[cyan]ghgrader score {username} --llm --refresh-llm[/cyan] to re-judge."
        )
    return verdicts


def _write_report(graded, snapshot, verdicts, rubric: Rubric, fmt: str, out: Path | None) -> Path:
    """Render a report and announce which rubric produced it."""
    if fmt not in {"html", "md"}:
        console.print(f"[red]Unknown format '{fmt}'.[/red] Use html or md.")
        raise typer.Exit(code=2)

    content = (
        html_report.render(graded, snapshot, verdicts)
        if fmt == "html"
        else md_report.render(graded)
    )
    destination = out or Path(f"reports/{graded.username}-{_slug(rubric.name)}.{fmt}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")

    # The rubric goes on its own line: wrapped onto the end of the path it was
    # easy to miss, which is how a full-stack report got mistaken for a cloud one.
    console.print(f"Wrote [cyan]{destination}[/cyan]")
    console.print(f"  rubric: [bold]{rubric.name} v{rubric.version}[/bold]")
    return destination


def _slug(name: str) -> str:
    """Filename-safe form of a rubric name.

    The rubric belongs in the default filename: grading one candidate against two
    role rubrics is a normal thing to do, and without it the second run silently
    overwrites the first.
    """
    cleaned = "".join(char if char.isalnum() else "-" for char in name.lower())
    return "-".join(part for part in cleaned.split("-") if part) or "rubric"


def _cached_usernames(cache_dir: Path) -> list[str]:
    """Every candidate with a cached snapshot, alphabetically."""
    if not cache_dir.is_dir():
        return []
    return sorted(
        entry.name for entry in cache_dir.iterdir() if (entry / "snapshot.json").is_file()
    )


def _settings_or_exit() -> Settings:
    try:
        return Settings()
    except Exception as exc:
        console.print(f"[red]Configuration error:[/red] {exc}")
        raise typer.Exit(code=2) from exc


def _load_rubric_or_exit(path: Path | None) -> Rubric:
    try:
        return load_rubric(path)
    except RubricError as exc:
        console.print(f"[red]Rubric error:[/red] {exc}")
        raise typer.Exit(code=2) from exc


rubric_app = typer.Typer(help="Inspect, export, and validate the grading rubric.")
app.add_typer(rubric_app, name="rubric")


def _load_or_exit(path: Path | None) -> Rubric:
    try:
        return load_rubric(path)
    except RubricError as exc:
        console.print(f"[red]Rubric error:[/red] {exc}")
        raise typer.Exit(code=2) from exc


@rubric_app.command("show")
def rubric_show(
    rubric_path: Path | None = typer.Option(
        None, "--rubric", help="Rubric YAML to inspect. Defaults to the packaged rubric."
    ),
) -> None:
    """Print the active rubric: criteria, point split, and stack table."""
    rubric = _load_or_exit(rubric_path)

    table = Table(title=f"{rubric.name} v{rubric.version}")
    table.add_column("Key", style="dim", no_wrap=True)
    table.add_column("Criterion", style="cyan", no_wrap=True)
    table.add_column("Points", justify="right")
    table.add_column("Deterministic", justify="right")
    table.add_column("LLM", justify="right")
    table.add_column("Method")

    for criterion in rubric.criteria:
        table.add_row(
            criterion.key,
            criterion.name,
            f"{criterion.max_points:g}",
            f"{criterion.deterministic_budget:g}" or "—",
            f"{criterion.llm_budget:g}",
            criterion.method.value,
        )
    console.print(table)
    console.print(
        f"[bold]{rubric.total_points:g}[/bold] points total — "
        f"{rubric.deterministic_points:g} deterministic, {rubric.llm_points:g} from the LLM stage"
    )

    stack = Table(title="Stack table")
    stack.add_column("Tier", no_wrap=True)
    stack.add_column("Technology", style="cyan")
    stack.add_column("Weight", justify="right")
    stack.add_column("Detected by")

    for tech in sorted(rubric.stack.technologies, key=lambda t: (t.tier.value, t.label)):
        sources = [
            name
            for name, values in (
                ("languages", tech.languages),
                ("packages", tech.packages),
                ("files", tech.files),
                ("keywords", tech.keywords),
            )
            if values
        ]
        stack.add_row(
            tech.tier.value,
            tech.label,
            f"{rubric.stack.weight_for(tech.tier):g}",
            ", ".join(sources),
        )
    console.print(stack)
    console.print(
        f"Core target: [bold]{rubric.stack.core_target:g}[/bold] "
        f"(sum of core weights) · breadth target: {rubric.stack.breadth_target:g} · "
        f"split {rubric.stack.core_weight:g}/{rubric.stack.breadth_weight:g}"
    )


@rubric_app.command("init")
def rubric_init(
    destination: Path = typer.Argument(..., help="Where to write the editable rubric."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing file."),
) -> None:
    """Write an editable copy of the default rubric."""
    if destination.exists() and not force:
        console.print(
            f"[red]{destination} already exists.[/red] Pass [cyan]--force[/cyan] to overwrite."
        )
        raise typer.Exit(code=1)

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(default_rubric_text(), encoding="utf-8")

    # Band anchors live beside the rubric and are referenced by relative path, so the
    # two must be exported together or the copy will not load.
    guidance_dir = destination.parent / "guidance"
    guidance_dir.mkdir(parents=True, exist_ok=True)
    guidance = default_guidance_files()
    for name, text in sorted(guidance.items()):
        (guidance_dir / name).write_text(text, encoding="utf-8")

    console.print(f"Wrote [cyan]{destination}[/cyan]")
    console.print(
        f"Wrote [cyan]{len(guidance)}[/cyan] guidance files to [cyan]{guidance_dir}/[/cyan]"
    )
    console.print("Edit it, then use it with:")
    console.print(f"  [cyan]ghgrader rubric validate {destination}[/cyan]")
    console.print(f"  [cyan]ghgrader score <username> --rubric {destination}[/cyan]")
    console.print(f"Or set [cyan]GHGRADER_RUBRIC_PATH={destination}[/cyan] to make it the default.")


@rubric_app.command("validate")
def rubric_validate(
    rubric_path: Path = typer.Argument(..., help="Rubric YAML to validate."),
) -> None:
    """Check a rubric file for errors before grading with it."""
    rubric = _load_or_exit(rubric_path)

    console.print(f"[green]Valid.[/green] {rubric.name} v{rubric.version}")
    console.print(
        f"  {len(rubric.criteria)} criteria totalling {rubric.total_points:g} points "
        f"({rubric.deterministic_points:g} deterministic, {rubric.llm_points:g} LLM)"
    )
    core = [t for t in rubric.stack.technologies if t.tier.value == "core"]
    console.print(
        f"  {len(rubric.stack.technologies)} technologies, {len(core)} core "
        f"(core target {rubric.stack.core_target:g})"
    )
    if not core:
        console.print(
            "  [yellow]Warning:[/yellow] no core technologies, so the stack criterion "
            "will award only breadth credit."
        )


if __name__ == "__main__":
    app()
