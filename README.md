# ghgrader

Automated grading of GitHub profiles against a hiring rubric. Paste a username, get a
scored report with evidence for every point awarded.

Built to be driven from a CLI now and wrapped in a FastAPI service later: all logic
lives in service classes with injected dependencies, and the entry points are thin.

## Status

| Stage | What it does | State |
| --- | --- | --- |
| 1. Collect | Pull profile, activity, collaboration, and full commit history into a cached snapshot | **done** |
| 2. Score | Deterministic scoring of 47 of the 90 points, with evidence and smell flags | **done** |
| 3. Judge | LLM scoring for the 43 points that need reading comprehension, via LiteLLM | **done** |
| 4. Report | HTML per candidate, CSV per cohort, Markdown for pasting | **done** |
| 5. API | FastAPI wrapper over the same services | planned |

### Points by stage

| Criterion | Deterministic | LLM | Rubric |
| --- | ---: | ---: | ---: |
| Repository Organization | 4 | 6 | 10 |
| Commit Hygiene | 12 | 13 | 25 |
| Code Readability | — | 5 | 5 |
| Language/Framework Proficiency | 15 | — | 15 |
| Solution Complexity | — | 10 | 10 |
| Collaboration Practices | 7 | — | 7 |
| Compliance Readiness | 5 | — | 5 |
| README Quality | — | 3 | 3 |
| Comments & Internal Docs | 1 | 2 | 3 |
| Profile Presentation | 1 | 2 | 3 |
| Recency of Activity | 1 | — | 1 |
| Showcased Projects | — | 1 | 1 |
| Starred Projects | 1 | 1 | 2 |
| **Total** | **47** | **43** | **90** |

## Setup

```bash
uv sync
cp .env.example .env     # then add your GitHub token
```

The token needs **public read access only** — `public_repo` and `read:user` on a
classic PAT, or a fine-grained token with public repository read. A token is required
even for public data because GitHub's GraphQL API rejects unauthenticated requests.

## Usage

```bash
uv run ghgrader collect octocat                  # fetch and cache a snapshot
uv run ghgrader collect octocat --refresh        # ignore the cached snapshot
uv run ghgrader score octocat                    # deterministic scoring only (free)
uv run ghgrader score octocat --llm              # + LLM judges, full 90 points
uv run ghgrader score octocat --llm --refresh-llm  # re-judge instead of reusing verdicts
uv run ghgrader score octocat --json             # machine-readable report

uv run ghgrader score octocat --llm --report html  # score AND report, one rubric
uv run ghgrader report octocat                   # regenerate a report from cache
uv run ghgrader report octocat --format md       # Markdown, for Slack or a hiring doc
uv run ghgrader export --out cohort.csv          # every cached candidate, one row each
```

`--llm` needs `GHGRADER_LITELLM_BASE_URL`, `GHGRADER_LITELLM_API_KEY`, and
`GHGRADER_JUDGE_MODEL` in `.env`. Verdicts are cached to
`~/.cache/ghgrader/<username>/verdicts.json`, so re-scoring after a rubric change never
re-spends on the model — only `--refresh-llm` does.

Snapshots land in `~/.cache/ghgrader/<username>/snapshot.json`, with clones alongside
in `repos/`. Collection is the slow, rate-limited stage; scoring reads only the cached
snapshot, so re-grading after a rubric change costs nothing.

## Reports

Three formats, because a hiring process has two different moments:

| Format | For | Command |
| --- | --- | --- |
| **HTML** | The report a reviewer reads: score bars, evidence, flags | `ghgrader report <user>` |
| **CSV** | Cohort comparison — sort, shortlist, paste into a tracker | `ghgrader export` |
| **Markdown** | Pasting into Slack, Notion, or a hiring doc | `ghgrader report <user> -f md` |

**There is no PDF exporter, deliberately.** `weasyprint` needs system libraries
(`pango`, `cairo`) on every machine that runs it, for something a print stylesheet
already does. Open the HTML, press Cmd+P, get a clean 10-page PDF — verified. That
keeps the tool installable with nothing but `uv sync`.

