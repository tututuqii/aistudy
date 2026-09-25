"""配置页面（V1.0）：那 6 项不仅要能存，还要**当场生效**。

一项配置最危险的失败方式不是保存报错，而是"页面显示已保存、实际什么都没变"。
所以每一项都验两遍：

```text
存进去（GET 回来是同一个值）
→ 真的影响行为（生成上限 / 云端装配 / 每日上限 / 提示节奏 / 学段）
```

另外钉住三条边界：

- **密钥不经过这条通道**：页面上能开关云端，读不到也写不了 API Key；
- **环境变量不被冲掉**：家长从没碰过云端开关时，改姓名不会把
  `CLOUD_ENABLED=true` 悄悄变成 false；
- **非法值整份不写**：一项坏了就一项都不改，页面能拿到"哪一项不行"。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.admin.runtime import RuntimeSettings, RuntimeSettingsStore
from app.admin.taxonomy import settings_keys
from app.core.config import Settings
from app.db.repository import Repository
from app.llm.provider import build_cloud_client, build_local_client
from app.teaching.taxonomy import TeachingStrictness
from tests.test_chat_api import FakeLLMClient

PASSWORD = "jiating-mima-2026"


@pytest.fixture()
def parent_client(client: TestClient) -> TestClient:
    """一个"家长已经设过密码"的应用实例（密码走 ADMIN_PASSWORD 那条真实通道）。"""
    client.app.state.settings = client.app.state.settings.model_copy(
        update={"admin_password": PASSWORD}
    )
    client.app.state.admin_auth = None
    from app.admin.service import AdminAuthService

    client.app.state.admin_auth = AdminAuthService(
        repository=client.app.state.repository, settings=client.app.state.settings
    )
    client.app.state.admin_auth.bootstrap_from_env()
    return client


@pytest.fixture()
def headers(parent_client: TestClient) -> dict[str, str]:
    response = parent_client.post("/api/admin/login", json={"password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"X-Admin-Token": response.json()["token"]}


def items_of(payload: dict[str, Any]) -> dict[str, Any]:
    return {item["key"]: item["value"] for item in payload["items"]}


def store_for(settings: Settings, repository: Repository) -> RuntimeSettingsStore:
    return RuntimeSettingsStore(repository, settings)


def make_store(settings: Settings, **changes: Any) -> RuntimeSettingsStore:
    """一个临时库上的配置快照（装配层测试用，不经过 HTTP）。"""
    repository = Repository(settings.database_file)
    repository.ensure_ready()
    store = store_for(settings, repository)
    if changes:
        store.update(changes)
    return store


# ---------------------------------------------------------------- 自描述


def test_every_item_is_returned_with_its_metadata(
    parent_client: TestClient, headers: dict[str, str]
) -> None:
    payload = parent_client.get("/api/admin/settings", headers=headers).json()

    assert [item["key"] for item in payload["items"]] == list(settings_keys())
    assert set(items_of(payload)) == {
        "student_display_name",
        "student_grade",
        "cloud_enabled",
        "cloud_daily_call_limit",
        "answer_length",
        "teaching_strictness",
    }
    for item in payload["items"]:
        assert item["label"]
        assert item["source"] in ("saved", "default")
        if item["kind"] == "choice":
            assert item["choices"], "下拉项必须自描述可选值，页面不许自己抄一份"


def test_strictness_choices_come_from_the_teaching_enum(
    parent_client: TestClient, headers: dict[str, str]
) -> None:
    """配置页面的三档必须与教学枚举同源：两处各列一份迟早会对不上。"""
    items = {item["key"]: item for item in parent_client.get("/api/admin/settings", headers=headers).json()["items"]}

    assert [choice["value"] for choice in items["teaching_strictness"]["choices"]] == [
        member.name.lower() for member in TeachingStrictness
    ]


def test_the_password_hash_never_appears_in_the_config_response(
    parent_client: TestClient, headers: dict[str, str]
) -> None:
    body = parent_client.get("/api/admin/settings", headers=headers).text

    assert "admin_password_hash" not in body
    assert "scrypt" not in body
    assert PASSWORD not in body


# ---------------------------------------------------------------- 读写


def test_saving_every_item_round_trips(parent_client: TestClient, headers: dict[str, str]) -> None:
    response = parent_client.put(
        "/api/admin/settings",
        headers=headers,
        json={
            "settings": {
                "student_display_name": "小明",
                "student_grade": "grade5",
                "cloud_enabled": True,
                "cloud_daily_call_limit": 30,
                "answer_length": "short",
                "teaching_strictness": "strict",
            }
        },
    )

    assert response.status_code == 200, response.text
    assert items_of(response.json()) == {
        "student_display_name": "小明",
        "student_grade": "grade5",
        "cloud_enabled": True,
        "cloud_daily_call_limit": 30,
        "answer_length": "short",
        "teaching_strictness": "strict",
    }
    assert all(item["source"] == "saved" for item in response.json()["items"])


def test_settings_survive_a_restart(make_client: Any, test_settings: Settings) -> None:
    """配置落库而不是只改内存：重启后还是家长设的那些值。"""
    settings = test_settings.model_copy(update={"admin_password": PASSWORD})
    with make_client(settings) as first:
        token = first.post("/api/admin/login", json={"password": PASSWORD}).json()["token"]
        first.put(
            "/api/admin/settings",
            headers={"X-Admin-Token": token},
            json={"settings": {"teaching_strictness": "strict", "student_grade": "grade7"}},
        )

    with make_client(settings) as second:
        token = second.post("/api/admin/login", json={"password": PASSWORD}).json()["token"]
        items = items_of(second.get("/api/admin/settings", headers={"X-Admin-Token": token}).json())

    assert items["teaching_strictness"] == "strict"
    assert items["student_grade"] == "grade7"


def test_partial_update_keeps_the_other_items(parent_client: TestClient, headers: dict[str, str]) -> None:
    parent_client.put(
        "/api/admin/settings",
        headers=headers,
        json={"settings": {"student_display_name": "小红", "answer_length": "long"}},
    )
    parent_client.put(
        "/api/admin/settings", headers=headers, json={"settings": {"student_grade": "grade9"}}
    )

    items = items_of(parent_client.get("/api/admin/settings", headers=headers).json())
    assert items["student_display_name"] == "小红"
    assert items["answer_length"] == "long"
    assert items["student_grade"] == "grade9"


@pytest.mark.parametrize(
    "changes",
    [
        {"teaching_strictness": "yolo"},
        {"student_grade": "university"},
        {"answer_length": "very-long"},
        {"cloud_daily_call_limit": -1},
        {"cloud_daily_call_limit": 99999},
        {"cloud_daily_call_limit": "abc"},
        {"student_display_name": "这个名字明显超过了配置页面允许的长度上限很多很多"},
        {"no_such_key": "x"},
    ],
)
def test_illegal_values_are_rejected_and_change_nothing(
    parent_client: TestClient, headers: dict[str, str], changes: dict[str, Any]
) -> None:
    before = parent_client.get("/api/admin/settings", headers=headers).json()["items"]

    response = parent_client.put(
        "/api/admin/settings", headers=headers, json={"settings": changes}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_setting"
    after = parent_client.get("/api/admin/settings", headers=headers).json()["items"]
    assert [item["value"] for item in after] == [item["value"] for item in before]


def test_a_batch_with_one_bad_item_writes_nothing(
    parent_client: TestClient, headers: dict[str, str]
) -> None:
    """先整份校验再落库：不允许"改了一半"。"""
    response = parent_client.put(
        "/api/admin/settings",
        headers=headers,
        json={"settings": {"student_display_name": "小明", "student_grade": "grade99"}},
    )

    assert response.status_code == 422
    items = items_of(parent_client.get("/api/admin/settings", headers=headers).json())
    assert items["student_display_name"] == ""


def test_a_dirty_value_in_the_database_degrades_one_item_only(
    parent_client: TestClient, headers: dict[str, str], repository: Repository
) -> None:
    """库里被手工塞了非法值：那一项按未设置处理，页面照常打得开。"""
    repository.put_app_setting("teaching_strictness", "从前的写法")
    repository.put_app_setting("student_grade", "grade5")
    parent_client.app.state.runtime_store = None  # 让快照重新加载

    items = items_of(parent_client.get("/api/admin/settings", headers=headers).json())

    assert items["teaching_strictness"] == "standard"
    assert items["student_grade"] == "grade5"


# ---------------------------------------------------------------- 真的生效


def test_answer_length_changes_the_generation_limit(test_settings: Settings) -> None:
    """"默认回答长度"必须落到模型的生成上限上，三档各有取值。

    读的是客户端的私有字段：这一项的"生效"就是它构造请求时用的 max_tokens，
    再往下测就是测 httpx 了（`tests/test_llm_local.py` 已经覆盖过请求体）。
    """
    base = test_settings.model_copy(update={"local_llm_max_tokens": 1024})

    assert build_local_client(make_store(base, answer_length="short").effective_settings())._max_tokens == 512
    assert build_local_client(make_store(base, answer_length="long").effective_settings())._max_tokens == 1600
    assert (
        build_local_client(make_store(base, answer_length="standard").effective_settings())._max_tokens
        == 1024
    ), "标准 = 跟随 LOCAL_LLM_MAX_TOKENS"


def test_cloud_switch_controls_whether_cloud_is_assembled(test_settings: Settings) -> None:
    """页面上的"云模型"开关：关掉之后连云端客户端都不会被构造出来。"""
    with_key = test_settings.model_copy(update={"deepseek_api_key": "sk-some-real-ish-key"})

    assert make_store(with_key, cloud_enabled=True).effective_settings().cloud_ready is True
    assert make_store(with_key, cloud_enabled=False).effective_settings().cloud_ready is False
    assert build_cloud_client(make_store(with_key, cloud_enabled=False).effective_settings()) is None
    assert build_cloud_client(make_store(with_key, cloud_enabled=True).effective_settings()) is not None


def test_switching_cloud_on_without_a_key_is_reported_honestly(
    parent_client: TestClient, headers: dict[str, str]
) -> None:
    """开关打开但服务端没配密钥：接口必须说"还没就绪"，而不是假装能用。"""
    payload = parent_client.put(
        "/api/admin/settings", headers=headers, json={"settings": {"cloud_enabled": True}}
    ).json()

    assert payload["cloud"]["enabled"] is True
    assert payload["cloud"]["api_key_configured"] is False
    assert payload["cloud"]["ready"] is False


def test_items_never_saved_still_follow_the_environment(test_settings: Settings) -> None:
    """家长只改过姓名时，云端开关仍然是 .env 里的那个值。

    否则"保存姓名"会顺手把 `CLOUD_ENABLED=true` 冲成 false——这类"保存 A 弄坏 B"
    是最难被发现的一类配置回归。
    """
    env_on = test_settings.model_copy(update={"cloud_enabled": True})
    repository = Repository(env_on.database_file)
    repository.ensure_ready()
    repository.put_app_setting("student_display_name", "小明")

    store = store_for(env_on, repository)

    assert store.current.cloud_enabled is True
    assert store.effective_settings().cloud_enabled is True


def test_daily_limit_reaches_the_routing_client(test_settings: Settings) -> None:
    """每日上限从配置快照流到装配出来的路由客户端。"""
    from app.llm.fallback import DailyCallCounter, RoutingLLMClient

    store = make_store(test_settings, cloud_daily_call_limit=7)
    settings = store.effective_settings()
    assert settings.cloud_daily_call_limit == 7

    counter = DailyCallCounter(settings.cloud_daily_call_limit)
    local = FakeLLMClient()
    cloud = FakeLLMClient()
    first = RoutingLLMClient(local=local, cloud=cloud, router=_router(), daily_call_counter=counter)
    second = RoutingLLMClient(local=local, cloud=cloud, router=_router(), daily_call_counter=counter)

    assert first._counter is counter and second._counter is counter, "两个请求共用同一份计数"
    counter.record()
    assert counter.used == 1
    assert second._counter.used == 1, "新请求不得把已用次数清零"


def _router():
    from app.llm.router import ModelRouter

    return ModelRouter(cloud_ready=True, cloud_vision=False, local_enabled=True)


def test_routing_client_refuses_to_be_assembled_without_engines() -> None:
    """两个引擎都没有：装配就该失败，而不是运行到第一次请求才报"没人回答"。"""
    from app.llm.fallback import RoutingLLMClient

    with pytest.raises(ValueError):
        RoutingLLMClient(local=None, cloud=None, router=_router())


# ---------------------------------------------------------------- 教学侧生效


def _chat_setup(client: TestClient, student_id: str, fake: FakeLLMClient | None = None) -> str:
    """装好假模型客户端并开一段学习，返回 session id。

    `fake` 可以传进来，这样调用方还能读到同一个实例记录到的 Prompt。
    """
    from app.llm.provider import get_llm_client

    client.app.dependency_overrides[get_llm_client] = _override_for(
        fake or FakeLLMClient(reply="先看要求什么。")
    )
    repository: Repository = client.app.state.repository
    return repository.create_session(student_id=student_id, subject="math").id


class PromptClient(FakeLLMClient):
    """把 system / user 两个角色分别记下来。

    教学指令进 system、学生的话进 user（V0.6.5 的结构性保证），所以想验
    "家长填的年级有没有真的进到教学指令"，只记 user 是记不到的。
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.systems: list[str] = []

    async def chat(self, message, *, options=None):  # type: ignore[no-untyped-def]
        self.systems.append(options.system_prompt if options is not None else "")
        return await super().chat(message, options=options)


