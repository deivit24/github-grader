"""Self-contained HTML report for one candidate.

No external requests, no build step: a single file a reviewer can open, email, or
print. The print stylesheet is deliberate — Cmd+P produces a clean PDF, which is
cheaper and more portable than depending on a PDF toolchain.
"""

from __future__ import annotations

from datetime import datetime
from html import escape
from itertools import groupby

from ghgrader.judge.models import JudgeResult
from ghgrader.models import CandidateSnapshot
from ghgrader.scoring.models import CriterionScore, Flag, GradeReport

#: Score share above which a criterion reads as strong / adequate.
_STRONG = 0.7
_ADEQUATE = 0.4

_SEVERITY_LABEL = {
    "review": "Needs human review",
    "warn": "Worth a look",
    "info": "Context",
}


def render(
    report: GradeReport,
    snapshot: CandidateSnapshot | None = None,
    judge_result: JudgeResult | None = None,
) -> str:
    """Render a complete HTML report."""
    return _PAGE.format(
        title=escape(f"GitHub assessment — {report.username}"),
        css=_CSS,
        header=_header(report),
        summary=_summary(report),
        flags=_flags(report.flags),
        criteria=_criteria(report),
        repositories=_repositories(snapshot, judge_result),
        footer=_footer(report),
    )


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def _header(report: GradeReport) -> str:
    percent = report.percentage_of_total if report.is_complete else report.percentage_of_assessed
    tone = _tone(percent / 100)
    completeness = (
        ""
        if report.is_complete
        else '<p class="caveat">Partial assessment: some criteria could not be scored.</p>'
    )
    return f"""
      <header class="masthead">
        <div class="who">
          <p class="eyebrow">GitHub assessment</p>
          <h1>{escape(report.username)}</h1>
          <p class="meta">
            {escape(report.rubric_name)} v{escape(report.rubric_version)}
            &middot; graded {report.graded_at:%d %b %Y}
            &middot; data collected {report.snapshot_collected_at:%d %b %Y}
          </p>
        </div>
        <div class="headline-score tone-{tone}">
          <span class="score-value">{report.awarded_points:.1f}</span>
          <span class="score-of">of {report.total_points:g}</span>
          <span class="score-pct">{percent:.0f}%</span>
        </div>
      </header>
      {completeness}
    """


def _summary(report: GradeReport) -> str:
    """A compact bar per criterion, grouped by rubric category."""
    sections = []
    for category, scores in groupby(report.scores, key=lambda s: s.category):
        rows = "".join(_summary_row(score) for score in scores)
        sections.append(
            f'<section class="category">'
            f"<h3>{escape(category or 'Uncategorised')}</h3>"
            f'<table class="summary">{rows}</table>'
            f"</section>"
        )
    return "".join(sections)


def _summary_row(score: CriterionScore) -> str:
    if not score.scored:
        return f"""
          <tr class="unscored">
            <th>{escape(score.name)}</th>
            <td class="bar-cell"><div class="bar"><span style="width:0%"></span></div></td>
            <td class="num">not scored</td>
          </tr>"""

    share = score.awarded / score.available if score.available else 0.0
    return f"""
      <tr>
        <th>{escape(score.name)}</th>
        <td class="bar-cell">
          <div class="bar tone-{_tone(share)}"><span style="width:{share * 100:.0f}%"></span></div>
        </td>
        <td class="num">{score.awarded:g} <span class="of">/ {score.max_points:g}</span></td>
      </tr>"""


def _flags(flags: list[Flag]) -> str:
    """Flags come before the detail: they are what a reviewer must act on."""
    if not flags:
        return (
            '<section class="panel"><h2>Flags</h2>'
            '<p class="empty">No flags raised.</p></section>'
        )

    order = {"review": 0, "warn": 1, "info": 2}
    items = []
    for flag in sorted(flags, key=lambda f: order.get(f.severity.value, 9)):
        repos = (
            f'<p class="flag-repos">{escape(", ".join(flag.repos))}</p>' if flag.repos else ""
        )
        items.append(f"""
          <li class="flag sev-{flag.severity.value}">
            <p class="flag-head">
              <span class="badge">{escape(_SEVERITY_LABEL.get(flag.severity.value, ''))}</span>
              <code>{escape(flag.code)}</code>
            </p>
            <p>{escape(flag.message)}</p>
            {repos}
          </li>""")

    return (
        f'<section class="panel"><h2>Flags for human review</h2>'
        f'<ul class="flags">{"".join(items)}</ul></section>'
    )


def _criteria(report: GradeReport) -> str:
    cards = []
    for score in report.scores:
        evidence = "".join(f"<li>{escape(line)}</li>" for line in score.evidence)
        share = score.awarded / score.available if score.available and score.scored else 0.0
        value = (
            f"{score.awarded:g} <span class='of'>/ {score.max_points:g}</span>"
            if score.scored
            else "<span class='of'>not scored</span>"
        )
        cards.append(f"""
          <article class="criterion">
            <div class="criterion-head">
              <h3>{escape(score.name)}</h3>
              <p class="criterion-score tone-{_tone(share)}">{value}</p>
            </div>
            <p class="method">{escape(score.method)}</p>
            <ul class="evidence">{evidence}</ul>
          </article>""")

    return f'<section class="panel"><h2>Evidence</h2>{"".join(cards)}</section>'


