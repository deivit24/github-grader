"""LiteLLM client for the judging stage.

The only module that talks to a model. It forces structured output through a tool call
so scores arrive as validated data rather than prose to be regex-parsed, and falls back
to parsing JSON from the message body if a proxy or model does not honour tool_choice.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Protocol

logger = logging.getLogger(__name__)

_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class JudgeError(RuntimeError):
    """The model could not be reached, or returned nothing usable."""


class JudgeClient(Protocol):
    """The model surface the judges depend on. Faked in tests."""

    model: str

    async def complete(
        self,
        *,
        system: str,
        user: str,
        tool_name: str,
        schema: dict[str, Any],
        required_keys: list[str] | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        """Return (structured result, prompt tokens, completion tokens)."""
        ...


class LiteLLMJudgeClient:
    """Calls a model through a LiteLLM proxy."""

    def __init__(
        self,
        *,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 2000,
        timeout_seconds: int = 120,
        max_attempts: int = 2,
    ) -> None:
        # A bare model name is routed through the proxy; an explicit provider prefix
        # (openai/..., anthropic/...) is passed through untouched.
        self.model = model if "/" in model else f"litellm_proxy/{model}"
        self._base_url = base_url
        self._api_key = api_key
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._timeout = timeout_seconds
        self._max_attempts = max_attempts

    async def complete(
        self,
        *,
        system: str,
        user: str,
        tool_name: str,
        schema: dict[str, Any],
        required_keys: list[str] | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        import litellm

        required = required_keys or []

        tool = {
            "type": "function",
            "function": {
                "name": tool_name,
                "description": "Submit the rubric scores for this candidate.",
                "parameters": schema,
            },
        }
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

        last_error = ""
        for attempt in range(self._max_attempts):
            try:
                response = await litellm.acompletion(
                    model=self.model,
                    messages=messages,
                    tools=[tool],
                    tool_choice={"type": "function", "function": {"name": tool_name}},
                    temperature=self._temperature,
                    max_tokens=self._max_tokens,
                    api_base=self._base_url,
                    api_key=self._api_key,
                    timeout=self._timeout,
                )
            except Exception as exc:  # litellm raises provider-specific errors
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("judge call failed (attempt %d): %s", attempt + 1, last_error)
                continue

            payload = _extract_payload(response)
            truncated = _finish_reason(response) == "length"

            if payload is not None:
                missing = _missing_keys(payload, required)
                if not missing or attempt == self._max_attempts - 1:
                    if missing:
                        # Return what we have, but the caller records the gap so a
                        # partial judgement can never masquerade as a complete one.
                        logger.warning(
                            "judge omitted %d criteria: %s", len(missing), ", ".join(missing)
                        )
                    usage = getattr(response, "usage", None)
                    return (
                        payload,
                        getattr(usage, "prompt_tokens", 0) or 0,
                        getattr(usage, "completion_tokens", 0) or 0,
                    )

                # A truncated reply parses as valid JSON containing only the criteria
                # the model finished before running out of room, so an incomplete
                # payload must be retried rather than accepted.
                last_error = f"reply omitted {len(missing)} criteria: {', '.join(missing)}"
                nudge = (
                    f"Your reply was missing: {', '.join(missing)}. "
                    "Call the function again with ALL required criteria present. "
                    "Keep every `reasoning` to one short sentence and every `evidence` "
                    "list to at most three brief items so the whole reply fits."
                )
            else:
                last_error = (
                    "reply was truncated before any complete criterion"
                    if truncated
                    else "model returned no parseable structured output"
                )
                nudge = (
                    "Your previous reply could not be parsed. Reply only by calling "
                    f"the {tool_name} function with valid arguments, keeping each "
                    "reasoning to one short sentence."
                )

            logger.warning("judge attempt %d incomplete: %s", attempt + 1, last_error)
            # Give the model the failure so the retry is informed rather than identical.
            messages.append({"role": "user", "content": nudge})

        raise JudgeError(f"judging failed after {self._max_attempts} attempts: {last_error}")


def _missing_keys(payload: dict[str, Any], required: list[str]) -> list[str]:
    """Criteria absent from the verdicts array."""
    returned = {
        entry.get("key") for entry in payload.get("verdicts") or [] if isinstance(entry, dict)
    }
    return [key for key in required if key not in returned]


def _finish_reason(response: Any) -> str:
    """Anthropic reports 'length' when max_tokens cut the reply short."""
    try:
        return str(getattr(response.choices[0], "finish_reason", "") or "")
    except (AttributeError, IndexError, TypeError):
        return ""


def _extract_payload(response: Any) -> dict[str, Any] | None:
    """Pull structured arguments from a tool call, or JSON from the message body."""
    try:
        message = response.choices[0].message
    except (AttributeError, IndexError, TypeError):
        return None

    for call in getattr(message, "tool_calls", None) or []:
        arguments = getattr(getattr(call, "function", None), "arguments", None)
        parsed = _loads(arguments)
        if parsed is not None:
            return parsed

    return _loads(getattr(message, "content", None))


def _loads(raw: Any) -> dict[str, Any] | None:
    """Parse a JSON object from a string, tolerating code fences and prose around it."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None

    for candidate in _json_candidates(raw):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _json_candidates(raw: str):
    yield raw
    if fenced := _JSON_FENCE.search(raw):
        yield fenced.group(1)
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        yield raw[start : end + 1]
