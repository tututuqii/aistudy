"""Model Router（V0.7）：决定一次调用走本地、云端、还是先本地后云端。

定位与纪律
----------

- **纯函数决策**：`ModelRouter.route(task)` 只读构造参数与任务形状
  （是否带图），输出固定的三选一 + 原因码。不读写数据库、不发请求、
  无状态——所以能逐格穷举测试。
- **它不做执行**。真正"本地失败换云端"的执行在 `app/llm/fallback.py` 的
  `RoutingLLMClient` 里；路由器只回答"允许什么"。
- **云端不能绕过教学**：路由发生在客户端装配层，教学决策与 Prompt 编译
  在它**上游**已经完成，云端模型拿到的就是编译好的教学指令——
  它没有机会自行提升 Hint Level 或放开答案权限。

基础路由规则（spec）
--------------------

```text
默认本地优先：普通知识、简单英语、小学数学、普通作文建议、清晰的错题图片
考虑云端：  本地不可用/超时、复杂学科、本地返回空或非法、
            错题识别失败/置信度低/关键信息缺失
```

落到实现上就是两条决策轴：

1. **能力轴**：云端没配视觉模型时，带图任务一律钉在本地
   （"不能把图片发给不支持视觉的模型"是 spec 硬要求）；
2. **开关轴**：云端关着 → 一切本地；本地被显式关闭 → 一切云端；
   两边都开着 → 本地优先、失败才云端（复杂学科与普通任务的区别只在于
   "是否允许兜底"，而默认全部允许兜底，所以不需要按学科分叉）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "RouteProvider",
    "RouteTask",
    "RouteDecision",
    "ModelRouter",
]

#: 带图任务 + 云端具备视觉能力 → 允许云端视觉兜底
REASON_VISION_FALLBACK_ALLOWED = "vision_fallback_allowed"
#: 带图任务但云端不支持视觉 → 钉在本地
REASON_CLOUD_NO_VISION = "cloud_no_vision"
#: 云端关闭（或未配密钥）→ 一切本地
REASON_CLOUD_DISABLED = "cloud_disabled"
#: 本地被显式关闭 → 一切云端
REASON_LOCAL_DISABLED = "local_disabled"
#: 本地 + 云端都可用 → 本地优先，失败才云端
REASON_LOCAL_FIRST = "local_first_with_fallback"
#: 本地被关闭而云端又不可用 → 只能硬着头皮本地（错误会如实上抛）
REASON_FALLBACK_UNAVAILABLE = "fallback_unavailable"


class RouteProvider(Enum):
    """路由结果的三选一（spec：输出固定为这三个值之一）。"""

    LOCAL = "LOCAL"
    CLOUD = "CLOUD"
    LOCAL_THEN_CLOUD = "LOCAL_THEN_CLOUD"


@dataclass(frozen=True)
class RouteTask:
    """一次调用的任务形状。目前唯一影响路由的字段是"带不带图"。"""

    has_images: bool = False


@dataclass(frozen=True)
class RouteDecision:
    """路由决策：走哪个 provider（或先本地后云端），以及为什么。"""

    provider: RouteProvider
    reason_code: str


class ModelRouter:
    """纯函数路由器。所有事实（开关 / 能力）从构造函数注入。"""

    def __init__(
        self,
        *,
        cloud_ready: bool,
        cloud_vision: bool,
        local_enabled: bool = True,
    ) -> None:
        self._cloud_ready = bool(cloud_ready)
        self._cloud_vision = bool(cloud_vision)
        self._local_enabled = bool(local_enabled)

    def route(self, task: RouteTask) -> RouteDecision:
        """按开关与能力轴给出决策；任何输入都有确定输出。"""
        # 1) 本地被显式关闭：云端可用就全走云端；
        #    连云端也关了（配置矛盾）→ 只能本地，但原因码要如实区分出来
        if not self._local_enabled:
            if not self._cloud_ready:
                return RouteDecision(
                    RouteProvider.LOCAL, REASON_FALLBACK_UNAVAILABLE
                )
            return RouteDecision(RouteProvider.CLOUD, REASON_LOCAL_DISABLED)

        # 2) 云端不可用：只有本地一条路
        if not self._cloud_ready:
            return RouteDecision(RouteProvider.LOCAL, REASON_CLOUD_DISABLED)

        # 3) 带图任务：云端必须声明视觉能力，否则钉在本地
        if task.has_images:
            if self._cloud_vision:
                return RouteDecision(
                    RouteProvider.LOCAL_THEN_CLOUD, REASON_VISION_FALLBACK_ALLOWED
                )
            return RouteDecision(RouteProvider.LOCAL, REASON_CLOUD_NO_VISION)

        # 4) 纯文本（含复杂学科）：本地优先，失败才云端
        return RouteDecision(RouteProvider.LOCAL_THEN_CLOUD, REASON_LOCAL_FIRST)
