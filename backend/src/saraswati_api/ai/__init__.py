"""Saraswati AI module - Configurable chat completion adapter."""

from saraswati_api.ai.agent_executor import (
    AgentExecutionOutcome,
    AgentExecutionRequest,
    AgentExecutionStatus,
    AgentExecutor,
    AgentExecutorValidationError,
    execute_agent,
)
from saraswati_api.ai.client import ChatCompletionClient
from saraswati_api.ai.config import ChatConfig, load_chat_config_from_env
from saraswati_api.ai.exceptions import (
    AuthenticationError,
    ChatAdapterError,
    ConfigurationError,
    ProviderUnavailableError,
    RateLimitError,
    ResponseFormatError,
    TimeoutError,
    TransportError,
    ValidationError,
)
from saraswati_api.ai.models import (
    ChatCompletionResult,
    ChatMessage,
    ChatRole,
    ChatStreamChunk,
    Usage,
    parse_usage,
)

__all__ = [
    "AgentExecutionOutcome",
    "AgentExecutionRequest",
    "AgentExecutionStatus",
    "AgentExecutor",
    "AgentExecutorValidationError",
    "AuthenticationError",
    "ChatAdapterError",
    "ChatCompletionClient",
    "ChatCompletionResult",
    "ChatConfig",
    "ChatMessage",
    "ChatRole",
    "ChatStreamChunk",
    "ConfigurationError",
    "ProviderUnavailableError",
    "RateLimitError",
    "ResponseFormatError",
    "TimeoutError",
    "TransportError",
    "Usage",
    "ValidationError",
    "execute_agent",
    "load_chat_config_from_env",
    "parse_usage",
]
