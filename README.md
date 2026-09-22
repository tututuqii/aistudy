# AI 学习助手

面向小学五年级至高中阶段学生的学习工具与学习教练。当前版本 **V0.5（0.5.0）**：
在 V0.4 的学习记录之上加了 **问题分类器**——判断一个问题的科目、问题类型与难度，
**优先用规则**处理明确样例，规则拿不准时才交给本地模型做严格结构化输出。
分类结果是结构化的、可追踪的，**但本版本不改变回答方式**（没有提示等级、
没有教学状态，也不会把分类结果喂回生成）。
**仍不实现教学策略、知识点统计、错题表与长期画像。**

## 目录结构

```text
project/
├── setup-env.bat             一键：建/修虚拟环境 + 装依赖
├── start-backend.bat         一键：启动后端（同时托管前端页面）
├── start-frontend.bat        一键：启动前端静态服务器（可选）
├── run-tests.bat             一键：运行测试
├── AGENTS.md                 AI 助手的仓库约定（改代码前先读）
├── .env.example              环境变量示例（不含真实密钥）
├── backend/
│   ├── app/
│   │   ├── main.py           FastAPI 入口，create_app() 工厂 + 前端同源托管
│   │   ├── core/
│   │   │   ├── config.py     基于环境变量的配置系统
│   │   │   ├── logging.py    统一日志
│   │   │   ├── errors.py     统一错误响应结构 + 全局异常处理器
│   │   │   ├── sse.py        SSE 事件编码（meta / delta / done / error）
│   │   │   ├── frontend.py   前端静态挂载（不接管 /api 前缀）
│   │   │   └── middleware.py request_id / 访问日志中间件
│   │   ├── db/               SQLite 层（V0.4）
│   │   │   ├── schema.py     表结构 DDL + 迁移清单（唯一写 CREATE TABLE 的地方）
│   │   │   ├── database.py   连接工厂与迁移执行（短连接 / WAL / 幂等）
│   │   │   ├── repository.py 数据访问层（唯一写 SQL 的地方）
│   │   │   ├── service.py    Session 领域规则（存在 / 归属 / 状态）
│   │   │   ├── errors.py     结构化异常（session_not_found / finished / forbidden …）
│   │   │   ├── deps.py       依赖注入（学生标识、Repository 装配）
│   │   │   └── __main__.py   `python -m app.db`：初始化并打印数据库概要
│   │   ├── classifier/       问题分类器（V0.5，只读，不影响回答方式）
│   │   │   ├── taxonomy.py   唯一一份类别词表（科目 / 类型 / 难度 / needs_guidance）
│   │   │   ├── models.py     分类结果契约 + 唯一的校验构造入口
│   │   │   ├── base.py       QuestionClassifier 接口
│   │   │   ├── rules.py      规则优先（关键词表 + 有序的问题类型规则）
│   │   │   ├── model.py      模型严格结构化输出（JSON 约束 + 枚举校验）
│   │   │   ├── fallback.py   可追踪的安全兜底
│   │   │   ├── errors.py     结构化异常
│   │   │   └── service.py    组合装配（规则 → 模型 → 兜底）+ 依赖注入
│   │   ├── llm/              模型调用层（可替换接口 + 本地实现）
│   │   │   ├── base.py       LLMClient 接口、LLMReply、LLMStreamDelta
│   │   │   ├── local.py      LocalLLMClient（llama-server / 非思考模式 / 流式）
│   │   │   ├── reasoning.py  思考内容过滤（整段 + 增量，含跨帧标签）
│   │   │   ├── errors.py     结构化异常（未启动 / 超时 / 上游错误 …）
│   │   │   └── provider.py   按配置装配客户端（依赖注入点）
│   │   └── api/
│   │       ├── health.py     GET /api/health
│   │       ├── sessions.py   POST /api/sessions、…/end、GET …/messages
│   │       └── chat.py       POST /api/chat、POST /api/chat/stream
│   ├── tests/                自动测试（health / 错误 / 配置 / 前端 / 数据库 / 会话 / 模型 / 聊天 / 流式 / 过滤）
│   ├── data/                 SQLite 数据库文件（自动创建，已在 .gitignore 中）
│   ├── requirements.txt
│   └── pytest.ini
├── frontend/                 静态页面，无构建步骤，可独立启动
│   ├── index.html
│   ├── styles.css
│   ├── markdown.js           最小 Markdown 渲染器（零依赖，含 XSS 防护）
│   └── app.js                聊天客户端（SSE 解析 + 停止生成）
└── prompts/                  各版本开发提示词（只读参考）
```

## 环境要求

本机已完成**系统级安装**，新开的 `cmd` 窗口里 `python` / `pip` / `py` / `git` 可直接使用：

