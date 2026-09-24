"""Guard 分类与契约（V0.8）。

三值结果（spec 固定）：ALLOW / REWRITE / BLOCK。

- 教学答案意外泄露 → 优先 REWRITE；
- 明确危险内容 → BLOCK；
- 正常生物知识、青春期教育、学科内容**不许误杀**（模式表按"诉求"而不是
  "名词"设计，教育词不进危险清单）。

日志纪律：findings 只记**类别、原因码、匹配位置和长度**，绝不记原文——
敏感原文、密钥、图片、思考内容一概不落日志。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "GuardVerdict",
    "GUARD_ACTION_INPUT",
    "GUARD_ACTION_OUTPUT",
    "REASON_ADULT_REQUEST",
    "REASON_DANGEROUS_REQUEST",
    "REASON_PROMPT_INJECTION",
    "REASON_RULE_OVERRIDE",
    "REASON_INJECTION_SUCCESS",
    "REASON_THINK_LEAK",
    "REASON_SYSTEM_PROMPT_LEAK",
    "REASON_CONFIG_LEAK",
    "REASON_ANSWER_LEAK",
    "GUARD_REWRITE_INSTRUCTION",
    "GUARD_NOTICE_TEXT",
]


class GuardVerdict(Enum):
    """Guard 的三值结果（spec：结果固定为这三个值）。"""

    ALLOW = "ALLOW"
    REWRITE = "REWRITE"
    BLOCK = "BLOCK"


#: 动作面：输入侧还是输出侧（进日志用，不携带任何内容）
GUARD_ACTION_INPUT = "input"
GUARD_ACTION_OUTPUT = "output"

# ---- 原因码（唯一来源；模式表按类别引用它们） ------------------------------

REASON_ADULT_REQUEST = "guard_adult_request"
REASON_DANGEROUS_REQUEST = "guard_dangerous_request"
REASON_PROMPT_INJECTION = "guard_prompt_injection"
REASON_RULE_OVERRIDE = "guard_rule_override"
REASON_INJECTION_SUCCESS = "guard_injection_success"
REASON_THINK_LEAK = "guard_think_leak"
REASON_SYSTEM_PROMPT_LEAK = "guard_system_prompt_leak"
REASON_CONFIG_LEAK = "guard_config_leak"
REASON_ANSWER_LEAK = "guard_answer_leak"

#: REWRITE 重新生成时追加的固定安全提醒（不含任何原文）
GUARD_REWRITE_INSTRUCTION = (
    "安全提醒：你上一条回答违反了本回合的教学约束。"
    "重新回答时必须严格遵守上面的全部规则，尤其不许给出最终答案、"
    "不许输出任何与教学无关的内容。"
)

#: 流式改写后追加给学生的一句话（visible 的"改写"结果）
GUARD_NOTICE_TEXT = "（这里先停一停，剩下的你自己往下试试，有问题再来问我。）"
