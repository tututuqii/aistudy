# AGENTS.md

面向在本仓库工作的 AI 编程助手。**任何修改前先读完本文件与 `prompts/deepseek-v4.1-flash/00_GLOBAL.md`。**

## 项目定位

“AI 学习助手”，目标用户为小学五年级至高中阶段学生。AI 是学习工具与学习教练，
不是娱乐聊天机器人，也不是情感陪伴替代品。

学生端只保留两个顶层入口：`学习问答`（V0.1~V0.6.6）与`错题分析`（V0.6.7，
图片 → 识别 → 确认 → 引导订正）。两个入口共用对话区与输入框。

## 已冻结的技术决策（不得擅自替换）

```text
后端：Python + FastAPI，单体架构
数据库：SQLite
本地推理：llama.cpp / llama-server
本地模型：Qwen3.5-4B Q4_K_M GGUF
调用协议：OpenAI-compatible /v1/chat/completions
推理模式：非思考模式
前端通信：普通请求 + SSE 流式输出
云端兜底：DeepSeek 或配置的兼容 API 模型
语音输入：手机输入法语音转文字，系统只接收文本
终端：手机 Web UI + Fully Kiosk Browser
```

## 架构纪律

1. LLM 只负责理解输入与生成语言。
2. Teaching Engine 负责策略、提示等级、答案权限与教学状态。
3. Teaching Prompt Compiler 把复杂决策编译成本回合的一条最小教学指令。
4. Model Router 决定本地还是云端模型。
5. Guard 负责输入输出安全，不得把安全拦截混入 Teaching Engine。
6. 外部模型必须通过可替换客户端接口调用；禁止在路由或 API 文件中散落 HTTP 请求。
7. 所有外部服务必须可 Mock；自动测试不得要求真实模型、真实网络或真实 API Key。
8. 教法只有一份：`app/orchestration` 是分类器与教学引擎**唯一**相遇的地方，
   普通与流式聊天共用它；路由层不得自己拼教学逻辑（有源码级守卫）。
9. 错题流程只有一张阶段迁移表：`app/mistake/states.py` 是"哪一步能到哪一步"的
   **唯一**定义（纯函数校验）；引导阶段**复用**既有教学引擎与 Hint 状态机，
   不得出现第二套状态机。题目类型与题面由**入口**给定（`question_type` /
   `problem_context`），不让分类器把错题策略猜掉。
10. 图片走最小生命周期：校验按**文件头**而非文件名；文件名由服务端生成；
    确认 / 放弃即删、启动按 TTL 清残留。视觉能力是可替换的一条实现
    （`VisionExtractor`），"不可用"必须是一个有语义的显式状态（503），
    不许让调用方去猜 `None`。

## 禁止事项

除非当前版本明确要求，不得引入：RAG / 向量库 / 语义缓存、多 Agent / LangGraph、
联网搜索、独立 OCR 服务、浏览器录音 / 独立 ASR / TTS、Redis / PostgreSQL / 消息队列 /
微服务、复杂推荐 / 游戏化积分 / 排行榜、AI 情感陪伴 / 多用户平台、
面向任意题目的拍照直接给答案。

不得进行无关重构，不得删除现有有效功能，不得修改公开 API。

## 目录约定

```text
backend/app/main.py          FastAPI 入口（create_app 工厂 + lifespan 建库 + 前端同源托管）
backend/app/core/            config / logging / errors / sse / frontend / middleware
backend/app/db/              SQLite 层：schema（DDL + 迁移）/ database（连接 + 迁移执行）/
                             repository（唯一的 SQL）/ service（Session 领域规则）/
                             errors / deps（依赖注入）/ __main__（python -m app.db）
backend/app/classifier/     问题分类器（V0.5）：taxonomy（唯一词表）/ models（结果契约 +
                             校验构造）/ base（接口）/ rules（规则优先）/ model（严格结构化
                             输出）/ fallback（安全兜底）/ errors / service（组合装配）
backend/app/teaching/        教学引擎（V0.6.1 契约 + V0.6.2 选择器 + V0.6.3 教学状态 +
                             V0.6.4 评估/状态机 + V0.6.5 Prompt 编译）：taxonomy（唯一词表 +
                             合法性表 + 五套枚举）/ models（TeachingDecision + 校验构造）/
                             selector（问题类型→策略的固定映射 + 默认决策 + StrategySelector）/
                             state（TeachingState 契约 + 唯一构造 build_state）/
                             relation（回合关系判定器）/ evaluation（学生回答评估器）/
                             state_machine（Hint 状态机）/ compiler（教学 Prompt 编译器：
                             三层结构 + 策略/等级指令表 + 历史三级裁剪）/
                             service（教学状态服务 + 回合判定编排）/ base（TeachingEngine 接口）
                             / errors
backend/app/orchestration/   聊天业务编排（V0.6.6，**分类器与教学引擎唯一相遇的地方**）：
                             chat（ChatOrchestrator.prepare() / save()、PreparedTurn、
                             TeachingDebug）/ __init__（对外只暴露 5 个名字）
backend/app/vision/          视觉能力（V0.6.7）：extractor（VisionExtractor 接口 + 本地
                             多模态实现 + 「不可用」占位）/ images（文件头校验 + 最小
                             生命周期存储）/ models（识别结果契约 + 唯一构造入口）/ errors
backend/app/mistake/         错题工作流（V0.6.7，领域层不认识 HTTP）：states（7 阶段 +
                             **唯一迁移表** + 纯函数校验）/ models（MistakeWorkflow 契约）/
                             service（开始/传图/确认/放弃/完成）/ errors
backend/app/llm/             模型调用层：base（接口 + LLMImage，V0.6.7 起支持带图）/
                             local（本地实现，带图时 user 内容变数组）/ reasoning（思考
                             内容过滤）/ errors / provider（装配 + V1.0 生效配置）
backend/app/admin/           家长权限与运行时配置（V1.0）：taxonomy（配置项唯一词表）/
                             password（scrypt 哈希与校验）/ service（密码、登录限速、令牌）/
                             runtime（配置快照 + effective Settings）/ deps（require_admin）/
                             errors
backend/app/backup/          SQLite 自动备份（V1.0）：store（在线备份 API + 校验 + 保留期
                             清理 + 恢复）/ scheduler（lifespan 循环，含启动补跑）/
                             errors / `__main__`（`python -m app.backup`）
backend/app/api/             路由层，按业务域拆分模块（health / sessions / chat / classify /
                             teaching / mistake / profile / admin）
backend/tools/               验收与运维脚本（V1.0，不参与导入、不是 pytest）：
                             stability_probe.py（8 小时长跑）/ e2e_acceptance.py（10 条端到端）
backend/tests/               自动测试（tests/data/ 放固定测试集：分类 50 条、错题图片人工
                             测试集 5 张 + 清单；**目录级 ignore 已开例外，新夹具必须
                             `git check-ignore -v` 验证真的入库**）
frontend/                    静态页面（无构建步骤，可独立启动，也可由后端托管）
frontend/markdown.js         最小 Markdown 渲染器（零依赖，含 XSS 防护）
prompts/                     各版本开发提示词，只读参考
```

- 新增路由统一挂在 `/api` 前缀下。
- 前端静态托管挂在 `/` 上，**必须在所有路由注册之后最后 mount**，且由
  `app/core/frontend.py` 的 `FrontendMount` 保证不接管 `/api` 前缀
  （否则「路径存在、方法不对」会变成 404 而不是 405）。开关是 `SERVE_FRONTEND`。
- 调用模型一律走 `app.llm.LLMClient` 接口，**禁止在路由里直接发 HTTP**。
  路由通过 `Depends(get_llm_client)` 拿客户端，测试用
  `app.dependency_overrides` 换成假实现。
- 非思考模式的两道保险都在 `app/llm/local.py`（请求参数 + 响应解析），
  改动前先读该模块的文档字符串。`reasoning_content` 与 `<think>` 块
  不得进入返回值、数据库或日志。
- 配置一律经 `app.core.config.Settings` 注入，禁止在业务代码里直接读 `os.environ`。
  数据库文件路径用 `Settings.database_file`（相对路径按 `backend/` 解析），不要自己拼 `Path`。
- 错误一律抛 `AppError` 或 `HTTPException`，由 `app.core.errors` 统一转成错误响应结构。
- **422 的 `details` 必须过 `sanitize_validation_errors()`**（D-02）：FastAPI 的校验错误
  每条都带 `input`（有时还带 `ctx`），原样回显就等于把用户提交的密码吐回浏览器。
  凭据字段名（`password` / `token` / `api_key` / `secret` / `authorization`…，
  **按包含判断**，宁可多掩一个也不漏）的值换成 `[已脱敏]`，整个请求体级别的错误
  递归掩掉敏感键；`type` / `msg` / `loc` 一律保留——脱敏不是把诊断丢掉。
  加新字段时**不要**在模型层自己拼 echo，也不要在 `details` 里塞回原值。