def _repositories(
    snapshot: CandidateSnapshot | None, judge_result: JudgeResult | None
) -> str:
    """Which repositories the assessment actually looked at."""
    if snapshot is None:
        return ""

    judged = set(judge_result.judged_repositories) if judge_result else set()
    rows = []
    for repo in snapshot.repositories:
        if not repo.history.cloned:
            continue
        mark = '<span class="judged">judged</span>' if repo.metadata.name in judged else ""
        rows.append(f"""
          <tr>
            <td>{escape(repo.metadata.name)} {mark}</td>
            <td>{escape(repo.metadata.primary_language or "—")}</td>
            <td class="num">{repo.history.total_commit_count}</td>
            <td class="num">{len(repo.history.tracked_paths)}</td>
            <td class="num">{repo.metadata.stargazer_count}</td>
          </tr>""")

    excluded = (
        f'<p class="note">{len(snapshot.excluded_repos)} repositories excluded '
        "(forks, mirrors, empty, or beyond the cap).</p>"
        if snapshot.excluded_repos
        else ""
    )
    return f"""
      <section class="panel">
        <h2>Repositories assessed</h2>
        <table class="repos">
          <thead><tr>
            <th>Repository</th><th>Language</th>
            <th class="num">Commits</th><th class="num">Files</th><th class="num">Stars</th>
          </tr></thead>
          <tbody>{"".join(rows)}</tbody>
        </table>
        {excluded}
      </section>"""


def _footer(report: GradeReport) -> str:
    model = (
        f"LLM criteria judged by <code>{escape(report.judge_model)}</code>. "
        if report.judge_model
        else ""
    )
    notes = " ".join(escape(note) for note in report.notes)
    return f"""
      <footer>
        <p class="disclaimer">
          <strong>Decision support, not a decision.</strong> Every score above is
          traceable to the evidence listed with it. This report is intended to be read
          by a human reviewer who checks the flags and confirms the findings before any
          hiring decision is made. It should not be used to screen candidates
          automatically.
        </p>
        <p class="note">{model}{notes}</p>
        <p class="note">Generated {datetime.now():%d %b %Y at %H:%M} by ghgrader.</p>
      </footer>"""


def _tone(share: float) -> str:
    if share >= _STRONG:
        return "strong"
    if share >= _ADEQUATE:
        return "mid"
    return "weak"


# ---------------------------------------------------------------------------
# Presentation
# ---------------------------------------------------------------------------

