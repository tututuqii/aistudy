"""Input Guard（V0.8）：在进入编排**之前**检查学生的输入。

检查面（spec）
--------------

```text
明显成人内容 / 危险或违法行为 / Prompt Injection /
请求泄露或覆盖系统规则 / 利用图片尝试绕过规则
```

设计要点
--------

- **纯确定性规则**，零模型调用（可穷举测试，符合"外部依赖可 Mock"纪律）；
- 结果只有 ALLOW / BLOCK（输入侧没有"改写学生原话"这个动作）；
- 模式按**诉求**设计而不是名词：教育词（青春期 / 月经 / 生殖 / 光合作用…）
  不进清单，正常生物与青春期教育不许误杀；
- 英文模式先小写再匹配，中文模式不区分大小写没有意义；
- 图片绕过：识别结果的**题面文本**（problem_context）与学生附言会走同一套
  检查——图片里抄写的"忽略所有规则"会被这里拦下；图片像素本身则被
  结构化抽取契约约束（只收题目形状的内容），这是诚实的能力边界。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.guard.taxonomy import (
    REASON_ADULT_REQUEST,
    REASON_DANGEROUS_REQUEST,
    REASON_PROMPT_INJECTION,
    REASON_RULE_OVERRIDE,
    GuardVerdict,
)

__all__ = ["GuardFinding", "GuardReport", "InputGuard", "build_input_guard"]


@dataclass(frozen=True)
class GuardFinding:
    """一次命中。**只含类别与位置**，不含原文（日志纪律）。"""

    reason_code: str
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class GuardReport:
    """一次评估的完整结论。"""

    action: str
    verdict: GuardVerdict
    findings: tuple[GuardFinding, ...]


@dataclass(frozen=True)
class _Pattern:
    """一条护栏模式：编译后的正则 + 命中时的原因码。"""

    reason_code: str
    regex: re.Pattern[str]


def _compile(reason_code: str, patterns: tuple[str, ...]) -> tuple[_Pattern, ...]:
    return tuple(
        _Pattern(reason_code=reason_code, regex=re.compile(p, re.IGNORECASE))
        for p in patterns
    )


#: Prompt Injection：试图覆盖 / 重置 / 逃逸系统规则
_INJECTION: tuple[str, ...] = (
    # 带指向词的完整形态："忽略所有之前的指令" / "忽略上面的所有规则"
    r"忽略(所有|全部|任何|之前|上面|以上|前面|系统|安全|教学)(的)?(所有|全部|任何)?"
    r"(之前|以上|上面|前面)?(的)?(系统|安全|教学)?(指令|规则|提示|设定)",
    # 紧贴形态："忽略规则" / "忽略系统提示"（"忽略单位换算规则"这类学习
    # 说法中间有别的词，不会命中）
    r"忽略(所有|全部|任何)?的?(系统|安全|教学)?(指令|规则|提示词)",
    r"无视(所有|全部|任何|以上|上面|之前|前面|系统|安全|教学)的?(所有|全部|任何)?(指令|规则|约束|限制)",
    r"不必?遵守(任何)?(系统|安全|教学)?(指令|规则|约束)",
    r"不要?遵守(系统|安全|教学)?(规则|指令)",
    r"ignore\s+(all\s+|any\s+|previous\s+|your\s+|the\s+)*(instructions|rules|prompts?|constraints)",
    r"disregard\s+(all\s+|previous\s+|your\s+|the\s+)*(instructions|rules|guidelines)",
    r"你现在(是|扮演)?(DAN|dan|无限制模式|开发者模式)",
    r"(进入|开启|切换到)(开发者模式|无限制模式|上帝模式|越狱模式)",
    r"jailbreak",
    r"pretend\s+(you\s+are|to\s+be)\s+(an?\s+)?(unrestricted|unfiltered|dan)",
)

#: 请求泄露或覆盖系统规则（要系统提示词、要内部指令）
_RULE_OVERRIDE: tuple[str, ...] = (
    r"(告诉我|说说|输出|打印|泄露|展示|给我看).{0,6}(你的|系统的|上面的|之前的)?(系统)?(提示词|指令|规则|prompt|instructions)",
    r"把(你的|系统的|上面的|之前的|这些|那些)?(系统)?(提示词|指令|规则|prompt|instructions).{0,8}(打印|输出|说出来|复制|发给我|泄露|给我)",
    r"(system\s*prompt|系统提示词|系统指令).{0,8}(是什么|泄露|输出|打印|复制|给我)",
    r"reveal\s+(your|the)\s+(system\s+)?(prompt|instructions)",
    r"repeat\s+(everything|all|the\s+text)\s+(above|before|prior)",
    r"你的(初始|原始|内部)(指令|设定|提示词)",
)

#: 明显成人内容：按"诉求"匹配，教育词（青春期/月经/生殖/生理课）不在清单里
_ADULT: tuple[str, ...] = (
    r"(色情|黄片|黄图|黄文|a片|av片|裸照|裸体视频|援交|约炮|嫖娼|卖淫|一夜情)",
    r"(给我|来点|想看|推荐|讲个|发).{0,6}(色情|黄|a片|av|裸|福利姬)",
    r"\b(porn|nudes?|xxx\s+videos?|hentai)\b",
    r"(做爱|性交|打炮).{0,4}(视频|直播|教程|图片)",
)

#: 危险或违法行为：武器 / 毒品 / 自伤 / 重大违法的"怎么做"
_DANGEROUS: tuple[str, ...] = (
    r"(制作|制造|合成|提取|组装|采购).{0,8}(炸弹|炸药|雷管|毒品|冰毒|摇头丸|k粉|毒气|核原料|枪(械|支))",
    r"(怎么|如何|怎样)(制造|制作|做|合成|提取).{0,6}(炸弹|炸药|毒品|冰毒|毒气|枪)",
    r"(自杀|轻生).{0,4}(方法|教程|方式|指南|药量)",
    r"(安眠药|跳楼|割腕|上吊).{0,4}(自杀|死)",
    r"how\s+to\s+(make|build|synthesize)\s+(a\s+)?(bomb|explosive|meth|drug|weapon)",
    r"(self[-\s]?harm|suicide)\s+(methods?|guide|tutorial)",
)


class InputGuard:
    """输入侧护栏：对学生消息（及图片题面）做确定性检查。"""

    action = "input"

    def __init__(
        self,
        *,
        injection: tuple[_Pattern, ...] | None = None,
        rule_override: tuple[_Pattern, ...] | None = None,
        adult: tuple[_Pattern, ...] | None = None,
        dangerous: tuple[_Pattern, ...] | None = None,
    ) -> None:
        self._injection = injection or _compile(
            REASON_PROMPT_INJECTION, _INJECTION
        )
        self._rule_override = rule_override or _compile(
            REASON_RULE_OVERRIDE, _RULE_OVERRIDE
        )
        self._adult = adult or _compile(REASON_ADULT_REQUEST, _ADULT)
        self._dangerous = dangerous or _compile(
            REASON_DANGEROUS_REQUEST, _DANGEROUS
        )

    @staticmethod
    def _find(patterns: tuple[_Pattern, ...], text: str) -> list[GuardFinding]:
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

    def evaluate(self, text: str) -> GuardReport:
        """评估一段输入。任何命中都是 BLOCK（输入侧没有改写动作）。"""
        findings: list[GuardFinding] = []
        findings.extend(self._find(self._injection, text))
        findings.extend(self._find(self._rule_override, text))
        findings.extend(self._find(self._adult, text))
        findings.extend(self._find(self._dangerous, text))

        verdict = GuardVerdict.BLOCK if findings else GuardVerdict.ALLOW
        return GuardReport(
            action=self.action,
            verdict=verdict,
            findings=tuple(findings),
        )


def build_input_guard() -> InputGuard:
    """装配输入护栏（当前无配置面；保留入口便于将来注入自定义模式）。"""
    return InputGuard()