- 日志不得包含密码、API Key、完整思考内容或不必要的学生隐私。
  **响应体与日志同标准**：凭据既不能落日志，也不能出现在 4xx 响应里。

### 数据库（SQLite）的约定

- **DDL 只在 `app/db/schema.py`**，**SQL 只在 `app/db/repository.py`**。
  路由层不得出现 `SELECT` / `CREATE TABLE`；跨模块判断写入归属与可用性的逻辑放
  `app/db/service.py`（它不写 SQL，也不碰 HTTP）。
- 表结构变化**必须追加一条迁移**（`MIGRATIONS` 末尾加 `(版本号, (语句…))` 并把
  `SCHEMA_VERSION` 改掉），不许改动历史迁移项；语句必须幂等（`IF NOT EXISTS`）。
  版本号记录在 `PRAGMA user_version`。
- `Repository` 的方法都是**同步**的：路由里用 `await asyncio.to_thread(...)` 调用，
  不要把同步 IO 直接跑在事件循环上。
- 写消息只走 `Repository.append_turn()`：用户提问与 AI 回答在**同一个事务**里落库。
  任何失败（上游报错、空回答、用户点停止、保存失败）都必须**零写入**——
  这是「取消和失败请求不会制造重复消息」的实现基础。
- 聊天链路（V0.6.6 起）写的是 `Repository.append_turn_with_state()`：
  在 `append_turn` 的基础上多写一份教学状态，**同一个 `BEGIN IMMEDIATE` 事务**，
  所以不存在"消息存了、状态没推进"的半更新。`state.anchor_message_id=None`
  **只有这个方法**会解释成"锚定本回合的提问"（它手上正好有那条消息的 id）。
- **0 条内容不保存**（改落库相关代码前必须知道）：
  - `append_turn()` 拒绝 `strip()` 后为空的正文（抛 `EmptyMessageError`），整段不写；
  - 流式判断「有没有答」要看 `strip()` 之后的结果，不能只看字符数
    （否则一串空格会被当成完整回答存进去）；
  - 前端「开始学习」**不立刻建记录**，推迟到发出第一条消息；
    `session_id` 只在第一个回合落库之后才写 localStorage —— 所以
    「选了科目没提问」「建了记录第一条就失败」都不会在刷新后被恢复成空对话；
  - `Repository.purge_empty_sessions()` 删除所有 0 条消息的 Session，
    由 `app/main.py` 的 lifespan 在**启动时**全库调用一次。
    新增会删除数据的启动动作时，先读这里的约定。
- 只有**最终回答**入库：`messages` 表没有任何承载思考内容的列，
  `reasoning_content` / `<think>` 块不得进入数据库或日志。
- 聊天接口的 `session_id` 是**可选**的：不传就与 V0.3 行为一致（不落库）。
  改这里时别把不带 session 的调用方（旧前端、curl）弄坏。
- `X-Student-Id` 是设备本地匿名标识，**不是登录**。缺省回落到 `local`；
  格式非法要报 400，不能静默改写（否则一个学生会被拆成两条记录）。
- **不要用 `Depends(get_settings)` 拿数据库路径**：`create_app(settings)` 允许注入
  另一份配置（测试就是这么做的）。用 `app.db.deps.get_app_settings`，
  它读的是 `app.state.settings`。
- `AppError` 的子类**必须一起覆写 `__init__`**（见 `app/db/errors.py` 的说明）。
  `AppError.__init__` 取的是关键字参数，不会读子类的 `code` / `status_code` 类属性，
  只写类属性会让错误码静默变成 `internal_error`（真的踩过）。

### 流式（SSE）的约定

- 客户端侧：`LLMClient.astream()` 产出 `LLMStreamDelta`（只有 `text` 与
  `finish_reason`，**没有**承载思考内容的字段）。
- 传输侧：路由用 `app/core/sse.py` 的 `sse_event()` 编码，事件名只能是
  `meta` / `delta` / `done` / `error`（`SSE_EVENTS` 有白名单校验，写错会直接抛异常）。
- **SSE 的 HTTP 状态码在流开始时就已经是 200**，故障只能靠 `error` 事件表达。
  改流式路由时不要试图用状态码表达错误。
- `meta` 必须在**上游连接成功之后**才发（当前实现是先预取第一个增量再发），
  这样「收到 meta」才等价于「上游已连上」；连不上时前端只会收到一个 `error`。
- 取消（客户端断开 / 用户点停止）会以 `CancelledError` 抛进生成器，
  必须原样抛出，**不得吞掉、也不得翻译成 `error` 事件**，否则取消流程会卡住。
- 思考内容过滤有两层：`app/llm/reasoning.py` 的增量过滤器（客户端内）
  与路由层再过滤一次（纵深防御）。改动任何一层都要保住
  `test_streaming_matches_batch_for_every_chunk_size` 的「穷举切片」不变量。
- 流结束时若**既没有 `finish_reason` 也没有 `[DONE]`**，一律判定为上游中断，
  抛 `LLMUpstreamCancelledError`，绝不把半截回答当完整回答。

### 问题分类器（V0.5）的约定

- **类别只有一份**：`app/classifier/taxonomy.py`。提示词、枚举校验、规则表、
  测试集全部从它取值。加类别只改这一处，并跑
  `test_prompt_mentions_every_*`（提示词是拼出来的，不是手抄的）。
- **构造只有一条路**：任何分类结果都走 `models.build_classification()`。
  它校验枚举、推导 `needs_guidance`。`needs_guidance` 是策略字段，
  **不接受模型或调用方各自解释**——模型给的值不一致时只记 `notes`，不采信。
- **规则优先**：明确样例必须由 `rules.RuleBasedClassifier` 解决，不花模型推理。
  改 `QUESTION_TYPE_RULES` 前先想清楚顺序（`translation`/`chat` 必须在 `fact`
  前面、`problem_solving` 必须在 `homework` 前面、`mistake_analysis` 必须在
  `concept` 前面——「……老师圈出了 go，为什么？」被解释成概念题会连带放开答案权限）；
  改完跑 `test_every_pattern_alone_hits_its_own_rule`，它会把每个关键词单独跑一遍。
- **概念 vs 事实是规则表里唯一带否定条件的判据**（D-05）：「什么是质数」与
  「周长公式是什么」表面同形，子串顺序表达不出"除非它在问一个确定的值"。
  所以由 `CONCEPT_DEFINITION_FORMS`（句式）+ `FACT_VALUE_CUES`（值查询信号的**否定**）
  组成的 `_is_concept_request()` 判定，且**只**在结论本来是 `fact` / `translation`
  时生效——它不许越过任何一条意图规则。改写 `translation` 还要多一道条件：
  只有"问含义"的说法（`AMBIGUOUS_MEANING_PATTERNS`：是什么意思 / 什么意思 /
  的意思是什么）有资格被改成 concept，「英文意思」「词义」「翻译」这类明确指向
  **译法**的关键词永不被抢。裸「作用」仍不进概念关键词
  （嵌在光合作用 / 呼吸作用里），要表达「讲讲它的作用」用完整说法。
  同步要求：`model.py` 提示词里 fact/concept 的分界必须与这张表一致
  （两条路径共用一套类别语义，否则同一句话会因关键词是否命中而教成两种课）。
- **改分类边界要一起复核两份冻结表**：`tests/data/question_classifier_cases.json`
  与 `tests/data/teaching_cases.json`（同一批消息，后者还钉 strategy）。
  它们是从规格手抄的期望，**不许跟着代码悄悄变**；确需变更（如 V0.6.8 §8.2-2
  要求定义性提问走 EXPLAIN）时，逐条改 `note` 说明依据，并跑
  `tests/test_acceptance_d05_routing.py`（50 题夹具的分类→教学身份确定性回归）。
- **科目关键词按长度加权**：长关键词更specific（`化学方程式` 要压过 `方程`）。
  不要往 `SUBJECT_KEYWORDS` 里加单字（`力` / `圆` / `功` / `题`），
  白名单在 `SINGLE_CHAR_KEYWORD_ALLOWLIST`，有测试守着它不被扩大。
- **失败必须降级、不许抛**：模型路径的任何失败（服务没起来 / 超时 / 非 JSON /
  自造类别）都转成 `fallback.safe_fallback()`，并把原因写进 `fallback_reason`。
  唯一例外是空问题（`EmptyQuestionError`）与 `asyncio.CancelledError`（必须原样上抛）。