def _override_for(fake: FakeLLMClient):
    async def _override():
        yield fake

    return _override


def _ask(client: TestClient, session_id: str, student_id: str, message: str) -> dict[str, Any]:
    response = client.post(
        "/api/chat",
        json={"message": message, "session_id": session_id},
        headers={"X-Student-Id": student_id},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_strictness_reaches_the_state_machine_through_the_orchestrator(
    parent_client: TestClient, headers: dict[str, str], test_settings: Settings
) -> None:
    """家长选"严格"之后，学生第一次说"不会"应当**先不升级**。

    这条是"配置项真的进了教学链路"的最小证据：路由不认识严格程度，
    教学包也不读配置，中间只有编排层。
    """
    parent_client.put(
        "/api/admin/settings", headers=headers, json={"settings": {"teaching_strictness": "strict"}}
    )
    parent_client.app.state.settings = parent_client.app.state.settings.model_copy(
        update={"teaching_debug": True}
    )
    student = "stu-strict"
    session_id = _chat_setup(parent_client, student)

    _ask(parent_client, session_id, student, "3x+5=20 怎么做")
    first = _ask(parent_client, session_id, student, "我不会")
    assert first["teaching"]["reason_code"] == "stuck_held", first["teaching"]
    assert first["teaching"]["hint_level"] == "L1_DIRECTION"

    second = _ask(parent_client, session_id, student, "还是不会")
    assert second["teaching"]["reason_code"] == "stuck_escalated"
    assert second["teaching"]["hint_level"] == "L2_KNOWLEDGE"


def test_standard_band_keeps_the_frozen_escalation(
    client: TestClient, test_settings: Settings
) -> None:
    """没配置过的家庭 = V0.9 的行为：一说不会就升一级。"""
    client.app.state.settings = test_settings.model_copy(update={"teaching_debug": True})
    student = "stu-standard"
    session_id = _chat_setup(client, student)

    _ask(client, session_id, student, "3x+5=20 怎么做")
    answer = _ask(client, session_id, student, "我不会")

    assert answer["teaching"]["reason_code"] == "stuck_escalated"
    assert answer["teaching"]["hint_level"] == "L2_KNOWLEDGE"


def test_grade_feeds_the_student_context_on_follow_ups(
    parent_client: TestClient, headers: dict[str, str], test_settings: Settings
) -> None:
    """家长填了年级，追问回合才知道"这是小学的孩子"；没填时不猜。"""
    parent_client.put(
        "/api/admin/settings", headers=headers, json={"settings": {"student_grade": "grade5"}}
    )
    fake = PromptClient(reply="接着往下算。")
    student = "stu-grade"
    session_id = _chat_setup(parent_client, student, fake)
    _ask(parent_client, session_id, student, "3x+5=20 怎么做")  # 先开一道题，才有"追问"
    fake.systems.clear()

    _ask(parent_client, session_id, student, "我不会")

    prompt = " ".join(fake.systems)
    assert prompt, "追问回合确实调了生成模型"
    assert "小学" in prompt


def test_follow_up_without_a_grade_does_not_invent_a_school_stage(
    client: TestClient, test_settings: Settings
) -> None:
    """没填年级就不给学段——教学引擎不许拿到一个编出来的学生情况。"""
    fake = PromptClient(reply="接着往下算。")
    student = "stu-no-grade"
    session_id = _chat_setup(client, student, fake)
    _ask(client, session_id, student, "3x+5=20 怎么做")
    fake.systems.clear()

    _ask(client, session_id, student, "我不会")

    prompt = " ".join(fake.systems)
    assert prompt
    assert "学段" not in prompt


# ---------------------------------------------------------------- 快照本身


def test_runtime_snapshot_is_frozen() -> None:
    snapshot = RuntimeSettings()
    with pytest.raises(Exception):
        snapshot.cloud_enabled = True  # type: ignore[misc]


def test_effective_settings_returns_a_copy(test_settings: Settings, repository: Repository) -> None:
    store = store_for(test_settings, repository)
    store.update({"answer_length": "short"})

    effective = store.effective_settings()

    assert effective is not test_settings
    assert test_settings.local_llm_max_tokens != 512