The HTML is a single self-contained file: no CDN, no fonts, no scripts. It emails,
opens offline, and renders in light or dark. All model-authored text is escaped, since
evidence strings come from an LLM and must never render as markup.

In the CSV, an unscored criterion is **blank, not zero** — a zero would read as
"assessed and found wanting" when nothing was assessed at all.

Both carry the same footer: scores are decision support traceable to their evidence,
for a human reviewer to check, not an automatic screen.

## Does editing the rubric require re-judging?

Usually not. Verdicts are cached as **shares (0.0–1.0)**, and points are computed at
scoring time as `share × llm_budget`, so most edits reuse the cache for free:

| Edit | Re-judge? | Why |
| --- | --- | --- |
| Change `max_points` or a hybrid split | **No** | Points are applied to the share afterwards |
| Change `aggregation` / `best_of` | **No** | Repositories combine at scoring time |
| Delete a criterion | **No** | It simply stops being scored |
| Edit the stack table or thresholds | **No** | Deterministic only; never reaches the judge |
| **Edit a `guidance_file`** | **Yes** | The share was produced against different anchors |
| **Change a criterion's `scope`** | **Yes** | It would be judged at a different level |
| **Add a judged criterion** | **Yes** | No verdict exists for it |

You do not have to track this yourself. Each judged criterion's scope and band anchors
are fingerprinted into the verdict cache, so a stale verdict is detected rather than
silently rescored:

```
$ ghgrader score alice --llm
Rubric changed since these verdicts were cached (guidance or scope changed for:
code_readability). Re-judging.
```

`score --llm` re-judges automatically — scoring a stale share against changed anchors
would be silently wrong, which is worse than the cost of judging again. `report` and
`export` never spend money, so they warn instead and tell you the command to run.

Point values are deliberately **excluded** from the fingerprint. Re-weighting a
criterion from 10 to 20 points is the most common edit and must stay free.

### Keeping the rubric consistent

`score` and `report` are separate commands with separate `--rubric` flags. Scoring
against one rubric and then running `report` without repeating the flag produces a
report for whichever rubric `report` defaulted to — the packaged `default.yaml`, or
whatever `GHGRADER_RUBRIC_PATH` points at.

Use `score --report` to do both in one invocation, which cannot mix them:

```bash
uv run ghgrader score alice --rubric src/ghgrader/rubric/cloud.yaml --llm --report html
```

Every report names its rubric on write and in the document itself, and the default
filename carries it (`alice-cloud-automation-engineer.html`).

## Customising the rubric

The rubric is **data, not code**. Criteria, point values, the stack table, and every
threshold live in a YAML file — no Python changes needed to retune grading.

```bash
uv run ghgrader rubric show                        # inspect the active rubric
uv run ghgrader rubric init my-rubric.yaml         # export the YAML + guidance/
uv run ghgrader rubric validate my-rubric.yaml     # check it before grading
uv run ghgrader score <username> --rubric my-rubric.yaml
```

Set `GHGRADER_RUBRIC_PATH=./my-rubric.yaml` to make a custom rubric the default.

**Full field reference:** [`src/ghgrader/rubric/REFERENCE.md`](src/ghgrader/rubric/REFERENCE.md)
— every criterion and stack field, the scoring formula, detection rules, and a
worked example.

What you can change by editing the YAML:

| Change | How |
| --- | --- |
| Retune a point value | Edit `max_points` (and the hybrid split, which must still sum) |
| Drop a criterion | Delete its block — the total rescales automatically |
| Remove a technology | Delete it from `stack.technologies` |
| Reweight a technology | Change its `tier` (`core` / `adjacent` / `other`) |
| Add a technology | Append an entry with at least one detection rule |
| Change transferable credit | Edit `stack.tier_weights` |
| Retune dump/burst/message detection | Edit `thresholds` |
| Retune what the judge rewards | Edit the criterion's `guidance_file` markdown |
| Add a **judged** criterion | Add the row with `scope` + `guidance_file`, write the markdown |

