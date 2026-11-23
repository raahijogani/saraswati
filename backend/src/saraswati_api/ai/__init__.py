"""Saraswati AI module - Configurable chat completion adapter."""

from saraswati_api.ai.agent_executor import (
    AgentExecutionOutcome,
    AgentExecutionRequest,
    AgentExecutionStatus,
    AgentExecutor,
    AgentExecutorValidationError,
    execute_agent,
)
from saraswati_api.ai.agent_telemetry import (
    AgentJobEvent,
    AgentJobEventKind,
    AgentJobStatus,
    AgentTelemetry,
    AgentTelemetryValidationError,
    create_agent_job_event,
    normalize_agent_job_event,
    normalize_telemetry,
    replay_events,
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
    "AgentJobEvent",
    "AgentJobEventKind",
    "AgentJobStatus",
    "AgentTelemetry",
    "AgentTelemetryValidationError",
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
    "create_agent_job_event",
    "execute_agent",
    "load_chat_config_from_env",
    "normalize_agent_job_event",
    "normalize_telemetry",
    "parse_usage",
    "replay_events",
]
