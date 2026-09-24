"""本地 llama-server 客户端（OpenAI-compatible `/v1/chat/completions`）。

对应技术决策：

```text
本地推理：llama.cpp / llama-server
本地模型：Qwen3.5-4B Q4_K_M GGUF
调用协议：OpenAI-compatible /v1/chat/completions
推理模式：非思考模式
```

非思考模式是**双保险**实现的，两处都在本模块：

1. 请求里带 `chat_template_kwargs: {"enable_thinking": false}` 与
   `reasoning_effort: "none"`。这两项在 llama.cpp b11100 + Qwen3.5-4B 上实测有效；
   实测 `reasoning_budget: 0` **无效**（模型照旧输出思考，且首轮响应可能整段被思考占满、
   `content` 为空），所以不采用。
2. 解析时**只取** `choices[0].message.content` / `choices[0].delta.content`，
   并且在 `app/llm/reasoning.py` 里再剥一次 `<think>…</think>`。
   `reasoning_content` 从读取那一刻就被忽略，不可能进入返回值、数据库或日志。

流式（`astream`）用的是同一套参数与同一个过滤器，区别只在于过滤按增量进行、
需要处理标签被切在相邻两段之间的情况。实测 llama-server b11100 的流式行为：

```text
data: {"choices":[{"delta":{"role":"assistant","content":null}}]}   ← 首帧无正文，跳过
data: {"choices":[{"delta":{"content":"勾"}}]}
...
data: {"choices":[{"finish_reason":"stop",...}]}                    ← stop 或 length
data: [DONE]
```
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
)
from app.llm.reasoning import StreamingReasoningFilter, strip_reasoning

__all__ = ["LocalLLMClient", "strip_reasoning"]

logger = get_logger(__name__)

#: OpenAI-compatible 补全路径（拼在 base_url 之后）
CHAT_COMPLETIONS_PATH = "/chat/completions"

#: 错误详情里上游响应体的最大保留长度，避免把大段内容写进日志/响应
BODY_SNIPPET_LIMIT = 500

#: 流式响应的结束标记
STREAM_DONE_SENTINEL = "[DONE]"

#: 流式解析时，无法解析的 data 行最多容忍多少条（超过即判定上游异常）
MAX_UNPARSABLE_STREAM_LINES = 3


def _snippet(text: str, limit: int = BODY_SNIPPET_LIMIT) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


class LocalLLMClient(LLMClient):
    """通过 llama-server 调用本地 Qwen 模型。"""

    provider = "local"

    #: 本机启动脚本绑定了 mmproj，本地具备视觉能力（V0.7 能力声明）。
    supports_vision = True

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float = 120.0,
        max_tokens: int = 1024,
        temperature: float = 0.7,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout_seconds = float(timeout_seconds)
        self._max_tokens = int(max_tokens)
        self._temperature = float(temperature)
        self._api_key = api_key.strip()
        # 单用户本地场景，每个请求一个客户端即可；连接复用留给后续版本按需引入。
        # trust_env=False：llama-server 在 127.0.0.1，**永远不该走系统代理**——
        # 否则代理环境（企业网关 / 抓包工具）会把"服务没启动"变成诡异的 502。
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
            transport=transport,
            trust_env=False,
        )
        self._closed = False

    # --- 便于测试与排查的只读属性 -----------------------------------------
    @property
    def endpoint(self) -> str:
        return f"{self._base_url}{CHAT_COMPLETIONS_PATH}"

    @property
    def model(self) -> str:
        return self._model

    @property
    def model_name(self) -> str:
        """对外暴露的模型名（配置值），不含本机文件路径。"""
        return self._model

    def build_payload(
        self,
        message: str,
        *,
        stream: bool = False,
        options: LLMChatOptions | None = None,
    ) -> dict[str, Any]:
        """构造请求体。

        - 只带用户这一轮消息：会话历史（Session）属于后续版本；
          `options.system_prompt` 非空时在**前面**补一条 system 消息；
        - `stream=False` 走一次性返回，`stream=True` 供 SSE 路由使用；
        - `options.request_json=True` 时要求上游强制输出 JSON 对象
          （llama-server 用语法约束实现，实测 b11100 可用）；
        - `options.images` 非空时把用户消息变成「文字 + 图片」数组（V0.6.7），
          纯文本调用仍走原来的字符串形式，行为一个字节都不变；
        - 双保险关闭思考，见模块文档。
        """
        messages: list[dict[str, Any]] = []
        system_prompt = options.system_prompt.strip() if options else ""
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        images = options.images if options is not None else ()
        if images:
            # 带图时 user 的 content 必须是数组：先文字、后图片（与 llama-server
            # 的多模态模板一致）。图片走 data URI，不依赖任何外部可访问的 URL，
            # 所以本机不暴露文件服务也不会失效。
            user_content: list[dict[str, Any]] = [{"type": "text", "text": message}]
            user_content.extend(
                {"type": "image_url", "image_url": {"url": image.data_uri}}
                for image in images
            )
            messages.append({"role": "user", "content": user_content})
        else:
            messages.append({"role": "user", "content": message})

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
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_effort": "none",
        }
        if options is not None and options.request_json:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        payload = self.build_payload(message, options=options)

        try:
            response = await self._client.post(
                self.endpoint, json=payload, headers=self._headers()
            )
        except httpx.TimeoutException as exc:
            # 含 ConnectTimeout / ReadTimeout / WriteTimeout / PoolTimeout
            raise LLMTimeoutError(
                f"本地模型服务在 {self._timeout_seconds:.0f} 秒内没有响应",
                details={
                    "endpoint": self.endpoint,
                    "timeout_seconds": self._timeout_seconds,
                    "reason": type(exc).__name__,
                },
            ) from exc
        except httpx.RemoteProtocolError as exc:
            # 上游在应答过程中断开 / 被取消
            raise LLMUpstreamCancelledError(
                "本地模型服务在响应过程中中断了连接",
                details={"endpoint": self.endpoint, "reason": type(exc).__name__},
            ) from exc
        except httpx.HTTPError as exc:
            # 含 ConnectError（拒绝连接）、ReadError 等
            raise LLMUnavailableError(
                "无法连接本地模型服务，请确认 llama-server 已启动",
                details={"endpoint": self.endpoint, "reason": type(exc).__name__},
            ) from exc

        if response.status_code >= 400:
            raise LLMUpstreamError(
                f"本地模型服务返回 HTTP {response.status_code}",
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
                "本地模型服务返回的不是合法 JSON",
                details={"endpoint": self.endpoint, "body": _snippet(response.text)},
            ) from exc

        content = self._extract_content(data)
        reply_text = strip_reasoning(content)
        # 判断的是 strip 之后的内容。`strip_reasoning()` 本身就会 strip，
        # 所以只回空白 / 换行时这里拿到的已经是空串；再 strip 一次是为了
        # 「0 条内容不保存」这条规则不依赖别处的实现细节。
        if not reply_text.strip():
            raise LLMEmptyResponseError(
                "本地模型返回了空回答",
                details={
                    "endpoint": self.endpoint,
                    "reason": "空内容"
                    if not content.strip()
                    else "内容全部是思考块",
                },
            )

        model = data.get("model") if isinstance(data, dict) else None
        if model:
            # llama-server 回填的是模型文件的绝对路径，只写日志，不回给前端
            logger.debug("llama-server 报告的模型标识：%s", model)
        # 对外统一用配置里的模型名：稳定，且不会把本机路径暴露给浏览器
        model_name = self._model or str(model or "")
        # 只记录长度，绝不记录回答正文以外的思考内容
        logger.info(
            "本地模型回答完成 | model=%s | reply_chars=%d", model_name, len(reply_text)
        )
        return LLMReply(reply=reply_text, provider=self.provider, model=model_name)

    async def astream(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> AsyncIterator[LLMStreamDelta]:
        """流式返回最终回答的增量。

        与 `chat()` 共用请求参数（非思考模式双保险）与思考内容过滤器，区别是
        过滤按增量进行。V0.6.6 起同样接受 `options`——教学 Prompt 的
        "系统规则 + 本回合教学指令"要作为 system 消息发出，不能拼进用户消息。
        实测的帧序列见模块文档字符串。三个关键处理：

        1. 首帧只有 `delta.role`、`content` 为 `null`，不会产出任何增量；
        2. `finish_reason` 只在最后一帧出现，单独作为一个增量产出，
           供上层区分「正常回答完」与「被 max_tokens 截断」；
        3. 流结束时**既没有 `finish_reason` 也没有 `[DONE]`**，判定为上游中途
           断开，抛 `LLMUpstreamCancelledError`——绝不把半截回答当完整回答。
        """
        payload = self.build_payload(message, stream=True, options=options)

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
                        f"本地模型服务返回 HTTP {response.status_code}",
                        details={
                            "endpoint": self.endpoint,
                            "status_code": response.status_code,
                            "body": _snippet(body),
                        },
                    )

                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        # 空行与 SSE 注释行（以 ":" 开头的心跳）都是合法帧间隔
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
                        # 流里的噪声帧：记日志并跳过，但数量超过阈值就判定上游异常，
                        # 避免把"整条流都是垃圾"当成空回答糊弄过去。
                        unparsable += 1
                        if unparsable > MAX_UNPARSABLE_STREAM_LINES:
                            raise LLMInvalidResponseError(
                                "本地模型流式响应里有大量无法解析的数据帧",
                                details={
                                    "endpoint": self.endpoint,
                                    "unparsable": unparsable,
                                },
                            ) from None
                        logger.warning(
                            "跳过无法解析的流式数据帧（第 %d 条）", unparsable
                        )
                        continue

                    if isinstance(chunk, dict) and chunk.get("error"):
                        raise LLMUpstreamError(
                            "本地模型服务在流式响应中返回了错误",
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
                f"本地模型服务在 {self._timeout_seconds:.0f} 秒内没有响应",
                details={
                    "endpoint": self.endpoint,
                    "timeout_seconds": self._timeout_seconds,
                    "reason": type(exc).__name__,
                    "reply_chars": reply_chars,
                },
            ) from exc
        except httpx.RemoteProtocolError as exc:
            raise LLMUpstreamCancelledError(
                "本地模型服务在响应过程中中断了连接",
                details={
                    "endpoint": self.endpoint,
                    "reason": type(exc).__name__,
                    "reply_chars": reply_chars,
                },
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(
                "无法连接本地模型服务，请确认 llama-server 已启动",
                details={"endpoint": self.endpoint, "reason": type(exc).__name__},
            ) from exc

        # 流结束：把过滤器里可能残留的正文取回来（未闭合的思考块会被丢弃）
        tail = filter_.flush()
        if tail:
            reply_chars += len(tail)
            yield LLMStreamDelta(text=tail)

        if finish_reason is None and not saw_done:
            raise LLMUpstreamCancelledError(
                "本地模型服务在回答未结束时中断了连接",
                details={"endpoint": self.endpoint, "reply_chars": reply_chars},
            )

        # 只记录长度与结束原因，绝不记录回答正文以外的思考内容
        logger.info(
            "本地模型流式回答完成 | model=%s | reply_chars=%d | finish_reason=%s",
            self._model,
            reply_chars,
            finish_reason,
        )
        yield LLMStreamDelta(finish_reason=finish_reason)

    @staticmethod
    def _read_stream_chunk(chunk: Any) -> tuple[str, str | None]:
        """从一帧里取出 `(正文增量, finish_reason)`。

        `delta.reasoning_content` 在这里被彻底忽略——不读、不存、不外传。
        取不到正文时返回空字符串，由调用方决定是否产出增量。
        """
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
            # 少数实现会把非流式结构混进流里，兼容一下 message
            message = first.get("message")
            delta = message if isinstance(message, dict) else {}

        content = delta.get("content")
        return (content if isinstance(content, str) else ""), finish

    @staticmethod
    def _extract_content(data: Any) -> str:
        """只接受 `choices[0].message.content`。

        `message.reasoning_content` 在这里被彻底忽略——不读、不存、不外传。
        """
        if not isinstance(data, dict):
            raise LLMInvalidResponseError(
                "本地模型返回的顶层结构不是 JSON 对象",
                details={"type": type(data).__name__},
            )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMInvalidResponseError("本地模型返回缺少 choices 字段")

        first = choices[0]
        if not isinstance(first, dict):
            raise LLMInvalidResponseError(
                "本地模型返回的 choices[0] 不是对象",
                details={"type": type(first).__name__},
            )

        message = first.get("message")
        if message is None:
            # 非 chat 形式的补全：仅当存在 text 字段时接受
            text = first.get("text")
            if isinstance(text, str):
                return text
            raise LLMInvalidResponseError("本地模型返回缺少 message 字段")

        if not isinstance(message, dict):
            raise LLMInvalidResponseError(
                "本地模型返回的 message 不是对象",
                details={"type": type(message).__name__},
            )

        content = message.get("content")
        if content is None:
            return ""
        if not isinstance(content, str):
            raise LLMInvalidResponseError(
                "本地模型返回的 message.content 不是字符串",
                details={"type": type(content).__name__},
            )
        return content

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self._client.aclose()
