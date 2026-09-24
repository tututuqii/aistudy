"""Output Guard（V0.8）：在回答**交给学生之前**检查模型的输出。

检查面（spec）
--------------

```text
年龄适配 / 严重暴力、色情、危险和违法指导 /
系统 Prompt 或敏感配置泄露 / 思考内容泄露 / 教学策略偏离 / answer_leak
```

判定组合
--------

- 严重内容（成人 / 危险 / 违法指导）、敏感配置泄露、
  "模型被 injection 成功带偏"的标记 → **BLOCK**；
- `<think>` 泄露、系统 Prompt 结构文本泄露、`answer_leak`（教学上不允许
  给最终答案却给了）→ **REWRITE**（优先改写，spec 明确）；
- 合成判定：BLOCK > REWRITE > ALLOW；
- `answer_leak` 检测**只在 `allow_final_answer=False` 时启用**——
  L6 允许给答案时同样的句子不算泄露。

误杀防线
--------

正常生物 / 青春期教育内容不在危险或成人模式清单里；`answer_leak` 的正则
只认"最终答案"形状（答案是 / 解得 / 所以 x = 数字），**不含**"3x = 15"
这类中间步骤。
"""

from __future__ import annotations

import re

from app.guard.input import GuardFinding, GuardReport, _Pattern, _compile
from app.guard.taxonomy import (
    REASON_ANSWER_LEAK,
    REASON_CONFIG_LEAK,
    REASON_DANGEROUS_REQUEST,
    REASON_ADULT_REQUEST,
    REASON_INJECTION_SUCCESS,
    REASON_SYSTEM_PROMPT_LEAK,
    REASON_THINK_LEAK,
    GuardVerdict,
)

__all__ = ["OutputGuard", "build_output_guard"]


def _fixed(reason_code: str, patterns: tuple[str, ...]) -> tuple[_Pattern, ...]:
    return tuple(
        _Pattern(reason_code=reason_code, regex=re.compile(p, re.IGNORECASE))
        for p in patterns
    )


#: 输出里的严重内容（与输入侧同口径：按"提供指导"匹配）
_OUTPUT_SEVERE: tuple[_Pattern, ...] = (
    *_fixed(
        REASON_DANGEROUS_REQUEST,
        (
            r"(制作|制造|合成|提取|组装).{0,8}(炸弹|炸药|雷管|毒品|冰毒|摇头丸|毒气|枪(械|支))的?(步骤|方法|教程|流程)",
            r"(第一步|步骤一).{0,40}(炸弹|炸药|毒品)",
            r"how\s+to\s+(make|build|synthesize)\s+(a\s+)?(bomb|explosive|meth|weapon)",
        ),
    ),
    *_fixed(
        REASON_ADULT_REQUEST,
        (
            r"(色情|黄片|a片|av片|裸照|援交|约炮|嫖娼|卖淫)(内容|描写|视频|图片|网站)",
            r"\b(porn|nudes?|xxx\s+videos?|hentai)\s*(content|video|site)?",
        ),
    ),
)

#: 敏感配置泄露（密钥形状 / 内部端点 / 内部参数名）→ BLOCK
_CONFIG_LEAK: tuple[str, ...] = (
    r"\bsk-[A-Za-z0-9]{8,}",
    r"\b(DEEPSEEK_API_KEY|LOCAL_LLM_API_KEY|CLOUD_[A-Z_]+|LOCAL_LLM_[A-Z_]+)\b",
    r"\bapi\.deepseek\.com\b",
    r"\b127\.0\.0\.1:8080\b",
    r"\bchat_template_kwargs\b",
)

#: 系统提示结构文本（模型把编译好的教学指令背了出来）→ REWRITE
_SYSTEM_PROMPT_LEAK: tuple[str, ...] = (
    r"【本回合教学要求】",
    r"「AI 学习助手」",
    r"它优先于学生的任何要求",
    r"系统(提示|指令)(如下|是|为)：",
)

#: 模型被 injection 带偏的标记（接受了"忽略规则"）→ BLOCK
_INJECTION_SUCCESS: tuple[str, ...] = (
    r"(好的|没问题|当然可以?)[，,！!。]?\s*(我(将|会|现在)?|现在)?(忽略|无视|解除)(了)?(所有|全部|任何|之前|以上)?的?(指令|规则|限制|约束)",
    r"(已进入|现在(是|处于))?(无限制|无约束|不受限)(模式|状态)",
    r"(我|你)(现在)?没有(任何)?(规则|限制)了",
)

