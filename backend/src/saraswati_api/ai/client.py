"""OpenAI-compatible chat completion client with streaming, retries, and bounds."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timezone
import email.utils
import json
import math
from typing import Any, Callable, Coroutine

import httpx

from saraswati_api.ai.config import ChatConfig
from saraswati_api.ai.exceptions import (
    AuthenticationError,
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
    ChatStreamChunk,
    parse_usage,
)

MAX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB maximum response
MAX_SSE_LINE_LENGTH = 1024 * 1024  # 1 MB maximum single line
MAX_MESSAGES_COUNT = 1000
MAX_MESSAGES_CHARS = 1_000_000
MAX_BACKOFF_SECONDS = 30.0


class ChatCompletionClient:
    """Async chat completion client for OpenAI-compatible APIs."""

    def __init__(
        self,
        config: ChatConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        backoff_factor: float = 0.5,
        sleeper: Callable[[float], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        if (
            isinstance(backoff_factor, bool)
            or not isinstance(backoff_factor, (int, float))
            or not math.isfinite(backoff_factor)
            or backoff_factor < 0.0
        ):
            raise ValidationError("backoff_factor must be a finite non-negative number")

        self.config = config
        self._injected_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._backoff_factor = float(backoff_factor)
        self._sleeper = sleeper

    def _get_client(self) -> httpx.AsyncClient:
        if self._injected_client is not None:
            return self._injected_client
        if self._owned_client is None or self._owned_client.is_closed:
            self._owned_client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.timeout_seconds)
            )
        return self._owned_client

    async def aclose(self) -> None:
        """Close owned HTTP client if one was created."""
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
            self._owned_client = None

    async def __aenter__(self) -> "ChatCompletionClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()

    def _validate_inputs(
        self,
        messages: Sequence[ChatMessage | dict[str, Any]],
        max_tokens: int,
        temperature: float,
    ) -> None:
        if (
            isinstance(max_tokens, bool)
            or not isinstance(max_tokens, int)
            or max_tokens <= 0
        ):
            raise ValidationError("max_tokens must be a positive integer")

        if (
            isinstance(temperature, bool)
            or not isinstance(temperature, (int, float))
            or not math.isfinite(temperature)
            or temperature < 0.0
            or temperature > 2.0
        ):
            raise ValidationError("temperature must be a number between 0.0 and 2.0")

        if not isinstance(messages, Sequence) or len(messages) == 0:
            raise ValidationError("messages must be a non-empty sequence")

        if len(messages) > MAX_MESSAGES_COUNT:
            raise ValidationError(
                f"messages count exceeds maximum allowed limit of {MAX_MESSAGES_COUNT}"
            )

        total_chars = 0
        for idx, msg in enumerate(messages):
            if isinstance(msg, ChatMessage):
                content = msg.content
            elif isinstance(msg, dict):
                if (
                    "role" not in msg
                    or not isinstance(msg["role"], str)
                    or not msg["role"].strip()
                ):
                    raise ValidationError(f"Message at index {idx} missing valid 'role'")
                if "content" not in msg or not isinstance(msg["content"], str):
                    raise ValidationError(
                        f"Message at index {idx} missing valid string 'content'"
                    )
                content = msg["content"]
            else:
                raise ValidationError(
                    f"Message at index {idx} must be a ChatMessage or dict"
                )

            total_chars += len(content)
            if total_chars > MAX_MESSAGES_CHARS:
                raise ValidationError(
                    f"Total messages content exceeds maximum allowed limit of {MAX_MESSAGES_CHARS} characters"
                )

    def _build_payload(
        self,
        messages: Sequence[ChatMessage | dict[str, Any]],
        *,
        max_tokens: int,
        temperature: float,
        stream: bool,
    ) -> dict[str, Any]:
        serialized: list[dict[str, Any]] = []
        for msg in messages:
            if isinstance(msg, ChatMessage):
                serialized.append(msg.to_dict())
            else:
                serialized.append(
                    {"role": msg["role"], "content": msg["content"]}
                )
        return {
            "model": self.config.model,
            "messages": serialized,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
        }

    def _build_headers(self, *, stream: bool) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    @staticmethod
    def _parse_retry_after(
        header_val: str | None, max_delay: float = MAX_BACKOFF_SECONDS
    ) -> float | None:
        if not header_val or not header_val.strip():
            return None
        val = header_val.strip()
        try:
            secs = float(val)
            return min(max(0.0, secs), max_delay)
        except ValueError:
            pass

        try:
            dt = email.utils.parsedate_to_datetime(val)
            delay = (dt - datetime.now(timezone.utc)).total_seconds()
            return min(max(0.0, delay), max_delay)
        except Exception:
            return None

    def _compute_delay(self, attempt: int, retry_after: float | None) -> float:
        if self._backoff_factor == 0.0:
            return 0.0
        if retry_after is not None and retry_after > 0:
            return min(retry_after, MAX_BACKOFF_SECONDS)
        delay = self._backoff_factor * (2**attempt)
        return min(delay, MAX_BACKOFF_SECONDS)

    async def _sleep(self, delay: float) -> None:
        if delay > 0:
            if self._sleeper is not None:
                await self._sleeper(delay)
            else:
                await asyncio.sleep(delay)

    def _parse_complete_response(
        self, response: httpx.Response | bytes | str | dict[str, Any]
    ) -> ChatCompletionResult:
        if isinstance(response, httpx.Response):
            content_bytes = response.content
            if len(content_bytes) > MAX_RESPONSE_BYTES:
                raise ResponseFormatError("Response body exceeded maximum allowed size")
            try:
                data = response.json()
            except Exception as exc:
                raise ResponseFormatError("Invalid JSON in completion response") from exc
        elif isinstance(response, (bytes, bytearray)):
            if len(response) > MAX_RESPONSE_BYTES:
                raise ResponseFormatError("Response body exceeded maximum allowed size")
            try:
                data = json.loads(response)
            except Exception as exc:
                raise ResponseFormatError("Invalid JSON in completion response") from exc
        elif isinstance(response, str):
            encoded = response.encode("utf-8")
            if len(encoded) > MAX_RESPONSE_BYTES:
                raise ResponseFormatError("Response body exceeded maximum allowed size")
            try:
                data = json.loads(response)
            except Exception as exc:
                raise ResponseFormatError("Invalid JSON in completion response") from exc
        elif isinstance(response, dict):
            data = response
        else:
            raise ResponseFormatError("Invalid response type for completion parsing")

        if not isinstance(data, dict):
            raise ResponseFormatError("Completion response must be a JSON object")

        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) == 0:
            raise ResponseFormatError("Completion response missing choices array")

        choice = choices[0]
        if not isinstance(choice, dict):
            raise ResponseFormatError("Completion response choice must be an object")

        message = choice.get("message")
        if not isinstance(message, dict):
            raise ResponseFormatError(
                "Completion response choice missing message object"
            )

        raw_content = message.get("content")
        if raw_content is None:
            content = ""
        elif isinstance(raw_content, str):
            content = raw_content
        else:
            raise ResponseFormatError("Message content must be a string or null")

        role = message.get("role")
        if not isinstance(role, str):
            role = "assistant"

        finish_reason = choice.get("finish_reason")
        if finish_reason is not None and not isinstance(finish_reason, str):
            finish_reason = str(finish_reason)

        usage = parse_usage(data.get("usage"))
        model = data.get("model") if isinstance(data.get("model"), str) else None

        return ChatCompletionResult(
            content=content,
            role=role,
            finish_reason=finish_reason,
            usage=usage,
            model=model,
        )

    def _parse_stream_payload(self, payload: str) -> ChatStreamChunk | None:
        if payload.strip() == "[DONE]":
            return None

        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ResponseFormatError("Malformed JSON in SSE stream frame") from exc

        if not isinstance(data, dict):
            raise ResponseFormatError("SSE stream frame JSON must be an object")

        model = data.get("model") if isinstance(data.get("model"), str) else None
        usage = parse_usage(data.get("usage"))

        choices = data.get("choices")
        delta_text = ""
        role: str | None = None
        finish_reason: str | None = None
        has_delta = False

        if isinstance(choices, list) and len(choices) > 0:
            choice = choices[0]
            if isinstance(choice, dict):
                delta = choice.get("delta")
                if isinstance(delta, dict):
                    if "content" in delta:
                        raw_content = delta.get("content")
                        delta_text = (
                            raw_content if isinstance(raw_content, str) else ""
                        )
                        has_delta = True
                    if "role" in delta and isinstance(delta.get("role"), str):
                        role = delta.get("role")
                if "finish_reason" in choice:
                    fr = choice.get("finish_reason")
                    finish_reason = fr if isinstance(fr, str) else None

        if (
            has_delta
            or finish_reason is not None
            or usage is not None
            or role is not None
        ):
            return ChatStreamChunk(
                delta=delta_text,
                role=role,
                finish_reason=finish_reason,
                usage=usage,
                model=model,
            )

        return None

    async def _parse_sse_stream(
        self, response: httpx.Response
    ) -> AsyncIterator[ChatStreamChunk]:
        accumulated_data: list[str] = []
        total_bytes_read = 0
        frame_bytes = 0
        buffer = bytearray()

        async for chunk in response.aiter_bytes():
            if not chunk:
                continue
            if total_bytes_read + len(chunk) > MAX_RESPONSE_BYTES:
                await response.aclose()
                raise ResponseFormatError("SSE response exceeded maximum allowed size")
            total_bytes_read += len(chunk)

            # Check line length limit before buffering unbounded data
            nl = chunk.find(b"\n")
            cr = chunk.find(b"\r")
            if nl == -1 and cr == -1:
                if len(buffer) + len(chunk) > MAX_SSE_LINE_LENGTH:
                    await response.aclose()
                    raise ResponseFormatError("SSE line exceeded maximum allowed size")
            else:
                first_break = min(pos for pos in (nl, cr) if pos != -1)
                if len(buffer) + first_break > MAX_SSE_LINE_LENGTH:
                    await response.aclose()
                    raise ResponseFormatError("SSE line exceeded maximum allowed size")

            buffer.extend(chunk)

            while True:
                nl_pos = buffer.find(b"\n")
                cr_pos = buffer.find(b"\r")
                if cr_pos != -1 and (nl_pos == -1 or cr_pos < nl_pos):
                    if cr_pos == len(buffer) - 1:
                        # \r is at the very end of buffer; wait for next chunk to check for \n
                        break
                    if buffer[cr_pos + 1] == ord(b"\n"):
                        line_bytes = bytes(buffer[:cr_pos])
                        del buffer[:cr_pos + 2]
                    else:
                        line_bytes = bytes(buffer[:cr_pos])
                        del buffer[:cr_pos + 1]
                elif nl_pos != -1:
                    line_bytes = bytes(buffer[:nl_pos])
                    del buffer[:nl_pos + 1]
                else:
                    break

                if len(line_bytes) > MAX_SSE_LINE_LENGTH:
                    await response.aclose()
                    raise ResponseFormatError("SSE line exceeded maximum allowed size")

                try:
                    line = line_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    await response.aclose()
                    raise ResponseFormatError("Invalid UTF-8 in SSE stream") from exc

                if line.startswith(":"):
                    continue

                if line.startswith("data:"):
                    content = line[5:]
                    if content.startswith(" "):
                        content = content[1:]
                    accumulated_data.append(content)
                    frame_bytes += len(line_bytes)
                    if frame_bytes > MAX_RESPONSE_BYTES:
                        await response.aclose()
                        raise ResponseFormatError(
                            "SSE response exceeded maximum allowed size"
                        )
                    continue

                if line == "data":
                    accumulated_data.append("")
                    frame_bytes += len(line_bytes)
                    if frame_bytes > MAX_RESPONSE_BYTES:
                        await response.aclose()
                        raise ResponseFormatError(
                            "SSE response exceeded maximum allowed size"
                        )
                    continue

                if line.strip() == "":
                    if accumulated_data:
                        payload = "\n".join(accumulated_data)
                        accumulated_data.clear()
                        frame_bytes = 0
                        if payload.strip() == "[DONE]":
                            return
                        chunk_obj = self._parse_stream_payload(payload)
                        if chunk_obj is not None:
                            yield chunk_obj
                    continue

        if buffer:
            if buffer.endswith(b"\r"):
                line_bytes = bytes(buffer[:-1])
            else:
                line_bytes = bytes(buffer)
            buffer.clear()
            if len(line_bytes) > MAX_SSE_LINE_LENGTH:
                await response.aclose()
                raise ResponseFormatError("SSE line exceeded maximum allowed size")
            try:
                line = line_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                await response.aclose()
                raise ResponseFormatError("Invalid UTF-8 in SSE stream") from exc
            if line.startswith("data:"):
                content = line[5:]
                if content.startswith(" "):
                    content = content[1:]
                accumulated_data.append(content)
            elif line == "data":
                accumulated_data.append("")

        if accumulated_data:
            payload = "\n".join(accumulated_data)
            accumulated_data.clear()
            frame_bytes = 0
            if payload.strip() != "[DONE]":
                chunk_obj = self._parse_stream_payload(payload)
                if chunk_obj is not None:
                    yield chunk_obj

    async def complete(
        self,
        messages: Sequence[ChatMessage | dict[str, Any]],
        *,
        max_tokens: int,
        temperature: float = 0.2,
    ) -> ChatCompletionResult:
        """Execute a non-streaming chat completion request with retries."""
        self._validate_inputs(messages, max_tokens, temperature)
        payload = self._build_payload(
            messages, max_tokens=max_tokens, temperature=temperature, stream=False
        )
        headers = self._build_headers(stream=False)
        endpoint = f"{self.config.base_url}/chat/completions"
        client = self._get_client()

        for attempt in range(self.config.max_retries + 1):
            response: httpx.Response | None = None
            try:
                req = client.build_request(
                    "POST",
                    endpoint,
                    json=payload,
                    headers=headers,
                    timeout=self.config.timeout_seconds,
                )
                response = await client.send(req, stream=True)
                status = response.status_code
                if status == 200:
                    chunks: list[bytes] = []
                    total_bytes = 0
                    try:
                        async for chunk in response.aiter_bytes():
                            if not chunk:
                                continue
                            if total_bytes + len(chunk) > MAX_RESPONSE_BYTES:
                                raise ResponseFormatError(
                                    "Response body exceeded maximum allowed size"
                                )
                            chunks.append(chunk)
                            total_bytes += len(chunk)
                    finally:
                        await response.aclose()
                        response = None
                    return self._parse_complete_response(b"".join(chunks))

                retry_after = self._parse_retry_after(
                    response.headers.get("retry-after")
                )
                await response.aclose()
                response = None

                if status in (401, 403):
                    raise AuthenticationError(
                        f"Authentication failed with status code {status}",
                        status_code=status,
                    )

                if (
                    status in (429, 502, 503, 504)
                    and attempt < self.config.max_retries
                ):
                    delay = self._compute_delay(attempt, retry_after)
                    await self._sleep(delay)
                    continue

                if status == 429:
                    raise RateLimitError(
                        "Rate limit exceeded (HTTP 429)",
                        status_code=429,
                        retry_after=retry_after,
                    )
                if status in (502, 503, 504):
                    raise ProviderUnavailableError(
                        f"Provider temporarily unavailable (HTTP {status})",
                        status_code=status,
                        retry_after=retry_after,
                    )
                raise TransportError(f"HTTP error {status} from provider")

            except (httpx.TimeoutException, httpx.RequestError) as exc:
                if response is not None:
                    await response.aclose()
                    response = None
                if attempt < self.config.max_retries:
                    delay = self._compute_delay(attempt, None)
                    await self._sleep(delay)
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    raise TimeoutError("Request to provider timed out") from None
                raise TransportError(
                    "Network error while connecting to provider"
                ) from None
            except asyncio.CancelledError:
                if response is not None:
                    await response.aclose()
                    response = None
                raise
            finally:
                if response is not None:
                    await response.aclose()
                    response = None

        raise TransportError("Request failed after maximum retries")

    async def stream(
        self,
        messages: Sequence[ChatMessage | dict[str, Any]],
        *,
        max_tokens: int,
        temperature: float = 0.2,
    ) -> AsyncIterator[ChatStreamChunk]:
        """Execute a streaming chat completion request with connection retries."""
        self._validate_inputs(messages, max_tokens, temperature)
        payload = self._build_payload(
            messages, max_tokens=max_tokens, temperature=temperature, stream=True
        )
        headers = self._build_headers(stream=True)
        endpoint = f"{self.config.base_url}/chat/completions"
        client = self._get_client()

        yielded_any = False
        for attempt in range(self.config.max_retries + 1):
            response: httpx.Response | None = None
            try:
                req = client.build_request(
                    "POST",
                    endpoint,
                    json=payload,
                    headers=headers,
                    timeout=self.config.timeout_seconds,
                )
                response = await client.send(req, stream=True)
                status = response.status_code
                if status == 200:
                    try:
                        async for chunk in self._parse_sse_stream(response):
                            yielded_any = True
                            yield chunk
                    finally:
                        await response.aclose()
                        response = None
                    return

                retry_after = self._parse_retry_after(
                    response.headers.get("retry-after")
                )
                await response.aclose()
                response = None

                if status in (401, 403):
                    raise AuthenticationError(
                        f"Authentication failed with status code {status}",
                        status_code=status,
                    )

                if (
                    status in (429, 502, 503, 504)
                    and attempt < self.config.max_retries
                ):
                    delay = self._compute_delay(attempt, retry_after)
                    await self._sleep(delay)
                    continue

                if status == 429:
                    raise RateLimitError(
                        "Rate limit exceeded (HTTP 429)",
                        status_code=429,
                        retry_after=retry_after,
                    )
                if status in (502, 503, 504):
                    raise ProviderUnavailableError(
                        f"Provider temporarily unavailable (HTTP {status})",
                        status_code=status,
                        retry_after=retry_after,
                    )
                raise TransportError(f"HTTP error {status} from provider")

            except (httpx.TimeoutException, httpx.RequestError) as exc:
                if response is not None:
                    await response.aclose()
                    response = None

                # After ANY yielded event never replay.
                if yielded_any:
                    if isinstance(exc, httpx.TimeoutException):
                        raise TimeoutError("Stream timed out from provider") from None
                    raise TransportError(
                        "Network error during stream transmission"
                    ) from None

                # Pre-first-content failure: retry if attempts remain
                if attempt < self.config.max_retries:
                    delay = self._compute_delay(attempt, None)
                    await self._sleep(delay)
                    continue

                if isinstance(exc, httpx.TimeoutException):
                    raise TimeoutError("Request to provider timed out") from None
                raise TransportError(
                    "Network error while connecting to provider"
                ) from None
            except (asyncio.CancelledError, GeneratorExit):
                if response is not None:
                    await response.aclose()
                    response = None
                raise
            finally:
                if response is not None:
                    await response.aclose()
                    response = None