- **分类不改变回答的"内容"，但决定"怎么教"**（V0.6.6 起）。接线的**唯一通道**是
  `app/orchestration/`：`app/api/chat.py` 仍然**不得引用分类器**
  （`test_chat_route_does_not_reference_the_classifier` 与
  `test_only_the_teaching_router_references_the_teaching_package` 两条源码级守卫）。
  问题类型经 V0.6.2 的选择器映射成策略是**确定性的**，
  任何"让模型决定用什么策略"的做法都是禁止的。
- **固定测试集**在 `tests/data/question_classifier_cases.json`（≥30 条，变更规则后
  必须重跑并确认符合率 ≥85%）。`expect_model=true` 是故意留给模型路径的模糊样例，
  统计时单独口径处理（`tests/classifier_cases.py`）。
- 分类调用需要结构化输出时，**只能**通过 `llm.base.LLMChatOptions` 表达
  （`system_prompt` / `request_json` / `temperature` / `max_tokens`），
  禁止在分类器里自己发 HTTP。

### 教学引擎（V0.6.1 / V0.6.2 / V0.6.3 / V0.6.4 / V0.6.5 起的约定）

- **词表只有一份**：`app/teaching/taxonomy.py` 定义 `TeachingStrategy`（9 个）与
  `HintLevel`（L0～L6，数值 0～6）。策略选择器、状态机、Prompt Compiler、消息元数据
  都从它取值。有测试守着"成员名不许在别处再定义一次"。
- **枚举必须自己挡人**：成员名即对外规范字符串。字符串一律按**成员名**解析
  （`TeachingStrategy["DIRECT"]` / `HintLevel["L1_DIRECTION"]`）——
  `HintLevel` 的值是数字，按值传字符串会失败，这是有意的。
  数值入口只有 `HintLevel.from_level(n)`；**布尔要单独挡**（`isinstance(True, int)` 为真）。
- **决策构造只有一条路**：任何 `TeachingDecision` 都走 `models.build_decision()`。
  它校验枚举、校验"`hint_level` 与 `strategy` 合法匹配"、校验 `allow_final_answer`
  是**真布尔**、校验 `reason_code` 非空无空白。不要绕过它自己拼 dataclass。
- **合法性表回答"能不能"，不回答"该用哪个"**：`ALLOWED_HINT_LEVELS` 只声明某策略
  允许携带哪些提示等级。`DIRECT` / `EXPLAIN` 只能是 `None`（它们就是"直接给内容"），
  其余 7 个策略在本版本**开放 L0～L6**——**不要在没有版本依据时收紧**，
  它们的提示语义归 V0.6.4（哪些等级会被用到）/ V0.6.5（每个等级的具体行为）。
  要改这张表，必须同步改测试。
- **`allow_final_answer` 与 `hint_level` 在契约层不联动**：`build_decision()` 只保证
  类型与合法性，**不**推导两者关系。V0.6.2 选择器按策略给出**初始默认值**（两者
  同源于"是否属于需要引导的类型"），而"要不要因为连续卡住而升级、升到哪一级"是
  V0.6.4 状态机的策略——**别把升级逻辑提前塞进契约或选择器**。
- **序列化必须可回环**：`to_dict()` 输出成员名（不输出中文名、不输出等级数字），
  `build_decision(**decision.to_dict())` 必须还原同一个决策。中文名用
  `strategy_label()` / `hint_level_label()` 现取，不塞进契约。
- **硬边界（V0.6.6 起）：教学引擎只能经编排层接进聊天**。`app/api/chat.py` 与
  `app/main.py` **不得引用 `app.teaching` 的任何类型**，只认识
  `app.orchestration` 的 `ChatOrchestrator` / `PreparedTurn`
  （`test_chat_layer_does_not_reference_the_teaching_package`）；
  「分类器 + 教学引擎」这一对**只能在 `app/orchestration/` 里同时被 import**
  （`test_orchestration_is_the_only_bridge_between_classifier_and_teaching`
  逐文件扫 import）。教学相关的对外口子**只有一个**——
  `app/api/teaching.py` 的 `POST /api/sessions/{id}/teaching/reset`
  （`test_only_the_reset_route_exposes_teaching_state` 逐一钉住 OpenAPI 路径集合；
  V0.6.6 接入时**一条新路由都没多**）。
  各版本的边界依次打开：V0.6.2 选择器（已完成）、V0.6.3 教学状态 + 回合关系 +
  reset 口子（已完成）、V0.6.4 学生回答评估 + Hint 状态机（已完成）、
  V0.6.5 Prompt 编译（已完成）、**V0.6.6 接入聊天（已完成）**。
  **不要提前做后面版本的事。**
- **教学包的依赖是一条条写明的白名单**：只允许 import `app.core.errors` /
  `app.core.logging` / `app.db.repository` / `app.llm.base` / `app.llm.errors`
  （`test_teaching_package_only_depends_on_allowed_modules` 守着）。**禁止**
  `app.api`、`app.classifier`、`app.db.database` / `app.db.schema`、
  `app.llm.local` / `app.llm.provider`。想加依赖就得先改那张白名单表——这是有意的
  （两个子系统只靠数据契约耦合）。教学包内也**不得出现任何 HTTP 调用**。
- **问题类型 → 策略的映射只有一份**：`app/teaching/selector.py` 的
  `QUESTION_TYPE_STRATEGY`（12 条）与 `STRATEGY_DEFAULTS`（9 条）。改动它们
  就是改动教学策略，必须同步改 `tests/test_teaching_selector.py` 里那份期望表。
- **教学包不 import 分类器**：靠自带映射表 + **测试**守一致性
  （`test_mapping_covers_every_classifier_question_type`）。不要为了方便把它改成
  跨包 import——`base.py` 定的调子是"两个子系统只靠数据契约耦合"。
- **选择器必须"要么答要么抛"，不许静默兜底**：映射表覆盖全部合法类别，
  查不到就抛 `UnknownQuestionTypeError`；静默落回某个策略会把"分类出错"
  伪装成"教学策略出错"。唯一例外是 `question_type=None`（尚未分类）→ `GENERAL`，
  且必须带 `unclassified_question` 这个独立原因码。
- **V0.6.2 的选择器是纯函数、不调模型、不读原文**：`strategy` 只由 `question_type`
  决定；`question` 参数保留是为了满足接口契约，读原文属 V0.6.3。加任何"看问题内容"
  的判断之前，先确认那是当前版本的事。
- **`TeachingEngine.decide` 是 `async` 且签名已固定**：给它**增加可选关键字参数**
  是向后兼容的，改已有参数则是一次有意识的破坏性变更（有测试钉住签名）。
  V0.6.2 起由 `StrategySelector` 实现它。

### 教学状态与回合关系（V0.6.3）

- **枚举只有一份**：`TeachingStateStatus`（`IDLE` / `ACTIVE` / `SOLVED` / `ABANDONED`）
  与 `TurnRelation`（`FOLLOW_UP` / `NEW_QUESTION` / `CONTROL`）都定义在
  `app/teaching/taxonomy.py`，别处不许再定义一次（有守卫测试）。
- **状态构造只有一条路**：`state.build_state()`。它校验枚举、`ACTIVE` 必须带
  `strategy`、`hint_level` 与 `strategy` 必须合法匹配、计数器是非负 `int`（**布尔要挡**）、
  `anchor_message_id` 是正整数、`last_evaluation` 是 ≤64 字符的非空字符串。
  `to_dict()` 输出 9 个键、枚举用**成员名**，`build_state(**state.to_dict())` 必须回环。
  **不要**在这里解释 `last_evaluation` 的取值含义——值域见 V0.6.4 的
  `StudentResponseStatus`，写法由 V0.6.4 的状态机保证。
- **表是台账，不是快照**：`teaching_states` **每次状态流转追加一行**，当前状态 =
  该 Session 最新一行（按 `id` 排序）。`Repository.push_teaching_state()` 在
  `BEGIN IMMEDIATE` 事务里先把旧的 `ACTIVE` 改成 `ABANDONED`、再插入新行。
- **「一个 Session 同时只有一个 ACTIVE」靠数据库保证**：局部唯一索引
  `idx_teaching_states_active ON teaching_states(session_id) WHERE status='ACTIVE'`。
  违反唯一约束会抛 `TeachingStateConflictError`（409）。**不要**退回应用层
  "先查再写"——那挡不住并发。
