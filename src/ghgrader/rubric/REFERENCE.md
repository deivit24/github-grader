# Rubric reference

Complete field reference for `default.yaml` and the `guidance/` markdown it points at.

This describes what each field *is*. For how to export and edit a rubric, and why the
scoring model is shaped this way, see the project README.

---

## Files

| Path | Contents |
| --- | --- |
| `default.yaml` | The rubric: criteria, stack table, thresholds |
| `guidance/*.md` | Band anchors for each judged criterion, one file per criterion |

`guidance_file` paths are resolved **relative to the directory holding the rubric**, so
a rubric and its guidance travel together. `ghgrader rubric init` exports both.

The rubric has four top-level keys:

| Key | Type | Required | Description |
| --- | --- | --- | --- |
| `name` | string | no | Shown in reports. Default `GitHub Scoring Rubric` |
| `version` | string | no | Shown in reports. Default `1.0` |
| `criteria` | list | **yes** | At least one criterion |
| `stack` | mapping | no | Technology table. Defaults apply if omitted |
| `thresholds` | mapping | no | Deterministic tuning knobs. Defaults apply if omitted |

Unknown keys are rejected at any level, so a typo fails loudly rather than being
silently ignored.

---

## Criteria

`total_points` is derived by summing every criterion's `max_points`. Adding or removing
a row rescales the rubric automatically; no total is written down anywhere.

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `key` | string | **yes** | — | Stable identifier. Used in CSV column headers and by the scorers |
| `name` | string | **yes** | — | Display name in reports |
| `category` | string | no | `""` | Grouping heading in reports |
| `max_points` | number > 0 | **yes** | — | This criterion's share of the rubric |
| `method` | enum | **yes** | — | `deterministic`, `llm`, or `hybrid` |
| `deterministic_points` | number ≥ 0 | hybrid only | `0` | Points the deterministic stage may award |
| `llm_points` | number ≥ 0 | hybrid only | `0` | Points the judging stage may award |
| `scope` | enum | LLM points only | `null` | `repository` or `profile` |
| `guidance` | string | LLM points only | `""` | Band anchors, written inline |
| `guidance_file` | string | LLM points only | `null` | Path to a markdown file of band anchors |
| `aggregation` | enum | no | `mean` | `mean` or `best`. Repository scope only |
| `best_of` | integer ≥ 1 | no | `3` | Repositories averaged when `aggregation: best` |

### `method`

| Value | Scored by | Notes |
| --- | --- | --- |
| `deterministic` | Measured facts only | Fully repeatable. Ignores `scope` and `guidance` |
| `llm` | The judging stage only | Requires `scope` and guidance |
| `hybrid` | Both stages | `deterministic_points + llm_points` must equal `max_points` |

A deterministic criterion is only scored if a scorer exists for its `key`. Adding a new
`deterministic` criterion to the YAML does **not** create a scorer for it; that requires
Python. Adding a new `llm` criterion requires no Python at all.

### `scope`

| Value | Judged | Combined |
| --- | --- | --- |
| `repository` | Once per selected repository | By `aggregation` |
| `profile` | Once for the whole account | Used directly |

### `aggregation`

Applies only to `repository` scope.

| Value | Behaviour | Suits |
| --- | --- | --- |
| `mean` | Average across every judged repository | Habits, where consistency is the signal: commit hygiene, readability, README quality |
| `best` | Average of the top `best_of` repositories | Capabilities, where the question is what the candidate *can* do: solution complexity |

### `guidance`

The band anchors the model applies. Supply **either** `guidance` (inline) **or**
`guidance_file` (a path); setting both is rejected.

Guidance is free text. By convention each file names the criterion, states what is being
assessed, and defines the 1.0 / 0.75 / 0.5 / 0.25 / 0.0 bands:

```
Code Readability — consistent formatting, naming, and useful comments.
  1.0  Consistent style throughout; names reveal intent; comments explain WHY.
  0.75 Clean and consistent; naming good; comments sparse but adequate.
  0.5  Readable but inconsistent: mixed conventions, some unclear names.
  0.25 Hard to follow. Cryptic names, dead code left in place.
  0.0  Unreadable, or nothing but generated/boilerplate code.
Judge only the source samples shown. If no source was sampled, score 0.0 and say so.
```

