"""LLM 客户端装配。

把配置对象变成可注入的客户端实例。路由只依赖 `LLMClient` 接口，
测试通过 `app.dependency_overrides` 替换掉本模块的依赖即可，无需真实模型。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from app.core.config import Settings, get_settings
from app.llm.base import LLMClient
from app.llm.local import LocalLLMClient


def build_llm_client(settings: Settings) -> LLMClient:
    """按配置构造客户端。本版本只有本地实现，云端兜底属于后续版本。"""
    return LocalLLMClient(
        base_url=settings.local_llm_base_url,
        model=settings.local_llm_model,
        timeout_seconds=settings.local_llm_timeout_seconds,
        max_tokens=settings.local_llm_max_tokens,
        temperature=settings.local_llm_temperature,
        api_key=settings.local_llm_api_key,
    )


async def get_llm_client() -> AsyncIterator[LLMClient]:
    """FastAPI 依赖：每个请求一个客户端，请求结束后释放连接。"""
    client = build_llm_client(get_settings())
    try:
        yield client
    finally:
        await client.aclose()
