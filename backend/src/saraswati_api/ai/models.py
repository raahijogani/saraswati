"""Data models for chat completion requests, results, and streaming events."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ChatRole(StrEnum):
    """Supported chat message roles."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    DEVELOPER = "developer"
    TOOL = "tool"


@dataclass(frozen=True)
class ChatMessage:
    """Normalized chat message."""

    role: str
    content: str
    name: str | None = None

    def to_dict(self) -> dict[str, str]:
        payload: dict[str, str] = {"role": self.role, "content": self.content}
        if self.name:
            payload["name"] = self.name
        return payload


@dataclass(frozen=True)
class Usage:
    """Token usage details from the provider.

    Missing fields remain None (never fabricated as 0).
    Retains optional provider-specific usage fields in extra.
    Does not estimate context or claim context limits are known.
    """

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def parse_usage(raw: Any) -> Usage | None:
    """Parse usage dictionary if present; missing fields remain None (never fabricated 0)."""
    if not isinstance(raw, dict):
        return None

    prompt_val = raw.get("prompt_tokens")
    completion_val = raw.get("completion_tokens")
    total_val = raw.get("total_tokens")

    prompt = (
        prompt_val
        if isinstance(prompt_val, int) and not isinstance(prompt_val, bool)
        else None
    )
    completion = (
        completion_val
        if isinstance(completion_val, int) and not isinstance(completion_val, bool)
        else None
    )
    total = (
        total_val
        if isinstance(total_val, int) and not isinstance(total_val, bool)
        else None
    )

    known_keys = {"prompt_tokens", "completion_tokens", "total_tokens"}
    extra = {k: v for k, v in raw.items() if k not in known_keys}

    if prompt is None and completion is None and total is None and not extra:
        return None

    return Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        extra=extra,
    )


@dataclass(frozen=True)
class ChatCompletionResult:
    """Normalized chat completion result."""

    content: str
    role: str = "assistant"
    finish_reason: str | None = None
    usage: Usage | None = None
    model: str | None = None


@dataclass(frozen=True)
class ChatStreamChunk:
    """Normalized streaming delta event."""

    delta: str = ""
    role: str | None = None
    finish_reason: str | None = None
    usage: Usage | None = None
    model: str | None = None