The judge returns a **share** from 0.0 to 1.0. Points are computed afterwards as
`share × llm_budget`, so guidance never mentions point values — the model is not told
what a criterion is worth.

### Validation

A criterion is rejected when:

- `method: hybrid` and `deterministic_points + llm_points ≠ max_points`
- `method` is not `hybrid` but a point split is set
- the criterion has LLM points and no `scope`
- the criterion has LLM points and no `guidance` or `guidance_file`
- both `guidance` and `guidance_file` are set
- `guidance_file` cannot be read
- `key` duplicates another criterion

---

## Stack table

Scores the `stack_proficiency` criterion. Two components, weighted:

```
core_share    = min(1, core_credit    / core_target)
breadth_share = min(1, (adjacent_credit + other_credit) / breadth_target)

awarded = max_points × (core_weight × core_share + breadth_weight × breadth_share)
```

`core_target` is **derived**: the sum of the `core` tier weight across every core
technology. Removing a core technology lowers the target, so full marks stay reachable.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `tier_weights` | mapping | `core: 1.0, adjacent: 0.7, other: 0.3` | Credit multiplier per tier. All three tiers must be present |
| `breadth_target` | number > 0 | `2.5` | Adjacent + other credit that saturates the breadth component |
| `max_other_credit` | number ≥ 0 | `0.9` | Cap on `other`-tier credit, so a tail of one-off languages cannot outweigh the job's stack |
| `core_weight` | 0–1 | `0.75` | Weight of core coverage |
| `breadth_weight` | 0–1 | `0.25` | Weight of breadth. Must sum with `core_weight` to exactly 1.0 |
| `technologies` | list | — | The technology entries below |

### Technology entries

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `key` | string | **yes** | Stable identifier. Must be unique |
| `label` | string | **yes** | Display name in evidence |
| `tier` | enum | **yes** | `core`, `adjacent`, or `other` |
| `languages` | list | one of these four | GitHub language names |
| `packages` | list | one of these four | Dependency names found in manifests |
| `files` | list | one of these four | Globs against tracked paths. Contains `/` → full path; otherwise file name |
| `keywords` | list | one of these four | Substrings of repo topics, description, or name |

An entry with none of the four detection lists is rejected: it could never match.

### How detection works

For each repository, the first matching rule wins, in this order:

| Order | Rule | Matched against | Matching |
| --- | --- | --- | --- |
| 1 | `languages` | GitHub's per-repo language list | Exact, case-insensitive |
| 2 | `packages` | Concatenated manifest contents | Word boundaries — `react` does **not** match `preact` |
| 3 | `files` | Tracked paths at HEAD | `fnmatch` glob, case-insensitive. A pattern containing `/` matches the **full repo-relative path** (`.github/workflows/*`); a bare pattern matches the **file name** at any depth (`Dockerfile`) |
| 4 | `keywords` | Topics + description + repo name | Substring, case-insensitive |

Manifests read include `requirements*.txt`, `pyproject.toml`, `package.json`, `go.mod`,
`Cargo.toml`, `Dockerfile*`, `dbt_project.yml`, `*.tf`, and similar. Vendored paths
(`node_modules/`, `.venv/`, `dist/`) are never matched.

### Credit per technology

A detected technology is either **strong** or **present**:

| Level | Condition (any) | Credit |
| --- | --- | --- |
| strong | primary language of ≥ 1 repository, **or** detected in ≥ 3 repositories, **or** ≥ 100 000 bytes of that language | `tier_weight × 1.0` |
| present | detected, but none of the above | `tier_weight × 0.5` |

A single `requirements.txt` line therefore counts as *present*, not *strong*. Depth
requires breadth of use.

### Example

```yaml
stack:
  tier_weights: {core: 1.0, adjacent: 0.7, other: 0.3}
  breadth_target: 2.5
  max_other_credit: 0.9
  core_weight: 0.75
  breadth_weight: 0.25

  technologies:
    - key: python
      label: Python
      tier: core
      languages: [python]

    - key: sql
      label: SQL / data modelling
      tier: core
      languages: [sql, plpgsql, tsql]
      packages: [sqlalchemy, psycopg, alembic, snowflake, duckdb, dbt-core]
      files: [dbt_project.yml, "*.sql"]

    - key: vue_svelte
      label: Vue / Svelte / Angular
      tier: adjacent
      languages: [vue, svelte]
      packages: [vue, nuxt, svelte, "@sveltejs/kit"]

    - key: go
      label: Go
      tier: other
      languages: [go]
```

