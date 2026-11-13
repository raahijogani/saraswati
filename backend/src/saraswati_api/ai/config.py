"""Configuration for the Saraswati AI chat completion adapter."""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from saraswati_api.ai.exceptions import ConfigurationError


@dataclass
class ChatConfig:
    """Configuration for chat completion client.

    Guarantees hard bounded validation and hides api_key in repr/str.
    """

    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0
    max_retries: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.base_url, str) or not self.base_url.strip():
            raise ConfigurationError("base_url must be a non-empty string")
        raw_url = self.base_url.strip()

        # Reject control characters (CR, LF, TAB, NUL, DEL, etc.)
        if any(ord(c) < 32 or ord(c) == 127 for c in raw_url):
            raise ConfigurationError("base_url contains invalid control characters")

        try:
            parsed = urlsplit(raw_url)
        except Exception:
            raise ConfigurationError("base_url is an invalid URL")

        if parsed.scheme not in ("http", "https"):
            raise ConfigurationError(
                "base_url must start with http:// or https://"
            )

        if not parsed.hostname:
            raise ConfigurationError("base_url must include a valid host")

        # Reject userinfo (username / password)
        if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
            raise ConfigurationError(
                "base_url must not contain userinfo (username or password)"
            )

        # Reject query parameters
        if parsed.query or "?" in raw_url:
            raise ConfigurationError("base_url must not contain query parameters")

        # Reject URL fragments
        if parsed.fragment or "#" in raw_url:
            raise ConfigurationError("base_url must not contain a URL fragment")

        try:
            port = parsed.port
        except ValueError:
            raise ConfigurationError("base_url contains an invalid port number")

        if port is not None and not (1 <= port <= 65535):
            raise ConfigurationError("base_url port must be between 1 and 65535")

        self.base_url = raw_url.rstrip("/")

        if not isinstance(self.model, str) or not self.model.strip():
            raise ConfigurationError("model must be a non-empty string")
        self.model = self.model.strip()

        if self.api_key is not None:
            if not isinstance(self.api_key, str) or not self.api_key.strip():
                raise ConfigurationError("api_key must be a non-empty string or None")
            self.api_key = self.api_key.strip()

        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0.0
            or self.timeout_seconds > 600.0
        ):
            raise ConfigurationError(
                "timeout_seconds must be a positive number <= 600.0"
            )
        self.timeout_seconds = float(self.timeout_seconds)

        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or self.max_retries < 0
            or self.max_retries > 10
        ):
            raise ConfigurationError(
                "max_retries must be an integer between 0 and 10"
            )

    def __repr__(self) -> str:
        masked_key = "'***'" if self.api_key else "None"
        return (
            f"ChatConfig(base_url={self.base_url!r}, model={self.model!r}, "
            f"api_key={masked_key}, timeout_seconds={self.timeout_seconds!r}, "
            f"max_retries={self.max_retries!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ChatConfig":
        """Load ChatConfig from environment mapping or os.environ."""
        return load_chat_config_from_env(env)


def load_chat_config_from_env(env: Mapping[str, str] | None = None) -> ChatConfig:
    """Load and validate ChatConfig from environment variables.

    Reads:
      SARASWATI_AI_BASE_URL (required)
      SARASWATI_AI_MODEL (required)
      SARASWATI_AI_API_KEY (optional)
      SARASWATI_AI_TIMEOUT_SECONDS (optional, default 30.0)
      SARASWATI_AI_MAX_RETRIES (optional, default 2)
    """
    source = os.environ if env is None else env

    base_url = source.get("SARASWATI_AI_BASE_URL")
    if not base_url or not base_url.strip():
        raise ConfigurationError(
            "SARASWATI_AI_BASE_URL environment variable is required and must not be empty"
        )

    model = source.get("SARASWATI_AI_MODEL")
    if not model or not model.strip():
        raise ConfigurationError(
            "SARASWATI_AI_MODEL environment variable is required and must not be empty"
        )

    api_key = source.get("SARASWATI_AI_API_KEY")
    if api_key is not None and not api_key.strip():
        api_key = None

    timeout_seconds = 30.0
    timeout_raw = source.get("SARASWATI_AI_TIMEOUT_SECONDS")
    if timeout_raw is not None and timeout_raw.strip():
        try:
            timeout_seconds = float(timeout_raw)
        except ValueError as exc:
            raise ConfigurationError(
                f"SARASWATI_AI_TIMEOUT_SECONDS must be a valid number: {timeout_raw}"
            ) from exc

    max_retries = 2
    retries_raw = source.get("SARASWATI_AI_MAX_RETRIES")
    if retries_raw is not None and retries_raw.strip():
        try:
            max_retries = int(retries_raw)
        except ValueError as exc:
            raise ConfigurationError(
                f"SARASWATI_AI_MAX_RETRIES must be a valid integer: {retries_raw}"
            ) from exc

    return ChatConfig(
        base_url=base_url,
        model=model,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )
