"""Deterministic unit tests for Saraswati AI chat completion adapter.

All tests use httpx.MockTransport with zero live provider calls.
Uses asyncio.run to avoid extra pytest async plugins.
"""

import asyncio
from collections.abc import AsyncIterator
import json
from typing import Any

import httpx
import pytest

from saraswati_api.ai import (
    AuthenticationError,
    ChatCompletionClient,
    ChatCompletionResult,
    ChatConfig,
    ChatMessage,
    ChatRole,
    ChatStreamChunk,
    ConfigurationError,
    ProviderUnavailableError,
    RateLimitError,
    ResponseFormatError,
    TimeoutError,
    TransportError,
    Usage,
    ValidationError,
    load_chat_config_from_env,
    parse_usage,
)


# ---------------------------------------------------------------------------
# Configuration & Environment Tests
# ---------------------------------------------------------------------------


def test_chat_config_valid() -> None:
    config = ChatConfig(
        base_url="https://provider.example/v1/",
        model="test-llm-model",
        api_key="secret-key-12345",
        timeout_seconds=45.0,
        max_retries=3,
    )
    # Trailing slash must be stripped
    assert config.base_url == "https://provider.example/v1"
    assert config.model == "test-llm-model"
    assert config.api_key == "secret-key-12345"
    assert config.timeout_seconds == 45.0
    assert config.max_retries == 3


def test_chat_config_repr_masks_api_key() -> None:
    secret = "sk-very-secret-token-abcdef"
    config = ChatConfig(
        base_url="https://provider.example/v1",
        model="gpt-4o",
        api_key=secret,
    )
    rep = repr(config)
    s = str(config)
    assert secret not in rep
    assert secret not in s
    assert "***" in rep
    assert "***" in s

    # When api_key is None
    config_no_key = ChatConfig(
        base_url="https://provider.example/v1",
        model="gpt-4o",
        api_key=None,
    )
    assert "None" in repr(config_no_key)


def test_chat_config_validation_failures() -> None:
    # Invalid base_url
    with pytest.raises(ConfigurationError, match="base_url"):
        ChatConfig(base_url="", model="m")
    with pytest.raises(ConfigurationError, match="base_url"):
        ChatConfig(base_url="ftp://invalid.example", model="m")

    # Invalid model
    with pytest.raises(ConfigurationError, match="model"):
        ChatConfig(base_url="https://provider.example", model="")
    with pytest.raises(ConfigurationError, match="model"):
        ChatConfig(base_url="https://provider.example", model="   ")

    # Invalid timeout_seconds bounds
    with pytest.raises(ConfigurationError, match="timeout_seconds"):
        ChatConfig(base_url="https://provider.example", model="m", timeout_seconds=0)
    with pytest.raises(ConfigurationError, match="timeout_seconds"):
        ChatConfig(base_url="https://provider.example", model="m", timeout_seconds=-5.0)
    with pytest.raises(ConfigurationError, match="timeout_seconds"):
        ChatConfig(base_url="https://provider.example", model="m", timeout_seconds=601.0)
    with pytest.raises(ConfigurationError, match="timeout_seconds"):
        ChatConfig(base_url="https://provider.example", model="m", timeout_seconds=True)  # type: ignore

    # Invalid max_retries bounds
    with pytest.raises(ConfigurationError, match="max_retries"):
        ChatConfig(base_url="https://provider.example", model="m", max_retries=-1)
    with pytest.raises(ConfigurationError, match="max_retries"):
        ChatConfig(base_url="https://provider.example", model="m", max_retries=11)
    with pytest.raises(ConfigurationError, match="max_retries"):
        ChatConfig(base_url="https://provider.example", model="m", max_retries=True)  # type: ignore


def test_load_chat_config_from_env_success() -> None:
    env = {
        "SARASWATI_AI_BASE_URL": "https://api.openai.com/v1",
        "SARASWATI_AI_MODEL": "gpt-4o-mini",
        "SARASWATI_AI_API_KEY": "sk-proj-testkey",
        "SARASWATI_AI_TIMEOUT_SECONDS": "25.5",
        "SARASWATI_AI_MAX_RETRIES": "4",
    }
    config = load_chat_config_from_env(env)
    assert config.base_url == "https://api.openai.com/v1"
    assert config.model == "gpt-4o-mini"
    assert config.api_key == "sk-proj-testkey"
    assert config.timeout_seconds == 25.5
    assert config.max_retries == 4
    assert "sk-proj-testkey" not in repr(config)


def test_load_chat_config_from_env_missing_required() -> None:
    with pytest.raises(ConfigurationError, match="SARASWATI_AI_BASE_URL"):
        load_chat_config_from_env({"SARASWATI_AI_MODEL": "m"})

    with pytest.raises(ConfigurationError, match="SARASWATI_AI_MODEL"):
        load_chat_config_from_env({"SARASWATI_AI_BASE_URL": "https://example.com"})


def test_parse_usage_known_and_unknown() -> None:
    # Full usage
    raw = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20, "cached_tokens": 4}
    usage = parse_usage(raw)
    assert usage is not None
    assert usage.prompt_tokens == 12
    assert usage.completion_tokens == 8
    assert usage.total_tokens == 20
    assert usage.extra == {"cached_tokens": 4}

    # Missing usage remains None, never fabricated 0
    assert parse_usage(None) is None
    assert parse_usage({}) is None
    assert parse_usage("not-a-dict") is None

    # Partial usage: missing fields are None, not 0
    partial = parse_usage({"completion_tokens": 5})
    assert partial is not None
    assert partial.prompt_tokens is None
    assert partial.completion_tokens == 5
    assert partial.total_tokens is None


# ---------------------------------------------------------------------------
# Client Input Validation Tests
# ---------------------------------------------------------------------------


def test_client_input_validation() -> None:
    config = ChatConfig(base_url="https://api.example.com/v1", model="m")
    client = ChatCompletionClient(config)

    async def run() -> None:
        # Invalid max_tokens
        with pytest.raises(ValidationError, match="max_tokens"):
            await client.complete([ChatMessage(role="user", content="hi")], max_tokens=0)
        with pytest.raises(ValidationError, match="max_tokens"):
            await client.complete([ChatMessage(role="user", content="hi")], max_tokens=-1)
        with pytest.raises(ValidationError, match="max_tokens"):
            await client.complete([ChatMessage(role="user", content="hi")], max_tokens=True)  # type: ignore

        # Invalid temperature
        with pytest.raises(ValidationError, match="temperature"):
            await client.complete(
                [ChatMessage(role="user", content="hi")],
                max_tokens=10,
                temperature=-0.1,
            )
        with pytest.raises(ValidationError, match="temperature"):
            await client.complete(
                [ChatMessage(role="user", content="hi")],
                max_tokens=10,
                temperature=2.1,
            )

        # Empty messages
        with pytest.raises(ValidationError, match="messages"):
            await client.complete([], max_tokens=10)

        # Malformed message dict
        with pytest.raises(ValidationError, match="role"):
            await client.complete([{"content": "hello"}], max_tokens=10)
        with pytest.raises(ValidationError, match="content"):
            await client.complete([{"role": "user"}], max_tokens=10)

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Non-Streaming .complete() Tests
# ---------------------------------------------------------------------------


def test_complete_success() -> None:
    recorded_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(request)
        data = json.loads(request.read())
        assert data["model"] == "test-model"
        assert data["messages"] == [{"role": "user", "content": "Hello world"}]
        assert data["max_tokens"] == 128
        assert data["temperature"] == 0.2
        assert data["stream"] is False

        response_body = {
            "id": "chatcmpl-test-01",
            "model": "test-model-v1",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Greetings human!"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 4,
                "total_tokens": 14,
            },
        }
        return httpx.Response(200, json=response_body)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                api_key="sk-test-token",
            )
            client = ChatCompletionClient(config, http_client=http_client)
            result = await client.complete(
                [ChatMessage(role=ChatRole.USER, content="Hello world")],
                max_tokens=128,
            )

            assert isinstance(result, ChatCompletionResult)
            assert result.content == "Greetings human!"
            assert result.role == "assistant"
            assert result.finish_reason == "stop"
            assert result.model == "test-model-v1"
            assert result.usage == Usage(prompt_tokens=10, completion_tokens=4, total_tokens=14)

            # Check request details
            assert len(recorded_requests) == 1
            req = recorded_requests[0]
            assert req.url == httpx.URL("https://provider.example/v1/chat/completions")
            assert req.headers.get("authorization") == "Bearer sk-test-token"
            assert req.headers.get("content-type") == "application/json"

    asyncio.run(run())


def test_complete_unknown_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        response_body = {
            "id": "chatcmpl-test-02",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "No usage here"},
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx.Response(200, json=response_body)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)
            result = await client.complete(
                [ChatMessage(role="user", content="test")],
                max_tokens=50,
            )
            # Missing usage must remain None, never fabricated 0
            assert result.usage is None

    asyncio.run(run())


def test_complete_401_no_retry() -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(401, json={"error": "Invalid API key"})

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                api_key="bad-key",
                max_retries=3,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)
            with pytest.raises(AuthenticationError) as exc_info:
                await client.complete([ChatMessage(role="user", content="test")], max_tokens=50)

            assert exc_info.value.status_code == 401
            # Must NOT retry on 401
            assert call_count == 1

    asyncio.run(run())


def test_complete_retryable_then_success() -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "Rate limit"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Recovered!"}}],
                "usage": {"total_tokens": 10},
            },
        )

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                max_retries=2,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)
            result = await client.complete([ChatMessage(role="user", content="test")], max_tokens=50)
            assert result.content == "Recovered!"
            assert call_count == 2

    asyncio.run(run())


def test_complete_retry_exhaustion() -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(503, json={"error": "Service Unavailable"})

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                max_retries=2,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)
            with pytest.raises(ProviderUnavailableError) as exc_info:
                await client.complete([ChatMessage(role="user", content="test")], max_tokens=50)

            assert exc_info.value.status_code == 503
            # Initial attempt + 2 retries = 3 attempts total
            assert call_count == 3

    asyncio.run(run())


def test_complete_timeout() -> None:
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        raise httpx.ReadTimeout("Read timed out")

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                max_retries=2,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)
            with pytest.raises(TimeoutError):
                await client.complete([ChatMessage(role="user", content="test")], max_tokens=50)

            assert call_count == 3

    asyncio.run(run())


def test_complete_malformed_json_and_schema() -> None:
    async def run_malformed_json() -> None:
        transport = httpx.MockTransport(lambda req: httpx.Response(200, text="not-valid-json{"))
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)
            with pytest.raises(ResponseFormatError, match="Invalid JSON"):
                await client.complete([ChatMessage(role="user", content="hi")], max_tokens=10)

    async def run_missing_choices() -> None:
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"choices": []}))
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)
            with pytest.raises(ResponseFormatError, match="missing choices"):
                await client.complete([ChatMessage(role="user", content="hi")], max_tokens=10)

    asyncio.run(run_malformed_json())
    asyncio.run(run_missing_choices())


# ---------------------------------------------------------------------------
# Streaming .stream() Tests
# ---------------------------------------------------------------------------


def test_stream_success_with_usage() -> None:
    sse_lines = [
        b": ping\n\n",
        b'data: {"model":"m1","choices":[{"index":0,"delta":{"role":"assistant","content":"First "}}]}\n\n',
        b'data: {"model":"m1","choices":[{"index":0,"delta":{"content":"second"}}]}\n\n',
        b'data: {"model":"m1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n',
        b'data: {"model":"m1","choices":[],"usage":{"prompt_tokens":12,"completion_tokens":2,"total_tokens":14}}\n\n',
        b"data: [DONE]\n\n",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        data = json.loads(request.read())
        assert data["stream"] is True
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"".join(sse_lines))

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            chunks: list[ChatStreamChunk] = []
            async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=50):
                chunks.append(chunk)

            assert len(chunks) == 4
            assert chunks[0].delta == "First "
            assert chunks[0].role == "assistant"
            assert chunks[1].delta == "second"
            assert chunks[2].finish_reason == "stop"
            assert chunks[3].usage == Usage(prompt_tokens=12, completion_tokens=2, total_tokens=14)

    asyncio.run(run())


def test_stream_unknown_usage() -> None:
    sse_lines = [
        b'data: {"choices":[{"delta":{"content":"No usage chunk"}}]}\n\n',
        b"data: [DONE]\n\n",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=b"".join(sse_lines))

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            chunks: list[ChatStreamChunk] = []
            async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=50):
                chunks.append(chunk)

            assert len(chunks) == 1
            assert chunks[0].delta == "No usage chunk"
            assert chunks[0].usage is None

    asyncio.run(run())


def test_stream_multiline_and_chunked_sse() -> None:
    # Multiline SSE data field and comment frames
    multiline_body = (
        b": comment 1\n"
        b"data: {\n"
        b'data: "model": "test-model",\n'
        b'data: "choices": [{"delta": {"content": "part1"}}]\n'
        b"data: }\n\n"
        b'data: {"choices": [{"delta": {"content": "part2"}}]}\n\n'
        b"data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=multiline_body)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            collected = ""
            async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=50):
                collected += chunk.delta

            assert collected == "part1part2"

    asyncio.run(run())


def test_stream_malformed_sse() -> None:
    bad_sse_body = b"data: {invalid json frame\n\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=bad_sse_body)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            with pytest.raises(ResponseFormatError, match="Malformed JSON"):
                async for _ in client.stream([ChatMessage(role="user", content="hi")], max_tokens=50):
                    pass

    asyncio.run(run())


def test_stream_no_replay_after_emitted_data() -> None:
    # Generator that yields one good chunk then raises network error mid-stream
    async def broken_stream() -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"emitted"}}]}\n\n'
        raise httpx.ReadError("Mid-stream connection drop")

    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=broken_stream(),
        )

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                max_retries=2,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)

            received = []
            with pytest.raises(TransportError):
                async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=50):
                    received.append(chunk.delta)

            # First chunk was received, and stream NEVER replayed/retried after data was emitted
            assert received == ["emitted"]
            assert call_count == 1

    asyncio.run(run())


def test_stream_cancellation_and_response_cleanup() -> None:
    tracker = {"closed_count": 0}

    class ClosableByteStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'data: {"choices":[{"delta":{"content":"chunk1"}}]}\n\n'
            while True:
                await asyncio.sleep(0.01)
                yield b'data: {"choices":[{"delta":{"content":"chunkN"}}]}\n\n'

        async def aclose(self) -> None:
            tracker["closed_count"] += 1

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=ClosableByteStream())

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            # 1. Test abandoned generator cleanup via aclose()
            gen = client.stream([ChatMessage(role="user", content="hi")], max_tokens=50)
            async for chunk in gen:
                assert chunk.delta == "chunk1"
                break
            await gen.aclose()

            # Underlying response cleanup must have been executed
            assert tracker["closed_count"] == 1

            # 2. Test prompt cancellation propagation
            consumed_first = asyncio.Event()

            async def consumer() -> None:
                async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=50):
                    consumed_first.set()

            task = asyncio.create_task(consumer())
            await consumed_first.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            assert tracker["closed_count"] == 2

    asyncio.run(run())


def test_no_exposed_secrets_or_private_messages() -> None:
    secret_key = "super-confidential-bearer-key-xyz"
    confidential_prompt = "Patient diagnosis: private condition 12345"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                api_key=secret_key,
            )
            client = ChatCompletionClient(config, http_client=http_client)

            with pytest.raises(AuthenticationError) as exc_info:
                await client.complete(
                    [ChatMessage(role="user", content=confidential_prompt)],
                    max_tokens=10,
                )

            err_str = str(exc_info.value)
            err_repr = repr(exc_info.value)

            assert secret_key not in err_str
            assert secret_key not in err_repr
            assert confidential_prompt not in err_str
            assert confidential_prompt not in err_repr
            assert "Bearer" not in err_str

    asyncio.run(run())


def test_client_context_manager_and_ownership() -> None:
    config = ChatConfig(base_url="https://provider.example/v1", model="test-model")

    async def run() -> None:
        client = ChatCompletionClient(config)
        # Using context manager
        async with client:
            owned = client._get_client()
            assert not owned.is_closed

        # Upon exit, owned client must be closed
        assert owned.is_closed

        # Injected client should not be closed on client.aclose()
        injected = httpx.AsyncClient()
        injected_client = ChatCompletionClient(config, http_client=injected)
        await injected_client.aclose()
        assert not injected.is_closed
        await injected.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Targeted Regressions for Streaming, Bounds, Redaction & Config