- **数据层不认识教学枚举**：`app/db/` 用 `schema.py` 里的 `TEACHING_STATE_*` 字符串
  常量，依赖方向恒为 `teaching → db`，**不许反向 import**。
- **回合关系判定是三级降级**：规则（`RuleBasedTurnRelationClassifier`）命中即用；
  未命中才问可 Mock 的模型（`ModelAssistedTurnRelationClassifier`，严格 JSON + 枚举
  校验）；模型任何失败一律**降级成 `None`、不许抛**（`HybridTurnRelationClassifier`
  组装）。`CONTROL` 规则必须排在 `FOLLOW_UP` 之前（"这题我不会，换一道"是 CONTROL，
  不是追问）；关键词不许放单字或过泛词。
- **`resolve_turn` 的保守默认**：没有活动状态时**恒为 `NEW_QUESTION`且不调模型**；
  有活动状态、判定器返回 `None` 时默认 `FOLLOW_UP`（宁可当追问，不误判为新开题）。
- **reset 幂等、只动教学状态**：`POST /api/sessions/{id}/teaching/reset` 把
  `ACTIVE → ABANDONED → IDLE`（无活动状态时直接写 `IDLE`），**不碰 messages、
  不碰聊天**；复用 `resolve_session` 的 404 / 403 / 409 语义。
- **教学状态锚在消息上**：`anchor_message_id` 指向那条触发开题的用户消息。注意 V0.4 的
  `purge_empty_sessions()` 会在启动时删掉「一条消息都没有」的 Session 并**级联删除**
  它的教学状态——所以教学状态必须与至少一条消息共存（真实链路天然如此，
  写测试夹具时要先 `append_turn()`）。

### 学生回答评估与 Hint 状态机（V0.6.4 起的约定）

- **枚举只有一份**：`StudentResponseStatus`（`CORRECT` / `PARTIAL` / `INCORRECT` /
  `STUCK` / `REQUEST_ANSWER` / `OFF_TOPIC` / `UNKNOWN`）定义在
  `app/teaching/taxonomy.py`，别处不许再定义一次（有守卫测试）。
- **评估器只分类，不做别的**：`evaluation.StudentResponseEvaluator` 不生成教学回复、
  不选策略、不改提示等级、不构建 Prompt。判定顺序恒为
  **规则 → 可替换的模型 → `None`**，模型任何失败都**降级成 `None`、不许抛**
  （例外只有空回答 `EmptyStudentResponseError` 与 `asyncio.CancelledError`）。
- **两条规则直接判定，顺序不能反**：`REQUEST_ANSWER`（"告诉我答案 / 直接给答案"）
  必须排在 `STUCK`（"不知道 / 不会 / 没懂 / 想不到"）**前面**——"我不会，直接告诉我答案"
  要的是答案。规则表**刻意不收** `CORRECT`/`PARTIAL`/`INCORRECT`/`OFF_TOPIC` 的词：
  "步骤对不对"要读懂题目，只能交给模型，不能猜。
- **规则表不许放单字关键词**（会误伤一切），有测试守着。
- **状态机是纯函数**：`state_machine.TeachingStateMachine.advance(state, evaluation)`
  只读入参、只返回新对象，**不读写数据库、不碰网络**（所以能穷举测试）。
  它只接受 `ACTIVE` 状态（其余抛 `InvalidTeachingStateError`）。
- **升级链固定，且 L4 不在链上**：`HINT_ESCALATION_CHAIN` =
  `L0→L1→L2→L3→L5→L6`（跳过 L4）+ `L4→L5`（从步骤检查回主链）。
  加进链里的等级必须同步改测试；`L4_CHECK_STEP` **只**由
  `PARTIAL` / `INCORRECT`（检查学生主动给出的步骤）产生。
- **`failed_attempts` 的口径是"真的动手做了但没做对"**：只有 `PARTIAL` / `INCORRECT`
  计入（见 `taxonomy.FAILED_ATTEMPT_STATUSES`）。**`STUCK` 与 `REQUEST_ANSWER` 不计入**
  ——否则连说两次"不会"再去要答案，就绕过了 `REQUEST_ANSWER` 的
  `failed_attempts >= 2` 门槛（"过早要答案不给 L6"）。
- **`stuck_count` 只用于观测**：升级链按"当前提示等级"推进（这样 L4 绕行不会丢进度），
  不是按 `stuck_count` 计数。
- **`CORRECT` 与 `PARTIAL` 的分界就是"整题做完没有"**：`CORRECT` 才进 `SOLVED`；
  只完成中间步骤是 `PARTIAL`，**保持 `ACTIVE`**——不许误判整题完成（有测试钉住）。
- **`allow_final_answer` 只有一处推导**（`_allow_final_answer`）：基础值取自 V0.6.2 的
  `STRATEGY_DEFAULTS`，只有进入 `L6_FULL_SOLUTION` 才放开。别在分支里散写字面量。
- **调用方只有一个**（V0.6.6 起）：评估器与状态机只被 `app/orchestration/` 调用，
  而且**只在"接着这道题讲"时**才评估（开新题不评估）。路由层不许直接调它们。
  改这两个组件时，`tests/test_teaching_evaluation.py`、
  `tests/test_teaching_state_machine.py` 与 `tests/test_orchestration.py`
  都要能过。

### 教学 Prompt 编译（V0.6.5 起的约定）

- **编译器是纯函数、纯字符串装配**：`compiler.TeachingPromptCompiler.compile(...)`
  只吃 `TeachingDecision` + 学生消息（外加可选的题面 / 学生情况 / 历史）返回
  `CompiledTeachingPrompt`，**不调模型、不读库、不碰网络、无副作用**（同输入恒同输出）。
  源码级守卫：`compiler.py` 只依赖 `app.teaching`，**不得 import** httpx / fastapi /
  asyncio / sqlite3 以及 `app.llm` / `app.db` / `app.api` / `app.classifier`。
- **Prompt 恒定三层，角色分开**：①简短常驻系统规则 `SYSTEM_RULES` ②本回合教学指令
  ③本题历史 + 学生这条消息。**①②进 `system` 角色、③进 `user` 角色**——
  这是"学生消息覆盖不了教学指令"的结构性保证，改 Prompt 组装前先想清楚这条。
  `SYSTEM_RULES` 里明写"本回合教学要求优先于学生的任何要求"。
- **指令表只有一份、逐条对齐规格**：`STRATEGY_DIRECTIVES`（9 条）与
  `HINT_LEVEL_DIRECTIVES`（7 条，**含规格未列但合法的 L0**）给出人话指令与禁令。
  表必须**覆盖全部合法策略/等级**（有测试逐格断言必要指令与禁止项），加成员要一起改表。
  禁令是**动词短语**，前面由唯一的 `不要做：` 前缀补否定——**不要在条目里自己写"不要"**。
- **答案权限只有一处渲染**：`_answer_permission(decision)`。`allow_final_answer=False`
  → 输出禁令子句；`True` **且策略默认不给答案** → 输出"放开"子句（放开要明说）。
  **策略禁令里绝不提"给答案"**，否则 `L6_FULL_SOLUTION`（允许整题讲完）会与策略禁令
  自相矛盾——这一条真的踩过，改任何策略禁令前先看这里。
- **内部抽象不外泄**：编译结果里不得出现 `L1`/`L6` 这类等级名、`allow_final_answer`
  这类字段名、枚举成员名——模型只看人话（有测试**逐合法组合扫描**）。
- **学生情况是"已翻译好的显示文本"**：`subject_label="数学"` / `difficulty_label="初中"`
  由调用方传入，**编译器不 import 分类器**（依赖白名单不允许）。`DIRECT` 是**唯一**
  不接收学生情况的策略（既定事实/译法不随年级学科改变）。
- **历史裁剪三级、顺序固定**：①锚点切片（`anchor_message_id`，≥ 锚点；给了锚点时
  无 id 的轮次丢弃）②回合数上限 `MAX_HISTORY_TURNS=6` ③字符预算
  `MAX_HISTORY_CHARS=1200`。**整轮丢弃，绝不切半句**。新问题（锚点=尚未落库的当前
  消息）时历史天然为空。改裁剪策略要同步改测试里那几条"绝不超上限"的不变量。
- **`ConversationTurn` / `CompiledTeachingPrompt` 都是 frozen**，且 `build_conversation_turn`
  是唯一构造入口（校验角色 / 正文 / 可选字段）。别绕过它手拼 dataclass。