That table has two `core` entries, so `core_target` is `1.0 + 1.0 = 2.0`.

Take a candidate strong in Python and in Vue and Go, with no SQL evidence anywhere, and
a `stack_proficiency` criterion worth 20 points:

```
core_credit    = 1.0 (python, strong)             ->  core_share    = 1.0 / 2.0 = 0.50
adjacent+other = 0.7 (vue) + 0.3 (go)      = 1.0  ->  breadth_share = 1.0 / 2.5 = 0.40
awarded        = 20 × (0.75 × 0.50 + 0.25 × 0.40) = 20 × 0.475      = 9.5
```

Half the core stack and moderate breadth earns just under half the points. Note that
saturating breadth alone would cap the score at `20 × 0.25 = 5.0`: breadth can never
substitute for the core stack.

---

## Thresholds

Tuning knobs for the deterministic scorers. Never reach the model.

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `big_dump_file_count` | integer > 0 | `50` | A non-initial commit touching more files than this is flagged as a big dump |
| `single_dump_tree_share` | 0–1 | `0.8` | Share of the file tree in the initial commit that reads as a wholesale upload |
| `single_dump_max_commits` | integer > 0 | `5` | Combined with the above: few commits *and* a near-complete first commit |
| `burst_ratio_threshold` | 0–1 | `0.9` | Share of commits inside one 24-hour window before the history reads as a burst |
| `min_descriptive_subject_chars` | integer ≥ 0 | `15` | Commit subjects shorter than this count as terse |
| `generic_messages` | list | see below | Subjects conveying nothing. Compared lowercased, punctuation stripped |
| `secret_file_patterns` | list | see below | Filename globs that commonly hold credentials |
| `secret_file_exempt_suffixes` | list | `.example .sample .template .dist .md` | Suffixes exempt from the secret check |

`generic_messages` defaults include `update`, `fix`, `fix stuff`, `wip`, `changes`,
`final`, `asdf`, and `.`.

`secret_file_patterns` defaults include `.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa`,
`credentials.json`, `secrets.y*ml`, `.npmrc`, and `.pypirc`.

Secret files are detected across the **whole history**, not just at HEAD: a `.env` added
and later deleted still leaked. Detection raises a review flag for a human; it never
deducts points automatically.

---

## Worked example: adding a judged criterion

Two files, no Python.

**1.** Add the row to `criteria` in `default.yaml`:

```yaml
  - key: testing_discipline
    name: Testing Discipline
    category: 1. Repository Structure & Code Hygiene
    max_points: 6
    method: llm
    scope: repository
    aggregation: mean
    guidance_file: guidance/testing_discipline.md
```

**2.** Write `guidance/testing_discipline.md`:

```
Testing Discipline — does this repository actually test its own behaviour?
  1.0  A real test suite covering the core logic, runnable from the manifest,
       with tests that would fail if the behaviour broke.
  0.75 Meaningful tests over the important paths, if incomplete.
  0.5  Some tests, but shallow or covering only trivial cases.
  0.25 A token test file, or scaffolding left from a framework template.
  0.0  No tests at all.
Judge from the file tree and manifests: a tests/ directory, a test runner in the
dependency list, and test files whose names map to real modules.
```

**3.** Validate and run:

```bash
ghgrader rubric validate default.yaml
ghgrader score <username> --llm
```

The rubric total rises by 6, the criterion appears in reports and as a CSV column, and
the judge scores it against the new anchors.

---

## Which edits invalidate cached verdicts

Verdicts are cached as shares, so most edits reuse them. Each judged criterion's `scope`
and guidance are fingerprinted into the cache; a mismatch is detected automatically.

| Edit | Re-judge |
| --- | --- |
| `max_points`, `deterministic_points`, `llm_points` | No |
| `aggregation`, `best_of` | No |
| Deleting a criterion | No |
| Anything under `stack` or `thresholds` | No |
| `guidance` or `guidance_file` contents | **Yes** |
| `scope` | **Yes** |
| Adding a judged criterion | **Yes** |

`ghgrader score --llm` re-judges automatically when it detects a mismatch. `report` and
`export` warn instead, since they never spend money.
