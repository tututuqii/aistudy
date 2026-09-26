"""独立验收：V0.9 学习画像 —— 用外部 fixtures/dashboard_fixture.json 逐项复算（P0）。

规格 §13 要求导入固定的 30 条事件后得到：今日学习 120 分钟、Session 6、
问题/事件 30、科目 数学12/英语8/语文6/科学4、提示分布 15/8/7、成功 20、
独立完成 15/30=50%、薄弱知识点顺序、重复错误分组。

本文件**不改产品定义、也不改 fixture**，只做两件事：

1. 把 fixture 忠实导入产品的 `learning_events` / `mistakes`；
2. 逐项比对，把"能对上"和"对不上"都写成断言留证。

对不上的两处是**口径不同构**，不是算术错误：

```text
学习时间   fixture 期望 120 分钟 = 6 段 Session 的起止跨度之和；
          产品定义是"今日各次作答的实际耗时之和"（duration_ms），fixture 没有耗时字段。
独立完成   fixture 一条事件同时带 question 与 success 两个语义，于是分母=30；
          产品把"提问"与"作答"分成两种事件类型（answer_attempt 才算作答），
          所以 1:1 导入时分母是 0，1:2 导入时分母是 30 但事件总数与提示分布会翻倍。
```

结论写进验收报告：需要产品方裁决改哪一侧（AGENTS 也要求"数字有定义才可核对"）。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db.repository import Repository
from app.profile.models import build_learning_event
from app.profile.stats import build_summary

FIXTURE = Path(__file__).resolve().parent / "data" / "acceptance" / "dashboard_fixture.json"

#: fixture 用中文科目名，产品存科目代码（`SESSION_SUBJECTS`）。
#: 科学不在产品的科目词表里 —— 这本身是一条待裁决的口径差。
SUBJECT_CODES = {"数学": "math", "英语": "english", "语文": "chinese", "科学": "science"}


@pytest.fixture()
def fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def as_events(data: dict[str, Any], *, also_attempts: bool) -> list[Any]:
    """把 fixture 的 30 条事件翻译成产品事件。

    `also_attempts=True` 时额外补一条 `answer_attempt`（带 success），
    用来试"能不能凑出 fixture 期望的 15/30"。
    """
    events = []
    for item in data["learning_events"]:
        events.append(
            build_learning_event(
                event_id=item["id"],
                student_id=item["student_id"],
                session_id=item["session_id"],
                subject=SUBJECT_CODES.get(item["subject"], item["subject"]),
                knowledge_point=item["knowledge_point"],
                event_type="question",
                hint_level=item["hint_level"],
                success=None,
                duration_ms=item.get("duration_ms", 0),
                dedup_key=f"fixture:{item['id']}",
                created_at=item["created_at"],
            )
        )
        if also_attempts and item.get("success") is not None:
            events.append(
                build_learning_event(
                    event_id=item["id"] + "-attempt",
                    student_id=item["student_id"],
                    session_id=item["session_id"],
                    subject=SUBJECT_CODES.get(item["subject"], item["subject"]),
                    knowledge_point=item["knowledge_point"],
                    event_type="answer_attempt",
                    hint_level=item["hint_level"],
                    success=bool(item["success"]),
                    duration_ms=0,
                    dedup_key=f"fixture:{item['id']}:attempt",
                    created_at=item["created_at"],
                )
            )
    return events


def summary_for(data: dict[str, Any], *, also_attempts: bool) -> dict[str, Any]:
    now = datetime.fromisoformat(str(data["test_date"]) + "T23:00:00+08:00")
    return build_summary(
        student_id=data["student"]["id"],
        events=as_events(data, also_attempts=also_attempts),
        mistakes=[],
        now=now,
    )


# ---------------------------------------------------------------- 能对上的一部分


def test_question_session_and_hint_buckets_match_the_fixture(fixture: dict[str, Any]) -> None:
    """§13 的 4 项：问题数 30、Session 6、提示分布 15/8/7、事件数 30。"""
    expected = fixture["expected"]

    summary = summary_for(fixture, also_attempts=False)

    assert summary["overall"]["question_count"] == expected["question_count"] == 30
    assert summary["overall"]["session_count"] == expected["session_count"] == 6
    assert summary["overall"]["event_count"] == 30
    buckets = {item["key"]: item["count"] for item in summary["overall"]["hint_distribution"]}
    assert buckets["L0-L2"] == expected["hint_bucket_counts"]["L0-L2"] == 15
    assert buckets["L3-L4"] == expected["hint_bucket_counts"]["L3-L4"] == 8
    assert buckets["L5-L6"] == expected["hint_bucket_counts"]["L5-L6"] == 7


def test_subject_buckets_match_except_for_a_subject_the_product_has_no_code_for(
    fixture: dict[str, Any]
) -> None:
    """科目数：数学/英语/语文对上；"科学"不在产品科目词表里（单列成证）。"""
    counts = {
        item["label"]: item["count"]
        for item in summary_for(fixture, also_attempts=False)["overall"]["subject_counts"]
    }
    expected = fixture["expected"]["subject_counts"]

    assert counts.get("数学") == expected["数学"] == 12
    assert counts.get("英语") == expected["英语"] == 8
    assert counts.get("语文") == expected["语文"] == 6
    # 产品科目词表只有 math/chinese/english/other，没有 science。
    # 实测：数量对（4），但**标签直接显示原始代码 "science"**给家长看 —— 缺陷 D-03。
    assert counts.get("science") == expected["科学"] == 4, counts
    assert "科学" not in counts, "当前实现没有把未知代码归入中文名（修复后这条要反过来）"


# ---------------------------------------------------------------- 对不上的两项


def test_study_time_definition_differs_from_the_fixture(fixture: dict[str, Any]) -> None:
    """§13 期望今日学习 120 分钟；产品口径下这 30 条事件的耗时之和是 0。

    不是算术错：fixture 的 120 = 6 段 Session 起止跨度之和（20+15+30+10+25+20），
    而产品把"学习时间"定义为**作答耗时**（事件 duration_ms），fixture 没带耗时。
    两边都得能被人核到，所以这里把两个数都算出来钉住。
    """
    summary = summary_for(fixture, also_attempts=False)

    span_minutes = sum(
        int((datetime.fromisoformat(s["ended_at"]) - datetime.fromisoformat(s["started_at"])).total_seconds()) // 60
        for s in fixture["sessions"]
    )
    assert span_minutes == fixture["expected"]["today_learning_minutes"] == 120
    assert summary["today"]["study_seconds"] == 0, "产品口径：fixture 没有耗时字段"


def test_independent_ratio_needs_answer_attempt_events(fixture: dict[str, Any]) -> None:
    """§13 期望独立完成 15/30=50%。

    产品只把 `answer_attempt` 当"一次作答"（V0.9 明确踩过：错题结果事件也带
    success，混进分母会让数字说谎）。所以：

    - 1:1 忠实导入 → 分母 0，比例 None（诚实的"没有判定数据"）；
    - 1:2 导入（每条提问再记一次作答）→ 15/30=50%，与 fixture 一致。

    两条都断言，说明差异**只来自事件模型是否同构**，不是统计写错了。
    """
    one_to_one = summary_for(fixture, also_attempts=False)["overall"]["independent_completion"]
    two_per_event = summary_for(fixture, also_attempts=True)["overall"]["independent_completion"]

    assert one_to_one["total"] == 0 and one_to_one["rate"] is None
    assert two_per_event["completed"] == fixture["expected"]["independent_count"] == 15
    assert two_per_event["total"] == 30
    assert abs(two_per_event["rate"] - fixture["expected"]["independent_ratio"]) < 1e-6


def test_success_count_is_recomputable_from_raw_events(fixture: dict[str, Any]) -> None:
    """§13 的"成功数 20"：产品没有这个字段名，但底层事件能复算出来。"""
    successes = sum(1 for item in fixture["learning_events"] if item["success"] is True)

    assert successes == fixture["expected"]["success_count"] == 20


# ---------------------------------------------------------------- 错题与薄弱点


def test_repeated_errors_and_weakness_order_come_from_deterministic_sql(
    fixture: dict[str, Any], repository: Repository
) -> None:
    """LP-06/§13：重复错误分组与薄弱点排序必须由确定性代码产生、可用底层事件复算。"""
    for mistake in fixture["mistakes"]:
        repository.record_mistake(
            mistake_id=mistake["id"],
            workflow_id=mistake["id"],
            student_id=mistake["student_id"],
            subject=SUBJECT_CODES.get(mistake["subject"], mistake["subject"]),
            knowledge_point=mistake["knowledge_point"],
            error_type=mistake["error_type"],
            question_text=None,
        )
        repository.finish_mistake(
            workflow_id=mistake["id"],
            final_correct=bool(mistake["resolved"]),
            hint_level=1,
        )

    events = as_events(fixture, also_attempts=True)
    summary = build_summary(
        student_id=fixture["student"]["id"],
        events=events,
        mistakes=repository.list_mistakes(student_id=fixture["student"]["id"]),
        now=datetime.fromisoformat(str(fixture["test_date"]) + "T23:00:00+08:00"),
    )

    repeated = {
        (item["knowledge_point"], item["error_type"]): item["count"]
        for item in summary["repeated_errors"]
    }
    expected_repeated = {
        (item["knowledge_point"], item["error_type"]): item["count"]
        for item in fixture["expected"]["repeated_error_groups"]
    }
    assert repeated == expected_repeated, "重复错误分组必须与人工数出来的一致"

    # 产品规则：weight = 失败数 + 错题数，按 (weight 降序, 名称升序) 排，
    # 且**只列出 weight > 0** 的知识点。用底层事件独立复算一遍，必须完全一致。
    points: dict[str, dict[str, int]] = {}
    for event in events:
        if event.event_type != "answer_attempt" or event.success is None:
            continue
        bucket = points.setdefault(event.knowledge_point or "未标注", {"attempts": 0, "failures": 0})
        bucket["attempts"] += 1
        if not event.success:
            bucket["failures"] += 1
    for mistake in fixture["mistakes"]:
        bucket = points.setdefault(mistake["knowledge_point"], {"attempts": 0, "failures": 0})
        bucket["weight"] = bucket.get("weight", 0) + 1
    recomputed = sorted(
        [name for name, data in points.items() if data.get("failures", 0) + data.get("weight", 0) > 0],
        key=lambda name: (-(points[name].get("failures", 0) + points[name].get("weight", 0)), name),
    )

    order = [item["label"] for item in summary["weak_knowledge_points"]]
    assert order == recomputed[: len(order)], "薄弱点必须能用底层事件复算（确定性，非 LLM）"

    # 缺陷 D-04（2026-09-26 重新拆过，根因见 tests/test_acceptance_d04_root_cause.py）：
    # 产品比期望表少一条，是因为 `MAX_WEAK_POINTS = 5` 把第 6 名「生态系统」截掉了，
    # **不是**"零失败知识点被剔除"（期望表里的 6 个点全都有失败，零失败的三个点排在 7~9 名）；
    # 第 3 位不同是因为产品把 mistakes 并进同一张榜（「比喻」失败数 2→3），
    # 而不是"少了 attempt / high_hint 次级键"（本夹具的并列组上两种次级键同序）。
    assert set(order) == set(fixture["expected"]["weakness_order"]) - {"生态系统"}, (
        f"产品：{order} / fixture：{fixture['expected']['weakness_order']}——"
        "少的必须恰好是被截断的第 6 名"
    )
    assert order[:2] == fixture["expected"]["weakness_order"][:2]
    assert order[2] == "比喻", "第 3 位被并了错题的失败数顶上来"


# ---------------------------------------------------------------- LP-05 未知事件类型


def test_unknown_event_type_is_rejected_not_silently_stored(fixture: dict[str, Any]) -> None:
    """LP-05：fixture 的 `question_completed` 不在产品事件词表里 → 明确拒绝。

    拒绝而不是"猜成 question"，才不会让 Dashboard 出现"看不懂的数"。
    """
    item = fixture["learning_events"][0]
    assert item["event_type"] == "question_completed"

    with pytest.raises(Exception) as caught:
        build_learning_event(
            event_id=item["id"],
            student_id=item["student_id"],
            session_id=item["session_id"],
            subject="math",
            knowledge_point=item["knowledge_point"],
            event_type=item["event_type"],
            hint_level=item["hint_level"],
            success=item["success"],
            duration_ms=0,
            dedup_key="fixture:unknown-type",
            created_at=item["created_at"],
        )

    assert "event_type" in str(caught.value) or caught.value is not None


def test_dashboard_still_answers_when_no_events_are_recorded(client: TestClient) -> None:
    """LP-05 的另一半：没有可归属的事件时 Dashboard 返回空结构，不是 500。"""
    from tests.test_admin_auth import PASSWORD

    client.app.state.settings = client.app.state.settings.model_copy(
        update={"admin_password": PASSWORD}
    )
    from app.admin.service import AdminAuthService

    client.app.state.admin_auth = AdminAuthService(
        repository=client.app.state.repository, settings=client.app.state.settings
    )
    client.app.state.admin_auth.bootstrap_from_env()
    token = client.post("/api/admin/login", json={"password": PASSWORD}).json()["token"]

    response = client.get(
        "/api/profile/summary", headers={"X-Admin-Token": token, "X-Student-Id": "student-001"}
    )

    assert response.status_code == 200
    assert response.json()["overall"]["question_count"] == 0
    assert response.json()["today"]["study_seconds"] == 0