### Judged criteria are data too

Band anchors are not in Python. Each judged criterion declares where it is assessed
and where its anchors live:

```yaml
  - key: testing_discipline
    name: Testing Discipline
    max_points: 6
    method: llm
    scope: repository            # or `profile`
    guidance_file: guidance/testing_discipline.md
```

`guidance/testing_discipline.md` holds the bands the model applies:

```
Testing Discipline — does this repository actually test its own behaviour?
  1.0  A real test suite covering the core logic, runnable from the manifest...
  0.5  Some tests, but shallow or covering only trivial cases.
  0.0  No tests at all.
```

That is the whole change — **no Python edit** — and the criterion is judged on the
next run:

```
Testing Discipline             0.87 / 6
  Mean across 10 repositories judged.
  Strongest: techpath-api (70%) — Real test suite present with Jest configured
  and tests covering unit and integration paths...
```

`scope` and `guidance` are **validated at load**, so a judged criterion can never be
asked for and then silently left unscored:

```
Rubric error: criterion 'team_fit' has 5 LLM points, so it needs
`scope: repository` or `scope: profile` and `guidance` text or a `guidance_file` path
```

Guidance can also be written inline with `guidance: |` instead of a file. Paths resolve
relative to the rubric, so a rubric and its guidance travel together —
`ghgrader rubric init` exports both.

### Worked example: Power Platform

Power Automate flows live in the Power Platform admin center, not in git, so almost no
candidate can evidence them. Left in the `core` tier, that slice is unreachable for
nearly everyone. Deleting the `power_automate` entry rescales `core_target` from 5.0 to
4.0 automatically, so full marks stay reachable:

```
with power_automate:     Language/Framework Proficiency  12.75 / 15
without power_automate:  Language/Framework Proficiency  15    / 15
```

Nothing is hard-coded to 5 core technologies — the target is derived by summing the
core tier weights, so adding or removing entries always rescales correctly.

### Validation

Rubrics are validated on load and unknown keys are **rejected**, so a typo fails loudly
rather than silently changing how candidates are graded:

```
$ ghgrader rubric validate broken.yaml
Rubric error: broken.yaml: 1 problem in the rubric:
  criteria.1: criterion 'commit_hygiene': deterministic_points + llm_points (18)
              must equal max_points (25)
```

## Design

```
cli.py                     thin handler (api.py will sit beside it)
  ├─ CandidateCollector    service: orchestration only
  │    ├─ GitHubApi        port -> GitHubClient   (GraphQL + REST search)
  │    ├─ RepoReader       port -> GitRepoReader  (git subprocess)
  │    └─ SnapshotStore    port -> FileSnapshotStore
  │  parsing.py            pure: git output -> models
  │  mapping.py            pure: API payloads -> models
  └─ scoring.service.grade  pure: snapshot -> GradeReport
       metrics.py          pure: measures facts ("median 2 files per commit")
       deterministic.py    pure: turns facts into points and evidence
  └─ JudgeService          service: LLM judging
       JudgeClient         port -> LiteLLMJudgeClient
       context.py          pure: snapshot -> token-budgeted evidence bundle
       prompts.py          pure: band anchors + response schema
       aggregate.py        pure: verdicts -> per-criterion shares
     rubric/               validated config: criteria, weights, stack table, thresholds
       default.yaml        the editable rubric definition
```

Measurement is separate from judgement: `metrics.py` decides what is *true*,
`deterministic.py` decides what it is *worth*. Thresholds can be retuned without
touching measurement code, and `rubric/default.yaml` is the only file to edit when the
rubric or the target stack changes — no scorer hard-codes a point value or a
technology name. The rubric is injected into `grade()`, so the future API can accept a
per-role rubric per request without any global state.

Each I/O boundary is a `Protocol`, so the whole pipeline runs in tests against fakes
with no network. Parsing and mapping are pure functions, which is where most of the
behaviour — and most of the test coverage — lives.