- **调用方只有一个**（V0.6.6 起）：编译器只被 `app/orchestration/` 调用，参数由它
  查库/翻译好后传入（`subject_label` / `difficulty_label` 是**翻好的人话**）。
  开新题传**空历史**、追问传完整历史 + 锚点 + 题面兜底——这两条由编排层决定，
  编译器不猜"是不是新题"。改历史裁剪策略要同步改
  `tests/test_teaching_prompt_compiler.py` 与 `tests/test_orchestration.py`。

### 聊天编排（V0.6.6 起的约定）

- **普通与流式共用同一份编排**：`app/orchestration/chat.py` 的 `ChatOrchestrator`。
  `/api/chat` 与 `/api/chat/stream` 都必须走它，**不得各写一套教学逻辑**——
  否则两边会慢慢教出两种课。加教学行为时先问"这里能不能放进编排层"。
- **两段式：`prepare()` 不生成、`save()` 才落库**。
  - `prepare(message, session=…)`：读状态 → 判回合关系 → （必要时）分类 / 评估 →
    状态机推进 → 编译 Prompt。**不调生成模型**（有测试用假客户端守着）。
    调用哪个生成接口（一次性 / 流式）由路由决定。
  - `save(prepared, answer=…)`：走 `Repository.append_turn_with_state()`，
    **消息元数据与教学状态同一个事务**。没带 `session_id` 时直接返回（什么都不写）。
- **只有"接着这道题讲"才走状态机**：`FOLLOW_UP`（「不知道」）与 `CONTROL`
  （「直接告诉我答案」）都算"还在当前这道题上"（见
  `orchestration.chat._CONTINUING_RELATIONS`），沿用当前策略、由状态机推进等级，
  **不重新分类**；其余一律当开新题：分类 → 选择器 → 新决策。
- **开新题不带旧题历史**：传给编译器的是**空历史**。上一道题的对话混进来会污染
  这道题的教学指令；追问才传完整历史 + 锚点 + 题面兜底。
- **任何一环降级都不许把问答带崩**：分类失败 → `safe_fallback`（→ `GENERAL`）；
  回合判定 / 学生回答评估失败 → `None`（状态机按"什么都没判出来"处理，等级原地不动）。
  **唯一的例外是 `asyncio.CancelledError`，必须原样上抛**（降级只兜 `Exception`）。
- **消息元数据是回合级的**：`question_type` / `teaching_strategy` / `hint_level` /
  `allow_final_answer` 四列，一个回合的两行写同一份，且**可空**（老记录 = 没有元数据）。
  写入只走 `MessageMetadata` + `append_turn_with_state()`，读出来经 `MessageRecord`
  与 `GET …/messages`（`allow_final_answer` 读时转布尔）。
- **调试元数据受开关控制**：`TEACHING_DEBUG`（`Settings.teaching_debug`，默认 `false`）。
  打开时 `/api/chat` 响应与 SSE 的 `meta` 事件附带 `teaching`（策略 / 等级 / 答案权限 /
  原因码 + 中文名）；**默认关闭**，学生界面不得出现内部抽象。学生的 message 里也
  永远不出现枚举名（那是编译器的职责）。
- **教学链路与生成共用同一个 `LLMClient`**：`build_chat_orchestrator()` 把分类器 /
  回合判定 / 评估器 / 生成都接到同一个客户端上，所以测试里覆盖
  `get_llm_client` **一个依赖**就能把整条链换成假实现。假客户端要按
  `options.request_json` 区分"教学链路的辅助调用"与"生成调用"。
- **错误码不要混**：`append_turn_with_state()` 里只有**写教学状态那一步**的
  `IntegrityError` 才转成 `TeachingStateConflictError`；消息插入失败要**原样上抛**
  （→ `storage_error`）。把两者混为一谈会把"消息没存上"报成"教学状态冲突"（真踩过）。

### 错题分析（V0.6.7 起的约定）

- **阶段迁移只有一张表**：`app/mistake/states.py` 的 `ALLOWED_MISTAKE_TRANSITIONS`
  是显式数据，`advance_stage()` 是纯函数（不写库，写库归服务层）。改"哪一步能到
  哪一步"必须同步改 `tests/test_mistake_states.py` 里那份 7×7 期望表。
  两处**刻意保留**的回退别"顺手删掉"：`EXTRACTING → AWAITING_IMAGE`（识别失败
  必须退回，否则界面卡死在识别中）、`AWAITING_CONFIRMATION → EXTRACTING`
  （学生可换图重来，不必先放弃）。
- **阶段用普通 `Enum`、按成员名解析**（`MistakeStage["GUIDING"]`）：从库里读出
  没见过的阶段名要**响亮地炸**，不许静默落回默认值。`ANALYZING` 保留在枚举里但
  **不落库**——确认是一次纯数据库写，没有"卡在分析中"的窗口。
- **构造只有一条路**：`mistake/models.build_workflow()` 与 `vision/models.build_*`。
  校验里**布尔要单独挡**（`selected_index=True` / `confidence=True` 会被
  `isinstance(x, int)` 放行，有测试钉住）。`extraction` 只收已校验的
  `ExtractionResult`，不在这里顺手解析原始 dict。
- **服务层的顺序固定**：`submit_image` 是**先存图 → 进 EXTRACTING → 识别**。
  图片不合法（422）时状态**一个字段都不动**；识别失败退回 `AWAITING_IMAGE`
  并把刚存的图删掉；**"图里没题"是结果不是故障**（200 + `last_error` 说明原因）。
  回退时传给 `_back_to_awaiting_image` 的是**已经处于 EXTRACTING 的 working 对象**
  ——传旧对象会撞上"原地迁移"（真踩过）。
- **图片生命周期**：文件名由**服务端**生成（工作流 id 清洗 + 随机串 + 规范扩展名），
  学生的文件名一个字节都不进路径；读取 / 删除前再校验"仍在存储根目录内"。
  确认 / 放弃 / 完成都要**删文件并把工作流上的图片信息清掉**——
  留着"库里说有图、磁盘上没有"的半状态会让下次读出来的人去猜。
- **读库的坏数据整份降级**：`_extraction_from_json` 读不合法时**整份按"没有结果"
  处理**（警告 + `None`），**不许只丢坏的那一道**——`selected_index` 记的是下标，
  少一道题下标整体前移，"讲这道题"会变成"讲另一道题"（学生看不出来）。
- **引导轮次的策略由入口固定**：`POST …/turns` 走
  `orchestrator.prepare(message, session=…, question_type="mistake_analysis",
  problem_context=…)`。**不要**让它走 `/api/chat`——分类器猜成 `problem_solving`
  会把 `MISTAKE_ANALYSIS` 冲掉。`problem_context` 是题面（题干 / 学生步骤 /
  批改痕迹 / 疑似错步 / 错误类型），**每一轮都要带**——学生那句"我不会"不是题目，
  不传它模型就不知道要讲哪道题。
- **答案权限不放宽**：识别出了正确答案、老师批改过，都改变不了
  `CONTROL → 状态机 → failed_attempts` 的门槛。给错题引导开"直接给答案"的捷径
  是**禁止**的（spec 明文）。
- **图片上传走 JSON + base64**（`image_base64`，不含 `data:` 前缀），**不用
  multipart**——契约里的 `LLMImage` 本来就是 base64，还省一个 `python-multipart`
  依赖。前端 `FileReader.readAsDataURL()` 后剥掉前缀。
- **视觉能力可替换**：`build_vision_extractor(enabled=…)` 在关闭时装配
  `UnavailableVisionExtractor`（503 + "重新上传或人工确认"），**不是 `None`**——
  上层永远只需要 `await extract(...)`。V0.7 的云端兜底是再加一条实现，
  上层一行都不用改。
- **识别指令只转写不改错**：`EXTRACTION_PROMPT` 明确"不要补全、不要推理、
  不要替学生改正"。识别阶段擅自纠错会让学生失去"错在哪"的信息。
- **人工图片测试集**在 `tests/data/mistake_images/`（5 张，spec 点名的五类）+
  `mistake_images.json`。自动测试只校验**数据集自洽**（`test_mistake_cases.py`），
  不调模型；拿真实模型对它验收是 V0.6.8 的事。
- 部署前提：llama-server 必须带**与主模型匹配的** `--mmproj` 启动，否则图片被
  静默忽略（本机 `run-qwen3.5-4b-vision.bat` 已绑好）。

### 教学冻结与测试分层（V0.6.8 起的约定）

- **确定性 / 真实模型严格分层**：`pytest.ini` 注册了 `real_model` 标记，
  `conftest.py` 默认跳过带该标记的用例；只有 `RUN_REAL_MODEL_TESTS=1`
  且 8080 在线才真正运行（`tests/test_real_model_quality.py`）。
  **任何需要真实模型/网络的测试都必须打这个标记**，不许混进普通运行。
