"""问题分类器（V0.5）。

职责：判断学生当前问题的**科目**、**问题类型**与**难度**，产出一份固定的
结构化结果（`QuestionClassification`）。

V0.5 的边界（重要）
-------------------
分类结果在本版本**不改变回答策略**。没有任何生成路径会读它：

- `app/api/chat.py` 不引用本包；
- 提示词里不注入分类结果；
- 没有 Hint Level、Teaching State、错题图片，也没有云端模型。

所以本版本只增加了一个**只读**的观察窗口 `POST /api/classify`，
用来把分类结果暴露出来供验证，而不是让聊天"变聪明"。
真正的策略化（按类型决定给不给答案）属于后续版本。

模块划分
--------
- `taxonomy`：唯一一份类别词表（枚举 / 中文名 / needs_guidance 推导）
- `models`：结果契约与**唯一**的校验构造入口
- `errors`：结构化异常
- `fallback`：可追踪的安全兜底
- `base`：`QuestionClassifier` 接口
- `rules`：规则优先
- `model`：模型严格结构化输出
- `service`：组合装配 + FastAPI 依赖
"""
