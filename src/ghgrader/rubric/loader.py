"""Loading and validating rubric YAML, including external guidance files."""

from __future__ import annotations

import logging
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ghgrader.rubric.models import Rubric

logger = logging.getLogger(__name__)

DEFAULT_RESOURCE = "default.yaml"
GUIDANCE_DIR = "guidance"


class RubricError(ValueError):
    """A rubric file is missing, unparseable, or invalid."""


def load_rubric(path: Path | str | None = None) -> Rubric:
    """Load a rubric from `path`, or the packaged default when path is None."""
    if path is None:
        return default_rubric()

    file = Path(path).expanduser()
    if not file.is_file():
        raise RubricError(f"Rubric file not found: {file}")

    return parse_rubric(file.read_text(encoding="utf-8"), source=str(file), base_dir=file.parent)


@lru_cache(maxsize=1)
def default_rubric() -> Rubric:
    """The rubric shipped with the package."""
    return parse_rubric(
        default_rubric_text(), source="<packaged default>", base_dir=packaged_rubric_dir()
    )


def packaged_rubric_dir() -> Path:
    """Directory holding the packaged rubric and its guidance files."""
    return Path(str(resources.files("ghgrader.rubric")))


def default_rubric_text() -> str:
    """Raw YAML of the packaged default, for `rubric init` to copy."""
    return resources.files("ghgrader.rubric").joinpath(DEFAULT_RESOURCE).read_text(encoding="utf-8")


def default_guidance_files() -> dict[str, str]:
    """Packaged guidance markdown, keyed by filename, for `rubric init` to copy."""
    directory = resources.files("ghgrader.rubric").joinpath(GUIDANCE_DIR)
    return {
        entry.name: entry.read_text(encoding="utf-8")
        for entry in directory.iterdir()
        if entry.name.endswith(".md")
    }


def parse_rubric(text: str, *, source: str = "<string>", base_dir: Path | None = None) -> Rubric:
    """Parse and validate rubric YAML, raising RubricError with a readable message.

    `guidance_file` paths are resolved relative to `base_dir` -- the directory holding
    the rubric -- so a rubric and its guidance travel together as one unit.
    """
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RubricError(f"{source}: invalid YAML — {exc}") from exc

    if not isinstance(raw, dict):
        raise RubricError(f"{source}: expected a YAML mapping at the top level")

    _inline_guidance_files(raw, base_dir, source)

    try:
        return Rubric.model_validate(raw)
    except ValidationError as exc:
        raise RubricError(f"{source}: {_format_errors(exc)}") from exc


def _inline_guidance_files(raw: dict[str, Any], base_dir: Path | None, source: str) -> None:
    """Replace each `guidance_file` with the file's contents before validation."""
    for criterion in raw.get("criteria") or []:
        if not isinstance(criterion, dict):
            continue
        relative = criterion.get("guidance_file")
        if not relative:
            continue
        if criterion.get("guidance"):
            raise RubricError(
                f"{source}: criterion '{criterion.get('key')}' sets both `guidance` and "
                "`guidance_file`; use one or the other"
            )
        if base_dir is None:
            raise RubricError(
                f"{source}: criterion '{criterion.get('key')}' uses `guidance_file`, "
                "which needs a rubric loaded from a file path"
            )

        target = (base_dir / relative).resolve()
        try:
            criterion["guidance"] = target.read_text(encoding="utf-8")
        except OSError as exc:
            raise RubricError(
                f"{source}: criterion '{criterion.get('key')}' points at guidance file "
                f"'{relative}', which could not be read ({exc.strerror})"
            ) from exc


def _format_errors(exc: ValidationError) -> str:
    """Render pydantic errors as something a rubric author can act on."""
    lines = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"]) or "(root)"
        lines.append(f"  {location}: {error['msg']}")
    count = len(lines)
    header = f"{count} problem{'s' if count != 1 else ''} in the rubric:"
    return "\n".join([header, *lines])
