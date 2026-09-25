"""带云端兜底的组合客户端（V0.7）：把 Model Router 的决策真正执行掉。

职责边界
--------

`ModelRouter`（`app/llm/router.py`）只回答"允许什么"；本模块的
`RoutingLLMClient` 负责执行——本地失败换云端、记录兜底事件、
执行每日调用上限，并保证**同一次请求最多兜底一次**（循环保护靠结构：
本地 → 云端是一条单向链，没有回到本地的路）。

调用方（聊天 / 错题 / 分类……）看到的仍然是 `LLMClient` 接口，
云端失败换成功的整个过程对它们透明——**学生不需要重新发送**。

兜底事件的记录
--------------

spec 要求每次 fallback 记录：时间、session_id、原因、本地是否失败、
目标 provider 和模型。两个落点：

1. 结构化日志（`logger.info`）——不含密钥、图片数据或思考内容；
2. `client.last_fallback_event`——最近一次兜底事件的对象，
   测试与排查直接读，不必解析日志。

`session_id` 通过 `set_fallback_context()` 由路由层在调用前塞进
contextvar（客户端接口本身不该为一个字段改签名）。
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.llm.base import LLMChatOptions, LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import (
    LLMDailyLimitError,
    LLMError,
    LLMFallbackExhaustedError,
)
from app.llm.router import ModelRouter, RouteDecision, RouteProvider, RouteTask

logger = get_logger(__name__)

__all__ = [
    "DailyCallCounter",
    "FallbackEvent",
    "RoutingLLMClient",
    "set_fallback_context",
    "reset_fallback_context",
]

#: 兜底上下文（session_id / request_id）。路由层在调用前设置。
_fallback_context: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "llm_fallback_context", default=None
)


def set_fallback_context(**values: str) -> contextvars.Token:
    """记录本次请求的上下文（session_id 等），兜底事件会带上它。"""
    return _fallback_context.set({k: v for k, v in values.items() if v})


def reset_fallback_context(token: contextvars.Token) -> None:
    _fallback_context.reset(token)


def current_fallback_context() -> dict[str, str]:
    return dict(_fallback_context.get() or {})


class FallbackEvent:
    """一次云端兜底的完整记录（spec 点名的字段一个不少）。"""

    def __init__(
        self,
        *,
        reason_code: str,
        local_failed: bool,
        provider: str,
        model: str,
        session_id: str | None,
        request_id: str | None,
        streamed: bool,
    ) -> None:
        self.timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self.reason_code = reason_code
        self.local_failed = local_failed
        self.provider = provider
        self.model = model
        self.session_id = session_id
        self.request_id = request_id
        self.streamed = streamed

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "reason_code": self.reason_code,
            "local_failed": self.local_failed,
            "provider": self.provider,
            "model": self.model,
            "streamed": self.streamed,
        }

    def __repr__(self) -> str:  # pragma: no cover - 仅为排查可读性
        return f"<FallbackEvent {self.to_dict()}>"


class DailyCallCounter:
    """云端每日调用计数（进程内存，重启清零——单用户本地场景足够）。

    `limit <= 0` 表示不限制。跨天自动归零（按本地日期）。

    `limit` 是**可写的**（V1.0）：家长在配置页面上改"每日最大云端调用次数"时，
    改的是这一份共享计数器的上限，而不是重建一个计数器——重建会把"今天已经
    用了多少次"一起丢掉，那正好是这个数字最该保住的部分。
    """

    def __init__(self, limit: int) -> None:
        self._limit = max(0, int(limit))
        self._day: str | None = None
        self._used = 0
        self._lock = asyncio.Lock()

    @property
    def limit(self) -> int:
        return self._limit

    @limit.setter
    def limit(self, value: int) -> None:
        number = int(value)
        self._limit = number if number > 0 else 0

    @property
    def used(self) -> int:
        """今日已用（只读，给家长后台显示"今天还剩多少"）。"""
        self._roll_day_if_needed()
        return self._used

    def _roll_day_if_needed(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        if self._day != today:
            self._day = today
            self._used = 0

    def allows(self) -> bool:
        """是否还允许一次云端调用。"""
        if self._limit <= 0:
            return True
        self._roll_day_if_needed()
        return self._used < self._limit

    def record(self) -> None:
        self._roll_day_if_needed()
        self._used += 1


class RoutingLLMClient(LLMClient):
    """本地优先、云端兜底的组合客户端。

    - `local` / `cloud` 都可为 `None`（本地被关闭 / 云端被关闭），
      但**不能同时为空**——那样没有任何引擎可用，构造时直接拒绝；
    - `provider` / `model_name` 是**动态属性**：反映最近一次实际使用的
      提供方，SSE 的 `meta` 事件因此在兜底发生后也能如实报告
      "这条回答是谁生成的"；
    - 每次请求**最多兜底一次**：本地 → 云端是一条单向链，不存在
      云端失败再回本地的循环；云端自身的重试次数由配置限定。
    """

    def __init__(
        self,
        *,
        local: LLMClient | None,
        cloud: LLMClient | None,
        router: ModelRouter,
        daily_call_limit: int = 0,
        daily_call_counter: DailyCallCounter | None = None,
    ) -> None:
        if local is None and cloud is None:
            raise ValueError("RoutingLLMClient 需要至少一个可用引擎（local / cloud）")
        self._local = local
        self._cloud = cloud
        self._router = router
        # V1.0：计数器可以由装配层传进来（**跨请求共享一份**）。
        # 自己 new 一份在语义上是个假的上限——客户端是每个请求新建的，
        # 于是"每日 200 次"会变成"每次请求 200 次"。
        self._counter = daily_call_counter or DailyCallCounter(daily_call_limit)
        self.last_fallback_event: FallbackEvent | None = None
        self._last_provider = (local or cloud).provider  # type: ignore[union-attr]
        self._last_model = (local or cloud).model_name  # type: ignore[union-attr]

    # --- 动态能力 ---------------------------------------------------------

    @property
    def provider(self) -> str:
        """最近一次实际使用的提供方（兜底发生后如实变化）。"""
        return self._last_provider

    @property
    def model_name(self) -> str:
        return self._last_model

    @property
    def local_client(self) -> LLMClient | None:
        return self._local

    @property
    def cloud_client(self) -> LLMClient | None:
        return self._cloud

    @property
    def supports_vision(self) -> bool:  # type: ignore[override]
        """只要有一个引擎能处理图片，这个组合客户端就能收图；
        具体发给谁由路由器决定。"""
        return (self._local is not None and self._local.supports_vision) or (
            self._cloud is not None and self._cloud.supports_vision
        )

    async def aclose(self) -> None:
        for client in (self._local, self._cloud):
            if client is not None:
                await client.aclose()

    # --- 一次性调用 -------------------------------------------------------

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        decision = self._router.route(RouteTask(has_images=bool(options and options.images)))
        reply = await self._execute_chat(message, options=options, decision=decision)
        self._remember(reply.provider, reply.model)
        return reply

    async def _execute_chat(
        self,
        message: str,
        *,
        options: LLMChatOptions | None,
        decision: RouteDecision,
    ) -> LLMReply:
        if decision.provider is RouteProvider.LOCAL:
            return await self._chat_local(message, options=options)

        if decision.provider is RouteProvider.CLOUD:
            return await self._chat_cloud_or_raise(
                message, options=options, reason_code=decision.reason_code
            )

        # LOCAL_THEN_CLOUD：本地优先，失败才云端
        try:
            assert self._local is not None
            return await self._local.chat(message, options=options)
        except asyncio.CancelledError:
            raise
        except LLMError as local_exc:
            assert self._local is not None
            logger.warning(
                "本地调用失败，准备云端兜底 | reason=%s | local_code=%s",
                decision.reason_code,
                local_exc.code,
            )
            return await self._chat_cloud_or_raise(
                message,
                options=options,
                reason_code=decision.reason_code,
                local_exc=local_exc,
            )

    async def _chat_local(self, message: str, *, options: LLMChatOptions | None) -> LLMReply:
        assert self._local is not None
        return await self._local.chat(message, options=options)

    async def _chat_cloud_or_raise(
        self,
        message: str,
        *,
        options: LLMChatOptions | None,
        reason_code: str,
        local_exc: LLMError | None = None,
    ) -> LLMReply:
        """走云端；上限已到或云端不可用时给出**明确**的错误。"""
        assert self._cloud is not None
        if not self._counter.allows():
            # 配额耗尽时区分两种情况：本地失败在先（根因是本地，但没得兜了）
            # 与云端是唯一引擎（纯粹是配额问题）。学生看到的提示必须能行动。
            if local_exc is not None:
                raise LLMDailyLimitError(
                    "本地模型调用失败，且今天的云端调用次数已达上限，请明天再试",
                    details={
                        "reason_code": reason_code,
                        "daily_limit": self._counter.limit,
                        "local_error": local_exc.code,
                    },
                )
            raise LLMDailyLimitError(
                "今天云端调用次数已达到上限，请明天再试或直接使用本地模型",
                details={
                    "reason_code": reason_code,
                    "daily_limit": self._counter.limit,
                },
            )
        try:
            reply = await self._cloud.chat(message, options=options)
        except LLMError as cloud_exc:
            if local_exc is not None:
                # 两边都失败：给出一条明确的错误，两边原因都带回去
                raise LLMFallbackExhaustedError(
                    "本地与云端模型都没能回答这次请求",
                    details={
                        "reason_code": reason_code,
                        "local_error": local_exc.code,
                        "cloud_error": cloud_exc.code,
                    },
                ) from cloud_exc
            raise  # 云端是唯一引擎，如实抛它自己的错误
        self._counter.record()
        self._record_fallback(
            reason_code=reason_code,
            local_failed=local_exc is not None,
            provider=reply.provider,
            model=reply.model,
            streamed=False,
        )
        return reply

    # --- 流式 -------------------------------------------------------------

    async def astream(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> AsyncIterator[LLMStreamDelta]:
        decision = self._router.route(RouteTask(has_images=bool(options and options.images)))

        if decision.provider is RouteProvider.LOCAL:
            async for delta in self._stream_local(message, options=options):
                yield delta
            return
        if decision.provider is RouteProvider.CLOUD:
            async for delta in self._stream_cloud_or_raise(
                message, options=options, reason_code=decision.reason_code
            ):
                yield delta
            return

        # LOCAL_THEN_CLOUD：本地流在**第一个增量之前**失败才允许换云端——
        # 已经吐过正文再失败，换云端会把半截回答重讲一遍，学生看到的是重复内容。
        assert self._local is not None
        emitted = False
        stream_error: LLMError | None = None
        try:
            async for delta in self._local.astream(message, options=options):
                emitted = True
                self._remember(self._local.provider, self._local.model_name)  # type: ignore[union-attr]
                yield delta
        except asyncio.CancelledError:
            raise
        except LLMError as exc:
            if emitted:
                logger.warning(
                    "本地流式在已输出 %d 个增量后失败，不能安全兜底 | reason=%s",
                    1,
                    decision.reason_code,
                )
                raise
            stream_error = exc

        if not emitted and stream_error is not None:
            async for delta in self._stream_cloud_or_raise(
                message, options=options, reason_code=decision.reason_code
            ):
                yield delta

    async def _stream_local(
        self, message: str, *, options: LLMChatOptions | None
    ) -> AsyncIterator[LLMStreamDelta]:
        assert self._local is not None
        async for delta in self._local.astream(message, options=options):
            self._remember(self._local.provider, self._local.model_name)  # type: ignore[union-attr]
            yield delta

    async def _stream_cloud_or_raise(
        self,
        message: str,
        *,
        options: LLMChatOptions | None,
        reason_code: str,
    ) -> AsyncIterator[LLMStreamDelta]:
        assert self._cloud is not None
        if not self._counter.allows():
            raise LLMDailyLimitError(
                "今天云端调用次数已达到上限，请明天再试或直接使用本地模型",
                details={"reason_code": reason_code, "daily_limit": self._counter.limit},
            )

        emitted_any = False
        used_model = self._cloud.model_name
        try:
            async for delta in self._cloud.astream(message, options=options):
                if delta.text:
                    if not emitted_any:
                        # 首个正文增量到手 = 云端真的连上了，记一次调用与事件
                        self._counter.record()
                        self._record_fallback(
                            reason_code=reason_code,
                            local_failed=True,
                            provider=self._cloud.provider,
                            model=self._cloud.model_name,
                            streamed=True,
                        )
                    emitted_any = True
                self._remember(self._cloud.provider, self._cloud.model_name)
                used_model = self._cloud.model_name
                yield delta
        except LLMError:
            # 云端流失败：计数是否已记？只在已确认连接（发过事件）后记一次——
            # 上面首增量时已记，这里不再重复。
            raise

        if not emitted_any:
            # 云端连上了但一条正文都没吐（空回答场景由云端客户端自己抛错），
            # 走到这里说明流正常结束但为空——同样算一次调用。
            self._counter.record()
            self._record_fallback(
                reason_code=reason_code,
                local_failed=True,
                provider=self._cloud.provider,
                model=used_model,
                streamed=True,
            )

    # --- 记录 -------------------------------------------------------------

    def _record_fallback(
        self,
        *,
        reason_code: str,
        local_failed: bool,
        provider: str,
        model: str,
        streamed: bool,
    ) -> None:
        context = current_fallback_context()
        event = FallbackEvent(
            reason_code=reason_code,
            local_failed=local_failed,
            provider=provider,
            model=model,
            session_id=context.get("session_id"),
            request_id=context.get("request_id"),
            streamed=streamed,
        )
        self.last_fallback_event = event
        # spec：记录时间 / session_id / 原因 / 本地是否失败 / provider / 模型。
        # 不记录密钥、图片数据或任何思考内容。
        logger.info(
            "云端兜底 | timestamp=%s | session_id=%s | request_id=%s | "
            "reason=%s | local_failed=%s | provider=%s | model=%s | streamed=%s",
            event.timestamp,
            event.session_id or "-",
            event.request_id or "-",
            event.reason_code,
            event.local_failed,
            event.provider,
            event.model,
            event.streamed,
        )

    def _remember(self, provider: str, model: str) -> None:
        self._last_provider = provider
        self._last_model = model
