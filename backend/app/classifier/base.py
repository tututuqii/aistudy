"""`QuestionClassifier` 接口。

契约（所有实现都必须满足）：

1. 输入是学生这一轮的**原始问题文本**，输出是 `QuestionClassification`；
2. 对任何**非空**问题都不得抛异常——识别不了就走
   `app.classifier.fallback.safe_fallback()`，返回 `general / other`；
   这条是 V0.5 的硬要求：分类失败不能把聊天流程带崩；
3. 空问题（`strip()` 后为空）抛 `EmptyQuestionError`——那不是"分类失败"，
   而是调用方给错了输入；
4. `asyncio.CancelledError` 必须原样向上抛，**不得**被兜底逻辑吞掉
   （否则取消流程会卡住，和 SSE 那边是同一个坑）。

接口刻意与聊天生成**无任何耦合**：本接口的返回值不会、也不允许在 V0.5
被喂回生成流程（见 `app/classifier/__init__.py`）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.classifier.models import QuestionClassification


class QuestionClassifier(ABC):
    """问题分类器契约。

    实现必须可替换：路由只依赖本接口，测试用假实现注入，不需要真实模型。
    """

    #: 实现标识，用于日志与响应里的 `matched`
    name: str = "unknown"

    @abstractmethod
    async def classify(self, question: str) -> QuestionClassification:
        """判断一个问题的科目、类型与难度。"""
