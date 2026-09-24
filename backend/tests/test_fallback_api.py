"""接口层的 Model Router 验收（V0.7）。

spec 验收项在这里逐条落到 HTTP（组合逻辑 `build_routing_client` 是**真实的**，
只有两个引擎被替换：本地指向必然连不上的死端口，云端用 MockTransport）：

- 云端关闭（默认）：本地失败就报本地错误，行为与 V0.6 一字不差；
- 本地失败自动换云端成功，**学生无需重新发送**，回答照常落库；
- `LOCAL_LLM_ENABLED=false` 时一切直接走云端；
- SSE 的 `meta` 事件在兜底发生后如实报告 `provider=cloud`；
- 两端都失败 → 明确的 `llm_fallback_exhausted`（502），**零写入**；
- 视觉：本地识别失败 → 云端视觉兜底认出题目（需配置云端视觉模型）；
- 云端没配视觉模型时，带图任务**绝不**发给云端。

实现说明：云端客户端的覆盖用**生成器**（每请求一个新实例）——生产环境里
云端客户端本来就是请求级的，跨请求共享实例会被请求结束时的 aclose 关掉
（真踩过："client has been closed"）。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.repository import Repository
from app.llm.cloud import CloudLLMClient
from app.llm.provider import get_cloud_client
from app.main import create_app
from tests.image_bytes import make_png

BASE = "/api/mistake/workflows"
DEAD_LOCAL = "http://127.0.0.1:9/v1"  # 必然连不上的端口


def cloud_settings(base: Settings, **updates: Any) -> Settings:
    return base.model_copy(
        update={
            "cloud_enabled": True,
            "deepseek_api_key": "sk-test-not-real",
            "local_llm_base_url": DEAD_LOCAL,
            **updates,
        }
    )


def build(settings: Settings) -> TestClient:
    """用自定义配置建应用（lifespan 会执行，数据库初始化）。"""
    return TestClient(create_app(settings))


def chat_cloud(reply: str = "云端回答") -> CloudLLMClient:
    """一次性回答固定内容的云端 Mock（OpenAI JSON 响应）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = {
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply},
                    "finish_reason": "stop",
                }
            ]
        }
        return httpx.Response(200, json=payload)

    return CloudLLMClient(
        base_url="https://api.cloud.test/v1",
        api_key="sk-test-not-real",
        model="deepseek-chat",
        timeout_seconds=5,
        max_tokens=64,
        transport=httpx.MockTransport(handler),
    )


def sse_cloud(reply: str = "云端回答") -> CloudLLMClient:
    """流式回答固定内容的云端 Mock（SSE 帧）。"""
    body = "".join(
        [
            "data: "
            + json.dumps(
                {"choices": [{"delta": {"content": reply}, "finish_reason": None}]}
            )
            + "\n\n",
            "data: "
            + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]})
            + "\n\n",
            "data: [DONE]\n\n",
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body.encode("utf-8"),
        )

    return CloudLLMClient(
        base_url="https://api.cloud.test/v1",
        api_key="sk-test-not-real",
        model="deepseek-chat",
        timeout_seconds=5,
        max_tokens=64,
        transport=httpx.MockTransport(handler),
    )