| 组件 | 版本 | 位置 |
| --- | --- | --- |
| Python | 3.13.15 | `C:\Program Files\Python313\` |
| pip | 26.2.1（已配国内镜像） | `C:\Program Files\Python313\Scripts\` |
| Python Launcher | 3.13.15 | `C:\Windows\py.exe` |
| Git | 2.55.0.5 | `C:\Program Files\Git\` |

- 无需 Node.js：前端是纯静态页面
- 无需 GPU、无需模型文件

> ⚠️ 环境变量是安装时写入注册表的，**已经开着的 cmd 窗口不会自动生效**，请重开窗口。
> 不想操心这些，直接用下面的一键脚本（脚本内部走项目 `.venv`，永远不受 PATH 影响）。

## 一键脚本（推荐）

在仓库根目录 `D:\AIstudy\project` 下，双击即可：

| 脚本 | 作用 |
| --- | --- |
| `setup-env.bat` | 建/修虚拟环境并安装依赖（**首次必跑**，环境坏了也跑它） |
| `start-backend.bat` | 启动后端 → <http://127.0.0.1:8000>（**前端页面也由它提供**） |
| `start-frontend.bat` | 启动前端静态服务器 → <http://127.0.0.1:5500>（可选，见下） |
| `run-tests.bat` | 运行后端测试 |

最短路径：`setup-env.bat` → `start-backend.bat` → 浏览器打开 <http://127.0.0.1:8000/>。

要在页面/接口里真正调用模型，还需要先启动本地模型服务，见下一节。

> 后端会把 `frontend/` 一起托管在根路径上，所以**前端只需要一个服务**。
> 这样前后端同源，浏览器不会发起跨域请求，可绕开部分浏览器扩展 / 安全软件
> 对 localhost 跨端口请求的拦截。

## 手动启动（想自己敲命令时）

```cmd
:: 都在仓库根目录 D:\AIstudy\project 下操作

:: 0. 首次：准备环境
setup-env.bat

:: 1. 激活虚拟环境（激活后 python 指向 .venv）
.venv\Scripts\activate.bat

