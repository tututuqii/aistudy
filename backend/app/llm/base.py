"""LLM 客户端的可替换接口。

本模块只定义契约，不关心是本地还是云端实现。后续版本的 Model Router
只允许依赖这里的接口，不得直接依赖某个具体实现。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass


@dataclass(frozen=True)
class LLMImage:
    """随一次调用一起发给模型的图片（V0.6.7）。

    它只承载"给模型看的图"本身，**不承担任何业务语义**——不知道这是题目照片
    还是别的，也不判断它合不合法。校验、存储与生命周期都归上层（`app.vision`），
    模型客户端只负责把它编码进请求。

    - `mime_type`：图片的媒体类型（如 `image/png`）。上层已经验证过，
      客户端原样使用，不猜、不改写、不做格式转换。
    - `data_base64`：**已编码**的 base64 文本，不含 `data:` 前缀。

    用 base64 而不是 `bytes`：OpenAI 兼容协议就是这么传图的，本地与将来
    的云端客户端能共用同一份契约，不必各自再编码一遍。
    """

    mime_type: str
    data_base64: str

    @property
    def data_uri(self) -> str:
        """拼成 OpenAI 兼容协议约定的 data URI。"""
        return f"data:{self.mime_type};base64,{self.data_base64}"


@dataclass(frozen=True)
class LLMChatOptions:
    """单次调用的可选覆盖项。

    V0.5 起引入：问题分类器需要「一条系统指令 + 强制 JSON 输出 + 更低的温度」，
    但它**只能**通过这些选项表达诉求，不得绕过 `LLMClient` 自己去发 HTTP。

    字段全部可选，默认值表示"用客户端的默认配置"，因此既有调用方
    （`chat(message)`）的行为完全不变。
    """

    #: 系统指令。为空表示不加 system 消息（与 V0.2 起的单条 user 消息一致）。
    system_prompt: str = ""

    #: 是否要求上游**强制**输出 JSON 对象（llama-server 走语法约束）。
    #: 仍然不能相信上游一定给对内容——落地的校验在调用方。
    request_json: bool = False

    #: 覆盖温度；`None` 表示沿用配置值。
    temperature: float | None = None

    #: 覆盖单次生成长度上限；`None` 表示沿用配置值。分类这类任务只需要几十个 token。
    max_tokens: int | None = None

    #: 随本次调用一起发送的图片（V0.6.7）。为空表示纯文本请求——
    #: 既有调用方（分类器、教学链、普通聊天）的行为一个字节都不变。
    #: 传了图之后，`message` 仍然走文本部分，图片作为附加内容一并发给上游。
    images: tuple[LLMImage, ...] = ()


@dataclass(frozen=True)
class LLMReply:
    """一次问答的最终结果。

    这里**只有最终回答**。思考内容（`reasoning_content`、`<think>` 块或等价字段）
    不得出现在本对象的任何字段中，也不得写入日志。
    """

    reply: str
    provider: str
    model: str


@dataclass(frozen=True)
class LLMStreamDelta:
    """流式响应里的一个增量。

    - `text`：本次新增的**最终回答**文本，可能为空字符串（例如上游只发心跳或
      只发 `finish_reason`）。
    - `finish_reason`：上游给出的结束原因（`stop` / `length` 等），只在最后一个
      增量上出现；为 `None` 表示"还没结束"。

    与 `LLMReply` 一样，这里**没有**任何承载思考内容的字段：`reasoning_content`
    在客户端内部就被丢弃，不会走到这个对象上。
    """

    text: str = ""
    finish_reason: str | None = None


class LLMClient(ABC):
    """模型客户端契约。

    所有实现必须可以通过依赖注入被替换成假实现，自动测试不得依赖真实模型。
    """

    #: 提供方标识，会直接返回给前端（本版本只有 local）
    provider: str = "unknown"

    #: 当前实际使用的模型名，用于 SSE 的 `meta` 事件
    model_name: str = ""

    #: **能力声明**：该客户端能否接收图片（V0.7）。Model Router 依据它
    #: 决定带图任务允许谁处理——"不能把图片发给不支持视觉的模型"是
    #: spec 的硬要求，声明必须显式，不许调用方去猜。
    supports_vision: bool = False

    @abstractmethod
    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        """发送单轮用户消息，返回最终回答。

        实现必须：
        - 只发用户这一轮的消息（会话历史属于后续版本），
          `options.system_prompt` 非空时额外附一条系统指令；
        - 明确关闭思考模式；
        - 把连接失败、超时、非 2xx、非法响应、空回答等转成 `app.llm.errors`
          里的结构化异常，禁止吞掉异常。
        """

    @abstractmethod
    def astream(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> AsyncIterator[LLMStreamDelta]:
        """流式发送单轮用户消息，逐段产出最终回答。

        实现必须：
        - 与 `chat()` 使用同一套非思考模式参数与非思考内容过滤；
        - 与 `chat()` 一样支持 `options.system_prompt`（V0.6.6 起）：
          教学 Prompt 的"系统规则 + 本回合教学指令"必须走 system 角色，
          不能拼进用户消息——否则学生的话就能盖过教学指令；
        - 首个增量尽早产出，不要先攒完整段回答再一次性吐出；
        - 上游中断（没有正常结束标记就断流）要抛
          `app.llm.errors.LLMUpstreamCancelledError`，不得当成正常结束；
        - 连接失败、超时、非 2xx、非法响应等一律抛 `app.llm.errors` 里的
          结构化异常，禁止吞掉异常。

        调用方（SSE 路由）通过异步迭代读取；迭代到一半停止（客户端断开或
        用户点停止）时，实现应当释放上游连接。
        """

    async def aclose(self) -> None:
        """释放底层资源。默认实现什么都不做。"""
        return None