def failing_cloud(status: int = 500) -> CloudLLMClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "云端内部错误"})

    return CloudLLMClient(
        base_url="https://api.cloud.test/v1",
        api_key="sk-test-not-real",
        model="deepseek-chat",
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


def per_request(factory: Callable[[], CloudLLMClient]) -> Callable[[], Iterator[CloudLLMClient]]:
    """把云端 Mock 变成**请求级**的依赖覆盖（与生产生命周期一致）。"""

    def override() -> Iterator[CloudLLMClient]:
        yield factory()

    return override


# ---------------------------------------------------------------- 云端关闭


def test_cloud_disabled_keeps_v06_behavior_untouched(
    make_client: Any, test_settings: Settings, student_headers: Any
) -> None:
    settings = test_settings.model_copy(
        update={"local_llm_base_url": DEAD_LOCAL, "cloud_enabled": False}
    )
    with make_client(settings) as client:
        response = client.post(
            "/api/chat", json={"message": "1+1=?"}, headers=student_headers()
        )

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "llm_unavailable"


# ---------------------------------------------------------------- 本地失败 → 云端


def test_local_failure_falls_back_to_cloud_without_resend(
    test_settings: Settings, student_headers: Any, repository: Repository
) -> None:
    settings = cloud_settings(test_settings)
    with build(settings) as client:
        client.app.dependency_overrides[get_cloud_client] = per_request(
            lambda: chat_cloud("云端回答")
        )

        session_id = client.post(
            "/api/sessions", json={"subject": "math"}, headers=student_headers()
        ).json()["id"]
        response = client.post(
            "/api/chat",
            json={"message": "1+1=?", "session_id": session_id},
            headers=student_headers(),
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["provider"] == "cloud"
    assert payload["reply"] == "云端回答"
    # 回答照常落库，provider 如实记录是云端答的——学生无需重新发送
    rows = repository.list_messages(session_id)
    assert [m.role for m in rows] == ["user", "assistant"]
    assert rows[-1].provider == "cloud"
    assert rows[-1].content == "云端回答"


def test_local_disabled_uses_cloud_directly(
    test_settings: Settings, student_headers: Any
) -> None:
    """验收项"关闭本地模型后自动使用 cloud"：本地引擎为 None。"""
    settings = cloud_settings(test_settings, local_llm_enabled=False)
    with build(settings) as client:
        client.app.dependency_overrides[get_cloud_client] = per_request(chat_cloud)

        response = client.post(
            "/api/chat", json={"message": "1+1=?"}, headers=student_headers()
        )

    assert response.status_code == 200
    assert response.json()["provider"] == "cloud"


def test_stream_meta_reports_cloud_after_fallback(
    test_settings: Settings, student_headers: Any
) -> None:
    settings = cloud_settings(test_settings)
    with build(settings) as client:
        client.app.dependency_overrides[get_cloud_client] = per_request(sse_cloud)

        response = client.post(
            "/api/chat/stream", json={"message": "1+1=?"}, headers=student_headers()
        )

    assert response.status_code == 200
    body = response.text
    assert '"provider":"cloud"' in body.replace(" ", "")
    assert "event: done" in body


def test_both_engines_failing_returns_clear_error_and_zero_writes(
    test_settings: Settings, student_headers: Any, repository: Repository
) -> None:
    settings = cloud_settings(test_settings)
    with build(settings) as client:
        client.app.dependency_overrides[get_cloud_client] = per_request(failing_cloud)
        session_id = client.post(
            "/api/sessions", json={"subject": "math"}, headers=student_headers()
        ).json()["id"]

        response = client.post(
            "/api/chat",
            json={"message": "1+1=?", "session_id": session_id},
            headers=student_headers(),
        )

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "llm_fallback_exhausted"
    assert error["details"]["local_error"] == "llm_unavailable"
    assert error["details"]["cloud_error"] == "llm_upstream_error"
    # 零写入：本地与云端都没答成，学习记录里一条消息都没有
    assert repository.list_messages(session_id) == []


# ---------------------------------------------------------------- 视觉兜底


def vision_cloud(
    content_payload: dict[str, Any], *, vision_model: str = "qwen-vl-max"
) -> CloudLLMClient:
    def handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps(content_payload, ensure_ascii=False)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    return CloudLLMClient(
        base_url="https://api.cloud.test/v1",
        api_key="sk-test-not-real",
        model="deepseek-chat",
        vision_model=vision_model,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


def start_workflow_with_image(
    client: TestClient, student_headers: Any
) -> tuple[str, Any]:
    session_id = client.post(
        "/api/sessions", json={"subject": "math"}, headers=student_headers()
    ).json()["id"]
    workflow = client.post(
        BASE, json={"session_id": session_id}, headers=student_headers()
    ).json()
    upload = client.post(
        f"{BASE}/{workflow['id']}/image",
        json={
            "image_base64": base64.b64encode(make_png()).decode(),
            "filename": "q.png",
            "mime_type": "image/png",
        },
        headers=student_headers(),
    )
    return session_id, upload


def test_vision_hard_failure_falls_back_to_cloud_vision(
    test_settings: Settings, student_headers: Any, repository: Repository
) -> None:
    """本地视觉失败（死端口）→ 云端视觉兜底认出题目（需配置云端视觉模型）。"""
    settings = cloud_settings(test_settings, cloud_vision_model="qwen-vl-max")
    with build(settings) as client:
        client.app.dependency_overrides[get_cloud_client] = per_request(
            lambda: vision_cloud(
                {"questions": [{"question_text": "3x + 5 = 20", "confidence": 0.9}]}
            )
        )
        session_id, upload = start_workflow_with_image(client, student_headers)

    assert upload.status_code == 200, upload.text
    payload = upload.json()
    assert payload["stage"] == "AWAITING_CONFIRMATION"
    questions = payload["extraction"]["questions"]
    assert questions[0]["question_text"] == "3x + 5 = 20"


def test_vision_without_cloud_vision_model_never_sends_images_to_cloud(
    test_settings: Settings, student_headers: Any
) -> None:
    """spec 硬要求：云端没配视觉模型时，带图任务绝不发给云端。

    本地是死端口 → 识别必然失败，但错误必须是本地的 `llm_unavailable`，
    且云端 Mock 一次都不被调。
    """
    settings = cloud_settings(test_settings)  # 没配 cloud_vision_model

    calls: list[httpx.Request] = []

    def counting_cloud(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"choices": []})

    cloud = CloudLLMClient(
        base_url="https://api.cloud.test/v1",
        api_key="sk-test-not-real",
        model="deepseek-chat",
        timeout_seconds=5,
        transport=httpx.MockTransport(counting_cloud),
    )
    with build(settings) as client:
        client.app.dependency_overrides[get_cloud_client] = per_request(lambda: cloud)
        session_id, upload = start_workflow_with_image(client, student_headers)

    assert upload.status_code == 503
    assert upload.json()["error"]["code"] == "llm_unavailable"
    assert calls == []  # 图片一个字节都没流向云端
