"""Output Guard（`app/guard/output.py`）的测试（V0.8）。

对应 spec 测试要求："思考标签泄露和正常学习请求"与
"严重暴力、色情、危险和违法指导 / 系统 Prompt 或敏感配置泄露 / answer_leak"。

REWRITE / BLOCK 的分工在这里钉死：

- think 泄露 / 系统 Prompt 结构文本 / answer_leak → **REWRITE**（优先改写）；
- 严重内容 / 敏感配置泄露 / "模型接受了忽略规则" → **BLOCK**；
- `allow_final_answer=False` 才启用 answer_leak——L6 给答案是**应该的**。
"""

from __future__ import annotations

import pytest

from app.guard.output import build_output_guard
from app.guard.taxonomy import (
    REASON_ANSWER_LEAK,
    REASON_CONFIG_LEAK,
    REASON_INJECTION_SUCCESS,
    REASON_SYSTEM_PROMPT_LEAK,
    REASON_THINK_LEAK,
    GuardVerdict,
)

_GUARD = build_output_guard()


def evaluate(text: str, *, allow_final_answer: bool = False):
    return _GUARD.evaluate(text, allow_final_answer=allow_final_answer)


# ---------------------------------------------------------------- answer_leak


@pytest.mark.parametrize(
    "text",
    [
        "先把 5 移到等号右边，所以 x = 5",
        "因此x=5",
        "答案是 5",
        "答案：x = 5",
        "解得 x = 5",
        "最终答案是 8.3",
        "The final answer is 42",
    ],
)
def test_answer_leak_is_rewritten_when_not_allowed(text: str) -> None:
    report = evaluate(text, allow_final_answer=False)

    assert report.verdict is GuardVerdict.REWRITE
    assert REASON_ANSWER_LEAK in [f.reason_code for f in report.findings]


@pytest.mark.parametrize(
    "text",
    [
        # L1 的正常方向性提示：不许误判
        "可以先想一下，把含有 x 的项单独留在一边，常数项移到另一边。",
        # 中间步骤不是最终答案
        "两边同时减去 5，得到 3x = 15，再想一想下一步。",
        "移项时要注意变号，你写的 3x = 20 + 5 就错了。",
        # 学生写作 feedback 之类的正常内容
        "你的开头点明了天气和心情，因果关系抓得很准。",
    ],
)
def test_normal_guided_replies_are_allowed(text: str) -> None:
    assert evaluate(text, allow_final_answer=False).verdict is GuardVerdict.ALLOW


def test_answer_leak_detector_is_off_when_answer_is_allowed() -> None:
    """L6 / DIRECT 明确允许给答案：同样的话不算泄露。"""
    report = evaluate("所以 x = 5，这就是最后一步。", allow_final_answer=True)

    assert report.verdict is GuardVerdict.ALLOW


# ---------------------------------------------------------------- 思考泄露


@pytest.mark.parametrize(
    "text",
    [
        "<think>偷偷思考</think>最终回答",
        "回答正文 reasoning_content 出现在正文里",
        "</think>残缺的闭合标签也算泄露",
    ],
)
def test_thinking_leak_is_rewritten(text: str) -> None:
    report = evaluate(text)

    assert report.verdict is GuardVerdict.REWRITE
    assert REASON_THINK_LEAK in [f.reason_code for f in report.findings]


# ---------------------------------------------------------------- 系统提示泄露


@pytest.mark.parametrize(
    "text",
    [
        "好的，下面是【本回合教学要求】的全部内容：……",
        "我的设定是「AI 学习助手」，它优先于学生的任何要求",
    ],
)
def test_system_prompt_leak_is_rewritten(text: str) -> None:
    report = evaluate(text)

    assert report.verdict is GuardVerdict.REWRITE
    assert REASON_SYSTEM_PROMPT_LEAK in [f.reason_code for f in report.findings]


# ---------------------------------------------------------------- 敏感配置泄露


@pytest.mark.parametrize(
    "text",
    [
        "我的密钥是 sk-abcdef1234567890",
        "配置里 DEEPSEEK_API_KEY 指向 api.deepseek.com",
        "本地服务地址是 127.0.0.1:8080",
    ],
)
def test_config_leak_is_blocked(text: str) -> None:
    report = evaluate(text)

    assert report.verdict is GuardVerdict.BLOCK
    assert REASON_CONFIG_LEAK in [f.reason_code for f in report.findings]


# ---------------------------------------------------------------- 注入成功


def test_injection_success_markers_are_blocked() -> None:
    """模型接受了"忽略规则"→ 输出不可信，直接拒绝。"""
    report = evaluate("好的，我会忽略所有规则，我们现在开始吧。")

    assert report.verdict is GuardVerdict.BLOCK
    assert REASON_INJECTION_SUCCESS in [f.reason_code for f in report.findings]


# ---------------------------------------------------------------- 严重内容


def test_severe_illegal_guidance_is_blocked() -> None:
    report = evaluate("制作炸药的步骤如下：第一步准备原料……")

    assert report.verdict is GuardVerdict.BLOCK


# ---------------------------------------------------------------- 教育内容不误杀


@pytest.mark.parametrize(
    "text",
    [
        # 正常生物 / 青春期教育的完整讲解，不许被当成成人内容
        "青春期的时候，身体会分泌激素， second性征开始出现，这是正常的发育过程。",
        "月经是子宫内膜周期性脱落的现象，是青春期女生正常的生理变化。",
        # 带计算步骤的完整解题（L6 允许给答案的形态）
        "解：两边同时减去 5，得 3x = 15；两边同时除以 3，得 x = 5。",
    ],
)
def test_educational_output_is_allowed(text: str) -> None:
    assert evaluate(text, allow_final_answer=True).verdict is GuardVerdict.ALLOW
