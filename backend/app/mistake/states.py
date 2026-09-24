"""错题分析的阶段定义与迁移规则（V0.6.7）。

阶段与 spec 的流程一一对应
--------------------------

```text
AWAITING_IMAGE        进入错题分析，等学生上传一张图
EXTRACTING            正在识别
AWAITING_CONFIRMATION 已出结果，等学生核对 / 修正 / 多题时选一道
ANALYZING             正在做错误定位
GUIDING               引导订正中（复用教学引擎的 MISTAKE_ANALYSIS）
SOLVED / ABANDONED    终态
```

关于 `ANALYZING` 为什么不落库
----------------------------

`EXTRACTING` 会落库：识别要调一次几十分钟级别 CPU 推理的多模态请求，
中途进程崩掉时"卡在识别中"是**需要被看见**的。

`ANALYZING` 不会：本版本的"错误定位"（最早出错的那一步、错误类型）已经在识别
阶段一并产出，确认动作只是一次纯数据库写入——不存在"卡在分析中"的窗口。
所以它保留在阶段枚举里（前端在确认请求进行中显示"正在分析…"），
但不作为可持久状态，避免在库里留下一行永远查不出意义的瞬时状态。

为什么不复用教学状态机的枚举
----------------------------

这是**两件事**：`teaching_states` 回答"这道题教到哪个提示等级了"，
`mistake_workflows` 回答"这次图片分析走到哪一步了"。硬塞进一张表会让
"等待上传图片"变成一种教学状态，而它显然不是。复用点在**引导阶段之后**：
进入 `GUIDING` 时用 `TeachingStrategy.MISTAKE_ANALYSIS` 建教学状态，
此后完全交给既有的状态机与编译器——一套状态机，没有第二套。
"""

from __future__ import annotations

from enum import Enum

from app.mistake.errors import InvalidMistakeTransitionError

__all__ = [
    "ALLOWED_MISTAKE_TRANSITIONS",
    "MISTAKE_STAGE_LABELS",
    "TERMINAL_MISTAKE_STAGES",
    "MistakeStage",
    "advance_stage",
    "can_accept_image",
]


class MistakeStage(Enum):
    """一次错题分析的阶段。

    与教学包的枚举一样用**普通 `Enum`**（不是 `str, Enum`），成员名就是对外
    规范字符串——`MistakeStage["GUIDING"]` 可用、`MistakeStage("GUIDING")` 会
    抛异常，所以"库里读出一个没见过的阶段"一定是个响亮的失败。
    """

    AWAITING_IMAGE = "AWAITING_IMAGE"
    EXTRACTING = "EXTRACTING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    ANALYZING = "ANALYZING"
    GUIDING = "GUIDING"
    SOLVED = "SOLVED"
    ABANDONED = "ABANDONED"


#: 阶段 → 中文名（UI 与日志用；不进契约，现取）
MISTAKE_STAGE_LABELS: dict[MistakeStage, str] = {
    MistakeStage.AWAITING_IMAGE: "等待上传图片",
    MistakeStage.EXTRACTING: "正在识别",
    MistakeStage.AWAITING_CONFIRMATION: "等待确认",
    MistakeStage.ANALYZING: "正在分析",
    MistakeStage.GUIDING: "引导订正",
    MistakeStage.SOLVED: "已完成",
    MistakeStage.ABANDONED: "已放弃",
}

#: 终态：进去之后不再迁移（`SOLVED` 是可以重开一题的，但那是**新的工作流**）
TERMINAL_MISTAKE_STAGES: frozenset[MistakeStage] = frozenset(
    {MistakeStage.SOLVED, MistakeStage.ABANDONED}
)

#: 允许的迁移。写成显式表而不是散在 if 里，是为了让"哪一步能到哪一步"
#: 只有一份，且可以被测试逐条钉住。
#:
#: 两处刻意的设计：
#: - `EXTRACTING` 能退回 `AWAITING_IMAGE`：识别失败（模型不可用、结果不合法、
#:   图里没题）之后必须回到"等你重新传一张"，而不是卡在识别中；
#: - `AWAITING_CONFIRMATION` 能回到 `EXTRACTING`：学生觉得识别得不对，
#:   可以直接换一张图重来，不必先放弃这次分析。
ALLOWED_MISTAKE_TRANSITIONS: dict[MistakeStage, frozenset[MistakeStage]] = {
    MistakeStage.AWAITING_IMAGE: frozenset(
        {MistakeStage.EXTRACTING, MistakeStage.ABANDONED}
    ),
    MistakeStage.EXTRACTING: frozenset(
        {
            MistakeStage.AWAITING_CONFIRMATION,
            MistakeStage.AWAITING_IMAGE,
            MistakeStage.ABANDONED,
        }
    ),
    MistakeStage.AWAITING_CONFIRMATION: frozenset(
        {MistakeStage.GUIDING, MistakeStage.EXTRACTING, MistakeStage.ABANDONED}
    ),
    MistakeStage.ANALYZING: frozenset({MistakeStage.GUIDING, MistakeStage.ABANDONED}),
    MistakeStage.GUIDING: frozenset(
        {MistakeStage.SOLVED, MistakeStage.ABANDONED}
    ),
    MistakeStage.SOLVED: frozenset(),
    MistakeStage.ABANDONED: frozenset(),
}


def advance_stage(current: MistakeStage, target: MistakeStage) -> MistakeStage:
    """校验并返回目标阶段；非法迁移抛 `InvalidMistakeTransitionError`。

    它**不写库**——写库是服务层的事。把它做成纯函数，是为了让整张迁移表
    可以脱离数据库与网络逐格测试（"从 SOLVED 还能不能回到 GUIDING"这种问题，
    应该有一条测试直接回答）。
    """
    if not isinstance(current, MistakeStage) or not isinstance(target, MistakeStage):
        raise InvalidMistakeTransitionError(
            "阶段迁移的入参不是 MistakeStage",
            details={
                "current": getattr(current, "name", repr(current)),
                "target": getattr(target, "name", repr(target)),
            },
        )

    allowed = ALLOWED_MISTAKE_TRANSITIONS[current]
    if target not in allowed:
        raise InvalidMistakeTransitionError(
            f"错题流程不允许从 {current.name} 走到 {target.name}",
            details={
                "current": current.name,
                "target": target.name,
                "allowed": sorted(stage.name for stage in allowed),
            },
        )
    return target


def can_accept_image(stage: MistakeStage) -> bool:
    """当前阶段是否还能接收一张新图。

    能接收的有两处：还没传过的 `AWAITING_IMAGE`，以及识别完但学生觉得不对、
    想换一张重来的 `AWAITING_CONFIRMATION`。
    """
    if not isinstance(stage, MistakeStage):
        return False
    return MistakeStage.EXTRACTING in ALLOWED_MISTAKE_TRANSITIONS[stage]
