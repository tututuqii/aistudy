"""学习画像（V0.9）：事件流水 → 确定性统计 → 家长后台。

包内分工：

- `taxonomy.py`：事件类型 / 知识点粒度 / 提示分桶 / 口径说明（唯一来源）；
- `models.py`：`build_learning_event()` 唯一构造入口（校验后产出数据层记录）；
- `recorder.py`：写入门面（幂等、失败不打断对话）；
- `stats.py`：纯函数聚合（Dashboard 的每个数字都由它算出）；
- `service.py`：把仓库读出来的事实交给 `stats`，给路由一个方法调用。
"""

from __future__ import annotations

from fastapi import Depends

from app.db.deps import get_repository
from app.db.repository import Repository
from app.profile.recorder import LearningEventRecorder
from app.profile.service import LearningProfileService

__all__ = [
    "LearningEventRecorder",
    "LearningProfileService",
    "get_learning_recorder",
    "get_learning_profile_service",
]


def get_learning_recorder(
    repository: Repository = Depends(get_repository),
) -> LearningEventRecorder:
    """FastAPI 依赖：画像写入器（无状态，测试可整体替换）。"""
    return LearningEventRecorder(repository)


def get_learning_profile_service(
    repository: Repository = Depends(get_repository),
) -> LearningProfileService:
    """FastAPI 依赖：画像读服务（Dashboard 的数字全由它算）。"""
    return LearningProfileService(repository)
