"""聊天接口的落库行为自动测试（V0.4 核心）。

`V0.4.md` 的验收项在这里被逐条覆盖：

```text
创建数学 Session 后连续聊天 10 轮
关闭并重新打开前端后可以恢复记录（= 新应用读同一个库）
FastAPI 重启后记录仍存在
取消和失败请求不会制造重复消息
```

关键语义：**一个回合要么全写、要么不写**。所以下列情况都必须零写入：
上游报错、空回答、用户点停止、保存本身失败。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from app.api.chat import _stream_events
from app.db.repository import Repository
from app.llm.base import LLMClient, LLMReply, LLMStreamDelta
from app.llm.errors import (
    LLMEmptyResponseError,
    LLMUnavailableError,
    LLMUpstreamCancelledError,
)
from app.llm.provider import get_llm_client

MODEL = "Qwen3.5-4B-Q4_K_M"
CHAT_PATH = "/api/chat"
STREAM_PATH = "/api/chat/stream"
SESSIONS_PATH = "/api/sessions"


# ------------------------------------------------------------- 假客户端


class ScriptedLLMClient(LLMClient):
    """按脚本产出回答的假客户端；`chat()` 与 `astream()` 共用一份脚本。

    V0.6.6 起，生成用的那个客户端**同时也是教学链路**（回合判定 / 分类 /
    学生回答评估）用的客户端。为了让"落库"这批用例的断言仍然只在讲"生成"，
    这里把两类调用分开记：

    - `received`：**生成**调用（真正要给学生看的回答）。与 V0.4/V0.5 时同义，
      所以 `received == []`（"连模型都不该碰"）与 `len(received) == 10`
      （"10 轮各生成一次"）这类断言原样成立；
    - `auxiliary`：教学链路的**辅助**调用（都带 `request_json=True`）。
      它们拿到的是非 JSON（或空）回答，于是分类器 / 判定器 / 评估器自然走
      安全兜底——这正是没有真模型时希望发生的事。
    """

    provider = "local"
    model_name = MODEL

    def __init__(
        self,
        script: tuple[str, ...] = ("1 + 1 = 2",),
        *,
        reply: str | None = None,
        error: Exception | None = None,
        error_after: int | None = None,
    ) -> None:
        self._script = script
        self._reply = reply if reply is not None else "".join(script)
        self._error = error
        self._error_after = error_after
        self.received: list[str] = []
        self.auxiliary: list[str] = []
        self.closed = False

    @staticmethod
    def _is_auxiliary(options: object) -> bool:
        """教学链路的辅助调用一律带 `request_json=True`；生成长回答不带。"""
        return bool(getattr(options, "request_json", False))

    async def chat(self, message: str, *, options: object = None) -> LLMReply:
        if self._is_auxiliary(options):
            self.auxiliary.append(message)
            if self._error is not None:
                raise self._error
            return LLMReply(reply="", provider=self.provider, model=MODEL)
        self.received.append(message)
        if self._error is not None:
            raise self._error
        return LLMReply(reply=self._reply, provider=self.provider, model=MODEL)

    def astream(
        self, message: str, *, options: object = None
    ) -> AsyncIterator[LLMStreamDelta]:
        async def _generate() -> AsyncIterator[LLMStreamDelta]:
            self.received.append(message)
            try:
                if self._error is not None and self._error_after is None:
                    raise self._error
                for index, text in enumerate(self._script):
                    if self._error is not None and index == self._error_after:
                        raise self._error
                    yield LLMStreamDelta(text=text)
                if self._error is not None and self._error_after == len(self._script):
                    raise self._error
                yield LLMStreamDelta(finish_reason="stop")
            finally:
                self.closed = True

        return _generate()

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture()
def install_fake_client(client: TestClient):
    """替换 `get_llm_client` 依赖。"""

    def _install(fake: ScriptedLLMClient) -> ScriptedLLMClient:
        async def _override() -> AsyncIterator[LLMClient]:
            try:
                yield fake
            finally:
                await fake.aclose()

        client.app.dependency_overrides[get_llm_client] = _override
        return fake

    yield _install
    client.app.dependency_overrides.clear()


@pytest.fixture()
def math_session(client: TestClient, student_headers) -> dict:
    """一段进行中的数学学习。"""
    response = client.post(
        SESSIONS_PATH,
        json={"subject": "math"},
        headers=student_headers("stu-owner"),
    )
    assert response.status_code == 201
    return response.json()


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        name = ""
        data = ""
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data = line[len("data:") :].strip()
        events.append((name, json.loads(data) if data else {}))
    return events


def payloads(events: list[tuple[str, dict]], name: str) -> list[dict]:
    return [data for event, data in events if event == name]


def saved_messages(repository: Repository, session_id: str) -> list[tuple[str, str]]:
    return [(m.role, m.content) for m in repository.list_messages(session_id)]


# ------------------------------------------------------------- /api/chat


def test_chat_without_session_id_does_not_touch_the_database(
    client: TestClient, repository: Repository, install_fake_client
) -> None:
    """不带 session_id 时必须与 V0.3 行为一致：只回答，不落库。"""
    install_fake_client(ScriptedLLMClient())

    response = client.post(CHAT_PATH, json={"message": "1+1=?"})

    assert response.status_code == 200
    assert repository.database.describe()["tables"]["messages"] == 0  # type: ignore[index]


def test_chat_saves_the_question_and_the_answer(
    client: TestClient,
    repository: Repository,
    math_session: dict,
    student_headers,
    install_fake_client,
) -> None:
    install_fake_client(ScriptedLLMClient(reply="1 + 1 = 2"))

    response = client.post(
        CHAT_PATH,
        json={"message": "1+1=?", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 200
    assert saved_messages(repository, math_session["id"]) == [
        ("user", "1+1=?"),
        ("assistant", "1 + 1 = 2"),
    ]


def test_saved_assistant_message_records_the_provider(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient())

    client.post(
        CHAT_PATH,
        json={"message": "1+1=?", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    messages = repository.list_messages(math_session["id"])

    assert messages[0].provider is None
    assert messages[1].provider == "local"


def test_saved_question_is_trimmed(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient())

    client.post(
        CHAT_PATH,
        json={"message": "  1+1=?  ", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert saved_messages(repository, math_session["id"])[0] == ("user", "1+1=?")


def test_chat_on_unknown_session_is_404_and_never_calls_the_model(
    client: TestClient, repository: Repository, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient())

    response = client.post(CHAT_PATH, json={"message": "hi", "session_id": "ses-nope"})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"
    assert fake.received == []  # 连模型都不该碰
    assert repository.database.describe()["tables"]["messages"] == 0  # type: ignore[index]


def test_chat_on_finished_session_is_409(
    client: TestClient, math_session: dict, student_headers, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient())
    client.post(
        f"{SESSIONS_PATH}/{math_session['id']}/end", headers=student_headers("stu-owner")
    )

    response = client.post(
        CHAT_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_finished"
    assert fake.received == []


def test_chat_on_someone_elses_session_is_403(
    client: TestClient, math_session: dict, student_headers, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient())

    response = client.post(
        CHAT_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-thief"),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "session_forbidden"
    assert fake.received == []


def test_failed_chat_writes_nothing(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(error=LLMUnavailableError("无法连接本地模型服务"))
    )

    response = client.post(
        CHAT_PATH,
        json={"message": "1+1=?", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 503
    assert repository.count_messages(math_session["id"]) == 0


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_session_id_behaves_like_no_session(
    client: TestClient, repository: Repository, install_fake_client, value: str
) -> None:
    install_fake_client(ScriptedLLMClient())

    response = client.post(CHAT_PATH, json={"message": "hi", "session_id": value})

    assert response.status_code == 200
    assert repository.database.describe()["tables"]["messages"] == 0  # type: ignore[index]


def test_too_long_session_id_is_rejected(
    client: TestClient, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient())

    response = client.post(CHAT_PATH, json={"message": "hi", "session_id": "s" * 65})

    assert response.status_code == 422


def test_ten_rounds_produce_twenty_messages_in_order(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """V0.4 验收：创建数学 Session 后连续聊天 10 轮。"""
    fake = install_fake_client(ScriptedLLMClient(reply="好的"))

    for index in range(10):
        response = client.post(
            CHAT_PATH,
            json={"message": f"第 {index} 个问题", "session_id": math_session["id"]},
            headers=student_headers("stu-owner"),
        )
        assert response.status_code == 200

    messages = repository.list_messages(math_session["id"])
    assert len(messages) == 20
    assert [m.role for m in messages[:4]] == ["user", "assistant", "user", "assistant"]
    assert messages[0].content == "第 0 个问题"
    assert messages[18].content == "第 9 个问题"
    assert len(fake.received) == 10


def test_asking_the_same_question_twice_creates_two_turns(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """「不制造重复消息」不是靠去重，而是靠一次请求只写一次。"""
    install_fake_client(ScriptedLLMClient(reply="2"))

    for _ in range(2):
        client.post(
            CHAT_PATH,
            json={"message": "1+1=?", "session_id": math_session["id"]},
            headers=student_headers("stu-owner"),
        )

    assert saved_messages(repository, math_session["id"]) == [
        ("user", "1+1=?"),
        ("assistant", "2"),
        ("user", "1+1=?"),
        ("assistant", "2"),
    ]


def test_session_is_updated_when_a_turn_is_saved(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient())

    client.post(
        CHAT_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    response = client.get(
        f"{SESSIONS_PATH}/{math_session['id']}/messages",
        headers=student_headers("stu-owner"),
    )
    assert response.json()["session"]["message_count"] == 2


# ------------------------------------------------------------- /api/chat/stream


def test_stream_saves_the_turn_when_it_finishes(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("1 + ", "1 = ", "2")))

    response = client.post(
        STREAM_PATH,
        json={"message": "1+1=?", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 200
    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["meta", "delta", "delta", "delta", "done"]
    assert saved_messages(repository, math_session["id"]) == [
        ("user", "1+1=?"),
        ("assistant", "1 + 1 = 2"),
    ]


def test_stream_saved_answer_matches_the_deltas_the_client_saw(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("勾股", "定理", "是…")))

    response = client.post(
        STREAM_PATH,
        json={"message": "勾股定理是什么", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    events = parse_sse(response.text)
    streamed = "".join(data["text"] for data in payloads(events, "delta"))
    done = payloads(events, "done")[0]
    stored = repository.list_messages(math_session["id"])[1].content

    assert stored == streamed
    assert done["chars"] == len(stored)


def test_done_event_means_the_turn_is_already_persisted(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """收到 `done` 时必须已经落库——前端据此认为记录是安全。"""
    install_fake_client(ScriptedLLMClient(("好",)))

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert payloads(parse_sse(response.text), "done")
    assert repository.count_messages(math_session["id"]) == 2


def test_stream_without_session_id_does_not_write(
    client: TestClient, repository: Repository, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(("好",)))

    response = client.post(STREAM_PATH, json={"message": "hi"})

    assert response.status_code == 200
    assert repository.database.describe()["tables"]["messages"] == 0  # type: ignore[index]


def test_stream_upstream_failure_writes_nothing(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(
        ScriptedLLMClient(
            ("半截回答",),
            error=LLMUpstreamCancelledError("本地模型服务在回答未结束时中断了连接"),
            error_after=1,
        )
    )

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["meta", "delta", "error"]
    assert "done" not in [name for name, _ in events]
    assert repository.count_messages(math_session["id"]) == 0


def test_stream_empty_answer_writes_nothing(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    install_fake_client(ScriptedLLMClient(()))

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    events = parse_sse(response.text)
    assert payloads(events, "error")[0]["code"] == "llm_empty_response"
    assert repository.count_messages(math_session["id"]) == 0


#: 只有空白 / 换行的「回答」：看起来有字符，其实什么都没说
BLANK_ONLY_SCRIPTS: tuple[tuple[str, ...], ...] = (
    (" ",),
    ("\n",),
    ("\t\t",),
    ("  ", "\n"),
    ("\n\n\n",),
)


@pytest.mark.parametrize("script", BLANK_ONLY_SCRIPTS)
def test_stream_blank_only_answer_writes_nothing(
    client: TestClient,
    repository: Repository,
    math_session: dict,
    student_headers,
    install_fake_client,
    script: tuple[str, ...],
) -> None:
    """只回了空白 / 换行不算回答：不发 done，也一条都不写。

    守的是「0 条内容不保存」。如果按字符数判断，一串空格会被当成「完整回答」
    存进去，学习记录里就多出一条看不见的空消息。
    """
    install_fake_client(ScriptedLLMClient(script))

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    events = parse_sse(response.text)
    names = [name for name, _ in events]
    assert "done" not in names
    assert payloads(events, "error")[0]["code"] == "llm_empty_response"
    assert payloads(events, "error")[0]["details"]["reason"] == "内容全是空白"
    assert repository.count_messages(math_session["id"]) == 0


def test_stream_blank_only_answer_keeps_the_session_active(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """空回答被拒之后，这段学习还要能继续用（没有被写坏）。"""
    install_fake_client(ScriptedLLMClient(("   ",)))

    client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    session = repository.get_session(math_session["id"])
    assert session is not None
    assert session.status == "active"
    assert repository.list_messages(math_session["id"]) == []


def test_chat_with_a_blank_reply_writes_nothing(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """非流式：客户端已经判到空回答（真实客户端的正常路径）。"""
    install_fake_client(
        ScriptedLLMClient(error=LLMEmptyResponseError("本地模型返回了空回答"))
    )

    response = client.post(
        CHAT_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "llm_empty_response"
    assert repository.count_messages(math_session["id"]) == 0


def test_chat_guard_rejects_a_blank_reply_that_slips_past_the_client(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """最后一道守卫：即使某个客户端忘了判空，数据访问层也拒绝写入。

    假客户端直接返回 `"   "`（真实的 `LocalLLMClient` 会先一步抛
    `llm_empty_response`），此时应当由 `append_turn` 挡住，而不是把空白存进库。
    """
    install_fake_client(ScriptedLLMClient(("好",), reply="   \n"))

    response = client.post(
        CHAT_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_message"
    assert repository.count_messages(math_session["id"]) == 0


def test_blank_question_is_rejected_before_anything_is_written(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """空白提问同样不落库：在入参校验就被挡下，连模型都不会调。"""
    fake = install_fake_client(ScriptedLLMClient())

    response = client.post(
        CHAT_PATH,
        json={"message": "   ", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert fake.received == []
    assert repository.count_messages(math_session["id"]) == 0


def test_stream_cancellation_writes_nothing(
    client: TestClient, repository: Repository, math_session: dict, student_headers
) -> None:
    """用户点「停止生成」→ 生成器被 close → 必须零写入。"""
    fake = ScriptedLLMClient(("第一段", "第二段", "第三段"))
    session = repository.get_session(math_session["id"])
    assert session is not None

    async def _run() -> list[str]:
        stream = _stream_events(
            client=fake,
            message="hi",
            request_id="rid-cancel",
            repository=repository,
            session=session,
        )
        names = []
        for _ in range(3):  # meta + 两个 delta
            chunk = await stream.__anext__()
            names.append(chunk.split("\n", 1)[0].removeprefix("event: "))
        await stream.aclose()
        return names

    names = asyncio.run(_run())

    assert names == ["meta", "delta", "delta"]
    assert repository.count_messages(math_session["id"]) == 0


def test_stream_persist_failure_emits_error_instead_of_done(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """回答已经生成但存不下去时，必须让学生知道，而且不能谎报 done。"""
    install_fake_client(ScriptedLLMClient(("好",)))
    with repository.database.connect() as connection:
        connection.execute(
            "CREATE TRIGGER fail_assistant BEFORE INSERT ON messages "
            "WHEN NEW.role = 'assistant' "
            "BEGIN SELECT RAISE(ABORT, '模拟磁盘故障'); END"
        )

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    events = parse_sse(response.text)
    names = [name for name, _ in events]
    assert "done" not in names
    assert names[-1] == "error"
    assert payloads(events, "error")[0]["code"] == "storage_error"
    assert repository.count_messages(math_session["id"]) == 0


def test_stream_never_persists_reasoning_content(
    client: TestClient, repository: Repository, math_session: dict, student_headers, install_fake_client
) -> None:
    """纵深防御：即使客户端漏了过滤，落库的正文也必须是干净的。"""
    install_fake_client(
        ScriptedLLMClient(("<think>偷偷想一下</think>答案是 2",))
    )

    client.post(
        STREAM_PATH,
        json={"message": "1+1=?", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    stored = repository.list_messages(math_session["id"])[1].content
    assert stored == "答案是 2"
    assert "偷偷" not in stored


def test_stream_on_unknown_session_returns_json_404(
    client: TestClient, repository: Repository, install_fake_client
) -> None:
    """session 校验发生在流开始之前，所以是 JSON 404 而不是 SSE error 事件。"""
    fake = install_fake_client(ScriptedLLMClient(("好",)))

    response = client.post(STREAM_PATH, json={"message": "hi", "session_id": "ses-nope"})

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "session_not_found"
    assert fake.received == []


def test_stream_on_finished_session_returns_409(
    client: TestClient, math_session: dict, student_headers, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient(("好",)))
    client.post(
        f"{SESSIONS_PATH}/{math_session['id']}/end", headers=student_headers("stu-owner")
    )

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-owner"),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_finished"
    assert fake.received == []


def test_stream_on_someone_elses_session_returns_403(
    client: TestClient, math_session: dict, student_headers, install_fake_client
) -> None:
    fake = install_fake_client(ScriptedLLMClient(("好",)))

    response = client.post(
        STREAM_PATH,
        json={"message": "hi", "session_id": math_session["id"]},
        headers=student_headers("stu-thief"),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "session_forbidden"
    assert fake.received == []


# ------------------------------------------------------------- 重启与恢复


def test_history_is_readable_from_a_brand_new_process_like_app(
    make_client, test_settings, student_headers, install_fake_client, client: TestClient
) -> None:
    """更彻底的重启模拟：新建 app 实例 + 新建 TestClient，只共用数据库文件。"""
    created = client.post(
        SESSIONS_PATH, json={"subject": "math"}, headers=student_headers("stu-owner")
    ).json()
    install_fake_client(ScriptedLLMClient(reply="等于 2"))
    client.post(
        CHAT_PATH,
        json={"message": "1+1=?", "session_id": created["id"]},
        headers=student_headers("stu-owner"),
    )

    with make_client(test_settings) as restarted:
        payload = restarted.get(
            f"{SESSIONS_PATH}/{created['id']}/messages",
            headers=student_headers("stu-owner"),
        ).json()

    assert payload["session"]["id"] == created["id"]
    assert [m["content"] for m in payload["messages"]] == ["1+1=?", "等于 2"]
    assert payload["session"]["message_count"] == 2


def test_ten_rounds_then_restart_keeps_every_turn(
    client: TestClient, make_client, test_settings, student_headers, install_fake_client
) -> None:
    """10 轮 + 重启的组合验收：20 条消息一条不少、顺序不乱。"""
    session = client.post(
        SESSIONS_PATH, json={"subject": "math"}, headers=student_headers("stu-owner")
    ).json()
    install_fake_client(ScriptedLLMClient(reply="好的"))
    for index in range(10):
        client.post(
            CHAT_PATH,
            json={"message": f"问题 {index}", "session_id": session["id"]},
            headers=student_headers("stu-owner"),
        )

    with make_client(test_settings) as restarted:
        payload = restarted.get(
            f"{SESSIONS_PATH}/{session['id']}/messages",
            headers=student_headers("stu-owner"),
        ).json()

    messages = payload["messages"]
    assert len(messages) == 20
    assert messages[0]["content"] == "问题 0"
    assert messages[-2]["content"] == "问题 9"
    assert {m["role"] for m in messages} == {"user", "assistant"}
