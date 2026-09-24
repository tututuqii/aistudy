"""`TeachingEngine` 接口（V0.6.1）。

契约（所有实现都必须满足）：

1. 输入是学生这一轮的**原始问题文本**，可选带上 V0.5 已判定的问题类型；
2. 输出必须是经 `models.build_decision()` 构造出来的 `TeachingDecision`——
   不允许自己拼一个"长得像"的对象绕过校验；
3. 它是**纯决策**：只决定策略、提示等级与答案权限，不生成给学生的语言
   （Prompt 编译属 V0.6.5）；
4. 不读写 Session / 教学状态（属 V0.6.3），不调用云端模型；
5. `asyncio.CancelledError` 必须原样上抛，不得吞掉。

为什么 `decide` 定义成 `async`
------------------------------
契约一旦定成同步，等后续版本要读教学状态（V0.6.3，SQLite）时就必须改成
`async`，那是一次破坏性的接口变更；反过来，把同步逻辑放进 `async` 函数里
没有任何代价。所以这里先取"更宽"的那一侧。

V0.6.1 只有接口、没有任何实现——本版本刻意不写决策逻辑（见
`app/teaching/__init__.py`）。给 `decide` **增加可选关键字参数是向后兼容的**，
所以后续版本可以直接扩展输入，而不需要改动这个签名。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.teaching.models import TeachingDecision


class TeachingEngine(ABC):
    """教学引擎契约。

    实现必须可替换：调用方只依赖本接口，测试用假实现注入，不需要真实模型。
    """

    #: 实现标识，用于日志与调试元数据
    name: str = "unknown"

    @abstractmethod
    async def decide(
        self,
        question: str,
        *,
        question_type: str | None = None,
    ) -> TeachingDecision:
        """为这一回合产出一个 `TeachingDecision`。

        `question_type` 用 `app.classifier.taxonomy.QUESTION_TYPES` 里的取值
        （例如 `"problem_solving"`）；为 `None` 表示还没分类或不需要分类。
        这里用普通字符串而不是导入分类器的类型，是为了让两个子系统之间
        只靠数据契约耦合。
        """
