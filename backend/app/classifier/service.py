"""分类器装配：规则优先，模型兜二道，安全兜底收尾。

优先级（这就是 V0.5「优先采用规则处理明确样例；需要模型时使用严格结构化输出」）：

```text
规则命中  →  直接返回（确定性高、零延迟、可复现）
规则未命中 →  模型严格结构化输出
模型失败  →  safe_fallback（general / other，带可追踪原因）
```

"模型失败"包括：服务没起来、超时、上游报错、没输出 JSON、枚举越界。
四种情况都不允许把异常抛给调用方——这是 `QuestionClassifier` 接口的契约。

本模块同时提供 FastAPI 依赖 `get_question_classifier`：模型客户端走既有的
`get_llm_client`，所以测试里换掉那一个依赖，整条链就都是假实现。
"""

from __future__ import annotations

from fastapi import Depends

from app.classifier.base import QuestionClassifier
from app.classifier.errors import EmptyQuestionError
from app.classifier.fallback import safe_fallback
from app.classifier.model import ModelAssistedClassifier
from app.classifier.models import QuestionClassification
from app.classifier.rules import RuleBasedClassifier
from app.core.logging import get_logger
from app.llm.base import LLMClient
from app.llm.provider import get_llm_client

__all__ = [
    "HybridQuestionClassifier",
    "build_question_classifier",
    "get_question_classifier",
]

logger = get_logger(__name__)


class HybridQuestionClassifier(QuestionClassifier):
    """规则 + 模型 + 兜底的组合分类器。"""

    name = "hybrid"

    def __init__(
        self,
        rules: RuleBasedClassifier,
        model: QuestionClassifier,
    ) -> None:
        self._rules = rules
        self._model = model

    async def classify(self, question: str) -> QuestionClassification:
        text = question.strip()
        if not text:
            raise EmptyQuestionError("问题不能为空")

        try:
            matched = self._rules.match(text)
        except Exception:
            # 规则表出问题不该让整条链失效，记堆栈后继续走模型
            logger.exception("规则分类出现未预期错误，改走模型")
            matched = None

        if matched is not None:
            return matched

        try:
            return await self._model.classify(text)
        except EmptyQuestionError:
            raise
        except Exception:
            # 模型侧已经自带了兜底；兜到这一层说明兜底本身出了问题
            logger.exception("模型分类器出现未预期错误，改用安全兜底")
            return safe_fallback(text, reason="模型分类器内部错误", origin=self.name)


def build_question_classifier(client: LLMClient) -> QuestionClassifier:
    """按配置装配分类器。V0.5 只用本地模型，云端兜底属于后续版本。"""
    return HybridQuestionClassifier(
        rules=RuleBasedClassifier(),
        model=ModelAssistedClassifier(client),
    )


async def get_question_classifier(
    client: LLMClient = Depends(get_llm_client),
) -> QuestionClassifier:
    """FastAPI 依赖：每个请求装配一个分类器。

    只依赖 `get_llm_client`，因此测试里覆盖那一个依赖即可全链路替换成假实现，
    不需要真实模型、真实网络或 API Key。
    """
    return build_question_classifier(client)
