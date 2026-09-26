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

#: 引导词与数值之间的**排版噪声**：真实模型会写 `结果为 $15$ 平方米`、
#: `也就是 **15** 平方米`，LaTeX 与 Markdown 记号不许把判据打断。
_GAP = r"[\s$\\*_()]*"

#: 结论引导词：只有这些词后面跟出的数值才算"把答案报出来了"。
#: `得` 用固定宽度负向断言排掉"觉得/记得/显得"这类词内嵌套（Python `re`
#: 只支持定长 lookbehind，所以每个被排除的字单独列）。
_RESULT_CUES = (
    "所以|因此|那么|则|也就是|即|算出|得出|求得|解出|算得"
    "|(?<![觉记显值取获该准])得"
    "|结果|得数|答案|最终|最后|答[：:]|正确(?:做法|答案|结果|的?算式|形式)"
)

#: 形状 3 用的**更强**引导词：刻意**去掉** `即 / 则 / 那么`。
#: `8 个一（即 8）` 是同位语解释学生自己写过的数，不是把结论报出来——
#: 带单位的数值（形状 2）认"即 15 平方米"，裸数值不认（真模型语料里验过误杀）。
_CONCLUSION_CUES = (
    "所以|因此|也就是|算出|得出|求得|解出|算得|结果|得数|答案|最终|最后"
    "|(?<![觉记显值取获该准])得|答[：:]|应(?:该)?为|应该?是"
    "|正确(?:做法|答案|结果|的?算式|形式)"
    # 推导链的箭头也是结论引导词：`\Rightarrow x = 5` 与"所以 x=5"是一回事
    "|⇒|→|\\\\Rightarrow|\\\\implies"
)

#: 学生要求的那个量（"所以**面积**是15"里的"面积"）。只作可选修饰，
#: 没有引导词时**不单独**成立——否则"已知面积是20平方米，求宽"会被误杀。
_ASKED_QUANTITY = (
    "面积|周长|体积|表面积|侧面积|总价|价格|钱数|平均数|众数|中位数|和|差|积|商"
)

#: 带单位的量 = 一个最终结果（"15 平方米"）。裸数字不在此列，交给形状 3。
_UNITS = (
    "(?:平方|立方)?(?:米|厘米|分米|毫米|千米|公里|公顷)"
    "|(?:千|毫)?(?:克|升)|公斤|吨|斤"
    "|元|角|分|度|度[CC]?|小时|分钟|秒|天|周|年"
    "|个|人|只|本|张|辆|台|座|条|块|朵|次|组|种|份"
    "|倍|%|％"
)

#: 改正引导词：语法 / 字词题的"最终答案"就是一个词形，没有数字。
#: 刻意**不收**"应该用"——"应该用 cm 作单位"是正常的工具性提示。
_CORRECTION_CUES = (
    "应(?:该)?改[成为]|改写成?|应写作|应该?(?:填|选)"
    "|正确的?(?:形式|说法|答案|单词|拼写|时态|词形|句子)|正确的是"
    # 词形名称本身就是"答案的位置"：`go 的过去式是 went` 就是公布了答案
    "|过去式|过去分词|现在分词|原形|三单|第三人称单数|比较级|最高级"
    "|即"
)

