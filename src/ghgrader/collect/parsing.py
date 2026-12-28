"""Pure parsers for git plumbing output and file selection.

No subprocess calls, no network, no disk. Everything here takes a string and returns
domain models, which is what makes the collector testable without a GitHub token.
"""

from __future__ import annotations

import fnmatch
from datetime import datetime

from ghgrader.models import BranchRef, CommitRecord, FileChange, TagRef

# Record/field separators. ASCII RS (0x1e) and US (0x1f) cannot appear in git
# identity fields and essentially never appear in commit messages.
RECORD_SEP = "\x1e"
FIELD_SEP = "\x1f"

#: Pretty format matching _parse_commit_record's field order. The trailing separator
#: closes the body field so the `--raw` block that follows is cleanly delimited.
GIT_LOG_FORMAT = (
    f"{RECORD_SEP}%H{FIELD_SEP}%P{FIELD_SEP}%an{FIELD_SEP}%ae{FIELD_SEP}%aI"
    f"{FIELD_SEP}%cn{FIELD_SEP}%ce{FIELD_SEP}%cI{FIELD_SEP}%s{FIELD_SEP}%b{FIELD_SEP}"
)

_MIN_FIELDS = 11


def parse_datetime(value: str) -> datetime | None:
    """Parse git's strict-ISO output, tolerating blanks and malformed values."""
    value = value.strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def parse_git_log(output: str) -> list[CommitRecord]:
    """Parse `git log --raw` output produced with GIT_LOG_FORMAT.

    Malformed records are skipped rather than raising: one weird commit in a
    candidate's history should not fail the whole collection run.
    """
    commits: list[CommitRecord] = []
    for chunk in output.split(RECORD_SEP):
        if not chunk.strip():
            continue
        commit = _parse_commit_record(chunk)
        if commit is not None:
            commits.append(commit)
    return commits


def _parse_commit_record(chunk: str) -> CommitRecord | None:
    parts = chunk.split(FIELD_SEP)
    if len(parts) < _MIN_FIELDS:
        return None

    # Fields are positional from the left; the --raw block is always last. Anything
    # between them is the body, which may itself contain separators.
    sha, parents, a_name, a_email, a_date, c_name, c_email, c_date, subject = parts[:9]
    body = FIELD_SEP.join(parts[9:-1])
    raw_block = parts[-1]

    if not sha.strip():
        return None

    return CommitRecord(
        sha=sha.strip(),
        parents=parents.split(),
        author_name=a_name,
        author_email=a_email,
        authored_at=parse_datetime(a_date),
        committer_name=c_name,
        committer_email=c_email,
        committed_at=parse_datetime(c_date),
        subject=subject.strip(),
        body=body.strip(),
        files=parse_raw_file_changes(raw_block),
    )


def parse_raw_file_changes(raw_block: str) -> list[FileChange]:
    """Parse the `:<mode> <mode> <sha> <sha> <status>\\t<path>` lines of --raw output.

    Only tree-level data is involved, so this works on a blob:none partial clone
    without triggering a lazy fetch of file contents.
    """
    changes: list[FileChange] = []
    for line in raw_block.splitlines():
        line = line.rstrip("\n")
        if not line.startswith(":"):
            continue
        meta, _, path_part = line.partition("\t")
        if not path_part:
            continue
        meta_fields = meta.split()
        if not meta_fields:
            continue
        status = meta_fields[-1]
        # Renames/copies emit "old\tnew"; the destination path is what matters.
        path = path_part.split("\t")[-1].strip()
        if not path:
            continue
        changes.append(FileChange(path=path, status=status[:1].upper()))
    return changes


def parse_branch_refs(output: str) -> list[BranchRef]:
    """Parse for-each-ref output of `short-name|object-sha|committer-date`."""
    branches: list[BranchRef] = []
    for line in output.splitlines():
        fields = line.strip().split("|")
        if not fields or not fields[0]:
            continue
        name = fields[0]
        # Remote-tracking refs come back as "origin/main". The remote's symbolic HEAD
        # shortens to a bare "origin" (or "origin/HEAD") and is not a real branch.
        if name.endswith("/HEAD") or "/" not in name:
            continue
        branches.append(
            BranchRef(
                name=name.removeprefix("origin/"),
                tip_sha=fields[1] if len(fields) > 1 else "",
                tip_committed_at=parse_datetime(fields[2]) if len(fields) > 2 else None,
            )
        )
    return branches


def parse_tag_refs(output: str) -> list[TagRef]:
    """Parse `git for-each-ref refs/tags` with name and creation date."""
    tags: list[TagRef] = []
    for line in output.splitlines():
        fields = line.strip().split("|")
        if not fields or not fields[0]:
            continue
        tags.append(
            TagRef(
                name=fields[0],
                tagged_at=parse_datetime(fields[1]) if len(fields) > 1 else None,
            )
        )
    return tags


# ---------------------------------------------------------------------------
# File selection
# ---------------------------------------------------------------------------

_README_CANDIDATES = ("readme.md", "readme.rst", "readme.txt", "readme")