# ---------------------------------------------------------------------------


def test_chat_config_url_validation_and_secret_redaction() -> None:
    marker_pass = "MARKER_PASSWORD"
    marker_query = "MARKER_QUERY"
    bad_url = f"https://dummy:{marker_pass}@test.invalid/v1?api_key={marker_query}"

    with pytest.raises(ConfigurationError) as exc_info:
        ChatConfig(base_url=bad_url, model="m")
    err_msg = str(exc_info.value)
    assert marker_pass not in err_msg
    assert marker_query not in err_msg

    with pytest.raises(ConfigurationError, match="userinfo"):
        ChatConfig(base_url="https://user:pass@test.invalid/v1", model="m")
    with pytest.raises(ConfigurationError, match="userinfo"):
        ChatConfig(base_url="https://user@test.invalid/v1", model="m")
    with pytest.raises(ConfigurationError, match="query"):
        ChatConfig(base_url="https://test.invalid/v1?key=val", model="m")
    with pytest.raises(ConfigurationError, match="query"):
        ChatConfig(base_url="https://test.invalid/v1?", model="m")
    with pytest.raises(ConfigurationError, match="fragment"):
        ChatConfig(base_url="https://test.invalid/v1#section", model="m")
    with pytest.raises(ConfigurationError, match="control characters"):
        ChatConfig(base_url="https://test\n.invalid/v1", model="m")
    with pytest.raises(ConfigurationError, match="control characters"):
        ChatConfig(base_url="https://test\x00.invalid/v1", model="m")
    with pytest.raises(ConfigurationError, match="port"):
        ChatConfig(base_url="https://test.invalid:99999/v1", model="m")
    with pytest.raises(ConfigurationError, match="port"):
        ChatConfig(base_url="https://test.invalid:0/v1", model="m")
    with pytest.raises(ConfigurationError, match="host"):
        ChatConfig(base_url="https:///v1", model="m")

    # Local endpoints remain allowed
    cfg_local1 = ChatConfig(base_url="http://localhost:8000/v1/", model="m")
    assert cfg_local1.base_url == "http://localhost:8000/v1"
    cfg_local2 = ChatConfig(base_url="http://127.0.0.1:8080", model="m")
    assert cfg_local2.base_url == "http://127.0.0.1:8080"


def test_chat_config_and_client_nan_infinity_validation() -> None:
    for bad_timeout in [float("nan"), float("inf"), float("-inf")]:
        with pytest.raises(ConfigurationError, match="timeout_seconds"):
            ChatConfig(base_url="https://provider.example/v1", model="m", timeout_seconds=bad_timeout)

    valid_cfg = ChatConfig(base_url="https://provider.example/v1", model="m")
    client = ChatCompletionClient(valid_cfg)

    async def run_temperature_tests() -> None:
        for bad_temp in [float("nan"), float("inf"), float("-inf")]:
            with pytest.raises(ValidationError, match="temperature"):
                await client.complete([ChatMessage(role="user", content="hi")], max_tokens=10, temperature=bad_temp)
            with pytest.raises(ValidationError, match="temperature"):
                async for _ in client.stream([ChatMessage(role="user", content="hi")], max_tokens=10, temperature=bad_temp):
                    pass

    asyncio.run(run_temperature_tests())

    for bad_backoff in [float("nan"), float("inf"), float("-inf"), -0.5, True]:
        with pytest.raises(ValidationError, match="backoff_factor"):
            ChatCompletionClient(valid_cfg, backoff_factor=bad_backoff)  # type: ignore


def test_injected_client_timeout_request_extension() -> None:
    recorded_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "done"}}]},
        )

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, timeout=10.0) as injected_http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                timeout_seconds=42.5,
            )
            client = ChatCompletionClient(config, http_client=injected_http_client)
            await client.complete([ChatMessage(role="user", content="hi")], max_tokens=10)

            assert len(recorded_requests) == 1
            req = recorded_requests[0]
            timeout_ext = req.extensions.get("timeout")
            assert timeout_ext is not None
            assert timeout_ext.get("connect") == 42.5
            assert timeout_ext.get("read") == 42.5

    asyncio.run(run())