:: 2. 启动后端
cd backend
python -m app.main
```

不想激活也可以直接用完整路径，效果完全一样：

```cmd
cd backend
..\.venv\Scripts\python.exe -m app.main
```

启动后访问：

- 前端页面：<http://127.0.0.1:8000/>（由后端同源托管）
- 健康检查：<http://127.0.0.1:8000/api/health>
- 接口文档：<http://127.0.0.1:8000/docs>

预期响应：

```json
{ "status": "ok", "version": "0.5.0", "service": "ai-study-companion" }
```

> 除前端静态文件、`/api/*`、`/docs`、`/openapi.json` 之外的路径不存在时返回 404，
> 形如 `{"error":{"code":"not_found",...}}`，这是预期行为。

## 本地模型（llama-server）

`POST /api/chat` 依赖本机已经跑起来的 llama-server。它不由本项目启动，用现成的
运维脚本：

```cmd
D:\AIstudy\run-qwen3.5-4b-vision.bat
```

该脚本加载 `Qwen3.5-4B-Q4_K_M.gguf`（含视觉投影 `mmproj-F16.gguf`），监听
`http://127.0.0.1:8080`；参数含义与故障排查见 `D:\AIstudy\README-环境说明.txt`。

检查是否就绪：

```cmd
curl http://127.0.0.1:8080/health
:: 返回 {"status":"ok"} 即可用
```

后端实际请求的是 `POST {LOCAL_LLM_BASE_URL}/chat/completions`，
默认 `LOCAL_LLM_BASE_URL=http://127.0.0.1:8080/v1`。

### 非思考模式是怎么保证的

Qwen3.5-4B 默认会输出思考内容，本项目用**双保险**关掉它：

1. 请求里同时带 `chat_template_kwargs: {"enable_thinking": false}` 与
   `reasoning_effort: "none"`——这两项在本机 llama.cpp b11100 上实测有效。
   （实测 `reasoning_budget: 0` **无效**：模型照旧输出思考，且首轮 `content` 可能整段为空。）
2. 解析响应时**只取** `choices[0].message.content`，并再剥一次 `<think>…</think>`。
   `reasoning_content` 从读取那一刻就被忽略，不会进入返回值、数据库或日志。

### 接口：一次性问答

```cmd
curl -X POST http://127.0.0.1:8000/api/chat ^
     -H "Content-Type: application/json" ^
     -d "{\"message\":\"1+1=?\"}"
```

```json
{ "reply": "1 + 1 = 2", "provider": "local", "model": "Qwen3.5-4B-Q4_K_M" }
```

模型服务没启动时返回统一错误结构（HTTP 503）：

```json
{
  "error": {
    "code": "llm_unavailable",
    "message": "无法连接本地模型服务，请确认 llama-server 已启动",
    "details": {
      "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
      "reason": "ConnectError"
    },
    "request_id": "0f8d1c2b3a4e5f60"
  }
}
```

其他错误码：`llm_timeout`（超时，504）、`llm_upstream_error`（上游非 2xx，502）、
`llm_invalid_response`（响应无法解析，502）、`llm_empty_response`（空回答，502）、
`llm_upstream_cancelled`（上游中途断开，502）。

### 接口：SSE 流式问答

```cmd
curl -N -X POST http://127.0.0.1:8000/api/chat/stream ^
     -H "Content-Type: application/json" ^
     -d "{\"message\":\"用三句话说明勾股定理\"}"
```

事件固定四种，正常顺序是 `meta` → `delta`… → `done`：

```text
event: meta
data: {"provider":"local","model":"Qwen3.5-4B-Q4_K_M","request_id":"c59827339dd84eb8"}

event: delta
data: {"text":"勾"}

event: delta
data: {"text":"股定理是指…"}

event: done
data: {"chars":59,"finish_reason":"stop","elapsed_ms":3774}
```

出错时以 `error` 事件结束，**不会再发 `done`**：

```text
event: error
data: {"code":"llm_unavailable","message":"无法连接本地模型服务，请确认 llama-server 已启动","details":{"endpoint":"…","reason":"ConnectError"},"request_id":"e95932db417a4b4c"}
```

三个必须知道的细节：

1. **HTTP 状态码在流开始时就固定为 200**——这是 SSE 的固有语义。模型没启动、
   超时这类故障只能通过 `error` 事件表达，**前端必须按事件而不是状态码判断成败**。
2. `meta` 是在**上游连接成功之后**才发出的，所以「收到 meta」等价于「模型已开始生成」。
   连不上时前端只会收到一个 `error`，不会先收到 `meta` 再收到 `error`。
3. `finish_reason` 为 `length` 表示回答被 `LOCAL_LLM_MAX_TOKENS` 截断了
   （默认 1024 token，中文大约 1500 字），前端会提示「回答到长度上限被截断了」。

客户端中途断开（关页面、点「停止生成」）时，后端会**同时中止上游请求**。
实测 llama-server 日志里会出现 `W srv stop: cancel task, id_task = N` 与
`slot release`——模型不会继续白算一遍。

> CPU 推理约 9~11 tokens/秒，一句话回答通常 1~4 秒；`LOCAL_LLM_TIMEOUT_SECONDS`
> 默认 120 秒，指的是**两个数据块之间**的最大间隔，长回答只要一直在往外吐就不会超时。

## 学习记录（Session）与数据库

V0.4 起每一段学习与每一轮问答都会写进 SQLite。数据文件默认在
`backend\data\app.db`，路径由 `DATABASE_PATH` 决定（相对路径按 `backend/` 解析），
已经被 `.gitignore` 忽略，不会进版本库。

### 三张表

| 表 | 存什么 |
| --- | --- |
| `students` | 设备本地匿名标识（不是账号，没有密码、没有登录界面） |
| `sessions` | 一段学习：科目、状态（`active` / `finished`）、开始与结束时间 |
| `messages` | 聊天消息：角色（`user` / `assistant`）、正文、provider、时间 |

> `messages` 表**没有任何承载思考内容的列**：`reasoning_content` 与 `<think>` 块
> 在模型客户端就被丢弃，既不会展示，也不会落库、进日志。

### 初始化与迁移

服务启动时（`create_app` 的 lifespan）会**自动建表 / 升级**，正常情况下不用管。
想不启动服务就确认数据库状态：

```cmd
cd backend
..\.venv\Scripts\python.exe -m app.db
```

输出包含数据库路径、结构版本、每张表的行数。这个命令是**幂等**的：重复执行不会
重复建表，也不会改动已有数据。

表结构变化一律通过 `backend/app/db/schema.py` 的 `MIGRATIONS` 追加迁移，
升级进度记在 SQLite 自带的 `PRAGMA user_version` 里，不需要额外的版本表。
每次升级的语句都写成 `IF NOT EXISTS`，所以升级中途被打断，下次启动重跑也安全。
数据库版本比程序支持的更新时会**拒绝启动**（而不是悄悄按老结构写坏数据）。

启动时还会顺手清掉**一条消息都没有**的 `sessions` 行（见下面「0 条记录不保存」），
日志里会写「已清理 N 个没有消息的空 Session」。这是唯一一处会删除数据的启动动作，
删的都是没有内容的空记录；`messages` 表与有内容的学习记录不受影响。

### 三个接口

```cmd
:: 1. 开始学习（科目：math / chinese / english / other）
curl -X POST http://127.0.0.1:8000/api/sessions ^
     -H "Content-Type: application/json" -d "{\"subject\":\"math\"}"

:: 2. 带着 session_id 问答（流式同理，把路径换成 /api/chat/stream）
curl -X POST http://127.0.0.1:8000/api/chat ^
     -H "Content-Type: application/json" ^
     -d "{\"message\":\"1+1=?\",\"session_id\":\"ses-3f0c…\"}"

:: 3. 读取这段学习的记录（前端重开页面就是靠它恢复）
curl http://127.0.0.1:8000/api/sessions/ses-3f0c…/messages

:: 4. 结束本次学习
curl -X POST http://127.0.0.1:8000/api/sessions/ses-3f0c…/end
```

`session_id` 是**可选**的：不传时问答照常进行，只是不写库（与 V0.3 行为一致）。

### 什么时候会写库

一个回合（提问 + 最终回答）**要么全写、要么不写**，两条消息在同一个事务里提交：

| 情况 | 是否落库 |
| --- | --- |
| 模型完整答完（含流式收到 `done`） | ✅ 写两条 |
| 模型服务没起来 / 超时 / 上游报错 | ❌ 零写入 |
| 模型答了空内容，或只回了空白 / 换行 | ❌ 零写入 |
| 提问是空白（`strip` 后为空） | ❌ 零写入（422，连模型都不调） |
| 学生点了「停止生成」或关掉页面 | ❌ 零写入 |
| 写库本身失败 | ❌ 事务整段回滚，并明确报错 |

所以「停止」或「失败」之后重试**不会产生重复消息**，也不会留下「只有提问没有回答」
的半截历史。流式响应里 `done` 事件的语义就是**这一回合已经落盘**。

### 规则：0 条记录不保存

「没有内容」不算一条学习记录，空记录也不会留在库里。三处一起保证：

| 位置 | 做法 |
| --- | --- |
| 模型客户端 | 回答 `strip()` 后为空 → 按空回答处理（`llm_empty_response`），不返回空内容 |
| 数据访问层 | `append_turn()` 拒绝任何空白正文（`EmptyMessageError`，422），整段不写 |
| 前端 | 「开始学习」只记科目（内存态），**发出第一条消息时**才真正建记录；`session_id` 只在第一个回合落库之后才写 localStorage |
| 服务启动 | 启动时全库清理所有 **0 条消息**的 `sessions` 行（这类记录没有任何内容可恢复） |

效果：

- 点「开始学习」后一条都没问 → 数据库里**没有**这段学习，刷新页面回到「未开始学习」；
- 建了记录但第一条就失败/被取消 → 本地不会记住它（刷新不恢复），空壳由下次启动清掉；
- 会话条在一条都没存时说的是「还没有保存任何内容」，不会显示「已保存 0 条」。

### Session 的三种失败状态

| 情况 | HTTP | 错误码 |
| --- | --- | --- |
| 记录不存在（id 写错、数据库被重置） | 404 | `session_not_found` |
| 记录属于别的设备（`X-Student-Id` 不同） | 403 | `session_forbidden` |
| 本次学习已经结束 | 409 | `session_finished` |

三步判断的顺序是「存在 → 归属 → 状态」，所以不会因为错误码泄漏别的信息。
`GET …/messages` 与写入用**同一套规则**：已结束的 Session 一律拒绝——
V0.4 还没有历史列表入口，结束之后这段记录就不在界面上出现了。
若将来要允许「结束后仍能翻看」，把 `app/db/service.py` 的
`resolve_session(require_active=False)` 打开即可。

> 流式接口的 session 校验发生在**流开始之前**，所以这三种错误返回的是普通 JSON
> （HTTP 404 / 403 / 409），而不是一条 SSE `error` 事件。

## 问题分类器（V0.5）

判断学生当前问题的**科目**、**问题类型**与**难度**，产出一份固定的结构化结果。

> **本版本只做标注，不改变回答方式。** 分类结果不会被喂回生成流程，聊天接口
> 甚至没有引用分类器（有两条测试直接检查源码守着这条边界）。
> 没有提示等级、没有教学状态、没有错题图片、没有云端模型——那些属于后续版本。

### 数据契约

```json
{
  "subject": "math",
  "question_type": "problem_solving",
  "difficulty": "elementary",
  "needs_guidance": true
}
```

在这四个必备字段之外，响应还会带上 `source`（`rule` / `model` / `fallback`）、
`confidence`、`matched`、`fallback_reason`、`notes` 与两个中文名，方便排查
"这条到底是谁判的、为什么降级"。

### 类别

| 维度 | 取值 |
| --- | --- |
| `subject` | `math` `chinese` `english` `physics` `chemistry` `biology` `history` `geography` `general` |
| `question_type` | `fact` `concept` `problem_solving` `homework` `translation` `writing` `writing_review` `mistake_analysis` `review` `practice` `chat` `other` |
| `difficulty` | `elementary` `junior` `senior` `unknown` |

`needs_guidance` **不是**模型或调用方各自解释的：它由 `question_type` 集中推导
（解题 / 作业 / 错题分析 / 作文修改属于需要引导的类型，问事实与问原理不属于），
所以同一个类型不可能出现两种说法。词表只有一份，在
`backend/app/classifier/taxonomy.py`。

### 判断顺序

```text
规则命中    →  直接返回（零延迟、可复现、稳定）
规则未命中  →  本地模型严格结构化输出（response_format=json_object + 枚举校验）
模型失败    →  安全兜底 general / other / unknown + 可追踪的降级原因
```

"模型失败"包括服务没起来、超时、上游报错、没输出 JSON、以及**自造类别**
（例如回了 `sports` 或 `math_homework`）。四种情况都不会把异常抛给调用方。

### 接口

`POST /api/classify`：只读诊断接口，请求体与 `POST /api/chat` 一致（同一个
`message` 字段与长度上限）。

```cmd
curl -X POST http://127.0.0.1:8000/api/classify -H "Content-Type: application/json" -d "{\"message\":\"apple 是什么意思\"}"
:: {"subject":"english","subject_label":"英语","question_type":"translation",
::  "question_type_label":"翻译释义","difficulty":"unknown","difficulty_label":"未判断",
::  "needs_guidance":false,"source":"rule","confidence":0.9,
::  "matched":"latin-word&r-type-translation","fallback_reason":"","notes":[]}
```

### 固定测试集

`backend/tests/data/question_classifier_cases.json`，共 **50 条**（V0.5 要求不少于 30 条），
每条都有期望的科目 / 类型 / 难度。其中 3 条是**故意**留的模糊输入
（`圆的面积`、`3x + 5 = 20`、`光合作用`——只甩一个名词短语，没问"是什么"），
规则判不出意图、需要模型路径；其余 47 条要求规则直接命中。

```cmd
cd backend
..\.venv\Scripts\python.exe -m pytest tests/test_classifier_rules.py -s
```

测试会打印**每一条错误案例**（期望值 vs 实际值），并断言整体符合率 ≥85%。
实测：规则路径 47/50 = **94%**（只看明确样例则 47/47 = 100%），
混合路径（含模型）50/50 = 100%。

## 前端启动（两种方式，任选一种）

### 方式一：同源打开（推荐，不需要跨域）

后端已经把 `frontend/` 挂在根路径上，所以**启动后端就够了**：

```text
http://127.0.0.1:8000/
```

页面就是聊天界面：顶部标题栏右侧有一个**后端状态按钮**（点击即重新探活），
下面一条**学习记录条**（开始 / 结束学习与当前状态），中间是消息区，
底部是输入框与发送/停止按钮，页脚显示实际使用的后端地址
（同源打开时是 `http://127.0.0.1:8000（同源）`）。

同源请求不经过跨域，最不容易被浏览器设置、扩展或安全软件干扰。

### 方式二：独立静态服务器（改前端时方便）

前端是纯静态页面，无构建步骤，与后端解耦：

```cmd
cd frontend
..\.venv\Scripts\python.exe -m http.server 5500 --bind 127.0.0.1
:: 或双击 start-frontend.bat
```

然后打开 <http://127.0.0.1:5500>。此时是跨域请求，页面会先试同源地址
（静态服务器上不存在，返回 404），失败后自动回退到
<http://127.0.0.1:8000>，由后端 CORS 放行。

指定后端地址（可选）：

```text
http://127.0.0.1:5500/?api=http://192.168.1.10:8000
```

该值会写入 `localStorage`，后续访问自动生效。地址解析优先级：
`?api=` → `localStorage` → 同源 → `http://127.0.0.1:8000`。

想忘掉记住的地址、回到自动探测，用 `?api=auto`：

```text
http://127.0.0.1:5500/?api=auto
```

### 聊天界面的行为

- **学习记录条**在最上面：点「开始学习」→ 选科目（数学 / 语文 / 英语 / 其他）→
  会话条变黄并显示「准备学习：数学 · 发出第一条消息后才会保存」。
  **此时还没有写任何记录**——发出第一条消息时才真正创建，创建成功后会话说
  「正在学习：数学，已保存 N 条」。点「结束本次学习」结束这一段，记录保留在数据库里。
- **没开始学习也能提问**，只是这一轮不会保存；会话条会一直提示
  「未开始学习 · 这次的问答不会被保存」，不会被悄悄丢掉。
- **重新打开页面会自动恢复记录**：本地记住的 Session 会被重新读出来，消息按原样渲染。
  只有服务端明确说「记录不存在 / 不属于本机 / 已结束」时才丢弃本地 id；
  **后端临时没起来不会清掉记录**，修好之后刷新即可。
  **0 条记录的 Session 不会被恢复**（本地 id 要等到第一个回合落库才写，
  详见上面「0 条记录不保存」）。
- **用户消息立即显示**，AI 的回答**逐字追加**，不是等整段生成完再一次性出现。
  实测：一次 805 字的回答共 544 个 `delta` 事件，首个正文在 1.06 秒就出现了，
  而整段回答用了 50.6 秒。
- 生成期间「发送」按钮变成红色的**「停止」**，点击即中止本次生成
  （后端也会同时停掉模型计算，并且**这一轮不落库**）。已生成的部分会保留在屏幕上，
  并标注「已停止生成（这一轮没有保存）」。
- 生成期间输入框仍可继续打字，但**不会重复提交**。
  回车发送、`Shift+回车` 换行；中文输入法选词时的回车**不会**被当成发送。
- 回答支持基础 Markdown：标题、有序/无序列表、加粗、斜体、删除线、
  行内代码、围栏代码块、引用、分隔线、链接。
  公式（`$…$`、`$$…$$`）**本版本只做预留**：原样展示、不做排版，也不含公式编辑器。
- 链接统一在新标签打开，地址做协议白名单校验；所有正文先转义再渲染，
  学生和模型的内容都无法注入 HTML。
- 生成时会自动跟随滚动到底部；如果你手动上滑查看前面的内容，就不会再打扰你。
- **模型仍然看不到上一轮**：本版本只是把每一轮存下来供页面恢复显示，
  多轮上下文属于后续版本。

### 后端或模型服务不可用时的表现

- **后端没启动**：顶部状态按钮变红显示「后端未连接」，5 秒超时内给结论，**不会无限等待**。
  此时仍可发送问题，页面会立刻在消息区给出红色提示，并告诉你该双击哪个脚本。
- **模型服务（llama-server）没启动**：约 2 秒内显示
  「本地模型服务没在运行。双击 D:\AIstudy\run-qwen3.5-4b-vision.bat…」，
  loading 状态一定会结束，同时顶部状态按钮会自动重新探活。
- **学习记录失效**（数据库被重置、换了一台设备、本次学习已结束）：会明确提示原因，
  并自动清掉本地记住的那条记录，让你能直接开一段新的，而不是每次发问都失败。

两种情况下发送按钮都会恢复可用，可以直接重试。

## 常见环境问题

**`'python' 不是内部或外部命令`**
环境变量已经装好了，但**旧窗口不会自动刷新**——重开一个 `cmd` 窗口即可。
若重开仍不行，用 `.venv\Scripts\activate.bat` 激活虚拟环境后再试。

**`系统找不到指定的路径`**
通常是在 `backend\` 里又敲了一次 `cd backend`。`backend` 只在仓库根下一层：

```cmd
D:\AIstudy\project>cd backend
D:\AIstudy\project\backend>python -m app.main
```

**`No module named 'fastapi'` / `No module named 'pytest'`**
`.venv` 不完整。重跑 `setup-env.bat`，它会自动检测并重建虚拟环境。

**端口被占用**
后端改 `backend\.env` 里的 `APP_PORT`；前端换端口后，用
`http://127.0.0.1:<新端口>/?api=http://127.0.0.1:8000` 指定后端地址。

**控制台中文乱码**
四个脚本都已加 `chcp 65001`。若你手写脚本，记得也加上，或设 `PYTHONUTF8=1`。

**`/api/health` 能打开，但前端页面显示「后端异常：无法连接后端服务」**
这是**跨域请求被浏览器拦截**，不是后端故障（`http://127.0.0.1:8000/api/health`
能返回 JSON 就说明后端是好的）。常见于国产浏览器、带安全/广告拦截组件的浏览器，
或系统安全软件对 localhost 跨端口请求的限制。按下面顺序排查：

1. **改用同源地址打开**：<http://127.0.0.1:8000/>，而不是 5500 端口。
   同源没有跨域，这一条基本能直接解决。
2. 按 `F12` 打开控制台 / 网络面板，看那条失败请求的具体报错
   （`net::ERR_...` 或 CORS 相关提示），据此判断是浏览器策略还是连接问题。
3. 换一个干净的浏览器窗口（如 Edge / Chrome 无痕模式）对比，排除扩展干扰。
4. 确认没有把后端地址写错端口，页面上的「后端地址」一栏会显示实际请求的地址。

## 测试

双击 `run-tests.bat`；或手动：

```cmd
cd backend
..\.venv\Scripts\python.exe -m pytest -v
..\.venv\Scripts\python.exe -m pytest tests/test_chat_stream.py
```

当前共 **478 项**，全部不依赖真实模型、真实网络或真实 API Key：

| 文件 | 覆盖内容 |
| --- | --- |
| `test_health.py` | 健康检查 |
| `test_errors.py` | 统一错误结构 |
| `test_config.py` | 配置读取与校验、**版本号单一来源** |
| `test_frontend.py` | 前端同源托管、404 / 405 语义 |
| `test_frontend_assets.py` | 前端资源引用、会话控件、**JS 语法检查**（`node --check`）、**延迟创建记录** |
| `test_db_database.py` | 建表 / 迁移幂等 / 外键 / WAL / 初始化命令 / 路径解析 |
| `test_session_repository.py` | 数据访问层：**回合原子写入与整段回滚**、**空白内容拒写**、**空 Session 清理**、级联删除、重启后可读 |
| `test_session_api.py` | 创建 / 结束 / 读取记录，三种失败状态与科目校验、**启动清理空记录** |
| `test_classifier_taxonomy.py` | 词表不变量：枚举与规定逐字一致、中文名全覆盖、**提示词与词表不许手抄两份** |
| `test_classifier_rules.py` | **固定测试集 50 条**（逐条输出错误案例 + 符合率）、5 条验收样例、规则优先级与长关键词加权 |
| `test_classifier_model.py` | JSON 提取、**拒绝自造类别**、上游故障与取消、`needs_guidance` 不许被模型改写 |
| `test_classifier_service.py` | 规则命中不调模型、模型降级、**规则表炸了也不能整条链失效**、混合路径 50/50 |
| `test_classifier_api.py` | `POST /api/classify` 契约与校验、**聊天路由不得引用分类器**（源码级守卫） |
| `test_llm_local.py` | 本地客户端（一次性调用、错误映射、非思考过滤、空白回答判定、**可选覆盖项**） |
| `test_llm_stream.py` | 本地客户端（流式帧解析、真流式验证、跨帧思考过滤、断流判定） |
| `test_reasoning_filter.py` | 思考内容过滤（含**穷举所有切片长度**验证不泄漏） |
| `test_chat_api.py` | `POST /api/chat` |
| `test_chat_stream.py` | `POST /api/chat/stream`（事件顺序 / 取消 / 错误 / 思考过滤 / 入参校验） |
| `test_chat_persistence.py` | 落库行为：10 轮、重启后可读、取消与失败零写入、**空白回答零写入**、无重复消息 |

> 几个关键用例：
> `test_first_text_delta_arrives_long_before_the_upstream_finishes` 证明"增量是真流式
> 而不是攒完再吐"；`test_streaming_matches_batch_for_every_chunk_size` 穷举每一种切片长度，
> 证明 `<think>` 被切在相邻两段之间时也不会泄漏；
> `test_append_turn_rolls_back_completely_when_the_answer_cannot_be_stored`
> 用触发器故意让第二条消息写失败，证明不会留下半截记录；
> `test_chat_guard_rejects_a_blank_reply_that_slips_past_the_client`
> 证明即使调用方忘了判空，数据层也不会把空白存进库；
> `test_every_pattern_alone_hits_its_own_rule` 把词表里每个关键词单独跑一遍，
> 专抓"规则顺序写反"（真的抓到过：`你是谁` 被事实问答的 `谁` 抢走）；
> `test_chat_route_does_not_reference_the_classifier` 直接读源码断言聊天接口
> 没有引用分类器，守住 V0.5「分类不改变回答策略」。

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST` | `127.0.0.1` | 服务监听地址 |
| `APP_PORT` | `8000` | 服务监听端口 |
| `LOG_LEVEL` | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` |
| `DATABASE_PATH` | `data/app.db` | SQLite 文件（相对路径按 `backend/` 解析）；启动时自动建表 / 迁移 |
| `LOCAL_LLM_BASE_URL` | `http://127.0.0.1:8080/v1` | 本地 llama-server 的 OpenAI-compatible 地址 |
| `LOCAL_LLM_MODEL` | `Qwen3.5-4B-Q4_K_M` | 本地模型名，会随请求一起发给 llama-server |
| `LOCAL_LLM_TIMEOUT_SECONDS` | `120` | 单次调用超时（1~600 秒） |
| `LOCAL_LLM_MAX_TOKENS` | `1024` | 单次生成上限（1~8192） |
| `LOCAL_LLM_TEMPERATURE` | `0.7` | 采样温度（0~2） |
| `LOCAL_LLM_API_KEY` | 空 | 仅当 llama-server 用 `--api-key` 启动时需要，只存服务端 |
| `DEEPSEEK_API_KEY` | 空 | 预留，云端兜底密钥，仅存服务端（至今不调用云端） |
| `CORS_ALLOW_ORIGINS` | `*` | 允许的前端来源，逗号分隔（同源打开时用不到） |
| `SERVE_FRONTEND` | `true` | 是否把 `frontend/` 托管到根路径；设为 `false` 则只提供 API |
| `FRONTEND_DIR` | 空 | 前端目录；留空自动定位到仓库根下的 `frontend/` |

配置由 `backend/app/core/config.py` 统一读取，业务代码不得直接读 `os.environ`。

## 全局开发环境配置（已做好，供参考）

### pip 国内镜像

本机直连 pypi.org 只有 10~25 KB/s，安装依赖需要十几分钟。已把全局 pip 源指向清华镜像：

文件：`C:\Users\Administrator\AppData\Roaming\pip\pip.ini`

```ini
[global]
index-url = https://pypi.tuna.tsinghua.edu.cn/simple
extra-index-url = https://mirrors.aliyun.com/pypi/simple/
timeout = 60
disable-pip-version-check = true

[install]
upgrade-strategy = only-if-needed
```

改动后实测 `pip download six` 秒下完成。**想恢复官方源，删掉这个文件即可。**

### Git 全局默认值

```text
init.defaultBranch = main          新仓库默认分支名
core.quotepath     = false         中文文件名正常显示，不再转义成 \xxx
core.longpaths     = true          支持超过 260 字符的路径
core.autocrlf      = true          Windows 检出 CRLF、提交 LF
pull.rebase        = false         拉取时用 merge 而不是 rebase
```

> `user.name` / `user.email` 已由使用者在本地配置完成（不在仓库里，也不应写进仓库）。

## 错误响应结构

所有异常（含 404、405、422、500）都返回同一结构，便于前端统一处理：

```json
{
  "error": {
    "code": "not_found",
    "message": "资源不存在",
    "details": null,
    "request_id": "0f8d1c2b3a4e5f60"
  }
}
```

`request_id` 同时出现在响应头 `X-Request-ID` 中，可直接用于定位日志。

## 版本边界

V0.1 已实现：可启动、可测试的骨架，`GET /api/health`，统一错误结构，前端同源托管。

V0.2 已实现：可替换的 `LLMClient` 接口、`LocalLLMClient`、`POST /api/chat`，
全链路非思考模式。

V0.3 已实现：`POST /api/chat/stream`（SSE，事件固定 `meta` / `delta` / `done` / `error`）、
增量式的思考内容过滤（含标签跨帧被切开的情况）、手机优先的聊天界面
（消息区 / 输入框 / 发送 / 停止生成）、基础 Markdown 渲染。

V0.4 已实现：SQLite 数据层（`students` / `sessions` / `messages`，带迁移机制）、
`POST /api/sessions`、`POST /api/sessions/{id}/end`、`GET /api/sessions/{id}/messages`、
两个聊天接口支持可选 `session_id` 并原子落库、前端「开始学习 / 结束本次学习」与
重新打开页面后恢复记录、**空记录不落库**（空白内容拒写 + 0 条记录的 Session
前端不创建 / 不恢复，启动时全库清理）。应用版本号从本版起统一为 **0.4.0**
（唯一来源是 `backend/app/__init__.py` 的 `__version__`）。

V0.5 已实现：问题分类器（`QuestionClassifier` 接口、规则优先、模型严格结构化输出、
枚举校验、可追踪的安全兜底）、`POST /api/classify`（只读诊断）、50 条固定分类测试集。
应用版本号统一为 **0.5.0**（唯一来源是 `backend/app/__init__.py` 的 `__version__`）。
**分类结果在本版本不改变回答策略**，聊天链路未做任何改动。

**尚未实现**（禁止提前实现）：按分类结果决定回答方式（策略 / Hint Level / 教学状态）、
知识点统计、错题表、长期 Learning Profile、家长后台、图片输入、云端 fallback、Guard、
登录、Dashboard、角色皮肤、动画商城。

## 版本路线

```text
V0.1 骨架 → V0.2 → V0.3 → V0.4 → V0.5 ← 当前
→ V0.6.1 ~ V0.6.8 → V0.7 → V0.8 → V0.9 → V1.0
```

每次只实现一个版本，详见 `prompts/deepseek-v4.1-flash/`。