#: Manifests worth reading at HEAD. Matched case-insensitively against the basename,
#: except patterns containing "/" which match the full path.
_MANIFEST_PATTERNS = (
    "requirements*.txt",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "poetry.lock",
    "uv.lock",
    "environment.yml",
    "package.json",
    "tsconfig.json",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "build.gradle",
    "Gemfile",
    "composer.json",
    "*.csproj",
    "Dockerfile*",
    "docker-compose*.y*ml",
    "dbt_project.yml",
    "*.tf",
    "Makefile",
    ".pre-commit-config.yaml",
    ".eslintrc*",
    ".prettierrc*",
    "ruff.toml",
    ".flake8",
)

#: Directories whose contents are vendored or generated and should never be sampled.
_IGNORED_DIR_PARTS = frozenset(
    {
        "node_modules",
        "vendor",
        "dist",
        "build",
        ".venv",
        "venv",
        "env",
        "site-packages",
        "__pycache__",
        ".git",
        ".next",
        ".nuxt",
        "target",
        "bin",
        "obj",
        "coverage",
        ".terraform",
        "migrations",
    }
)


def is_vendored_path(path: str) -> bool:
    """True if a path lives in a dependency, build-output, or generated directory."""
    return any(part in _IGNORED_DIR_PARTS for part in path.split("/"))


def find_readme(paths: list[str]) -> str | None:
    """Return the repo-root README path, preferring markdown."""
    root_files = [p for p in paths if "/" not in p]
    lowered = {p.lower(): p for p in root_files}
    for candidate in _README_CANDIDATES:
        if candidate in lowered:
            return lowered[candidate]
    for lower, original in lowered.items():
        if lower.startswith("readme"):
            return original
    return None


def find_manifests(paths: list[str], limit: int = 25) -> list[str]:
    """Return dependency/config manifest paths, root-level ones first."""
    matches = [path for path in paths if not is_vendored_path(path) and _matches_manifest(path)]
    matches.sort(key=lambda p: (p.count("/"), p.lower()))
    return matches[:limit]


def _matches_manifest(path: str) -> bool:
    basename = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(basename.lower(), pattern.lower()) for pattern in _MANIFEST_PATTERNS)


#: Source extensions worth sampling, by the GitHub language they belong to. Used to
#: prefer files in the repository's primary language when picking readability samples.
_LANGUAGE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "python": (".py",),
    "javascript": (".js", ".jsx", ".mjs"),
    "typescript": (".ts", ".tsx"),
    "vue": (".vue",),
    "go": (".go",),
    "rust": (".rs",),
    "ruby": (".rb",),
    "php": (".php",),
    "java": (".java",),
    "kotlin": (".kt",),
    "c#": (".cs",),
    "c++": (".cpp", ".cc", ".hpp"),
    "c": (".c", ".h"),
    "lua": (".lua",),
    "elixir": (".ex", ".exs"),
    "sql": (".sql",),
    "svelte": (".svelte",),
    "html": (".html",),
    "css": (".css", ".scss"),
    "shell": (".sh",),
}

_ALL_SOURCE_EXTENSIONS = tuple({ext for exts in _LANGUAGE_EXTENSIONS.values() for ext in exts})

#: Generated, minified, or test-fixture files that say nothing about how someone writes
#: code, and would waste the judge's context if sampled.
_NON_REPRESENTATIVE = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".d.ts",
    ".lock",
    "-lock.json",
    ".pb.go",
    "_pb2.py",
    ".generated.ts",
)


def find_source_samples(
    paths: list[str], primary_language: str | None, limit: int = 5
) -> list[str]:
    """Pick source files that best represent how this candidate writes code.

    Prefers the repository's primary language and files under a source directory,
    skipping vendored, generated, and minified paths. Ordering is deterministic so the
    same snapshot always yields the same sample -- a judge score that changed because
    the sample changed would be untraceable.
    """
    preferred = _LANGUAGE_EXTENSIONS.get((primary_language or "").lower(), ())

    candidates = [
        path
        for path in paths
        if path.lower().endswith(_ALL_SOURCE_EXTENSIONS)
        and not is_vendored_path(path)
        and not path.lower().endswith(_NON_REPRESENTATIVE)
    ]

    def rank(path: str) -> tuple[int, int, int, str]:
        lower = path.lower()
        return (
            0 if preferred and lower.endswith(preferred) else 1,
            0 if lower.split("/", 1)[0] in {"src", "app", "lib", "server", "internal"} else 1,
            # Entry points and tests are less representative of everyday style.
            1 if any(part in lower for part in ("test", "__init__", "setup", "conftest")) else 0,
            path,
        )

    candidates.sort(key=rank)
    return candidates[:limit]


def find_doc_files(paths: list[str], limit: int = 50) -> list[str]:
    """Return markdown documentation paths, excluding vendored trees."""
    docs = [
        path
        for path in paths
        if path.lower().endswith((".md", ".rst", ".adoc")) and not is_vendored_path(path)
    ]
    docs.sort(key=lambda p: (p.count("/"), p.lower()))
    return docs[:limit]