_CSS = """
:root {
  --ink: #16181d; --ink-soft: #5b6270; --ink-faint: #8a91a0;
  --bg: #ffffff; --panel: #fbfbfd; --line: #e3e6ec;
  --strong: #1c7c54; --mid: #b0740a; --weak: #b3261e;
  --strong-bg: #e7f4ee; --mid-bg: #fdf3e0; --weak-bg: #fdeceb;
  --accent: #2b3a67;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --ink: #e9ecf2; --ink-soft: #a6adbb; --ink-faint: #7c8494;
    --bg: #14161a; --panel: #1b1e24; --line: #2c313a;
    --strong: #5fd39b; --mid: #e0aa4a; --weak: #f08a82;
    --strong-bg: #17301f; --mid-bg: #32270f; --weak-bg: #33191a;
    --accent: #9fb0e0;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 2.5rem 1.5rem 4rem;
  background: var(--bg); color: var(--ink);
  font: 16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, system-ui, sans-serif;
}
main { max-width: 62rem; margin: 0 auto; }
h1 { font-size: 2.1rem; margin: .15rem 0 .35rem; letter-spacing: -.02em; }
h2 { font-size: 1.05rem; text-transform: uppercase; letter-spacing: .09em;
     color: var(--ink-soft); margin: 0 0 1.1rem; font-weight: 650; }
h3 { font-size: 1rem; margin: 0; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .86em; }

.masthead {
  display: flex; justify-content: space-between; align-items: flex-start;
  gap: 2rem; flex-wrap: wrap;
  padding-bottom: 1.5rem; border-bottom: 3px solid var(--accent); margin-bottom: 2rem;
}
.eyebrow { margin: 0; font-size: .7rem; text-transform: uppercase;
           letter-spacing: .16em; color: var(--ink-faint); font-weight: 650; }
.meta { margin: 0; color: var(--ink-soft); font-size: .86rem; }
.headline-score { text-align: right; line-height: 1; }
.score-value { font-size: 3.4rem; font-weight: 700; letter-spacing: -.03em; }
.score-of { display: block; color: var(--ink-faint); font-size: .8rem; margin-top: .35rem; }
.score-pct { display: inline-block; margin-top: .6rem; padding: .2rem .6rem;
             border-radius: 999px; font-size: .82rem; font-weight: 650; }
.tone-strong .score-pct, .tone-strong.score-pct {
  background: var(--strong-bg); color: var(--strong); }
.tone-mid .score-pct, .tone-mid.score-pct { background: var(--mid-bg); color: var(--mid); }
.tone-weak .score-pct, .tone-weak.score-pct { background: var(--weak-bg); color: var(--weak); }
.caveat { background: var(--mid-bg); color: var(--mid); padding: .7rem 1rem;
          border-radius: 8px; font-size: .9rem; margin: 0 0 1.5rem; }

.category { margin-bottom: 1.6rem; }
.category h3 { font-size: .78rem; text-transform: uppercase; letter-spacing: .07em;
               color: var(--ink-faint); margin-bottom: .5rem; font-weight: 650; }
table { width: 100%; border-collapse: collapse; }
.summary th { text-align: left; font-weight: 500; padding: .4rem .8rem .4rem 0;
              white-space: nowrap; font-size: .92rem; }
.summary td { padding: .4rem 0; }
.bar-cell { width: 55%; }
.bar { background: var(--line); border-radius: 999px; height: 9px; overflow: hidden; }
.bar span { display: block; height: 100%; border-radius: 999px; background: var(--ink-faint); }
.bar.tone-strong span { background: var(--strong); }
.bar.tone-mid span { background: var(--mid); }
.bar.tone-weak span { background: var(--weak); }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap;
       padding-left: .9rem; font-size: .92rem; }
.of { color: var(--ink-faint); font-weight: 400; }
.unscored th, .unscored .num { color: var(--ink-faint); font-style: italic; }

.panel { margin-top: 2.6rem; padding-top: 1.6rem; border-top: 1px solid var(--line); }
.flags { list-style: none; padding: 0; margin: 0; display: grid; gap: .8rem; }
.flag { background: var(--panel); border-left: 4px solid var(--ink-faint);
        border-radius: 0 8px 8px 0; padding: .9rem 1.1rem; }
.flag p { margin: 0 0 .35rem; }
.flag p:last-child { margin-bottom: 0; }
.flag-head { display: flex; align-items: center; gap: .6rem; flex-wrap: wrap; }
.badge { font-size: .68rem; text-transform: uppercase; letter-spacing: .08em;
         font-weight: 700; padding: .15rem .5rem; border-radius: 4px; }
.sev-review { border-left-color: var(--weak); }
.sev-review .badge { background: var(--weak-bg); color: var(--weak); }
.sev-warn { border-left-color: var(--mid); }
.sev-warn .badge { background: var(--mid-bg); color: var(--mid); }
.sev-info { border-left-color: var(--ink-faint); }
.sev-info .badge { background: var(--line); color: var(--ink-soft); }
.flag-repos { color: var(--ink-faint); font-size: .84rem;
  font-family: ui-monospace, Menlo, monospace; }

.criterion { padding: 1rem 0; border-bottom: 1px solid var(--line); }
.criterion:last-child { border-bottom: 0; }
.criterion-head { display: flex; justify-content: space-between; align-items: baseline; gap: 1rem; }
.criterion-score { margin: 0; font-weight: 650;
  font-variant-numeric: tabular-nums; white-space: nowrap; }
.criterion-score.tone-strong { color: var(--strong); }
.criterion-score.tone-mid { color: var(--mid); }
.criterion-score.tone-weak { color: var(--weak); }
.method { margin: .1rem 0 .6rem; font-size: .72rem; text-transform: uppercase;
          letter-spacing: .08em; color: var(--ink-faint); }
.evidence { margin: 0; padding-left: 1.1rem; color: var(--ink-soft); font-size: .93rem; }
.evidence li { margin-bottom: .3rem; }

.repos th { text-align: left; font-size: .72rem; text-transform: uppercase;
            letter-spacing: .07em; color: var(--ink-faint); padding-bottom: .5rem;
            border-bottom: 1px solid var(--line); }
.repos td { padding: .42rem 0; border-bottom: 1px solid var(--line); font-size: .9rem; }
.judged { font-size: .64rem; text-transform: uppercase; letter-spacing: .07em;
          background: var(--strong-bg); color: var(--strong); padding: .1rem .4rem;
          border-radius: 4px; margin-left: .4rem; vertical-align: middle; }
.empty, .note { color: var(--ink-faint); font-size: .86rem; }
footer { margin-top: 3rem; padding-top: 1.5rem; border-top: 1px solid var(--line); }
.disclaimer { background: var(--panel); border-radius: 8px; padding: 1rem 1.2rem;
              font-size: .89rem; color: var(--ink-soft); }
.disclaimer strong { color: var(--ink); }

/* Cmd+P produces the PDF, so no PDF toolchain is needed. */
@media print {
  :root { --bg: #fff; --panel: #f7f7f9; --line: #d8dbe2; --ink: #000; --ink-soft: #333; }
  body { padding: 0; font-size: 11pt; }
  .panel, .criterion, .flag, section.category { break-inside: avoid; }
  .masthead { break-after: avoid; }
  h2 { break-after: avoid; }
}
"""

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<main>
{header}
{summary}
{flags}
{criteria}
{repositories}
{footer}
</main>
</body>
</html>
"""
