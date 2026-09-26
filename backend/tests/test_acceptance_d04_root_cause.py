"""独立验收：D-04 薄弱知识点的根因分解（确定性，零模型调用）。

旧报告把差异归给两件事——「排序少了 attempt / high_hint 次级键」和「产品剔除零失败
知识点、而期望表里含一个零失败知识点」。用 `dashboard_fixture.json` 逐格重算后：
**第二条不成立**，**第一条在这份夹具上没有产生任何可观察差异**。真正的差异是三件
互不相干的事：

```text
(A) 条数     产品 MAX_WEAK_POINTS = 5 截断；期望表是它自己排序键下的前 6 名。
(B) 排序输入  产品把 mistakes 并进同一张榜（未订正的错题再 +1 failure），
             规格的 failure_count 只来自学习事件 →「比喻」因此从第 4 位爬到第 3 位。
(C) 粒度     夹具的 knowledge_point 是题目级名称（一元一次方程），产品真实链路
             只写 科目×题型（数学·解题方法）→ 两边比的不是同一个维度。
```

本文件只指认「哪一步造成哪一处不同」，不改产品定义、不改夹具。
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.db.repository import Repository
from app.profile.models import build_learning_event
from app.profile.stats import MAX_WEAK_POINTS, build_summary
from app.profile.taxonomy import knowledge_point_name

FIXTURE = Path(__file__).resolve().parent / "data" / "acceptance" / "dashboard_fixture.json"

SUBJECT_CODES = {"数学": "math", "英语": "english", "语文": "chinese", "科学": "science"}


@pytest.fixture()
def dashboard_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _events(data: dict[str, Any], *, attempts_too: bool) -> list[Any]:
    """夹具事件 → 产品事件。

    夹具一条事件同时带「提问」与「success」两个语义，而产品把提问和作答分成两种类型
    （只有 `answer_attempt` 算一次作答）。`attempts_too=True` 时补记一次作答，
    让薄弱点榜有分母——这本身是另一条已登记的口径差，不在这里裁决。
    """
    events: list[Any] = []
    for item in data["learning_events"]:
        common = dict(
            student_id=item["student_id"],
            session_id=item["session_id"],
            subject=SUBJECT_CODES.get(item["subject"], item["subject"]),
            knowledge_point=item["knowledge_point"],
            hint_level=item["hint_level"],
            created_at=item["created_at"],
        )
        events.append(
            build_learning_event(
                event_id=item["id"],
                event_type="question",
                success=None,
                duration_ms=0,
                dedup_key=f"fixture:{item['id']}",
                **common,
            )
        )
        if attempts_too:
            events.append(
                build_learning_event(
                    event_id=f"{item['id']}-attempt",
                    event_type="answer_attempt",
                    success=bool(item["success"]),
                    duration_ms=0,
                    dedup_key=f"fixture:{item['id']}:attempt",
                    **common,
                )
            )
    return events


def _store_mistakes(data: dict[str, Any], repository: Repository) -> list[Any]:
    for mistake in data["mistakes"]:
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
    return repository.list_mistakes(student_id=data["student"]["id"])


def _summary(data: dict[str, Any], repository: Repository) -> dict[str, Any]:
    return build_summary(
        student_id=data["student"]["id"],
        events=_events(data, attempts_too=True),
        mistakes=_store_mistakes(data, repository),
        now=datetime.fromisoformat(str(data["test_date"]) + "T23:00:00+08:00"),
    )


def _spec_sorted(counters: dict[str, dict[str, int]], *, limit: int | None = None) -> list[str]:
    """按夹具自己声明的 `weakness_sort_rule` 排序（纯函数，不从产品代码反读）。

    failure DESC, attempt DESC, high_hint DESC, knowledge_point ASC
    """
    ordered = sorted(
        counters,
        key=lambda name: (
            -counters[name]["failures"],
            -counters[name]["attempts"],
            -counters[name]["high_hint"],
            name,
        ),
    )
    return ordered[:limit] if limit is not None else ordered


def _event_side_counters(data: dict[str, Any]) -> dict[str, dict[str, int]]:
    """只从学习事件数出来的 attempts / failures / high_hint（不碰 mistakes 表）。"""
    counters: dict[str, dict[str, int]] = defaultdict(
        lambda: {"attempts": 0, "failures": 0, "high_hint": 0}
    )
    for event in data["learning_events"]:
        point = counters[event["knowledge_point"]]
        point["attempts"] += 1
        if event["success"] is False:
            point["failures"] += 1
        if (event["hint_level"] or 0) >= 5:
            point["high_hint"] += 1
    return dict(counters)


def _product_side_counters(
    dashboard_fixture: dict[str, Any], repository: Repository
) -> dict[str, dict[str, int]]:
    """产品口径下的同一张表：`answer_attempt` 的失败数再并入未订正错题。"""
    counters: dict[str, dict[str, int]] = {}

    def bucket(name: str) -> dict[str, int]:
        return counters.setdefault(
            name, {"attempts": 0, "failures": 0, "high_hint": 0}
        )

    for event in _events(dashboard_fixture, attempts_too=True):
        if event.event_type != "answer_attempt" or event.success is None:
            continue
        item = bucket(event.knowledge_point)
        item["attempts"] += 1
        if not event.success:
            item["failures"] += 1
        if event.hint_level is not None and event.hint_level >= 5:
            item["high_hint"] += 1
    for mistake in _store_mistakes(dashboard_fixture, repository):
        if mistake.final_correct is False:
            bucket(mistake.knowledge_point)["failures"] += 1
    return counters


# ------------------------------------------------ (A) 少的那一条来自截断


def test_expected_list_is_the_top_six_of_the_fixtures_own_sort_rule(
    dashboard_fixture: dict[str, Any]
) -> None:
    """期望表 = 规格排序键下的**前 6 名**，里面没有任何零失败知识点。

    旧报告称「产品只保留 weight>0，而期望表里含一个零失败知识点」——重算不成立：
    三个零失败点（光合作用 / 基础词汇 / 小数乘法）在这份排序里位于 7~9 名。
    """
    counters = _event_side_counters(dashboard_fixture)
    full_order = _spec_sorted(counters)
    expected_order = dashboard_fixture["expected"]["weakness_order"]

    assert len(full_order) == 9
    assert full_order[:6] == expected_order
    assert full_order[6:] == ["基础词汇", "小数乘法", "光合作用"]

    zero_failure = {name for name, data in counters.items() if data["failures"] == 0}
    assert zero_failure == {"光合作用", "基础词汇", "小数乘法"}
    assert not zero_failure & set(expected_order), "期望表里没有零失败知识点可被剔除"


def test_the_missing_sixth_point_is_cut_by_the_display_limit(
    dashboard_fixture: dict[str, Any], repository: Repository
) -> None:
    """产品少一条的直接原因是 `MAX_WEAK_POINTS = 5`，不是任何过滤条件。"""
    assert MAX_WEAK_POINTS == 5

    summary = _summary(dashboard_fixture, repository)
    shown = [item["label"] for item in summary["weak_knowledge_points"]]
    expected_order = dashboard_fixture["expected"]["weakness_order"]

    assert len(shown) == 5
    assert set(shown) == set(expected_order) - {"生态系统"}, "掉出去的第 6 名就是生态系统"
    assert _event_side_counters(dashboard_fixture)["生态系统"]["failures"] == 1


# ------------------------------------------------ (B) 第 3 位不同来自并表排序


def test_unresolved_mistakes_are_folded_into_the_failure_count(
    dashboard_fixture: dict[str, Any], repository: Repository
) -> None:
    """未订正的错题同时进 `failures` 和 `mistakes`，于是同一条错在 weight 里加两次。

    「比喻」3 次作答失败 2 次、另有 1 条未订正错题：页面表头是
    「知识点 / 出错过 / 作答 / 错题」，实得「出错过 3」，家长核不回那 2 次。
    """
    row = next(
        item
        for item in _summary(dashboard_fixture, repository)["weak_knowledge_points"]
        if item["label"] == "比喻"
    )

    assert _event_side_counters(dashboard_fixture)["比喻"] == {
        "attempts": 3,
        "failures": 2,
        "high_hint": 1,
    }
    assert row["attempts"] == 3
    assert row["mistakes"] == 1
    assert row["failures"] == 3
    assert row["weight"] == 4


def test_the_third_position_difference_is_explained_by_the_merged_source(
    dashboard_fixture: dict[str, Any], repository: Repository
) -> None:
    """两条路径各算一遍，就能指认第 3 位是谁造成的。

    - 只用事件侧失败数 + 规格排序键 → 与期望表逐位相同；
    - 换成产品合并后的失败数 + 同一套排序键 → 「比喻」仍然抢先，第 3 位照样错。
    """
    expected_order = dashboard_fixture["expected"]["weakness_order"]

    assert _spec_sorted(_event_side_counters(dashboard_fixture), limit=6) == expected_order
    assert _spec_sorted(_product_side_counters(dashboard_fixture, repository))[:4] == [
        "一元一次方程",
        "一般过去时",
        "比喻",
        "异分母分数加法",
    ]


# ------------------------------------------------ (C) 次级键：没有证据


def test_the_missing_secondary_keys_show_no_effect_on_this_fixture(
    dashboard_fixture: dict[str, Any], repository: Repository
) -> None:
    """产品只有（weight 降序, 名称升序），缺 attempt / high_hint 次级键——

    但在这份夹具的并列组上，按名称升序与按作答数降序给出**同一顺序**，
    所以不能把任何一处可见差异记在它头上。旧报告列为已证实根因之一，不成立。
    """
    rows = {
        item["label"]: item
        for item in _summary(dashboard_fixture, repository)["weak_knowledge_points"]
    }
    by_weight: dict[int, list[str]] = defaultdict(list)
    for label, row in rows.items():
        by_weight[row["weight"]].append(label)
    tied_groups = [sorted(names) for names in by_weight.values() if len(names) > 1]

    assert tied_groups, "这份夹具必须有并列组，否则本条没有意义"
    for group in tied_groups:
        assert group == sorted(group, key=lambda name: -rows[name]["attempts"]), (
            f"并列组 {group} 上两种次级键给出同一顺序 → 无法证明缺键造成了差异"
        )


# ------------------------------------------------ (D) 两边的维度不同构


def test_the_fixture_knowledge_points_are_a_dimension_the_product_never_writes() -> None:
    """产品真实链路只写 科目×题型，写不出「一元一次方程」。

    验收导入能跑通，是因为 `build_learning_event` 允许调用方直接给字符串。
    所以 D-04 的「顺序不同」是在两个维度上比顺序——与已登记的
    `question_completed` 事件类型、「120 分钟 = Session 起止跨度」属同一类不同构。
    """
    assert knowledge_point_name("math", "problem_solving") == "数学·解题方法"
    assert knowledge_point_name("math", "no_such_type") is None
    assert knowledge_point_name(None, "fact") is None

    produced = {
        knowledge_point_name(subject, question_type)
        for subject in ("math", "chinese", "english")
        for question_type in (
            "fact",
            "concept",
            "problem_solving",
            "homework",
            "translation",
            "writing",
            "writing_review",
            "mistake_analysis",
            "review",
            "practice",
            "chat",
            "other",
        )
    }
    for name in dashboard_fixture_names():
        assert name not in produced, f"{name} 不是产品能产生的知识点标签"


def dashboard_fixture_names() -> list[str]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [item["knowledge_point"] for item in data["learning_events"]]


# ------------------------------------------------ 夹具自证


def test_fixture_event_counts_are_what_the_recomputation_assumes(
    dashboard_fixture: dict[str, Any]
) -> None:
    """30 条事件、9 个知识点、10 次失败、5 条错题——上面的复算都以此为前提。"""
    counters = _event_side_counters(dashboard_fixture)

    assert sum(c["attempts"] for c in counters.values()) == 30
    assert len(counters) == 9
    assert sum(c["failures"] for c in counters.values()) == 10
    assert sum(1 for c in counters.values() if c["failures"] > 0) == 6
    assert len(dashboard_fixture["mistakes"]) == 5
    assert len(dashboard_fixture["expected"]["repeated_error_groups"]) == 2
