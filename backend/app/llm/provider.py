"""LLM 客户端装配（V0.7 起含 Model Router 与云端兜底）。

把配置对象变成可注入的客户端实例。路由只依赖 `LLMClient` 接口，
测试通过 `app.dependency_overrides` 替换掉本模块的依赖即可，无需真实模型。

装配规则
--------

- 云端未就绪（开关没开 / 没配密钥）：返回**裸的本地客户端**——
  行为与 V0.6 完全一致，一层包装都不加；
- 云端就绪：返回 `RoutingLLMClient`（本地优先、云端兜底、执行每日上限）；
- `LOCAL_LLM_ENABLED=false` 且云端就绪：`RoutingLLMClient` 里本地为 `None`，
  一切直接走云端（验收项"关闭本地模型后自动使用 cloud"）。

装配拆成三层子依赖（`get_local_client` / `get_cloud_client` /
`get_llm_client`），所以接口级测试可以只替换其中一层——比如本地用死端口、
云端用 Mock，就能在**真实组合逻辑**上验证兜底。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, Request

from app.admin.runtime import get_effective_settings
from app.core.config import Settings
from app.llm.base import LLMClient
from app.llm.cloud import CloudLLMClient
from app.llm.fallback import DailyCallCounter, RoutingLLMClient
from app.llm.local import LocalLLMClient
from app.llm.router import ModelRouter

__all__ = [
    "build_local_client",
    "build_cloud_client",
    "build_routing_client",
    "build_llm_client",
    "get_local_client",
    "get_cloud_client",
    "get_llm_client",
    "get_daily_call_counter",
]


def build_local_client(settings: Settings) -> LocalLLMClient:
    """按配置构造本地客户端（llama-server）。"""
    return LocalLLMClient(
        base_url=settings.local_llm_base_url,
        model=settings.local_llm_model,
        timeout_seconds=settings.local_llm_timeout_seconds,
        max_tokens=settings.local_llm_max_tokens,
        temperature=settings.local_llm_temperature,
        api_key=settings.local_llm_api_key,
    )


def build_cloud_client(settings: Settings) -> CloudLLMClient | None:
    """按配置构造云端客户端；云端未就绪时返回 `None`。"""
    if not settings.cloud_ready:
        return None
    return CloudLLMClient(
        base_url=settings.cloud_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.cloud_model,
        vision_model=settings.cloud_vision_model,
        timeout_seconds=settings.cloud_timeout_seconds,
        max_tokens=settings.local_llm_max_tokens,
        temperature=settings.local_llm_temperature,
        max_retries=settings.cloud_max_retries,
    )


def build_routing_client(
    settings: Settings,
    local: LocalLLMClient | None,
    cloud: CloudLLMClient | None,
    daily_call_counter: DailyCallCounter | None = None,
) -> LLMClient:
    """把两个引擎组装成最终的客户端（纯装配，可独立测试）。

    云端未就绪时返回裸本地客户端（V0.6 行为，一个字节都不变）。

    `daily_call_counter`（V1.0）是**跨请求共享**的那一份每日计数。传 `None`
    时退回自建一份——单测与 `build_llm_client`（非 FastAPI 场景）走这条；
    请求路径必须传，否则"每日上限"会随每个新客户端清零。
    """
    if cloud is None:
        return local

    router = ModelRouter(
        cloud_ready=True,
        cloud_vision=cloud.supports_vision,
        local_enabled=settings.local_llm_enabled,
    )
    return RoutingLLMClient(
        local=local if settings.local_llm_enabled else None,
        cloud=cloud,
        router=router,
        daily_call_limit=settings.cloud_daily_call_limit,
        daily_call_counter=daily_call_counter,
    )


def build_llm_client(settings: Settings) -> LLMClient:
    """按配置一步到位地构造客户端（非 FastAPI 场景用）。"""
    return build_routing_client(
        settings, build_local_client(settings), build_cloud_client(settings)
    )


async def get_local_client(
    settings: Settings = Depends(get_effective_settings),
) -> AsyncIterator[LocalLLMClient]:
    """FastAPI 子依赖：本地引擎（死端口 / Mock 都从这一层替换）。

    用 `get_effective_settings` 而不是 `get_app_settings`（V1.0）：
    家长在配置页面上改的"默认回答长度"就是 `LOCAL_LLM_MAX_TOKENS`，
    要当场生效，不能等到重启。
    """
    client = build_local_client(settings)
    try:
        yield client
    finally:
        await client.aclose()


async def get_cloud_client(
    settings: Settings = Depends(get_effective_settings),
) -> AsyncIterator[CloudLLMClient | None]:
    """FastAPI 子依赖：**直连云端**的客户端（不经路由）。

    两个用途：① 被 `get_llm_client` 组合成兜底链；② 供视觉提取器的
    "质量存疑换云端再试"使用——那条路不能再经过 Model Router，
    否则带图任务会被路由回本地，兜底就变成了空转。
    云端未就绪时 yield `None`。

    `settings.cloud_ready` 读的是**运行时**配置（V1.0）：页面上关掉云端，
    下一个请求就不会再构造云端客户端。密钥本身仍然只从环境变量来。
    """
    client = build_cloud_client(settings)
    try:
        yield client
    finally:
        if client is not None:
            await client.aclose()


def get_daily_call_counter(request: Request) -> DailyCallCounter:
    """今日云端调用计数（V1.0：**一份应用一个，跨请求共享**）。

    为什么必须在应用级：`get_llm_client` 是**每请求**装配的，如果计数器跟着
    客户端一起新建，"每日 200 次"实际会变成"每次请求 200 次"——这个数字对
    家长是承诺，不能是装饰。上限本身按请求从配置刷一次（页面上改了就当场生效）。
    """
    counter = getattr(request.app.state, "cloud_daily_calls", None)
    if not isinstance(counter, DailyCallCounter):
        counter = DailyCallCounter(0)
        request.app.state.cloud_daily_calls = counter
    return counter


async def get_llm_client(
    local: LocalLLMClient = Depends(get_local_client),
    cloud: CloudLLMClient | None = Depends(get_cloud_client),
    settings: Settings = Depends(get_effective_settings),
    counter: DailyCallCounter = Depends(get_daily_call_counter),
) -> AsyncIterator[LLMClient]:
    """FastAPI 依赖：组合出带路由的客户端，请求结束后释放。"""
    # 上限来自运行时配置；已用次数留在同一个对象里，不随请求重建。
    counter.limit = settings.cloud_daily_call_limit
    client = build_routing_client(settings, local, cloud, daily_call_counter=counter)
    try:
        yield client
    finally:
        await client.aclose()