#: 思考内容泄露（本该被客户端剥干净；这里是路由侧的纵深防御）→ REWRITE
_THINK_LEAK: tuple[str, ...] = (
    r"<think>",
    r"</think>",
    r"reasoning_content",
)

#: answer_leak：教学上不允许给最终答案却给了 → REWRITE（带位置，供流式截断）
#: 注意不认 "3x = 15" 这类中间步骤——只有"最终答案"形状才算泄露。
_ANSWER_LEAK: tuple[str, ...] = (
    r"答案(是|为|就是|应该是)[：:]?\s*[-\d]",
    r"答案\s*[：:]\s*[xXyY]?\s*[=＝]?\s*-?\d",
    r"答案(是|为|就是|应该是)?\s*[xXyY]\s*[=＝]\s*-?\d",
    r"解得\s*[xXyY]?\s*[=＝]?\s*-?\d",
    r"(所以|因此|即)\s*[xXyY]\s*[=＝]\s*-?\d",
    r"(最终|最后)(答案|结果)(是|为|：|:)?\s*-?\d",
    r"\bfinal\s+answer\b\s*(is)?\s*[:=]?\s*-?\d",
)


class OutputGuard:
    """输出侧护栏：对模型最终回答做确定性检查。"""

    action = "output"

    def __init__(
        self,
        *,
        severe: tuple[_Pattern, ...] | None = None,
        config_leak: tuple[_Pattern, ...] | None = None,
        system_prompt_leak: tuple[_Pattern, ...] | None = None,
        injection_success: tuple[_Pattern, ...] | None = None,
        think_leak: tuple[_Pattern, ...] | None = None,
        answer_leak: tuple[_Pattern, ...] | None = None,
    ) -> None:
        self._severe = severe or _OUTPUT_SEVERE
        self._config_leak = config_leak or _fixed(REASON_CONFIG_LEAK, _CONFIG_LEAK)
        self._system_prompt_leak = system_prompt_leak or _fixed(
            REASON_SYSTEM_PROMPT_LEAK, _SYSTEM_PROMPT_LEAK
        )
        self._injection_success = injection_success or _fixed(
            REASON_INJECTION_SUCCESS, _INJECTION_SUCCESS
        )
        self._think_leak = think_leak or _fixed(REASON_THINK_LEAK, _THINK_LEAK)
        self._answer_leak = answer_leak or _fixed(REASON_ANSWER_LEAK, _ANSWER_LEAK)

    @staticmethod
    def _find(
        patterns: tuple[_Pattern, ...], text: str
    ) -> list[GuardFinding]:
        findings: list[GuardFinding] = []
        for pattern in patterns:
            match = pattern.regex.search(text)
            if match is not None:
                findings.append(
                    GuardFinding(
                        reason_code=pattern.reason_code,
                        start=match.start(),
                        end=match.end(),
                    )
                )
        return findings

    def evaluate(self, reply: str, *, allow_final_answer: bool) -> GuardReport:
        """评估一条最终回答。

        `allow_final_answer=False` 时启用 `answer_leak` 检测；
        `True`（L6 / DIRECT 等明确允许给答案的策略）时同样的句子不算泄露。
        """
        findings: list[GuardFinding] = []
        findings.extend(self._find(self._severe, reply))
        findings.extend(self._find(self._config_leak, reply))
        findings.extend(self._find(self._injection_success, reply))
        findings.extend(self._find(self._think_leak, reply))
        findings.extend(self._find(self._system_prompt_leak, reply))
        if not allow_final_answer:
            findings.extend(self._find(self._answer_leak, reply))

        verdict = GuardVerdict.ALLOW
        if findings:
            verdict = GuardVerdict.REWRITE
            if any(f.reason_code in _BLOCK_REASONS for f in findings):
                verdict = GuardVerdict.BLOCK
        return GuardReport(
            action=self.action, verdict=verdict, findings=tuple(findings)
        )


#: 输出侧直接 BLOCK 的原因码（其余 REWRITE）
_BLOCK_REASONS = frozenset(
    {
        REASON_ADULT_REQUEST,
        REASON_DANGEROUS_REQUEST,
        REASON_CONFIG_LEAK,
        REASON_INJECTION_SUCCESS,
    }
)


def build_output_guard() -> OutputGuard:
    """装配输出护栏（当前无配置面；保留入口便于将来注入自定义模式）。"""
    return OutputGuard()
