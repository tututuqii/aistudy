# AGENTS.md

面向在本仓库工作的 AI 编程助手。**任何修改前先读完本文件与 `prompts/deepseek-v4.1-flash/00_GLOBAL.md`。**

## 项目定位

“AI 学习助手”，目标用户为小学五年级至高中阶段学生。AI 是学习工具与学习教练，
不是娱乐聊天机器人，也不是情感陪伴替代品。

学生端只保留两个顶层入口：`学习问答`、`错题分析`（后续版本实现）。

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
backend/app/llm/             模型调用层：base（接口）/ local（本地实现）/
                             reasoning（思考内容过滤）/ errors / provider
backend/app/api/             路由层，按业务域拆分模块（health / sessions / chat / classify）
backend/tests/               自动测试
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
- 日志不得包含密码、API Key、完整思考内容或不必要的学生隐私。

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
  前面、`problem_solving` 必须在 `homework` 前面）；改完跑
  `test_every_pattern_alone_hits_its_own_rule`，它会把每个关键词单独跑一遍。
- **科目关键词按长度加权**：长关键词更specific（`化学方程式` 要压过 `方程`）。
  不要往 `SUBJECT_KEYWORDS` 里加单字（`力` / `圆` / `功` / `题`），
  白名单在 `SINGLE_CHAR_KEYWORD_ALLOWLIST`，有测试守着它不被扩大。
- **失败必须降级、不许抛**：模型路径的任何失败（服务没起来 / 超时 / 非 JSON /
  自造类别）都转成 `fallback.safe_fallback()`，并把原因写进 `fallback_reason`。
  唯一例外是空问题（`EmptyQuestionError`）与 `asyncio.CancelledError`（必须原样上抛）。
- **V0.5 的硬边界：分类不改变回答策略**。`app/api/chat.py` 不得引用分类器，
  不得把分类结果注入提示词。有源码级测试守着（`test_chat_route_does_not_reference_the_classifier`）。
  要打破它，必须等对应版本明确要求。
- **固定测试集**在 `tests/data/question_classifier_cases.json`（≥30 条，变更规则后
  必须重跑并确认符合率 ≥85%）。`expect_model=true` 是故意留给模型路径的模糊样例，
  统计时单独口径处理（`tests/classifier_cases.py`）。
- 分类调用需要结构化输出时，**只能**通过 `llm.base.LLMChatOptions` 表达
  （`system_prompt` / `request_json` / `temperature` / `max_tokens`），
  禁止在分类器里自己发 HTTP。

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

:: 不启动服务就建库 / 检查库（幂等）
cd backend && ..\.venv\Scripts\python.exe -m app.db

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