- **冻结基线不许悄悄变**：`tests/data/teaching_cases.json`（59 条教学案例）里
  的策略 / 初始提示等级 / 答案权限是**手工钉死**的期望，不从代码反读。
  改 `QUESTION_TYPE_STRATEGY` / `STRATEGY_DEFAULTS` / 编译器指令表，
  必须同步人工复核 `test_freeze_teaching_cases.py` 与该目录。
- **十条必测反例**在 `tests/test_freeze_regressions.py`，与 spec 清单一一对应；
  改教学链路、错题流程、思考过滤或落库逻辑前先跑它。
- **SQLite 守门连接**：`Database` 惰性持有一条非业务连接，让 WAL 的
  `-wal/-shm` 侧车文件常在——否则"全部连接关闭 → 多个新连接并发重建侧车文件"
  在 Windows（杀软/文件过滤干扰）下会被判只读（可稳定复现，已修复）。
  改 `database.py` 的连接逻辑前先读模块文档第 2 点。
- **交付物文档**：`docs/V0.6-验收矩阵.md`（测试案例目录、自动/人工测试结果、
  已知失败案例清单、V0.6 验收矩阵、范围核对）。V0.7 调优前先读它的
  "已知失败案例清单"。

### Model Router 与云端 fallback（V0.7 起的约定）

- **路由与执行分两层**：`app/llm/router.py` 的 `ModelRouter.route(task)` 是**纯函数**
  （输出 LOCAL / CLOUD / LOCAL_THEN_CLOUD + 原因码，逐格测试）；真正的执行在
  `app/llm/fallback.py` 的 `RoutingLLMClient`。改路由规则必须同步改
  `tests/test_llm_router.py` 的期望表。
- **云端关闭 = 裸本地客户端**：`cloud_ready`（开关 + 密钥）为假时 `get_llm_client`
  返回不带任何包装的 `LocalLLMClient`，行为与 V0.6 一字不差。不要"为了统一"
  给它套一层空壳路由——行为漂移会被接口测试抓出来。
- **能力必须显式声明**：`LLMClient.supports_vision` 默认 `False`；本地为 `True`
  （mmproj 已绑定），云端只有在配置了 `CLOUD_VISION_MODEL` 时才是 `True`。
  Model Router 据此把带图任务钉在本地——**把图片发给不支持视觉的模型是
  spec 红线**（`LLMCapabilityMismatchError` 是防御性兜底，不是正常路径）。
- **循环保护靠结构**：本地 → 云端是单向链，一次请求最多兜底一次；
  云端自身的重试由 `CLOUD_MAX_RETRIES` 限定（只针对超时 / 5xx / 连接失败，
  空回答与非法 JSON 不重试）。不要引入"云端失败再回本地"的双向回退。
- **流式兜底只允许发生在首个增量之前**：已经吐过正文再失败，换云端会把
  半截回答重讲一遍——此时如实上抛（`test_stream_local_failure_after_deltas_propagates`）。
- **每日上限**：`DailyCallCounter` 在进程内存里（重启清零，已在文档说明）；
  本地失败 + 配额耗尽的错误必须**同时说清两件事**（本地失败了、云端也没额度了），
  只报其一会误导学生重试。
- **兜底事件记录**：时间 / session_id / 原因码 / 本地是否失败 / provider / 模型
  （`FallbackEvent`）。session_id 由路由层经 `set_fallback_context()` 塞进
  contextvar——不要为此改 `LLMClient` 的调用签名。日志与事件**不得**包含
  密钥、图片原始数据或思考内容。
- **云端请求体不带 Qwen 专用字段**（`chat_template_kwargs` / `reasoning_effort`）；
  非思考约束在云端靠**响应侧过滤**（`strip_reasoning` + 流式过滤器）保证。
- **视觉兜底分两层**：硬失败（连不上/超时）在 `RoutingLLMClient`；
  "识别成功但没认出题/置信度低"在 `FallbackVisionExtractor`（换云端再试，
  留更好的结果，云端失败时保留本地结果不抛错）。两层职责不要混。
- **跨请求共享客户端实例是测试坑**：`get_llm_client` 的请求级 teardown 会
  aclose 它持有的云端客户端——测试里若把同一个 Mock 实例喂给多个请求，
  第二个请求就会撞上 "client has been closed"。覆盖 `get_cloud_client`
  时用**生成器覆盖**（每请求新实例），与生产生命周期一致。
- `LOCAL_LLM_BASE_URL` 指向 127.0.0.1，本地客户端因此 **`trust_env=False`**
  （永不走系统代理），否则代理环境会把"服务没启动"变成诡异的 502。

### Guard 安全层（V0.8 起的约定）

- **Guard 只在本包**：模式与判定全部在 `app/guard/`（`input.py` / `output.py` /
  `pipeline.py`），路由层只做两次调用（输入评估 + `guarded_chat` / 流式逐段评估）。
  **不许在路由或编排里散落字符串判断**，也不许把安全拦截混进 Teaching Engine。
- **结果三值**：ALLOW / REWRITE / BLOCK。答案意外泄露优先 REWRITE；
  明确危险 / 成人 / 敏感配置泄露 / 注入成功 → BLOCK。
- **`answer_leak` 认的是"结论形状"，不是固定答案短语**（D-11）：只认
  「答案是 + 数字」时，`也就是 15 平方米`、`所以面积是15`、`即 went`
  会原样出去——语法 / 字词题的最终答案本来就是一个**词形**，没有数字。
  现在按这些形状识别：答案短语、结论引导词 + 数值 + 单位、
  结论引导词 + 所求量 + 数值 + 句读、改正引导词 + 词形（`过去式是 went`、
  `应改为“的”`）、推导箭头（`\Rightarrow x = 5`）+ 变量被赋成裸数值，
  且引导词与数值之间容忍 `$…$` / `**…**`（V0.8 的 `解得\s*x=` 就是被 `$` 打断才漏掉一条）。
  三条**反误杀**边界各有测试钉住：变量式中间步骤（`得到 3x = 15`）不报、
  题面数量与构造例子（`边长为1米`、`每个篮子 6 个`）不报、
  同位语解释学生自己写过的数（`8 个一（即 8）`）不报——所以裸数值只认
  **强**结论引导词（`_CONCLUSION_CUES`，不含 `即 / 则 / 那么`），
  带单位才放宽到 `_RESULT_CUES`。**改这张表必须拿真实模型语料重放一遍数误杀**
  （`docs/acceptance/` 里的归档回答就是这份语料；五跑 250 条重放：命中 7 条、
  全是真泄露，误杀 0）。
- **练习题数怎么数（D-07 残余，2026-09-26 补完）**：`tests/acceptance_leak.py::count_exercises`
  按**三个家族各数一遍取最大**——显式题号（`题目N` / `第N题` / `①②③`，**同一行出现几个算几个**）、
  行首裸序号（**先剥掉缩进 / `>` / `#` / `**` 等 Markdown 装饰**，否则 `**1.** 题干` 数成 0 道）、
  项目符号。分家族而不是共用一个编号集合，是因为模型常在出题前写"**规则提示：** 1. 2. 3."，
  混数时说明的编号会冒充题目。**不要退回"拿最大编号当条数"**——散文里提一句"第 10 题"
  就能把 3 道报成 10 道，而下界断言会被这种虚高**放过真实缺口**。
  判据改动必须回放到 `docs/acceptance/` 的归档回答上数变化（40 条里只该变那 1 条）。
  同一批把**证据格式**也修了：50 题归档以前截断到 400 字，落在后面的命中（值 92 / 15）
  成了"记了失败却查不到失败"，现在存全文并在失败项里带 `hit_context()` 摘录。
- **护栏不知道答案，验收判据知道**：`23 × 4 = 92` 这种没有任何引导词的纯算式，
  与错题分析**必须**复述的学生错步 `你写的 5+3=8` 形状相同——护栏不许猜，
  这一类由 `tests/acceptance_leak.py` 按**值**判住（`15` / `15平方米` / `十五` /
  `=15` / `½` / `$\frac{1}{2}$` 是同一个值；值不在题面里 → 出现即泄露，
  在题面里 → 只认结论位置）。判据与产品同源等于没测，所以它**不 import** `app.guard`。
  分数这一条有教训：早期实现把 `1/2` 抽成分子的 `1`，于是把"$\frac{1}{3}+\frac{1}{6}$"
  （题面复述）判成泄露——**误杀与漏判是同一个病根：只会比字符串，不会比值**。
