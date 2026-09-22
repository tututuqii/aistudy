"""本地 llama-server 客户端（OpenAI-compatible `/v1/chat/completions`）。

对应技术决策：

```text
本地推理：llama.cpp / llama-server
本地模型：Qwen3.5-4B Q4_K_M GGUF
调用协议：OpenAI-compatible /v1/chat/completions
推理模式：非思考模式
```

非思考模式是**双保险**实现的，两处都在本文件：

1. 请求里带 `chat_template_kwargs: {"enable_thinking": false}` 与
   `reasoning_effort: "none"`。这两项在 llama.cpp b11100 + Qwen3.5-4B 上实测有效；
   实测 `reasoning_budget: 0` **无效**（模型照旧输出思考，且首轮响应可能整段被思考占满、
   `content` 为空），所以不采用。
2. 解析响应时**只取** `choices[0].message.content`，并且再剥一次 `<think>…</think>`。
   `reasoning_content` 从读取那一刻就被忽略，不可能进入返回值、数据库或日志。
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.core.logging import get_logger
from app.llm.base import LLMClient, LLMReply
from app.llm.errors import (
    LLMEmptyResponseError,
    LLMInvalidResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMUpstreamCancelledError,
    LLMUpstreamError,
)

logger = get_logger(__name__)

#: OpenAI-compatible 补全路径（拼在 base_url 之后）
CHAT_COMPLETIONS_PATH = "/chat/completions"

#: 错误详情里上游响应体的最大保留长度，避免把大段内容写进日志/响应
BODY_SNIPPET_LIMIT = 500

_THINK_BLOCK_RE = re.compile(
    r"<think(?:ing)?>.*?</think(?:ing)?>", re.IGNORECASE | re.DOTALL
)
_THINK_OPEN_RE = re.compile(r"<think(?:ing)?>", re.IGNORECASE)


def strip_reasoning(text: str) -> str:
    """剥掉 `<think>…</think>` 块，只留最终回答。

    - 已闭合的思考块整段删除；
    - 未闭合的思考块（生成被截断）从标签处截断——标签之后的内容都还在思考里；
    - 同时兼容 `<thinking>` 写法。
    """
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    opened = _THINK_OPEN_RE.search(cleaned)
    if opened is not None:
        cleaned = cleaned[: opened.start()]
    return cleaned.strip()


def _snippet(text: str, limit: int = BODY_SNIPPET_LIMIT) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


class LocalLLMClient(LLMClient):
    """通过 llama-server 调用本地 Qwen 模型。"""

    provider = "local"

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
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
            transport=transport,
        )
        self._closed = False

    # --- 便于测试与排查的只读属性 -----------------------------------------
    @property
    def endpoint(self) -> str:
        return f"{self._base_url}{CHAT_COMPLETIONS_PATH}"

    @property
    def model(self) -> str:
        return self._model

    def build_payload(self, message: str) -> dict[str, Any]:
        """构造请求体。

        - 只带用户这一轮消息：会话历史（Session）属于后续版本；
        - `stream=False`：SSE 属于 V0.3，本版本一次性返回；
        - 双保险关闭思考，见模块文档。
        """
        return {
            "model": self._model,
            "messages": [{"role": "user", "content": message}],
            "max_tokens": self._max_tokens,
            "temperature": self._temperature,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_effort": "none",
        }

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def chat(self, message: str) -> LLMReply:
        payload = self.build_payload(message)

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
        if not reply_text:
            raise LLMEmptyResponseError(
                "本地模型返回了空回答",
                details={
                    "endpoint": self.endpoint,
                    "reason": "空内容"
                    if not content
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