def test_complete_oversize_stream_stops_early_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    import saraswati_api.ai.client as client_module

    monkeypatch.setattr(client_module, "MAX_RESPONSE_BYTES", 16)

    class CountingByteStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.consumed_chunks = 0
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(5):
                self.consumed_chunks += 1
                yield b"0123456789"  # 10 bytes per chunk

        async def aclose(self) -> None:
            self.closed = True

    stream = CountingByteStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            with pytest.raises(ResponseFormatError, match="maximum allowed size"):
                await client.complete([ChatMessage(role="user", content="hi")], max_tokens=10)

            assert stream.consumed_chunks <= 2
            assert stream.consumed_chunks == 2
            assert stream.closed is True

    asyncio.run(run())


def test_stream_oversize_sse_line_stops_early_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    import saraswati_api.ai.client as client_module

    monkeypatch.setattr(client_module, "MAX_SSE_LINE_LENGTH", 16)

    class CountingSSEStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.consumed_chunks = 0
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(5):
                self.consumed_chunks += 1
                yield b"0123456789"

        async def aclose(self) -> None:
            self.closed = True

    stream = CountingSSEStream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            with pytest.raises(ResponseFormatError, match="maximum allowed size"):
                async for _ in client.stream([ChatMessage(role="user", content="hi")], max_tokens=10):
                    pass

            assert stream.consumed_chunks <= 2
            assert stream.consumed_chunks == 2
            assert stream.closed is True

    asyncio.run(run())


def test_stream_multibyte_utf8_split_across_chunks() -> None:
    class SplitUTF8Stream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'data: {"choices":[{"delta":{"content":"\xf0\x9f'
            yield b'\x8c\x9f"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        async def aclose(self) -> None:
            self.closed = True

    stream = SplitUTF8Stream()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(base_url="https://provider.example/v1", model="test-model")
            client = ChatCompletionClient(config, http_client=http_client)

            chunks: list[ChatStreamChunk] = []
            async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=10):
                chunks.append(chunk)

            assert len(chunks) == 1
            assert chunks[0].delta == "🌟"
            assert stream.closed is True

    asyncio.run(run())


def test_stream_pre_first_content_read_error_retries_and_succeeds() -> None:
    class ErrorStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            raise httpx.ReadError("Immediate read error before any chunks emitted")
            yield b""  # pragma: no cover

        async def aclose(self) -> None:
            self.closed = True

    class OkStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        async def aclose(self) -> None:
            self.closed = True

    err_stream = ErrorStream()
    ok_stream = OkStream()
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=err_stream)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=ok_stream)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                max_retries=2,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)

            results: list[str] = []
            async for chunk in client.stream([ChatMessage(role="user", content="hi")], max_tokens=10):
                results.append(chunk.delta)

            assert results == ["ok"]
            assert call_count == 2
            assert err_stream.closed is True
            assert ok_stream.closed is True

    asyncio.run(run())


def test_protocol_error_redaction_in_complete_and_stream() -> None:
    marker_leak = "SECRET_PROVIDER_INTERNAL_URL_AND_AUTH_MARKER"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError(f"HTTP/1.1 syntax error on {marker_leak}")

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            config = ChatConfig(
                base_url="https://provider.example/v1",
                model="test-model",
                max_retries=1,
            )
            client = ChatCompletionClient(config, http_client=http_client, backoff_factor=0.0)

            with pytest.raises(TransportError) as exc_info_comp:
                await client.complete([ChatMessage(role="user", content="hi")], max_tokens=10)

            comp_err_str = str(exc_info_comp.value)
            comp_err_repr = repr(exc_info_comp.value)
            assert marker_leak not in comp_err_str
            assert marker_leak not in comp_err_repr
            assert exc_info_comp.value.__cause__ is None

            with pytest.raises(TransportError) as exc_info_stream:
                async for _ in client.stream([ChatMessage(role="user", content="hi")], max_tokens=10):
                    pass

            stream_err_str = str(exc_info_stream.value)
            stream_err_repr = repr(exc_info_stream.value)
            assert marker_leak not in stream_err_str
            assert marker_leak not in stream_err_repr
            assert exc_info_stream.value.__cause__ is None

    asyncio.run(run())