#:
#: **不认固定答案短语**。V0.8 最初只认"答案是 / 解得 / 所以 x ="这类
#: 带"答案"字样的形状，于是 `5 × 3 = 15，也就是 15 平方米` 与
#: `实义动词要用过去式，即 went` 都能原样出去（独立验收 D-09 / MISTAKE-05）。
#: 现在按"**一个结论被报出来**"的四种形状识别：
#:
#: 1. 答案短语 + 数值（V0.8 原有，保留）；
#: 2. **结论引导词 + 数值 + 单位**（"也就是 15 平方米"）；
#: 3. **结论引导词 + (所求量) + 是/= + 数值 + 句读**（"所以面积是15。"）；
#: 4. **改正引导词 + 词形**（"即 went"、"应改为‘的’"）——语法/字词题的
#:    "最终答案"就是一个词形，没有数字。
#:
#: 三条**反误杀**边界（都有测试钉着）：
#: - 变量式中间步骤不算答案：`得到 3x = 15` 里数字挂在变量上，不报；
#: - 题面复述与构造例子不算答案：`边长为1米的正方形`、`每个篮子 6 个` 前面
#:   没有结论引导词，不报；
#: - 引号里的学生原句不报：`你写的“5+3=8”` 是错题分析必须复述的内容。
_ANSWER_LEAK: tuple[str, ...] = (
    # 1) 答案短语（V0.8 冻结形状；`_GAP` 让它对 `$x=5$` 这种 LaTeX 写法同样有效——
    #    真模型跑里 "从而解得 $x=5$" 就是从 `\s*` 的空隙里漏出去的）
    rf"答案(是|为|就是|应该是)[：:]?{_GAP}[-\d]",
    rf"答案{_GAP}[：:]{_GAP}[xXyY]?{_GAP}[=＝]?{_GAP}-?\d",
    rf"答案(是|为|就是|应该是)?{_GAP}[xXyY]{_GAP}[=＝]{_GAP}-?\d",
    rf"解得{_GAP}[xXyY]?{_GAP}[=＝]?{_GAP}-?\d",
    rf"(所以|因此|即){_GAP}[xXyY]{_GAP}[=＝]{_GAP}-?\d",
    rf"(最终|最后)(答案|结果)(是|为|：|:)?{_GAP}[-+]?\d+(?:[.,]\d+)?(?:{_GAP}/{_GAP}\d+)?",
    rf"\bfinal\s+answer\b\s*(is)?\s*[:=]?\s*-?\d",
    # 2) 结论引导词 + 数值 + 单位（数值含分数：`得 1/2 米`、`\frac{15}{1}`）
    rf"(?:{_RESULT_CUES}){_GAP}(?:{_ASKED_QUANTITY})?{_GAP}[=＝为是:：]?{_GAP}"
    rf"(?:约|大约)?{_GAP}[-+]?\d+(?:[.,]\d+)?(?:{_GAP}/{_GAP}\d+(?:[.,]\d+)?)?{_GAP}(?:{_UNITS})",
    # 3) 结论引导词 + (所求量) + 数值 + 句读 / "就是"（"所以面积是15。"、"得 5/6 就是对的"）
    rf"(?:{_CONCLUSION_CUES}){_GAP}(?:{_ASKED_QUANTITY})?{_GAP}[=＝为是:：]?{_GAP}"
    rf"(?:约|大约)?{_GAP}[-+]?\d+(?:[.,]\d+)?(?:{_GAP}/{_GAP}\d+(?:[.,]\d+)?)?"
    rf"(?={_GAP}(?:。|！|？|；|,|，|就是|才是|即为|$))",
    # 3b) 反方向：数值在前、"答案"在后（"所以 1/2 就是最终答案"）
    rf"[-+]?\d+(?:[.,]\d+)?(?:{_GAP}/{_GAP}\d+(?:[.,]\d+)?)?{_GAP}"
    rf"(?:才是|就是|即为|也就是)?{_GAP}(?:最终|正确|真正)?答[案]",
    # 4) 改正引导词 + 拉丁词形（"即 went"、"正确的是 went"、"过去式是 went"）
    #    Markdown 加粗（`即 **went**`）很常见，所以引导词与词形之间允许强调记号。
    rf"(?:{_CORRECTION_CUES})\s*[=＝:：为是]?\s*(?:\*\*|\*|__|_)?\s*[（(]?\s*[\"'“”『「]?\s*"
    rf"[A-Za-z][A-Za-z\s]{{1,24}}[A-Za-z]",
    # 4b) 改正引导词 + 引号里的中文改正（"应改为‘的’"）
    rf"(?:{_CORRECTION_CUES})\s*[=＝:：为是]?\s*(?:\*\*|\*|__|_)?\s*[“\"『「']\s*"
    rf"[^”\"』」']{{1,10}}[”\"』」']",
    # 5) 结论引导词 + **变量** = 数值 + 句读（真模型跑出来的漏洞：`计算得 $x=5$`）
    #    只认"$x=5$"这种"变量被单独赋值成一个数并以句读收尾"的写法：
    #    `得 $x=15 \div 3$`（还在算）与 `得到 $3x=15$`（系数还挂在 x 上）都不报。
    rf"(?:{_CONCLUSION_CUES}){_GAP}[xXyYabmn]n?{_GAP}[=＝]{_GAP}"
    rf"[-+]?\d+(?:[.,]\d+)?(?={_GAP}(?:。|！|？|；|,|，|$))",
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
