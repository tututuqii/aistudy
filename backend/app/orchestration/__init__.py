"""聊天业务编排（V0.6.6）。

这里住着**唯一**一个把分类器与教学引擎组合起来的地方：
`app/orchestration/chat.py` 的 `ChatOrchestrator`。

为什么要单独一层
----------------
教学包（`app/teaching`）的依赖是一条条写明的白名单，**不允许** import 分类器
（`tests/test_teaching_engine.py` 守着），因为两个子系统只靠数据契约耦合；
分类器（`app.classifier`）也明确"不改变回答策略"。两者谁都不能把对方装进来。

于是"把 V0.5 与 V0.6.1～V0.6.5 串成一条链"这件事必须发生在**第三方**里——
就是本包。它对外只暴露一件事：`ChatOrchestrator`。

对路由层的意义
--------------
`app/api/chat.py` 只认识 `ChatOrchestrator` 与它返回的 `PreparedTurn`，
不认识 `TeachingDecision` / `CompiledTeachingPrompt` / `QuestionClassification`
任何内部类型（V0.5 起的源码级守卫因此仍然成立）。普通与流式两条路由调用的是
**同一对方法**（`prepare` / `save`），所以不存在"两套逻辑各写一遍"。

这一层的固定链路（V0.6.6 spec 原文）
------------------------------------

```text
收到用户消息 → 读取 Session 与 TeachingState → 判断回合关系
→ 必要时分类 → 必要时评估学生回答 → 状态机 → TeachingDecision
→ Teaching Prompt Compiler → LocalLLMClient → 保存消息元数据 → 更新 TeachingState
```

`prepare()` 负责前三段到编译器为止；`save()` 负责最后两步，且它们
**在同一个事务里**完成（见 `app.db.repository.append_turn_with_state`）。
"""

from app.orchestration.chat import (
    ChatOrchestrator,
    PreparedTurn,
    TeachingDebug,
    build_chat_orchestrator,
    get_chat_orchestrator,
)

__all__ = [
    "ChatOrchestrator",
    "PreparedTurn",
    "TeachingDebug",
    "build_chat_orchestrator",
    "get_chat_orchestrator",
]
