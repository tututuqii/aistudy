"""聊天接口。

V0.2 只做一次性问答：前端发一条消息，后端调本地 Qwen 模型，返回最终回答。
流式输出（SSE）、会话历史、问题分类、教学策略都**不属于**本版本。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from app.llm.base import LLMClient
from app.llm.provider import get_llm_client

router = APIRouter(tags=["chat"])

#: 单条消息最大长度，防止超长输入把本地模型的上下文打爆
MAX_MESSAGE_CHARS = 4000


class ChatRequest(BaseModel):
    """学生这一轮的问题。"""

    message: str = Field(
        min_length=1,
        max_length=MAX_MESSAGE_CHARS,
        description="学生的问题，不能为空",
    )

    @field_validator("message")
    @classmethod
    def _strip_and_reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message 不能为空")
        return stripped


class ChatResponse(BaseModel):
    """模型回答。

    只包含最终回答：思考内容（reasoning_content / `<think>` 块）在模型客户端里
    就被丢弃，不会出现在此结构的任何字段中。
    """

    reply: str = Field(description="模型的最终回答，已剔除思考内容")
    provider: str = Field(description="回答由哪个提供方产生，本版本固定为 local")
    model: str = Field(description="本次实际使用的模型名")


@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="向本地模型提问（一次性返回最终回答）",
    description=(
        "调用本地 llama-server 提供的 Qwen3.5-4B，全链路为非思考模式。\n\n"
        "故障时返回统一错误结构，`code` 可能为 `llm_unavailable`（模型服务未启动）、"
        "`llm_timeout`（超时）、`llm_upstream_error`（上游非 2xx）、"
        "`llm_invalid_response`（响应无法解析）或 `llm_empty_response`（空回答）。"
    ),
)
async def chat(
    payload: ChatRequest,
    client: LLMClient = Depends(get_llm_client),
) -> ChatResponse:
    reply = await client.chat(payload.message)
    return ChatResponse(
        reply=reply.reply,
        provider=reply.provider,
        model=reply.model,
    )
