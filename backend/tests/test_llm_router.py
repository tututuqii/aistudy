"""Model Router（`app/llm/router.py`）的测试（V0.7）。

路由器是**纯函数**：只读构造参数（云端是否就绪 / 云端有没有视觉能力 /
本地是否被显式关闭）与任务形状（带不带图），输出固定的三选一 + 原因码。
所以这里可以逐格穷举，覆盖 spec 测试要求里的
"禁用云端""视觉能力不匹配""关闭本地模型"三个路由面。
"""

from __future__ import annotations

import pytest

from app.llm.router import (
    REASON_CLOUD_DISABLED,
    REASON_CLOUD_NO_VISION,
    REASON_FALLBACK_UNAVAILABLE,
    REASON_LOCAL_DISABLED,
    REASON_LOCAL_FIRST,
    REASON_VISION_FALLBACK_ALLOWED,
    ModelRouter,
    RouteProvider,
    RouteTask,
)


def make_router(
    *,
    cloud_ready: bool = True,
    cloud_vision: bool = False,
    local_enabled: bool = True,
) -> ModelRouter:
    return ModelRouter(
        cloud_ready=cloud_ready,
        cloud_vision=cloud_vision,
        local_enabled=local_enabled,
    )


# ---------------------------------------------------------------- 云端关闭


def test_cloud_disabled_routes_everything_to_local() -> None:
    """云端没开（或没配密钥）：无论带不带图都只有本地一条路。"""
    router = make_router(cloud_ready=False)

    for task in (RouteTask(has_images=False), RouteTask(has_images=True)):
        decision = router.route(task)
        assert decision.provider is RouteProvider.LOCAL
        assert decision.reason_code == REASON_CLOUD_DISABLED


def test_local_disabled_with_cloud_down_still_serves_local() -> None:
    """本地被关闭而云端又不可用：只能硬着头皮本地（错误会如实上抛），
    但路由结果必须是确定的一个值，不允许"既不本地也不云端"这种悬空。"""
    router = make_router(cloud_ready=False, local_enabled=False)

    decision = router.route(RouteTask(has_images=False))

    assert decision.provider is RouteProvider.LOCAL
    assert decision.reason_code == REASON_FALLBACK_UNAVAILABLE


# ---------------------------------------------------------------- 本地被关闭


def test_local_disabled_routes_everything_to_cloud() -> None:
    """验收项"关闭本地模型后自动使用 cloud"：本地关了就全走云端。"""
    router = make_router(local_enabled=False)

    for task in (RouteTask(has_images=False), RouteTask(has_images=True)):
        decision = router.route(task)
        assert decision.provider is RouteProvider.CLOUD
        assert decision.reason_code == REASON_LOCAL_DISABLED


# ---------------------------------------------------------------- 能力轴


def test_vision_task_without_cloud_vision_is_pinned_to_local() -> None:
    """spec 硬要求："不能把图片发给不支持视觉的模型"。

    云端就绪但没配视觉模型：带图任务钉在本地，不产生任何兜底。
    """
    router = make_router(cloud_vision=False)

    decision = router.route(RouteTask(has_images=True))

    assert decision.provider is RouteProvider.LOCAL
    assert decision.reason_code == REASON_CLOUD_NO_VISION


def test_vision_task_with_cloud_vision_allows_fallback() -> None:
    """配了云端视觉模型：带图任务允许"本地失败换云端"。"""
    router = make_router(cloud_vision=True)

    decision = router.route(RouteTask(has_images=True))

    assert decision.provider is RouteProvider.LOCAL_THEN_CLOUD
    assert decision.reason_code == REASON_VISION_FALLBACK_ALLOWED


def test_text_task_is_local_first_by_default() -> None:
    """普通文本（含复杂学科）：本地优先，失败才云端。

    spec 的"考虑云端：复杂高中数学、物理、化学"在本设计里落为
    "允许兜底"——本地答不了的时候云端接手，而不是跳过本地。
    """
    decision = make_router().route(RouteTask(has_images=False))

    assert decision.provider is RouteProvider.LOCAL_THEN_CLOUD
    assert decision.reason_code == REASON_LOCAL_FIRST


# ---------------------------------------------------------------- 纯函数性


def test_router_is_stateless_and_deterministic() -> None:
    """同一输入反复路由结果完全一致（决策不随调用次数漂移）。"""
    router = make_router()

    first = router.route(RouteTask(has_images=False))
    for _ in range(5):
        again = router.route(RouteTask(has_images=False))
        assert again == first


def test_route_provider_enum_has_exactly_the_three_spec_values() -> None:
    assert [member.name for member in RouteProvider] == [
        "LOCAL",
        "CLOUD",
        "LOCAL_THEN_CLOUD",
    ]


def test_all_reason_codes_are_unique_and_snake_case() -> None:
    codes = [
        REASON_VISION_FALLBACK_ALLOWED,
        REASON_CLOUD_NO_VISION,
        REASON_CLOUD_DISABLED,
        REASON_LOCAL_DISABLED,
        REASON_LOCAL_FIRST,
        REASON_FALLBACK_UNAVAILABLE,
    ]

    assert len(codes) == len(set(codes))
    for code in codes:
        assert code == code.strip()
        assert " " not in code


@pytest.mark.parametrize("cloud_vision", [False, True])
def test_cloud_disabled_decision_wins_over_vision_and_fallback(cloud_vision: bool) -> None:
    """云端关闭压倒视觉能力与兜底：本地开关开着时，结果恒为 LOCAL。"""
    router = make_router(cloud_ready=False, cloud_vision=cloud_vision, local_enabled=True)

    for task in (RouteTask(has_images=False), RouteTask(has_images=True)):
        decision = router.route(task)
        assert decision.provider is RouteProvider.LOCAL
        assert decision.reason_code == REASON_CLOUD_DISABLED


def test_both_disabled_reports_fallback_unavailable_not_cloud_disabled() -> None:
    """本地与云端都被关掉：结果仍是 LOCAL，但原因码要区分出来——
    "云端没开"和"你把两边都关了"是两种不同的配置错误。"""
    router = make_router(cloud_ready=False, local_enabled=False)

    decision = router.route(RouteTask(has_images=True))

    assert decision.provider is RouteProvider.LOCAL
    assert decision.reason_code == REASON_FALLBACK_UNAVAILABLE
