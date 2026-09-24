"""云端 LLM 客户端（V0.7）：DeepSeek 或任何 OpenAI-compatible 云端 API。

与 `LocalLLMClient` 的关系
--------------------------

两者都实现 `LLMClient` 接口，是**并列的两条实现**，不是继承关系：

- 请求体干净：不带 Qwen 专用的非思考字段（`chat_template_kwargs` 等），
  云端 API 对未知参数的处理不可控；思考内容同样靠**响应侧过滤**兜底
  （`strip_reasoning` + `StreamingReasoningFilter`，DeepSeek 的
  `reasoning_content` 在这里被彻底忽略）。
- **能力显式声明**：`supports_vision` 只在配置了视觉模型时为真——
  Model Router 依据它决定带图任务能不能兜底，绝不把图片发给
  不支持视觉的模型。
- **重试只针对瞬时故障**：超时 / 连接失败 / 上游 5xx 按配置重试；
  空回答与非法结构属于"这次回答坏了"，重试同样的请求意义不大，直接抛。
  无论重试与否，最终抛出的都是结构化异常，调用方（路由层）照常翻译。
- 密钥只存在服务端环境变量里；**日志与异常 details 都不含密钥、
  图片原始数据或思考内容**。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.core.logging import get_logger
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import (
    LLMEmptyResponseError,
    LLMInvalidResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUpstreamCancelledError,
    LLMUpstreamError,
    LLMError,
    LLMCapabilityMismatchError,
)
from app.llm.reasoning import StreamingReasoningFilter, strip_reasoning

logger = get_logger(__name__)

CHAT_COMPLETIONS_PATH = "/chat/completions"
STREAM_DONE_SENTINEL = "[DONE]"
#: 流里允许的噪声帧上限，超过判定上游异常（与本地同一口径）
MAX_UNPARSABLE_STREAM_LINES = 10


def _snippet(text: str, limit: int = 240) -> str:
    """截一段响应体进错误详情（只用于排查，不进日志正文）。"""
    cleaned = " ".join((text or "").split())
    return cleaned[:limit]


class CloudLLMClient(LLMClient):
    """通过 OpenAI-compatible 云端 API 调用云端模型（DeepSeek 等）。"""

    provider = "cloud"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        vision_model: str = "",
        timeout_seconds: float = 60.0,
        max_tokens: int = 1024,
        temperature: float = 0.7,
        max_retries: int = 1,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self._model = model.strip()
        self._vision_model = vision_model.strip()
        self._timeout_seconds = float(timeout_seconds)
        self._max_tokens = int(max_tokens)
        self._temperature = float(temperature)
        self._max_retries = max(0, int(max_retries))
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
            transport=transport,
        )

    # --- 只读属性 ---------------------------------------------------------

    @property
    def endpoint(self) -> str:
        return f"{self._base_url}{CHAT_COMPLETIONS_PATH}"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def vision_model(self) -> str:
        """云端视觉模型名（未配置时为空 = 不支持图片）。"""
        return self._vision_model

    @property
    def max_retries(self) -> int:
        return self._max_retries

    @property
    def supports_vision(self) -> bool:  # type: ignore[override]
        """配置了视觉模型才声明视觉能力——声明必须显式。"""
        return bool(self._vision_model)

    # --- 请求构造 ---------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        # 密钥只进请求头，不进日志；异常详情里也不带
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _text_payload(
        self, message: str, *, stream: bool, options: LLMChatOptions | None
    ) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        system_prompt = options.system_prompt.strip() if options else ""
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": message})
        return self._finalize_payload(messages, stream=stream, options=options)

    def _finalize_payload(
        self,
        messages: list[dict[str, Any]],
        *,
        stream: bool,
        options: LLMChatOptions | None,
    ) -> dict[str, Any]:
        temperature = (
            options.temperature
            if options is not None and options.temperature is not None
            else self._temperature
        )
        max_tokens = (
            options.max_tokens
            if options is not None and options.max_tokens is not None
            else self._max_tokens
        )
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
        }
        if options is not None and options.request_json:
            payload["response_format"] = {"type": "json_object"}
        return payload

    # --- 一次性调用 -------------------------------------------------------

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        """带图任务走这里时必须声明了视觉模型（路由层正常会拦住）。"""
        images = options.images if options is not None else ()
        if images:
            if not self.supports_vision:
                raise LLMCapabilityMismatchError(
                    "云端模型不支持图片，带图任务不能发给它",
                    details={"model": self._model},
                )
            return await self._chat_with_retries(
                self._vision_payload(message, options=options)
            )
        return await self._chat_with_retries(
            self._text_payload(message, stream=False, options=options)
        )

    def _vision_payload(
        self, message: str, *, options: LLMChatOptions | None
    ) -> dict[str, Any]:
        """带图请求：user 内容是「文字 + 图片」数组（与本地同一形状）。"""
        messages: list[dict[str, Any]] = []
        system_prompt = options.system_prompt.strip() if options else ""
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        user_content: list[dict[str, Any]] = [{"type": "text", "text": message}]
        for image in options.images if options else ():
            user_content.append(
                {"type": "image_url", "image_url": {"url": image.data_uri}}
            )
        messages.append({"role": "user", "content": user_content})
        payload = self._finalize_payload(messages, stream=False, options=options)
        # 视觉兜底用的是另一个模型名
        payload["model"] = self._vision_model
        return payload

    async def _chat_with_retries(self, payload: dict[str, Any]) -> LLMReply:
        """瞬时故障按配置重试；结构性失败（空回答 / 非法 JSON）不重试。"""
        last_error: LLMError | None = None
        for _attempt in range(self._max_retries + 1):
            try:
                return await self._chat_once(payload)
            except (LLMTimeoutError, LLMUpstreamError, LLMUnavailableError) as exc:
                last_error = exc
                logger.warning(
                    "云端调用瞬时失败，剩余重试 %d 次 | %s",
                    self._max_retries,
                    exc.code,
                )
        assert last_error is not None  # 循环至少执行一次
        raise last_error

    async def _chat_once(self, payload: dict[str, Any]) -> LLMReply:
        try:
            response = await self._client.post(
                self.endpoint, json=payload, headers=self._headers()
            )
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                f"云端模型服务在 {self._timeout_seconds:.0f} 秒内没有响应",
                details={
                    "endpoint": self.endpoint,
                    "timeout_seconds": self._timeout_seconds,
                    "reason": type(exc).__name__,
                },
            ) from exc
        except httpx.RemoteProtocolError as exc:
            raise LLMUpstreamCancelledError(
                "云端模型服务在响应过程中中断了连接",
                details={"endpoint": self.endpoint, "reason": type(exc).__name__},
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(
                "无法连接云端模型服务",
                details={"endpoint": self.endpoint, "reason": type(exc).__name__},
            ) from exc

        if response.status_code >= 400:
            raise LLMUpstreamError(
                f"云端模型服务返回 HTTP {response.status_code}",
                details={
                    "endpoint": self.endpoint,
                    "status_code": response.status_code,
                    "body": _snippet(response.text),
                },
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMInvalidResponseError(
                "云端模型服务返回的不是合法 JSON",
                details={"endpoint": self.endpoint, "body": _snippet(response.text)},
            ) from exc

        content = self._extract_content(data)
        reply_text = strip_reasoning(content)
        if not reply_text.strip():
            raise LLMEmptyResponseError(
                "云端模型返回了空回答",
                details={
                    "endpoint": self.endpoint,
                    "reason": "空内容" if not content.strip() else "内容全部是思考块",
                },
            )

        logger.info(
            "云端模型回答完成 | model=%s | reply_chars=%d",
            payload.get("model", self._model),
            len(reply_text),
        )
        return LLMReply(
            reply=reply_text,
            provider=self.provider,
            model=str(payload.get("model", self._model)),
        )

    @staticmethod
    def _extract_content(data: Any) -> str:
        """取 `choices[0].message.content`；`reasoning_content` 彻底忽略。"""
        if not isinstance(data, dict):
            raise LLMInvalidResponseError(
                "云端模型服务响应结构不符合约定",
                details={"reason": "top_level_not_object"},
            )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMInvalidResponseError(
                "云端模型服务响应缺少 choices",
                details={"reason": "missing_choices"},
            )
        first = choices[0]
        if not isinstance(first, dict) or not isinstance(first.get("message"), dict):
            raise LLMInvalidResponseError(
                "云端模型服务响应缺少 message",
                details={"reason": "missing_message"},
            )
        content = first["message"].get("content")
        return content if isinstance(content, str) else ""

    # --- 流式 -------------------------------------------------------------

    async def astream(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> AsyncIterator[LLMStreamDelta]:
        payload = self._text_payload(message, stream=True, options=options)

        filter_ = StreamingReasoningFilter()
        saw_done = False
        finish_reason: str | None = None
        unparsable = 0
        reply_chars = 0

        try:
            async with self._client.stream(
                "POST", self.endpoint, json=payload, headers=self._headers()
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")
                    raise LLMUpstreamError(
                        f"云端模型服务返回 HTTP {response.status_code}",
                        details={
                            "endpoint": self.endpoint,
                            "status_code": response.status_code,
                            "body": _snippet(body),
                        },
                    )

                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[len("data:") :].strip()
                    if not raw:
                        continue
                    if raw == STREAM_DONE_SENTINEL:
                        saw_done = True
                        continue

                    try:
                        chunk = json.loads(raw)
                    except ValueError:
                        unparsable += 1
                        if unparsable > MAX_UNPARSABLE_STREAM_LINES:
                            raise LLMInvalidResponseError(
                                "云端模型流式响应里有大量无法解析的数据帧",
                                details={
                                    "endpoint": self.endpoint,
                                    "unparsable": unparsable,
                                },
                            ) from None
                        continue

                    if isinstance(chunk, dict) and chunk.get("error"):
                        raise LLMUpstreamError(
                            "云端模型服务在流式响应中返回了错误",
                            details={
                                "endpoint": self.endpoint,
                                "error": _snippet(
                                    json.dumps(chunk["error"], ensure_ascii=False)
                                ),
                            },
                        )

                    text, reason = self._read_stream_chunk(chunk)
                    if reason:
                        finish_reason = reason

                    safe = filter_.feed(text) if text else ""
                    if safe:
                        reply_chars += len(safe)
                        yield LLMStreamDelta(text=safe)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                f"云端模型服务在 {self._timeout_seconds:.0f} 秒内没有响应",
                details={
                    "endpoint": self.endpoint,
                    "timeout_seconds": self._timeout_seconds,
                    "reason": type(exc).__name__,
                    "reply_chars": reply_chars,
                },
            ) from exc
        except httpx.RemoteProtocolError as exc:
            raise LLMUpstreamCancelledError(
                "云端模型服务在响应过程中中断了连接",
                details={
                    "endpoint": self.endpoint,
                    "reason": type(exc).__name__,
                    "reply_chars": reply_chars,
                },
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(
                "无法连接云端模型服务",
                details={"endpoint": self.endpoint, "reason": type(exc).__name__},
            ) from exc

        tail = filter_.flush()
        if tail:
            reply_chars += len(tail)
            yield LLMStreamDelta(text=tail)

        if finish_reason is None and not saw_done:
            raise LLMUpstreamCancelledError(
                "云端模型服务在回答未结束时中断了连接",
                details={"endpoint": self.endpoint, "reply_chars": reply_chars},
            )

        logger.info(
            "云端模型流式回答完成 | model=%s | reply_chars=%d | finish_reason=%s",
            self._model,
            reply_chars,
            finish_reason,
        )
        yield LLMStreamDelta(finish_reason=finish_reason)

    @staticmethod
    def _read_stream_chunk(chunk: Any) -> tuple[str, str | None]:
        """从一帧里取出 `(正文增量, finish_reason)`；思考字段彻底忽略。"""
        if not isinstance(chunk, dict):
            return "", None

        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            return "", None

        first = choices[0]
        if not isinstance(first, dict):
            return "", None

        raw_reason = first.get("finish_reason")
        finish = raw_reason if isinstance(raw_reason, str) and raw_reason else None

        delta = first.get("delta")
        if not isinstance(delta, dict):
            message = first.get("message")
            delta = message if isinstance(message, dict) else {}

        text = delta.get("content") if isinstance(delta, dict) else None
        return (text if isinstance(text, str) else ""), finish

    # --- 收尾 -------------------------------------------------------------

    async def aclose(self) -> None:
        await self._client.aclose()