### Why partial clones

Repositories are cloned with `--filter=blob:none`. The complete commit graph and all
trees arrive; file *contents* arrive only for the checked-out HEAD. `git log --raw`
reports which files each commit touched using tree data alone, so full commit-hygiene
analysis works without downloading history's blobs.

Measured on `pallets/click`: 3,320 commits in a 3.1 MB clone, with 1,500 commits and
their file lists parsed in 0.04s. History reads set `GIT_NO_LAZY_FETCH=1`, so a
partial clone fails loudly rather than silently re-downloading blobs.

The tradeoff: per-commit line counts (`--numstat`) *do* need blobs and are unavailable
in this mode. File-count-per-commit is what the "big dumps of files" check needs, so
this is deliberate. Set `GHGRADER_CLONE_MODE=full` when line counts or secret scanning
of deleted files are required.

### What gets excluded

Forks and mirrors are dropped before cloning — the rubric says to ignore forks, and a
mirror's commit history belongs to someone else and would corrupt the hygiene score.
Empty repos are dropped too. Every exclusion is recorded in `snapshot.excluded_repos`
with its reason, so the report can show what was skipped rather than hiding it.

Collection failures degrade instead of aborting: if the activity query fails, that
criterion loses its input and a `CollectionWarning` is recorded, but the rest of the
snapshot still collects.

### How LLM scores stay reproducible

A hiring score that changes between runs is indefensible, so four things constrain it:

- **Band anchors.** Every judged criterion defines what 0.0 / 0.25 / 0.5 / 0.75 / 1.0
  look like in `prompts.py`. The model matches a band rather than inventing a number.
- **Temperature 0** by default.
- **Forced structured output.** Scores arrive through a tool call validated against a
  JSON Schema, never parsed out of prose.
- **An array schema, not sibling fields.** Verdicts are one array with `minItems`,
  because a model will half-fill six sibling object fields and stop. Measured on Haiku:
  sibling objects returned all criteria for 2 of 4 repositories; an array with a length
  constraint returned 5 of 5. Splitting into two smaller calls was *worse* (1 of 4).
- **A completeness check with retry.** The client verifies every requested criterion
  came back and retries with a specific nudge if not. Anything still missing is recorded
  in `errors` — a partial judgement never reports as a complete one.
- **Required evidence.** Each score must cite files, directories, or commit subjects,
  so a reviewer can check it.

Judging is split by stage so the two halves never double-count: the prompt tells the
judge that cadence and commit size were already measured deterministically, and asks it
to score only message quality and message-to-file coherence.

Repository selection is deterministic (pinned first, then most commits), so re-judging
an unchanged snapshot sends the same repositories. A criterion the judge fails to return
is marked **unscored** rather than silently awarded zero — and for a hybrid criterion the
deterministic half it already earned is preserved.

Measured drift across two independent judging runs of the same snapshot:

```
total          61.96 -> 61.73   0.23 pts   0.3% of the rubric
worst criterion                 0.12 pts
11 of 13 criteria               identical
```

### Aggregation: habit vs capability

Per-repository verdicts combine differently depending on what the criterion asks:

- `mean` — commit hygiene, readability, README quality. These are *habits*, so
  consistency across repositories is the signal.
- `best` — solution complexity. This is a *capability* question ("can they build real
  systems?"), answered by their strongest work rather than dragged down by old
  coursework.

Set per criterion in the rubric YAML via `aggregation` and `best_of`.

## Development

```bash
uv run pytest
uv run ruff check src tests
uv run ruff format src tests
```

Tests need no token and no network. `test_git_reader.py` runs real `git` commands
against repositories built in a temp directory, because the log format string and the
parser have to agree and only real git output proves that.

## Intended use

This produces decision *support* for a human reviewer, not an automated hiring
decision. Every score carries its evidence so a reviewer can check it. Jurisdictions
including NYC (Local Law 144) regulate automated employment decision tools; keep a
person in the loop and keep the evidence trail.
