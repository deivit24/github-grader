"""Application settings.

Loaded once at the edge (CLI / API startup) and injected downward. Nothing in the
service or collection layers reads the environment directly.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class CloneMode(StrEnum):
    """How much of each repository to download.

    PARTIAL uses a blob:none partial clone: the full commit graph and all trees
    arrive, but file contents only for the checked-out HEAD. That is everything the
    commit-hygiene and structure metrics need, at a fraction of the bytes.

    FULL downloads every historical blob. Required for secret scanning, which must
    inspect file contents in deleted/rewritten commits, not just at HEAD.
    """

    PARTIAL = "partial"
    FULL = "full"


class Settings(BaseSettings):
    """Runtime configuration, read from environment or a local .env file."""

    model_config = SettingsConfigDict(
        env_prefix="GHGRADER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    github_token: SecretStr = Field(
        description="GitHub PAT with public read access. Required for the GraphQL API."
    )
    # --- LLM judging (step 3) ----------------------------------------------
    litellm_base_url: str | None = Field(
        default=None, description="LiteLLM proxy base URL, e.g. https://litellm.example.com"
    )
    litellm_api_key: SecretStr | None = Field(default=None, description="LiteLLM virtual key.")
    judge_model: str = Field(
        default="aws/claude-haiku-4.5", description="Model name as registered on the proxy."
    )
    judge_temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Zero by default: hiring scores must be reproducible run to run.",
    )
    judge_max_repos: int = Field(
        default=10,
        ge=1,
        description="Repositories sent to the judge, pinned first then most commits.",
    )
    judge_concurrency: int = Field(default=4, ge=1, le=16)
    judge_max_output_tokens: int = Field(
        default=8000,
        ge=256,
        description=(
            "Must fit a verdict for EVERY criterion in one reply. Too low and the "
            "reply is truncated mid-JSON, which silently drops the later criteria."
        ),
    )
    judge_timeout_seconds: int = Field(default=120, ge=10)

    cache_dir: Path = Field(default=Path("~/.cache/ghgrader"))
    rubric_path: Path | None = Field(
        default=None,
        description="Custom rubric YAML. Falls back to the packaged default when unset.",
    )

    # --- Collection tuning -------------------------------------------------
    max_repos: int = Field(
        default=30, ge=1, description="Non-fork repos to clone, newest push first."
    )
    max_commits_per_repo: int = Field(default=1500, ge=1)
    max_repo_size_kb: int = Field(
        default=250_000, ge=1, description="Skip cloning repos larger than this (GitHub diskUsage)."
    )
    max_readme_chars: int = Field(default=20_000, ge=0)
    clone_concurrency: int = Field(default=4, ge=1, le=16)
    contribution_years: int = Field(
        default=3, ge=1, le=10, description="Years of contribution calendar to pull."
    )
    clone_mode: CloneMode = Field(default=CloneMode.PARTIAL)
    git_timeout_seconds: int = Field(default=300, ge=10)
    http_timeout_seconds: int = Field(default=30, ge=5)

    @property
    def resolved_cache_dir(self) -> Path:
        return self.cache_dir.expanduser().resolve()
