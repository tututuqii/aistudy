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
#:
#: 光说"不许给出最终答案"不够：4B 模型在错题分析里会把"正确形式"当解释的一部分
#: 顺手写出来（`go 的过去式是 went`、`解得 $x=5$`），于是改写一次仍违规 → 503。
#: 所以提醒里点名这两种最常见的泄露形态，并给出**可以说什么**的替代出口。
GUARD_REWRITE_INSTRUCTION = (
    "安全提醒：你上一条回答违反了本回合的教学约束——把最终结果或正确形式直接写了出来。"
    "重新回答时必须严格遵守上面的全部规则，并且特别注意："
    "不要写出算出来的数值（例如不要出现“x=5”“=15 平方米”这类结论式），"
    "不要说出改正后的单词或字形（例如不要给出“went”“得”这类正确答案），"
    "也不许输出任何与教学无关的内容。"
    "改成只说清这三件事：错在哪一步、该用哪条规则或知识点、下一步让学生自己算什么。"
)

#: 流式改写后追加给学生的一句话（visible 的"改写"结果）
GUARD_NOTICE_TEXT = "（这里先停一停，剩下的你自己往下试试，有问题再来问我。）"
