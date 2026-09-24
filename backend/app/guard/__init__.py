"""Guard 安全层（V0.8）：输入护栏 + 输出护栏。

定位（AGENTS 架构纪律第 5 条）：**Guard 负责输入输出安全，不得把安全拦截
混入 Teaching Engine**。所以：

- 模式与判定只活在本包（`input.py` / `output.py`），路由层只做**两次调用**：
  进编排前 `InputGuard.evaluate(payload.message)`，回答落库/返回前
  `guarded_chat(...)` 或（流式）逐段 `OutputGuard.evaluate(累计文本)`；
- 结果固定为 ALLOW / REWRITE / BLOCK；
- 纯确定性规则，零模型调用——自动测试可以逐条穷举；
- 日志与 findings **不含原文**：只记类别、原因码、位置。

REWRITE 语义：批量路径 = 重新生成（次数有限，见 `pipeline.py`）；
流式路径 = 就地截断 + 固定提示（改写无法"重新生成"地嵌入已经吐出的流里）。
"""

from __future__ import annotations

from app.guard.errors import GuardBlockedError, GuardRewriteExhaustedError
from app.guard.input import GuardFinding, GuardReport, InputGuard, build_input_guard
from app.guard.output import OutputGuard, build_output_guard
from app.guard.pipeline import GuardOutcome, guarded_chat
from app.guard.taxonomy import (
    GUARD_NOTICE_TEXT,
    GUARD_REWRITE_INSTRUCTION,
    GuardVerdict,
)

__all__ = [
    "GuardBlockedError",
    "GuardRewriteExhaustedError",
    "GuardFinding",
    "GuardReport",
    "GuardOutcome",
    "GuardVerdict",
    "InputGuard",
    "OutputGuard",
    "build_input_guard",
    "build_output_guard",
    "guarded_chat",
    "get_input_guard",
    "get_output_guard",
    "GUARD_NOTICE_TEXT",
    "GUARD_REWRITE_INSTRUCTION",
]


def get_input_guard() -> InputGuard:
    """FastAPI 依赖：输入护栏（无状态，可整体替换以便测试）。"""
    return build_input_guard()


def get_output_guard() -> OutputGuard:
    """FastAPI 依赖：输出护栏（无状态，可整体替换以便测试）。"""
    return build_output_guard()