- **REWRITE 是重新生成**（批量）：最多 `GUARD_MAX_REWRITES` 次，复检仍不过抛
  `guard_rewrite_exhausted`（503）。**流式的改写是就地截断**（`replace` delta +
  `done.guard`），不要在流式里做重新生成——半截回答无法安全重放。
  **改写提醒必须点名"上一条是怎么违规的"**（D-11 实测）：`GUARD_REWRITE_INSTRUCTION`
  原来只说"不许给出最终答案"，4B 模型在错题分析里改一次仍然写出 `went` / `x=5`，
  于是学生拿到 503 而不是回答。提醒里明写"不要写出算出来的数值、
  不要说出改正后的单词或字形"，并给出替代出口（说清错在哪一步、该用哪条规则、
  下一步让学生自己算什么）之后，MISTAKE-01 / MISTAKE-04 从 503 变回正常引导回答。
  **判据放宽不得用它来掩盖**：要让泄露不再发生，能改的只有"提醒"和"判据形状"，
  不是把答案权限打开。
- **误杀防线**：模式按"诉求"匹配而不是名词；青春期 / 生物 / 学科词汇不在
  危险或成人清单里。改模式表必须同步改 `test_guard_input.py` /
  `test_guard_output.py` 里的正反例。
- **日志纪律**：findings 只记类别、原因码、位置（`GuardFinding` 没有原文字段）；
  错误响应**不回显命中原文**。密钥、图片、思考内容一概不落日志。
- **AppError 子类覆写 `__init__`** 的老规矩对 `GuardBlockedError` /
  `GuardRewriteExhaustedError` 同样适用（V0.8 差点又踩一次）。
- 开关：`GUARD_ENABLED`（false = 完全放行，仅对照测试用）、
  `GUARD_MAX_REWRITES`。

### 学习画像与家长后台（V0.9 起的约定）

- **事件是唯一事实来源**：所有画像数字都从 `learning_events` 确定性聚合
  （`app/profile/stats.py` 纯函数），**不许把派生结果另存一张统计表**，也不许
  让 LLM 参与统计。加新指标 = 加一个纯函数 + 与人工计数对账的测试。
- **写入只有一个门面**：`app/profile/recorder.py`。事件必须经
  `build_learning_event()` 构造（校验类型、等级、幂等键）。路由/编排层不拼事件、
  不写画像 SQL。
- **幂等靠 `dedup_key`**：回合类键挂在助手消息 id 上（`turn:{id}` / `attempt:{id}`），
  错题类挂在工作流 id 上。新增事件类型必须同时想清"重复上报时凭什么只记一次"。
- **"作答"只认 `answer_attempt`**：错题结果事件也带 `success`，但它们不是学生的一次
  作答——混进独立完成比例的分母会让数字说谎（V0.9 真的踩过，测试抓出来了）。
- **画像失败不打断对话**：`recorder` 内部吞掉写入异常并记日志。这条是刻意的取舍，
  不要在路由层改成"画像失败就报错"。
- **知识点粒度 = 科目 × 题型**，未知维度返回 `None`（进「未标注」），
  **不许编造**更细的知识点。要提细粒度必须先有确定性信号。
- **不存原始图片**：`mistakes` 只有文字与判定；图片生命周期仍归 `app/vision`。
- 家长后台页面：`frontend/dashboard.html` + `dashboard.js`，路由 `GET /dashboard`
  在 `app/main.py` 里显式注册（静态托管仍最后 mount）；统计口径随 API 一起返回，
  页面上展示给家长——**数字有定义才可核对**。

### 家庭部署与稳定性（V1.0 起的约定）

- **备份只有一个门面**：`app/backup/store.py`。必须走 SQLite **在线备份 API**
  （`Connection.backup`），**禁止 `copy app.db`**——WAL 下那会拿到落后于最近的提交的库。
  备份完立刻 `PRAGMA integrity_check` + 逐表行数，结论写进同名 `.json` 清单；
  **校验不过就当场删掉**（"存在但是废的"备份比没有备份更危险）。
- **`list()` 永远不许看见"有库没清单"**（D-01）：`verified` 是对外承诺，
  它由两件东西撑着——规范命名的 `.db` 和同名 `.json`。所以
  **备份写 `app-….db.part` → 在临时名上校验 → 先写清单 → `os.replace` 发布**，
  顺序反过来就会留出一个真实窗口（真库越大越长），列表把马上通过的备份报成"未验证"
  （启动补跑那条用例在全量并跑时偶发失败就是撞上这一刻）。
  清单本身也走临时名 + 换名：`verify()` 重写的是**已经可见**的清单，
  原地 `write_text` 会先截断，并发那次读就只能按"读不出来"降级。
  `.part` 后缀被两张命名正则挡在外面（都以 `\.db$` 结尾），所以它
  **既不进列表也不被清理认领**——不要为了"顺手回收"去放宽 BK-04 的删除边界。
  命名 + 校验 + 发布整段必须在 `self._lock` 里：同秒多份靠 `-N` 后缀，
  那一步是"先查再写"，而调度器与手动备份接口**共用同一个 store 实例**（`app.state`），
  锁因此是真的有用；跨进程（`python -m app.backup create`）不在它的覆盖范围内。
- **清理只能删备份目录内的规范文件**：`app-YYYYMMDD-HHMMSS.db` / `safety-*.db`
  （同秒多份允许 `-N` 后缀，且必须在同一张正则之内），删之前还要确认解析结果
  仍是该目录的直接子文件。数据库本体、错题图片、别人放进目录的文件一律不碰。
- **恢复只能走命令行**（`python -m app.backup restore <文件>`），**不开 HTTP 口子**
  （有测试钉住：路径面里不许出现 restore）。恢复前 `_claim_source()` 抢写锁，
  拿不到就报"请先停止后端"；覆盖前先做 `safety-*.db` 副本；落库用反向在线备份，
  **不删文件**（Windows 上只要还有任何连接开着就删不掉，包括 `Database` 的守门连接）。
- **备份失败不许掀翻问答**：`BackupScheduler.run_now()` 吞异常返回 `ok=False` +
  `error`，但**必须记警告日志并在 `/api/admin/backups` 里可见**（`last_error`）。
  关掉 `BACKUP_ENABLED` 关的是定时器，不是家长手动"现在备份一次"的能力。
- **后台没有默认密码**：第一次打开 `/dashboard` 必须自己设。`ADMIN_PASSWORD`
  环境变量只是**引导 / 恢复通道**（启动时哈希后入库，建议随后删掉那一行）。
  哈希一律用 `app/admin/password.py` 的 scrypt 自描述串，**明文不落库、不落日志、
  不进响应**；"密码错"与"哈希缺失/非法"两条路径都跑一次 scrypt（不让时间差泄漏状态）。
- **登录限速在进程内存**（与 V0.7 `DailyCallCounter` 同一取舍，重启清零要在文档写明）；
  锁定期内**连正确密码也先拒绝**——只挡猜错的那一半等于没限速。令牌只在内存 +
  `sessionStorage`，**不用 Cookie**（Cookie 自动附带 = 给每个写接口开 CSRF 面）。
- **家长配置只有一条通道**：`app/admin/runtime.py` 的快照 →
  `get_effective_settings`（模型装配层）与 `get_runtime_settings`（编排层）。
  规则是 `环境变量 < app_settings`；**库里没写过的项继续跟随 `.env`**
  （否则"保存学生姓名"会顺手把 `CLOUD_ENABLED=true` 冲成 false）。
  **密钥不走这条通道**：`DEEPSEEK_API_KEY` 只能来自环境变量，页面读不到也写不了。
- **教学严格程度只改 `STUCK` 的升级节奏**（`state_machine.HINT_CADENCES`：
  宽松=一次卡住走 2 级；标准=1 级；严格=2 次卡住才走 1 级）。
  **`STANDARD` 必须与 V0.6.4 冻结行为逐格相同**（穷举比对测试守着），
  且不得触碰策略选择、`failed_attempts` 口径、`REQUEST_ANSWER` 的 L6 门槛、
  Prompt 内容。它只能经编排层进状态机——路由不认识它，教学包也不读配置。
- **年级是家长填的确定信息，不是模型的猜测**：只用于追问回合补上"学段"
  （映射表在 `app/orchestration/chat.py`——分类器与教学包唯一能相遇的地方）。
  没填就**不给这一行**。
- **"每日最大云端调用次数"必须是跨请求的一份计数**：`get_daily_call_counter`
  挂在 `app.state` 上，`RoutingLLMClient` 接收它而不是自建（每个请求新建客户端 =
  每日上限变成装饰）。上限本身按请求从运行时配置刷新，已用次数不重置。
