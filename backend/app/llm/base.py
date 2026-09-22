"""LLM 客户端的可替换接口。

本模块只定义契约，不关心是本地还是云端实现。后续版本的 Model Router
只允许依赖这里的接口，不得直接依赖某个具体实现。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class LLMReply:
    """一次问答的最终结果。

    这里**只有最终回答**。思考内容（`reasoning_content`、`<think>` 块或等价字段）
    不得出现在本对象的任何字段中，也不得写入日志。
    """

    reply: str
    provider: str
    model: str


class LLMClient(ABC):
    """模型客户端契约。

    所有实现必须可以通过依赖注入被替换成假实现，自动测试不得依赖真实模型。
    """

    #: 提供方标识，会直接返回给前端（本版本只有 local）
    provider: str = "unknown"

    @abstractmethod
    async def chat(self, message: str) -> LLMReply:
        """发送单轮用户消息，返回最终回答。

        实现必须：
        - 只发用户这一轮的消息（会话历史属于后续版本）；
        - 明确关闭思考模式；
        - 把连接失败、超时、非 2xx、非法响应、空回答等转成 `app.llm.errors`
          里的结构化异常，禁止吞掉异常。
        """

    async def aclose(self) -> None:
        """释放底层资源。默认实现什么都不做。"""
        return None
