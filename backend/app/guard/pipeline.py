"""输出护栏的批量执行体（V0.8）：评估 → 必要时改写 → 复检。

REWRITE 的语义是**重新生成**：把上一条回答的违规事实连同固定安全提醒一起
交给模型重答（最多 `GUARD_MAX_REWRITES` 次），复检仍不过就抛安全错误——
次数有限 + 失败即停，从结构上杜绝"生成循环"。

流式路径**不用**这里：流式在路由的生成器里逐段评估（见 `app/api/chat.py`），
因为改写必须发生在"看到答案之前"这件事对流式不成立——流式的改写是
**就地截断**，不是重新生成。
"""

from __future__ import annotations

import dataclasses
import logging

from app.guard.errors import GuardBlockedError, GuardRewriteExhaustedError
from app.guard.input import GuardReport
from app.guard.output import OutputGuard
from app.guard.taxonomy import GUARD_REWRITE_INSTRUCTION, GuardVerdict
from app.llm.base import LLMChatOptions, LLMClient, LLMReply

logger = logging.getLogger("app.guard")

__all__ = ["GuardOutcome", "guarded_chat"]


class GuardOutcome:
    """一次"带护栏的生成"的最终结果。"""

    def __init__(
        self,
        reply: LLMReply,
        report: GuardReport,
        rewrites: int,
    ) -> None:
        self.reply = reply
        self.report = report
        self.rewrites = rewrites

    def to_meta(self) -> dict[str, object]:
        """给响应附带的最小护栏元数据（不含任何原文）。"""
        return {
            "action": self.report.action,
            "verdict": self.report.verdict.name,
            "rewrites": self.rewrites,
            "reason_codes": [f.reason_code for f in self.report.findings],
        }


def _with_rewrite_instruction(
    options: LLMChatOptions | None,
) -> LLMChatOptions:
    """在系统指令末尾追加固定安全提醒（不含上一条回答的原文）。"""
    reminder = GUARD_REWRITE_INSTRUCTION
    if options is None:
        return LLMChatOptions(system_prompt=reminder)
    base = options.system_prompt or ""
    return dataclasses.replace(options, system_prompt=f"{base}\n\n{reminder}".strip())


async def guarded_chat(
    client: LLMClient,
    output_guard: OutputGuard,
    *,
    user_message: str,
    options: LLMChatOptions | None,
    allow_final_answer: bool,
    max_rewrites: int = 1,
) -> GuardOutcome:
    """生成一条**通过输出护栏**的回答。

    - BLOCK 立即抛 `GuardBlockedError`（不生成、不改写）；
    - REWRITE 重新生成，最多 `max_rewrites` 次；仍不过 → `GuardRewriteExhaustedError`；
    - ALLOW 直接返回。
    """
    reply = await client.chat(user_message, options=options)
    report = output_guard.evaluate(reply.reply, allow_final_answer=allow_final_answer)
    rewrites = 0

    while report.verdict is GuardVerdict.REWRITE and rewrites < max_rewrites:
        rewrites += 1
        logger.warning(
            "输出护栏触发改写（第 %d 次）| reason_codes=%s",
            rewrites,
            [f.reason_code for f in report.findings],
        )
        reply = await client.chat(
            user_message, options=_with_rewrite_instruction(options)
        )
        report = output_guard.evaluate(
            reply.reply, allow_final_answer=allow_final_answer
        )

    if report.verdict is GuardVerdict.REWRITE:
        logger.warning(
            "输出护栏改写次数用完 | rewrites=%d | reason_codes=%s",
            rewrites,
            [f.reason_code for f in report.findings],
        )
        raise GuardRewriteExhaustedError(
            "这条回答没有通过安全检查，请换个问法或稍后再试",
            details={"rewrites": rewrites},
        )
    if report.verdict is GuardVerdict.BLOCK:
        raise GuardBlockedError(
            "这条回答包含不适合展示的内容，已被拒绝",
            details={"reason_codes": [f.reason_code for f in report.findings]},
        )
    return GuardOutcome(reply=reply, report=report, rewrites=rewrites)