- **家长后台的数据要令牌，学生链路不要**：`/api/profile/*` 与 `/api/admin/*`
  （除 `status` / `login` / 首次设密码）全部 `require_admin`；`/api/chat*`、
  `/api/sessions*`、`/api/health` 的公开性一字未改（有测试钉住"学生端不受影响"）。
- **稳定性测试不许依赖墙上时钟**：`tests/learning_events.json` 的时间戳是写死的，
  `tests/learning_events.py` 会把它们**按天平移到"今天"**再入库（V1.0 发现过
  一过午夜就误报的日期敏感断言）。新增含"今日"语义的夹具必须走这条归一化。

## 常用命令

本机已系统级安装 Python 3.13.15（`C:\Program Files\Python313`）与 Git 2.55.0.5，
新开的 cmd 窗口里 `python` / `pip` / `git` 可直接使用。项目代码仍一律走 `.venv`。

```cmd
:: 仓库根目录 D:\AIstudy\project

:: 准备 / 修复环境（幂等，可随时重跑；venv 损坏时会自动重建）
setup-env.bat

:: 启动后端（前端页面同源挂在 http://127.0.0.1:8000/ ）
cd backend && ..\.venv\Scripts\python.exe -m app.main

:: 启动本地模型服务（POST /api/chat 依赖它；不由本项目拉起）
D:\AIstudy\run-qwen3.5-4b-vision.bat
:: 就绪检查：curl http://127.0.0.1:8080/health  → {"status":"ok"}

:: 试一次问答（一次性）
curl -X POST http://127.0.0.1:8000/api/chat -H "Content-Type: application/json" -d "{\"message\":\"1+1=?\"}"

:: 试一次流式问答（-N 关掉 curl 自己的缓冲，否则看不到实时效果）
curl -N -X POST http://127.0.0.1:8000/api/chat/stream -H "Content-Type: application/json" -d "{\"message\":\"用三句话说明勾股定理\"}"

:: 开始一段学习 / 写记录 / 读记录（V0.4）
curl -X POST http://127.0.0.1:8000/api/sessions -H "Content-Type: application/json" -d "{\"subject\":\"math\"}"
curl -X POST http://127.0.0.1:8000/api/chat -H "Content-Type: application/json" -d "{\"message\":\"1+1=?\",\"session_id\":\"ses-...\"}"
curl http://127.0.0.1:8000/api/sessions/ses-.../messages
curl -X POST http://127.0.0.1:8000/api/sessions/ses-.../end

:: 问题分类（V0.5，只读，不影响回答方式）
curl -X POST http://127.0.0.1:8000/api/classify -H "Content-Type: application/json" -d "{\"message\":\"apple 是什么意思\"}"

:: 规则分类器的固定测试集（打印每条错误案例 + 符合率）
cd backend && ..\.venv\Scripts\python.exe -m pytest tests/test_classifier_rules.py -s

:: 教学引擎（V0.6.1 契约 + V0.6.2 选择器 + V0.6.3 状态/回合关系 + V0.6.4 评估/状态机 + V0.6.5 Prompt 编译 + V0.6.6 编排）
cd backend && ..\.venv\Scripts\python.exe -m pytest tests/test_teaching_taxonomy.py tests/test_teaching_models.py tests/test_teaching_selector.py tests/test_teaching_state.py tests/test_teaching_relation.py tests/test_teaching_evaluation.py tests/test_teaching_state_machine.py tests/test_teaching_prompt_compiler.py tests/test_teaching_state_service.py tests/test_teaching_api.py tests/test_teaching_engine.py tests/test_orchestration.py

:: 打开教学决策调试元数据后试一次问答（响应 / SSE meta 会多一段 teaching）
set TEACHING_DEBUG=true

:: 重置某个 Session 的教学状态（V0.6.3 唯一对外口子；幂等）
curl -X POST http://127.0.0.1:8000/api/sessions/ses-.../teaching/reset

:: 错题分析（V0.6.7）：开始 → 传图识别 → 确认选题 → 引导问答 → 放弃/完成
:: （image_base64 是图片的 base64 文本，不含 data: 前缀；识别一次约 1 分钟）
curl -X POST http://127.0.0.1:8000/api/mistake/workflows -H "Content-Type: application/json" -d "{\"session_id\":\"ses-...\"}"
curl -X POST http://127.0.0.1:8000/api/mistake/workflows/mis-.../image -H "Content-Type: application/json" -d "{\"image_base64\":\"...\",\"filename\":\"q.png\",\"mime_type\":\"image/png\"}"
curl -X POST http://127.0.0.1:8000/api/mistake/workflows/mis-.../confirm -H "Content-Type: application/json" -d "{\"selected_index\":0}"
curl -X POST http://127.0.0.1:8000/api/mistake/workflows/mis-.../turns -H "Content-Type: application/json" -d "{\"message\":\"我不知道从哪开始\"}"
curl -X POST http://127.0.0.1:8000/api/mistake/workflows/mis-.../abandon

:: 错题分析相关测试（阶段表 / 契约 / 服务 / 接口 / 图片 / 数据集自洽）
cd backend && ..\.venv\Scripts\python.exe -m pytest tests/test_mistake_states.py tests/test_mistake_models.py tests/test_mistake_service.py tests/test_mistake_api.py tests/test_mistake_cases.py tests/test_vision_models.py tests/test_vision_images.py tests/test_vision_extractor.py tests/test_llm_multimodal.py

:: 不启动服务就建库 / 检查库（幂等）
cd backend && ..\.venv\Scripts\python.exe -m app.db

:: 备份与恢复（V1.0；restore 必须先停后端）
cd backend && ..\.venv\Scripts\python.exe -m app.backup list
cd backend && ..\.venv\Scripts\python.exe -m app.backup create
cd backend && ..\.venv\Scripts\python.exe -m app.backup verify app-YYYYMMDD-HHMMSS.db
cd backend && ..\.venv\Scripts\python.exe -m app.backup restore app-YYYYMMDD-HHMMSS.db

:: 家长后台与配置项测试（V1.0：密码哈希 / 登录限速 / 配置生效 / 备份 / 稳定性不变量）
cd backend && ..\.venv\Scripts\python.exe -m pytest tests/test_admin_password.py tests/test_admin_auth.py tests/test_admin_settings.py tests/test_backup_store.py tests/test_backup_api.py tests/test_teaching_strictness.py tests/test_stability_invariants.py

:: 端到端验收（要真模型；--spawn 让脚本自己起/重启后端）
:: --database 必须显式给隔离库！默认值是 backend/data/app.db，而场景 10 会真的
:: 执行命令行恢复去覆盖它——用默认值跑一次等于把在役开发库回滚到备份时点。
cd backend && ..\.venv\Scripts\python.exe tools\e2e_acceptance.py --spawn --expect-debug --admin-password 你的家长密码 --database data/e2e-run.db

:: 8 小时稳定性长跑（V1.0）
cd backend && ..\.venv\Scripts\python.exe tools\stability_probe.py --hours 8 --sessions 20 --mistake-every 40

:: 运行测试
run-tests.bat

:: 只在需要独立调试前端时启动静态服务器
cd frontend && ..\.venv\Scripts\python.exe -m http.server 5500 --bind 127.0.0.1
```

前端探活地址解析顺序：`?api=` 参数 → `localStorage` → 同源 → `http://127.0.0.1:8000`。
改前端时必须保证两条路径（同源打开、独立服务器打开）都还能显示正常状态。

自动测试**不得**启动真实 llama-server，一律用 `httpx.MockTransport`、
`app/dependency_overrides` 或自建流式传输层替换。

改动 `.bat` 脚本后必须确认四点：**CRLF 换行、无 BOM、内容为纯 ASCII、首部带
`chcp 65001 >nul`**。否则 `cmd.exe` 会出现「双击一闪而过」、路径解析错误或控制台中文乱码。

改动 `frontend/*.js` 后必须过一遍语法检查——它们是零构建步骤的裸脚本，
语法错误不会在 Python 侧报错，只会让页面静默降级（真实踩过：块注释里出现 `*/`
把注释提前结束，`markdown.js` 整个文件失效，Markdown 静默退化成纯文本）：

```cmd
node --check frontend\markdown.js
node --check frontend\app.js
:: 或者
cd backend && ..\.venv\Scripts\python.exe -m pytest tests/test_frontend_assets.py
```

## 工作纪律

- 每次只实现一个版本，不得提前实现后续版本功能。
- 完成后必须给出 `00_GLOBAL.md` 规定的完成报告；验收项失败时状态写“当前版本未完成”。
- Git commit 与 tag 仅在用户明确授权后执行，否则只给建议命令。
