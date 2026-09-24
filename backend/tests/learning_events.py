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
from pathlib import Path
from typing import Any

DATA_FILE = Path(__file__).resolve().parent / "data" / "learning_events.json"


def load_fixture() -> dict[str, Any]:
    """读取固定数据（每次调用重新解析，避免测试之间互相改到同一份缓存）。"""
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def fixture_events() -> list[dict[str, Any]]:
    return list(load_fixture()["events"])


def fixture_mistakes() -> list[dict[str, Any]]:
    return list(load_fixture()["mistakes"])


def fixture_now() -> str:
    return str(load_fixture()["now"])


def fixture_expected() -> dict[str, Any]:
    return dict(load_fixture()["expected"])
