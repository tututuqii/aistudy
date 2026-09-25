"""学习画像固定测试数据的加载器（V0.9）。

与 `tests/classifier_cases.py`、`tests/teaching_cases.py` 同一套路：数据在
`tests/data/learning_events.json`，期望值**人工数出来**写在同一个文件里，
测试只负责"把数据灌进库 → 跑聚合 → 与期望逐项比对"。

这个文件同时被三处使用：

- `test_profile_stats.py`：纯函数层比对（不碰数据库）；
- `test_profile_migration.py`：灌进真库再用 Repository 读出来比对（
  "数据库里手工计算的数"这一侧）；
- `test_profile_api.py`：走 HTTP 看 Dashboard 拿到的数字。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

DATA_FILE = Path(__file__).resolve().parent / "data" / "learning_events.json"

#: ISO 时间串里的日期段（`2026-09-24T10:00:00+08:00` → `2026-09-24`）
_DATE_PART = re.compile(r"^(\d{4}-\d{2}-\d{2})(T.*)$")


def load_fixture() -> dict[str, Any]:
    """读取固定数据，并把所有日期**整体平移到"今天"**。

    数据文件里的时间戳是写死的（`now = 2026-09-24T21:00+08:00`），而画像的
    "今日"是按运行时的本地日期算的。原样灌进去的话，这套断言只在被录制的那一天
    成立——过了午夜就全线误报（V1.0 稳定性检查时正好撞上）。

    这里保留**每天的钟点与时区偏移**、只平移日期差，于是：
    - 「今日 / 昨日 / 五天前」的相对关系不变；
    - `active_window`（10:00 / 20:01 这种显示值）不变；
    - 人工数出来的 `expected` 一个数字都不用改。
    """
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    shifted = _shift_dates(data)
    data["now"] = shifted["now"]
    data["events"] = shifted["events"]
    data["mistakes"] = shifted["mistakes"]
    return data


def _local_day(stamp: str) -> date:
    """时间串的本地日期。看不懂的时间戳原样放行（不猜）。"""
    try:
        return datetime.fromisoformat(stamp).astimezone().date()
    except ValueError:
        return date.min


def _shift_dates(data: dict[str, Any]) -> dict[str, Any]:
    anchor = _local_day(str(data["now"]))
    real_today = datetime.now().astimezone().date()

    def move(stamp: str) -> str:
        match = _DATE_PART.match(stamp)
        if anchor == date.min or match is None:
            return stamp
        day = _local_day(stamp)
        if day == date.min:
            return stamp
        new_date = real_today - timedelta(days=(anchor - day).days)
        return f"{new_date.isoformat()}{match.group(2)}"

    return {
        "now": move(str(data["now"])),
        "events": [{**event, "created_at": move(str(event["created_at"]))} for event in data["events"]],
        "mistakes": [
            {**mistake, "created_at": move(str(mistake["created_at"]))}
            for mistake in data["mistakes"]
        ],
    }


def fixture_events() -> list[dict[str, Any]]:
    return list(load_fixture()["events"])


def fixture_mistakes() -> list[dict[str, Any]]:
    return list(load_fixture()["mistakes"])


def fixture_now() -> str:
    return str(load_fixture()["now"])


def fixture_expected() -> dict[str, Any]:
    return dict(load_fixture()["expected"])
