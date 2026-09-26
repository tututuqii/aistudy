# AI 学习助手

面向小学五年级至高中阶段学生的学习工具与学习教练。当前版本 **V1.0.0（1.0.0）**：
能力在 V0.9 就齐了（学习问答 + 错题分析两个入口、教学引擎、模型路由、护栏、画像与家长后台），
这一版**不加新能力**，做的是"把它留在家里长期用"需要的那几件事——

```text
自动备份（SQLite 在线备份 + 完整性校验 + 保留期清理 + 命令行恢复）
家长权限（没有默认密码、scrypt 哈希、登录限速、令牌只活在会话里）
配置页面（学生姓名与年级 / 云模型开关 / 每日云端上限 / 默认回答长度 / 教学严格程度）
稳定性与验收（8 小时长跑脚本 + 10 条端到端场景 + 不变量自动测试）
```

学生侧的既有闭环保持原样：
在 V0.6.6 把教学能力接进生成流程之后，V0.6.7 打开了**第二个顶层入口「错题分析」**——
拍一张错题照片，识别 → 核对确认 → 错误定位 → 引导订正，一次闭环：

```text
进入错题分析 → 等待上传图片（AWAITING_IMAGE）
            → 上传一张照片，识别（EXTRACTING，本地多模态 Qwen3.5-4B）
            → 展示结构化结果：题干 / 学生步骤 / 批改痕迹 / 最早错步 / 错误类型 / 置信度
            → 学生核对（可逐字修正），多题时自己挑一道
            → 进入引导（GUIDING，复用 MISTAKE_ANALYSIS 策略与既有 Hint 状态机）
            → 已完成 / 已放弃
```

普通聊天那条链路（V0.6.6）一字未动，两个入口共用对话区与输入框：

```text
学生消息 → 读 Session 与教学状态 → 判断新题 / 追问 / 控制
        → 必要时分类问题、评估学生这一句
        → 教学引擎产出决策（策略 / 提示等级 / 答案权限）
        → Prompt 编译器翻译成人话
        → 本地模型生成回答（普通一次性 / SSE 流式）
        → 回答落库（消息元数据 + 教学状态，同一个事务）
```

于是行为真的变了：问一道解题题会**引导着讲**（L1 只给方向、不给答案）；
说「不知道」会把提示等级往上推一级；**刚开题就要答案会被挡住**（只增加帮助）；
每一条消息都带上这一轮的教学元数据（策略 / 提示等级 / 是否允许最终答案），
可以事后对着记录复盘"当时是怎么教的"。

三个设计要点：**教法只有一份**（`app/api/chat.py` 不引用教学包的任何类型，
只认识编排层的 `ChatOrchestrator` / `PreparedTurn`，有源码级测试守着）；
**决策与落库分开**（`prepare()` 不调生成模型，`save()` 才写库，
且消息与教学状态在同一个事务里，模型报错就两边都不写）；
**教学链路内部只调可替换的客户端**（分类 / 判定 / 评估共用同一个 `LLMClient`，
测试注入假实现即可，不需要真模型、真网络、真 Key）。

错题分析入口遵守同样的纪律：**阶段只有一张迁移表**（`app/mistake/states.py`，
逐格测试）；**引导阶段没有第二套状态机**（进入 `GUIDING` 后完全交给既有教学引擎，
策略由入口固定为 `MISTAKE_ANALYSIS`，不让分类器再猜一遍）；**答案权限不因为
识别出了正确答案而放宽**（第一次要答案照样拿不到 L6）；**图片走最小生命周期**
（校验靠文件头而非文件名，确认 / 放弃即删，TTL 兜底清理）；**视觉能力是可替换的
一条实现**（`VisionExtractor` 接口 + 本地多模态实现 + 显式的"不可用"占位，
V0.7 云端兜底来了只需再加一条实现）。

调试元数据默认不外发，`TEACHING_DEBUG=true` 时 `/api/chat` 响应与 SSE 的
`meta` 事件会多带一段 `teaching`，供人工验收核对。**仍不实现云端模型、Guard。**
错题图片在本版本已实现（见「错题分析（V0.6.7）」）。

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
│   │   ├── teaching/         教学引擎（V0.6.1 契约 + V0.6.2 选择器 + V0.6.3 教学状态 + V0.6.4 评估与状态机 + V0.6.5 Prompt 编译）
│   │   │   ├── taxonomy.py   唯一一份词表（9 策略 / L0～L6 / 4 状态 / 3 回合关系 / 7 学生回答状态）
│   │   │   ├── models.py     TeachingDecision + 唯一的校验构造入口
│   │   │   ├── selector.py   问题类型 → 策略的固定映射表 + StrategySelector（V0.6.2）
│   │   │   ├── state.py      TeachingState + 唯一的校验构造入口（V0.6.3）
│   │   │   ├── relation.py   回合关系识别：规则表 + 可替换的模型判定器（V0.6.3）
│   │   │   ├── evaluation.py 学生回答评估：规则表 + 可替换的模型评估器（V0.6.4）
│   │   │   ├── state_machine.py  Hint 状态机：固定升级链 + L4 步骤检查（V0.6.4）
│   │   │   ├── compiler.py   教学 Prompt 编译器：三层结构 + 策略/等级指令表（V0.6.5）
│   │   │   ├── service.py    教学状态读写、reset、回合判定（V0.6.3）
│   │   │   ├── base.py       TeachingEngine 接口（decide 抽象契约）
│   │   │   └── errors.py     结构化异常
│   │   ├── vision/           视觉（多模态）能力（V0.6.7）
│   │   │   ├── extractor.py  VisionExtractor 接口 + 本地多模态实现 + 「不可用」占位
│   │   │   ├── images.py     图片校验（文件头魔数）与最小生命周期存储
│   │   │   ├── models.py     识别结果契约 + 唯一的校验构造入口
│   │   │   └── errors.py     结构化异常（类型 / 空文件 / 过大 / 损坏 / 不可用）
│   │   ├── mistake/          错题分析工作流（V0.6.7，领域层，不认识 HTTP）
│   │   │   ├── states.py     7 个阶段 + **唯一一张迁移表**（纯函数校验）
│   │   │   ├── models.py     MistakeWorkflow 契约 + 唯一的校验构造入口
│   │   │   ├── service.py    开始 / 传图识别 / 确认修正 / 放弃 / 完成的工作流服务
│   │   │   └── errors.py     结构化异常（404 / 403 / 409 / 422）
│   │   ├── orchestration/    聊天业务编排（V0.6.6，**分类器与教学引擎唯一相遇的地方**）
│   │   │   ├── chat.py       ChatOrchestrator.prepare() / save()、PreparedTurn、TeachingDebug
│   │   │   └── __init__.py   对外只暴露 5 个名字，聊天路由不必认识教学类型
│   │   ├── llm/              模型调用层（可替换接口 + 本地实现）
│   │   │   ├── base.py       LLMClient 接口、LLMReply、LLMStreamDelta、LLMImage（V0.6.7）
│   │   │   ├── local.py      LocalLLMClient（llama-server / 非思考模式 / 流式 / 带图请求）
│   │   │   ├── reasoning.py  思考内容过滤（整段 + 增量，含跨帧标签）
│   │   │   ├── errors.py     结构化异常（未启动 / 超时 / 上游错误 …）
│   │   │   └── provider.py   按配置装配客户端（依赖注入点）
│   │   └── api/
│   │       ├── health.py     GET /api/health
│   │       ├── sessions.py   POST /api/sessions、…/end、GET …/messages
│   │       ├── chat.py       POST /api/chat、POST /api/chat/stream
│   │       ├── classify.py   POST /api/classify（V0.5，只读诊断）
│   │       ├── teaching.py   POST /api/sessions/{id}/teaching/reset（V0.6.3）
│   │       └── mistake.py    错题分析的 7 个端点（V0.6.7）
│   ├── tests/                自动测试（health / 错误 / 配置 / 前端 / 数据库 / 会话 / 模型 / 聊天 / 流式 / 过滤 / 分类 / 教学契约 / 状态 / 评估 / 状态机 / 编排 / **视觉 / 错题**）
│   │   └── data/             固定测试数据：分类 50 条（V0.5）、**错题图片人工测试集**（V0.6.7）
│   ├── data/                 SQLite 数据库文件与错题图片（自动创建，已在 .gitignore 中）
│   ├── requirements.txt
│   └── pytest.ini
├── frontend/                 静态页面，无构建步骤，可独立启动
│   ├── index.html            两个顶层入口：学习问答 / 错题分析（V0.6.7）
│   ├── styles.css
│   ├── markdown.js           最小 Markdown 渲染器（零依赖，含 XSS 防护）
│   └── app.js                聊天客户端（SSE 解析 + 停止生成 + 错题分析流程）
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
{ "status": "ok", "version": "0.6.7", "service": "ai-study-companion" }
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

V0.6.6 起，回答**怎么讲**由教学引擎决定（见下面「教学链路（V0.6.6）」一节）。
打开调试开关后响应会多出一段 `teaching`：

```cmd
set TEACHING_DEBUG=true
```

```json
{
  "reply": "先看向方程两边同时减 5 会得到什么……",
  "provider": "local",
  "model": "Qwen3.5-4B-Q4_K_M",
  "teaching": {
    "relation": "NEW_QUESTION", "question_type": "problem_solving",
    "classification_source": "rule", "strategy": "GUIDED_PROBLEM_SOLVING",
    "strategy_label": "引导解题", "hint_level": "L1_DIRECTION",
    "hint_level_label": "方向提示", "allow_final_answer": false,
    "reason_code": "question_type:problem_solving", "state_status": "ACTIVE",
    "is_new_question": true, "history_turns": 0, "history_dropped": 0
  }
}
```

默认（`TEACHING_DEBUG=false`）**不含** `teaching`，响应结构与 V0.5 逐一相同——
这些是给开发与人工验收看的内部抽象，学生界面不显示。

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

`TEACHING_DEBUG=true` 时，`meta` 事件会额外带一段 `teaching`（字段与上面
`/api/chat` 的完全相同），所以流式也能对着验收单核对这一轮是怎么教的：

```text
event: meta
data: {"provider":"local","model":"Qwen3.5-4B-Q4_K_M","request_id":"…","teaching":{"relation":"NEW_QUESTION","strategy":"GUIDED_PROBLEM_SOLVING",…}}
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

### 五张表

| 表 | 存什么 |
| --- | --- |
| `students` | 设备本地匿名标识（不是账号，没有密码、没有登录界面） |
| `sessions` | 一段学习：科目、状态（`active` / `finished`）、开始与结束时间 |
| `messages` | 聊天消息：角色（`user` / `assistant`）、正文、provider、时间、**教学元数据**（V0.6.6） |
| `teaching_states` | 教学状态流水（V0.6.3）：状态、策略、锚点消息、提示等级、两个计数器…… |
| `mistake_workflows` | 一次错题分析（V0.6.7，schema v4）：阶段、图片元信息、识别结果 JSON、选题、确认与否 |

> `messages` 表**没有任何承载思考内容的列**：`reasoning_content` 与 `<think>` 块
> 在模型客户端就被丢弃，既不会展示，也不会落库、进日志。

> `messages` 的四个教学元数据列（`question_type` / `teaching_strategy` /
> `hint_level` / `allow_final_answer`，V0.6.6 由 schema v3 加上）是**回合级**的：
> 一个回合的两行写同一份，所以从任一行都能看出"这一轮是怎么教的"。
> 它们**可空**——V0.6.6 之前落的老记录读出来是"没有元数据"，而不是被塞一个默认值。
> 只有 `allow_final_answer` 在读取时会转成布尔（库里存 0/1）。

> `teaching_states` 是**流水**：每次状态迁移插一行，当前状态 = 最新的一行。
> "一名 Session 最多一个活动状态"由部分唯一索引 `WHERE status = 'ACTIVE'` 在
> 数据库层保证。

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
| 模型完整答完（含流式收到 `done`） | ✅ 写两条 + 推进教学状态 |
| 模型服务没起来 / 超时 / 上游报错 | ❌ 零写入（消息与教学状态都不动） |
| 模型答了空内容，或只回了空白 / 换行 | ❌ 零写入 |
| 提问是空白（`strip` 后为空） | ❌ 零写入（422，连模型都不调） |
| 学生点了「停止生成」或关掉页面 | ❌ 零写入 |
| 写库本身失败 | ❌ 事务整段回滚，并明确报错 |

所以「停止」或「失败」之后重试**不会产生重复消息**，也不会留下「只有提问没有回答」
的半截历史。流式响应里 `done` 事件的语义就是**这一回合已经落盘**。

V0.6.6 起，「这一回合的消息」与「推进后的教学状态」在**同一个事务**里写
（`Repository.append_turn_with_state()`），所以也不会出现「消息存了、教学状态没跟上」
这种半更新——下一轮不会误以为这道题还没开始。只有**写教学状态那一步**的约束冲突
才报 `teaching_state_conflict`；消息写入自身失败仍报 `storage_error`，
两者不混为一谈。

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

> **分类不直接决定回答内容，但决定"怎么教"。** V0.5 里分类结果只是标注；
> V0.6.6 起它接进了聊天链路：问题类型经 V0.6.2 的选择器映射成教学策略
> （例如 `problem_solving` → 引导式解题 + 不给最终答案），再由 V0.6.5 的
> 编译器翻成人话写进 Prompt。**映射仍然只有一份、是确定性的**，
> 没有"让模型决定用什么策略"这种事。接线的唯一通道是 `app/orchestration/`
> ——`app/api/chat.py` 仍然不引用分类器（有源码级测试守着）。
> 云端模型与错题图片仍不在本版本。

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

**唯一一处带否定条件的规则**（V0.6.8 §8.2-2 要求，验收缺陷 D-05 的修复）：
「什么是质数」与「周长公式是什么」表面同形，前者要一段讲解（`concept` → EXPLAIN），
后者要一个确定的值（`fact` → DIRECT）。子串顺序表达不出"除非"，所以
`app/classifier/rules.py` 里由 `CONCEPT_DEFINITION_FORMS`（概念句式）减去
`FACT_VALUE_CUES`（值查询信号）、再排除含外文词的问句与没有真实术语的输入，
判出"这是在请人讲解概念"。它**只**改写 `fact` 与"问含义"类的 `translation`
（「是什么意思」），解题 / 错题 / 练习 / 作文这些意图规则一律优先。
模型路径的提示词与这张表说的是同一套话，两条路径不会给出两种分类语义。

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

## 教学引擎（V0.6.1 契约 + V0.6.2 选择器 + V0.6.3 教学状态 + V0.6.4 评估与状态机 + V0.6.5 Prompt 编译 + V0.6.6 接入）

V0.6.1 把「怎么教」定义成**严格、可验证的数据契约**；V0.6.2 在这份契约上加了
第一个实现：按问题类型**确定性**地选策略；V0.6.3 又加了"记住教到哪了"——
教学状态、回合关系识别，以及一个显式的 reset 接口；V0.6.4 再加"学生答得怎么样"
——学生回答评估与 Hint 状态机（纯逻辑，穷举测试）；V0.6.5 把决策**翻译成人话**
——Prompt 编译器（纯字符串装配，不调模型）；V0.6.6 把这一整套**接进聊天**。

> **V0.6.6 起真实聊天行为已经变了**，教法由上面这条链路决定。
> 但边界仍然清楚：`app/api/chat.py` 不引用教学包的**任何类型**
> （有源码级测试守着），它只认识编排层的 `ChatOrchestrator` / `PreparedTurn`；
> 「分类器 + 教学引擎」这一对**只能在 `app/orchestration/` 里相遇**
> （另一条守卫逐文件扫 import，别处同时引用两者就红）。
> V0.6.3 只为教学状态开了 `app/api/teaching.py` 一个文件、一条 `reset` 路径，
> V0.6.6 接入时**一条新路由都没有多**。V0.6.7 的错题分析是第二个入口，
> 它同样只经由编排层使用教学引擎（策略由入口固定，分类器不参与）。
> 云端模型**不在本版本**。

### 五个固定枚举

| 枚举 | 取值 |
| --- | --- |
| `TeachingStrategy` | `DIRECT` `EXPLAIN` `GUIDED_PROBLEM_SOLVING` `WRITING_COACH` `WRITING_REVIEW` `MISTAKE_ANALYSIS` `REVIEW` `PRACTICE` `GENERAL` |
| `HintLevel` | `L0_CLARIFY` `L1_DIRECTION` `L2_KNOWLEDGE` `L3_FIRST_STEP` `L4_CHECK_STEP` `L5_DETAILED_GUIDANCE` `L6_FULL_SOLUTION`（数值 0～6） |
| `TeachingStateStatus` | `IDLE` `ACTIVE` `SOLVED` `ABANDONED`（V0.6.3） |
| `TurnRelation` | `FOLLOW_UP` `NEW_QUESTION` `CONTROL`（V0.6.3） |
| `StudentResponseStatus` | `CORRECT` `PARTIAL` `INCORRECT` `STUCK` `REQUEST_ANSWER` `OFF_TOPIC` `UNKNOWN`（V0.6.4） |

它们都是 Python `Enum`：`TeachingStrategy["BOGUS"]` / `HintLevel(7)` /
`TeachingStateStatus["BOGUS"]` / `StudentResponseStatus["BOGUS"]` 直接失败，
**枚举外取值不可能构造出来**，不需要调用方自觉。数值入口只有
`HintLevel.from_level(n)`（越界、非整数、布尔一律拒绝）。

### `TeachingDecision`

```json
{
  "strategy": "GUIDED_PROBLEM_SOLVING",
  "hint_level": "L1_DIRECTION",
  "allow_final_answer": false,
  "reason_code": "guided_initial"
}
```

- `hint_level` **可以为空**（`null`）：`DIRECT` / `EXPLAIN` 这类"直接给出所需内容"
  的策略不携带提示等级；
- 非空时必须与 `strategy` **合法匹配**，非法组合直接拒绝，**不会**被"自动纠正"；
- `allow_final_answer` 必须是**真正的布尔**：`"true"` / `1` / `None` 都不接受；
- `reason_code` 必须是非空、无空白、≤64 字符的字符串；
- 所有构造都必须经过 `build_decision()`——它是唯一的校验入口。

序列化输出的键与取值是**稳定**的：两个枚举输出**成员名**（不输出中文名、不输出
等级数字），所以 `build_decision(**decision.to_dict())` 能直接回环。

### 合法性表（本版本唯一的"规则"）

`backend/app/teaching/taxonomy.py` 的 `ALLOWED_HINT_LEVELS` 回答的是
"这个策略允许携带哪些提示等级"，**不**回答"这道题该用哪个策略"：

| 策略 | 允许的 `hint_level` |
| --- | --- |
| `DIRECT` / `EXPLAIN` | 只能为空（它们就是"直接给内容"） |
| 其余 7 个策略 | 开放 L0～L6 |

其余策略**故意不收紧**：它们的提示语义要由 V0.6.4 的状态机与 V0.6.5 的编译器
定义，V0.6.1 提前收紧就是在没有依据的情况下做策略决定，而且猜错会挡住后续版本。

### 接口

```python
class TeachingEngine(ABC):
    async def decide(self, question: str, *, question_type: str | None = None) -> TeachingDecision: ...
```

契约要点：输出必须是 `build_decision()` 构造的 `TeachingDecision`；它是**纯决策**
（不生成给学生的语言）；不读写 Session / 教学状态；`CancelledError` 原样上抛。
V0.6.1 里 `TeachingEngine` 还是抽象类（直接实例化会报 `TypeError`），
V0.6.2 给出了第一个实现 `StrategySelector`。

`decide` 定义成 `async`：同步签名等 V0.6.3 要读教学状态时就得改成 `async`，
那是破坏性变更；反过来把同步逻辑放进 `async` 函数没有任何代价。
给 `decide` 增加**可选**关键字参数是向后兼容的，后续版本可以直接扩展输入。

### 确定性策略选择器（V0.6.2）

`backend/app/teaching/selector.py`。一张固定映射表 + 每策略一份初始默认决策，
**没有模型参与**（"让模型决定固定映射"是明确禁止的）。

| 问题类型 | 策略 | 初始 `hint_level` | `allow_final_answer` |
| --- | --- | --- | --- |
| `fact` / `translation` | `DIRECT` | `null` | ✅ 允许 |
| `concept` | `EXPLAIN` | `null` | ✅ 允许 |
| `problem_solving` / `homework` | `GUIDED_PROBLEM_SOLVING` | `L1_DIRECTION` | ❌ 禁止 |
| `mistake_analysis` | `MISTAKE_ANALYSIS` | `L1_DIRECTION` | ❌ 禁止 |
| `writing_review` | `WRITING_REVIEW` | `L1_DIRECTION` | ❌ 禁止 |
| `writing` | `WRITING_COACH` | `null` | ✅ 允许 |
| `review` | `REVIEW` | `null` | ✅ 允许 |
| `practice` | `PRACTICE` | `null` | ✅ 允许 |
| `chat` / `other` | `GENERAL` | `null` | ✅ 允许 |

前三条（`DIRECT` / `EXPLAIN` 允许直接给内容、`GUIDED_PROBLEM_SOLVING` 是 L1 且不给
最终答案）是**规定写死的**。其余 6 个策略没有逐条规定，本版本沿用项目里**已有的
"需要引导"语义**（V0.5 的 `GUIDANCE_TYPES`）来补：需要引导 → 初始 L1 且不给答案；
不需要引导 → 不带提示等级、允许直接给内容。两个子系统的对齐由测试守着
（`test_defaults_follow_the_projects_guidance_semantics`），将来改任一边都会先红。

边界行为：

- `question_type=None`（尚未分类）→ `GENERAL`，原因码 `unclassified_question`，
  与真的被判成 `other` 区分开；
- 不认识的名字、空串、非字符串、布尔 → 抛 `UnknownQuestionTypeError`
  （结构化异常，`code=unknown_question_type`）。**不会静默落回某个策略**——
  映射表已覆盖全部合法类别，"查不到"意味着上游坏了。
- `question` 原文**不参与判断**：读原文是 V0.6.3（追问识别）的事；
- 纯函数：同一 `question_type` 反复调用结果完全一致。

本模块**不 import 分类器**（`app/teaching/base.py` 定的调子：两个子系统只靠数据契约
耦合），取自带的映射表；两边是否对得上由测试断言，而不是靠跨包 import。

### 教学状态（V0.6.3）

`backend/app/teaching/state.py` 定义契约，`service.py` 是领域层，
数据落在 SQLite 的 `teaching_states` 表（schema v2 建表，v3 未改动它的结构）。

```json
{
  "session_id": "ses-1f0c8b…",
  "status": "ACTIVE",
  "strategy": "GUIDED_PROBLEM_SOLVING",
  "anchor_message_id": 42,
  "hint_level": "L1_DIRECTION",
  "failed_attempts": 0,
  "stuck_count": 0,
  "last_evaluation": null,
  "updated_at": "2026-09-23T12:00:00.000+00:00"
}
```

- `status` 必须是四个固定取值之一；**`ACTIVE` 时 `strategy` 不能为空**——
  "正在教但不知道该用什么策略"不是一种状态，是上游出了问题；
- `hint_level` 与 `strategy` 必须合法匹配（沿用在 V0.6.1 定下的那张表）；
- 两个计数器必须是非负整数（`True` 不算）；`anchor_message_id` 是正整数或 `null`；
- `last_evaluation` 只校验形态，**不在这里钉死取值**——它的取值域由 V0.6.4 的
  `StudentResponseStatus` 定义，而"写进去的是什么"由 V0.6.4 的状态机保证；
- 所有构造都必须经过 `build_state()`，序列化恰好 9 个键、枚举输出成员名、
  可 `build_state(**state.to_dict())` 回环。

**表是状态流水，不是"一行一个 Session"**：每次状态迁移插一行，当前状态 = 最新的一行。
于是 `ACTIVE → ABANDONED → IDLE` 在库里是真实可查的两行，而不是被覆盖掉的字段。
"一名 Session 同时最多一个活动教学状态"由**部分唯一索引**在数据库层保证：

```sql
CREATE UNIQUE INDEX idx_teaching_states_active
    ON teaching_states (session_id) WHERE status = 'ACTIVE'
```

写入统一走 `Repository.push_teaching_state()`，它在 `BEGIN IMMEDIATE` 事务里
**先终结旧的 ACTIVE（标成 ABANDONED）再插新行**，所以并发推进会被写锁排成队，
绕过仓库直接写会被唯一索引挡下。

除了建表，V0.6.3 还做了三件事：

| 操作 | 说明 |
| --- | --- |
| `TeachingStateService.load()` | 读当前状态；从未推进过状态时返回 `None`（"没教过"≠"教完回到空闲"） |
| `TeachingStateService.begin_question()` | 开新题：把策略的初始 `hint_level` 落库、关联 `anchor_message_id`、放弃上一题 |
| `TeachingStateService.reset()` | `ACTIVE → ABANDONED → IDLE`，幂等；已是空闲时原样返回 |

### 回合关系识别（V0.6.3）

`backend/app/teaching/relation.py`。判定顺序就是 V0.6.3 要求的
"优先用规则、规则不能判断时才允许调用可 Mock 的本地分类器"：

```text
当前没有活动教学状态  →  NEW_QUESTION（没有"上一题"就谈不上追问，也不该动用模型）
有活动状态 → 规则命中  →  直接返回（零延迟、可复现）
         → 规则未命中  →  可替换的本地模型（严格 JSON + 枚举校验）
         → 模型也判不出 →  FOLLOW_UP（保守兜底）
```

- 规则的典型说法：追问 `不知道 / 还是不会 / 没懂 / 然后呢 / 卡住了 / 再讲一遍`；
  控制意图 `直接告诉我 / 给我答案 / 别提示 / 换一题 / 结束 / 算了`。
  **控制意图排在追问前面**——「这道题我不会，换一道」同时命中两边，学生的意图是换题；
- 规则**不收**过宽的词（`为什么` / `怎么` / `再` 横跨新题与追问两边），也不收单字；
- 兜底为什么是 `FOLLOW_UP`：两种误判的代价不对等。把追问误判成新题会丢掉学生正在
  求助的那道题；把新题误判成追问，最差只是带着旧题的教学指令回答，而 V0.6.5 的
  Compiler 只注入"当前题必要历史"，串味很轻。

### 教学状态接口（V0.6.3）

```http
POST /api/sessions/{session_id}/teaching/reset
```

显式放弃当前这道题：`ACTIVE → ABANDONED → IDLE`。已经是空闲时原样返回（幂等）；
从未有过教学状态的 Session 会得到一行 `IDLE`（"重置过"本身是一次有意义的动作）。
返回体 = 契约的 9 个字段 + 4 个展示用中文名 / 等级号。

归属与状态规则复用 Session 接口那一套：不存在 → 404 `session_not_found`、
属于别的学生 → 403 `session_forbidden`、已结束 → 409 `session_finished`。

**它不影响对话行为**：只动教学状态，不碰消息、不碰生成链路。

### 学生回答评估（V0.6.4）

`backend/app/teaching/evaluation.py`。判定顺序与 V0.6.3 的回合关系识别同构：

```text
规则命中     → 直接返回（确定性、零延迟、不占模型）
规则未命中   → 可替换的本地模型评估（严格 JSON + 强制枚举）
模型也判不出 → 返回 None，由调用方兜底
```

两条规则**直接判定**（spec 要求）：

| 说法 | 结果 |
| --- | --- |
| "不知道 / 不会 / 没懂 / 想不到" | `STUCK` |
| "告诉我答案 / 直接给答案" | `REQUEST_ANSWER` |

`REQUEST_ANSWER` 的规则排在 `STUCK` 前面：「这道题我不会，直接告诉我答案」
两边的词都命中，而学生的意图是要答案。

"步骤对不对"（`CORRECT` / `PARTIAL` / `INCORRECT` / `OFF_TOPIC`）不是关键词能判的，
规则表**刻意不收**这类词——判不出交给模型，而不是猜。模型路径的三层保障与分类器
同构（约束解码、只认 JSON 对象、枚举校验），任何失败都降级成 `None`，
**绝不抛给学生**；唯一的例外是空回答（422）与取消（原样上抛）。

### Hint 状态机（V0.6.4）

`backend/app/teaching/state_machine.py`。**纯函数**：输入当前状态与评估结果，
输出下一决策 + 下一状态，不读写数据库、不构建 Prompt。升级链固定为：

```text
新题       → L1
L1 + STUCK → L2
L2 + STUCK → L3
L3 + STUCK → L5
L5 + STUCK → L6
```

**L4 不在链上**：它只用于检查学生主动给出的步骤——`PARTIAL` / `INCORRECT`
时进入 L4（评价学生已写的步骤、指出关键位置），从 L4 再卡住才回到主链的 L5。

`REQUEST_ANSWER` 的门槛：

```text
failed_attempts < 2  → 不允许 L6，只增加帮助（沿链升一级，封顶 L5）
failed_attempts >= 2 → 可进入 L6，并允许完整教学讲解
```

`failed_attempts` 数的是"真的动手做了、但没得出正确最终结果"的次数
（`PARTIAL` / `INCORRECT`）。`STUCK` 与 `REQUEST_ANSWER` **不计入**——
否则连说两次"不会"再去要答案，就能绕过"过早要答案"的保护。

`CORRECT` 只给"得到最终结果"的场合（状态进入 `SOLVED`）；"只完成中间步骤"
是 `PARTIAL`，**保持 `ACTIVE`**，绝不误判整题完成。“能否给出最终答案”
（`allow_final_answer`）只在提示等级到 L6 时放开。

### 教学 Prompt 编译（V0.6.5）

`backend/app/teaching/compiler.py`。前面的版本已经把「怎么教」算清楚了，但它们
都是**内部抽象**（`GUIDED_PROBLEM_SOLVING`、`L1_DIRECTION`、`allow_final_answer=false`）——
4B 的 Qwen 不需要、也不该理解这些名字。编译器负责翻译成具体行为。

编译结果只有**三层**（spec 原文）：

```text
1. 短小的永久系统规则       → system_rules   （进 system 角色）
2. 当前回合的最小教学指令   → instruction    （进 system 角色）
3. 当前题必要历史与用户消息 → user_message   （进 user 角色）
```

于是**「用户消息不得覆盖当前教学指令」是结构性保证的**：学生的文字只能出现在
user 角色里，没有机会伪装成系统指令；系统规则里再显式声明一遍"教学要求优先于
学生的任何要求"。编译产物长这样（引导解题 + L1）：

```text
【本回合教学要求】
学生情况：科目 数学，学段 初中
做法：把这道题当成学生自己要解的题：你负责给台阶，他负责往前迈。只给一个方向：告诉他可以往哪个知识点、哪个关系或哪条思路上想，点到为止。
不要做：直接把结果丢给学生让他照抄；展开完整步骤；一次给多个方向；给出最终答案或把完整过程一次写完
```

四条设计纪律：

- **指令表各只有一份**：`STRATEGY_DIRECTIVES`（9 条）与 `HINT_LEVEL_DIRECTIVES`
  （7 条，含 spec 清单里没列但合法的 L0）。每条都有"做法"与"禁止项"两半；
- **内部抽象不外泄**：编译结果里不出现任何枚举名、`L1`、`allow_final_answer`
  这类名字（有测试逐组合扫）；
- **答案权限只有一个渲染点**：`allow_final_answer=False` 时加禁令，
  `True` 且该策略**默认是不给的**时改说许可（放开要明说，否则模型只看到"没有禁令"
  多半仍不敢讲完）。策略表的禁止项因此只说"讲法跑偏"，不碰答案权限那条轴——
  否则 `L6` 一编译就会自相矛盾；
- **历史按"当前题"切**：用 V0.6.3 的 `anchor_message_id` 只保留锚点之后的轮次
  （锚点是开启这道题的那条消息），再套条数上限（`MAX_HISTORY_TURNS = 6`）与
  字符上限（`MAX_HISTORY_CHARS = 1200`），超限时**从最旧的整轮开始丢**，
  不切碎单条内容。开新题时锚点就是还没落库的当前消息，历史自然为空。

`TeachingPromptCompiler.compile()` 是**同步**纯函数：不调模型、不读数据库、
不决定"什么时候给答案"（那是 V0.6.4 状态机的事，编译器只把它渲染出来）。
科目与学段以**已经翻好的展示文本**传入（`subject_label="数学"`）——教学包不允许
import 分类器的词表，把 `"math"` 这种码塞给 4B 模型等于把翻译工作推给模型；
只有 `DIRECT`（既定事实与译法）不注入学生情况。

### 教学链路接入聊天（V0.6.6）

`backend/app/orchestration/chat.py`。这是**唯一**同时认识分类器与教学引擎的地方，
普通与流式聊天共用它，所以"怎么教"不可能出现两套实现。

```text
收到学生消息
→ 读 Session 与 TeachingState                （没带 session_id 就全按"新题"走）
→ 判断 NEW_QUESTION / FOLLOW_UP / CONTROL
→ 必要时运行 QuestionClassifier               （只有开新题才分类）
→ 必要时评估学生这一句                        （只有"接着这道题"才评估）
→ TeachingStateMachine 推进提示等级
→ TeachingDecision → Prompt 编译器 → 本回合的 system / user
→ 本地模型生成（普通一次性 / SSE 流式）
→ 回答落库：消息元数据 + 教学状态，同一个事务
```

分成两段，中间夹着"调模型生成回答"这一步（那是路由层的事，因为两种调用方式不同）：

| 方法 | 做什么 | 不做什么 |
| --- | --- | --- |
| `prepare(message, session=…)` | 走完到**编译出 Prompt** 为止；纯计算 + 少量读库 | **不调生成模型** |
| `save(prepared, answer=…)` | 消息元数据与教学状态**同一个事务**落库 | 没带 session 时直接返回 |

四个容易走偏的地方，都有测试钉着：

1. **只有"接着这道题讲"才走状态机。** `FOLLOW_UP`（「不知道」）与 `CONTROL`
   （「直接告诉我答案」）都表示"还在当前这道题上"，此时沿用当前策略、
   由状态机推进提示等级，**不重新分类**；其余一律当开新题：分类 → 选择器 → 新决策。
2. **新题不带旧题历史，追问才带。** 开新题时传给编译器的是**空历史**——
   上一道题的对话不该混进这一道题的教学指令里；追问时传入完整历史 + 当前题锚点，
   由 V0.6.5 的编译器切出"本题历史"，并把**题面**作为历史被截断时的兜底。
3. **任何一环降级都不许把问答带崩。** 分类器失败 → 安全兜底（`general` / `other`
   → `GENERAL`）；回合判定与回答评估失败 → `None`，状态机按"什么都没判出来"处理
   （提示等级原地不动）。唯一照常上抛的是 `asyncio.CancelledError`。
4. **消息元数据是回合级的。** 一个回合的两行写同一份
   （`question_type` / `teaching_strategy` / `hint_level` / `allow_final_answer`），
   所以从任一行都能复盘"这一轮是怎么教的"，`GET …/messages` 也把它回给前端。

`prepare()` 的结果是一个 `PreparedTurn`：`system_prompt`（永久系统规则 + 本回合
教学指令）、`user_message`（本题历史 + 学生这一条），加上这一轮的决策回声
（策略 / 提示等级 / 答案权限 / 原因码 与中文名），供日志与调试元数据使用。

## 错题分析（V0.6.7）

第二个顶层入口。学生在手机上拍一张错题照片，系统识别出题干与学生写的步骤，
**经学生核对后**进入引导订正。整条链路是：

```text
POST /api/mistake/workflows                  开始一次分析 → AWAITING_IMAGE
POST /api/mistake/workflows/{id}/image       上传图片并识别 → EXTRACTING → AWAITING_CONFIRMATION
POST /api/mistake/workflows/{id}/confirm     确认（可修正）并选题 → GUIDING
POST /api/mistake/workflows/{id}/turns       引导问答（一轮）
POST /api/mistake/workflows/{id}/abandon     放弃（幂等）→ ABANDONED
POST /api/mistake/workflows/{id}/solve       标记完成 → SOLVED
GET  /api/mistake/workflows/{id}             读当前状态（刷新页面后恢复界面）
```

### 七个阶段与一张迁移表

`app/mistake/states.py` 把阶段与"哪一步能到哪一步"写成**显式数据**
（`AWAITING_IMAGE → EXTRACTING → AWAITING_CONFIRMATION → GUIDING → SOLVED/ABANDONED`，
外加 `ANALYZING` 保留枚举但不落库），`advance_stage()` 是纯函数，非法迁移抛 500。
两张刻意保留的**回退**有测试逐格钉住：

- `EXTRACTING → AWAITING_IMAGE`：识别失败（模型不可用 / 结果非法 / 图里没题）必须退回
  "等你重新传一张"，否则界面会永远停在"正在识别"；
- `AWAITING_CONFIRMATION → EXTRACTING`：学生觉得识别得不对，可以直接换一张重来，
  不必先放弃这次分析。

`ANALYZING` 为什么不落库：本版本的"错误定位"（最早错步、错误类型）已经在识别阶段
一并产出，确认只是一次纯数据库写入，不存在"卡在分析中"的窗口——保留枚举是为了
前端在确认请求进行中显示"正在分析…"，不作为可持久状态。

### 图片：按内容校验 + 最小生命周期

- **校验靠文件头，不靠文件名**。学生改个扩展名骗不过它：PNG 要有合法 IHDR 且以
  IEND 收尾、JPEG 要以 EOI 收尾、WebP 的 RIFF 长度必须对得上；声明的 MIME 只用来
  **交叉核对**（不一致就拒）。全部用标准库完成，没有引入图像处理依赖。
- 非法输入一律 422 且带具体原因：`empty_image` / `image_too_large` /
  `image_type_not_allowed` / `corrupted_image`。**校验失败时状态一个字段都不动**——
  一次误操作不会把已经识别好的结果冲掉。
- **文件名由服务端生成**（工作流 id 清洗 + 随机串 + 规范扩展名），学生给的文件名
  一个字节都不进路径；读取 / 删除前再做一次"仍在存储根目录内"校验，双重保险。
- **生命周期**：图片只在"识别 → 等待确认"这段窗口内有价值。确认进入引导（纯文本
  对话）、放弃、标记完成时**立即删除**并把工作流上的图片信息清掉；没走到确认就
  离开的残留由启动时的 `purge_expired()` 按 TTL（默认 2 小时）兜底清理。

### 识别：多模态 + 非思考 + 受校验的结构化结果

走 `LLMClient` 这一个既有接口（`LocalLLMClient` 在带图时把 user 消息变成
「文字 + 图片」数组，data URI 内嵌，不依赖任何外部可访问的 URL；不带图时请求体
一个字节都不变）。请求同时带 `response_format=json_object` 与非思考双保险。
识别指令明确"**只如实转写，不要补全、不要推理、不要替学生改正**"——纠错是引导
阶段的事，识别阶段只要诚实的转写。

模型输出当成不可信输入，全部过 `app/vision/models.py` 的构造校验：
`confidence` 拒绝布尔（`true` 会被 `isinstance(True, int)` 放行成满分置信度，让
"低置信度提示"永远不出现）、数组元素剥空白并截断、**空结果合法**（"图里没题"是
诚实的观察，返回 200 + 明确提示，不是 500）。低于阈值（默认 0.6）的题会在结果里
标出 `low_confidence_indexes`，前端据此提示"识别把握不大，请核对"。

**部署前提**：llama-server 必须用与主模型**匹配的** `--mmproj` 启动（本机的
`run-qwen3.5-4b-vision.bat` 已经绑好 `mmproj-F16.gguf`），否则图片会被静默忽略。

### 确认与引导：入口固定的策略

- **多题必须学生自己挑**（`selected_index` 必填），系统不替学生选题，
  更不会把整页题连着讲；
- 学生可以**逐字修正**题干与"最早出错的那一步"（其余字段只读展示——
  允许改步骤答案会让人以为"改了就等于做对了"）；修正走整体替换，
  来源记为 `manual_correction`；
- 引导问答走 `POST …/turns`（非流式）：**题目类型由入口给定**
  （`prepare(question_type="mistake_analysis")`，不跑分类器）——否则分类器猜成
  `problem_solving` 会把 `MISTAKE_ANALYSIS` 的教学策略冲掉；
- **题面由识别结果承担**：引导阶段学生说"我不会"，那句话不是题目。入口把选中的
  题干、学生已写的步骤、批改痕迹、疑似错误步骤一起作为题面传给编排层
  （`prepare(problem_context=…)`），每一轮都带上——否则模型根本不知道要讲哪道题，
  更谈不上"先指出最早错在哪一步"；
- **答案权限不放宽**：识别出了正确答案、老师批改过，都改变不了
  `CONTROL → 状态机 → failed_attempts` 那道门——第一次要答案拿不到 L6。

### 明确不做（V0.6.7 边界）

批量图片、自动框选或坐标标注、图片编辑、整页题目自动连续讲解、长期错题本、
独立 OCR 服务、拍照后直接公布答案。

### 人工图片测试集

`backend/tests/data/mistake_images/`（5 张）+ `mistake_images.json`（逐张的
预期识别结果），覆盖 spec 点名的五类：**印刷题、清晰手写步骤、多题页面、
模糊图片、错误批改痕迹**。自动测试只校验数据集自洽（五类齐全、图片真的是合法
PNG、预期结果能通过识别结果契约构造），**不调模型**；拿真实模型对着它验收
属 V0.6.8 的回归内容。


## 前端启动（两种方式，任选一种）

### 方式一：同源打开（推荐，不需要跨域）

后端已经把 `frontend/` 挂在根路径上，所以**启动后端就够了**：

```text
http://127.0.0.1:8000/
```

页面就是聊天界面：顶部标题栏右侧有一个**后端状态按钮**（点击即重新探活），
下面一条**顶层入口栏**（「学习问答 / 错题分析」两个页签，V0.6.7），
再下面是**学习记录条**（开始 / 结束学习与当前状态），中间是消息区，
底部是输入框与发送/停止按钮，页脚显示实际使用的后端地址
（同源打开时是 `http://127.0.0.1:8000（同源）`）。
**V1.0 起页脚不再有通往家长后台的链接**（V0.9 那里有一个安静链接）：
后台数据本来就要家长令牌才读得到，但入口挂在学生屏幕上本身就是个提示，所以撤掉；
家长从地址栏输入 `/dashboard` 打开。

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
- **「换一题」按钮**（正在学习时才出现）：放弃当前这道题、重新开始一道。
  它调 `POST …/teaching/reset` 把教学状态置回空闲，并在对话里留一条灰字说明；
  **不会清屏**，前面的记录仍在，只是下一句会被当成新题来教。
- **模型现在能看到"这道题"的上下文了**：继续同一道题时，Prompt 里会带上
  本题已进行的对话与题面；但**开新题时不带旧题内容**——上一道题的对话不会
  串进这一道题的教学指令里。整段 Session 也**不会**无限地塞给模型，
  有两个上限（最多 6 轮 / 1200 字符），超了从最旧的整轮丢。

### 错题分析入口（V0.6.7）

- 顶部点「错题分析」进入。**等待上传由后端阶段驱动**，不是模型用文字演的：
  面板会随 `AWAITING_IMAGE / EXTRACTING / AWAITING_CONFIRMATION / GUIDING`
  显示不同的标题、提示与可用按钮。
- 还没开始学习时，会先弹出科目选择——错题分析同样挂在一段学习记录上
  （消息与教学状态都在它下面），选完科目再传图。
- 选图后先做本地预检（类型 / 大小），不合法立即提示、不发请求；合法才上传识别，
  期间面板显示「正在识别这张图…本地 CPU 上大概要一分钟左右」，按钮全部禁用。
- 识别完成进入**核对**：题干与"最早出错的那一步"可直接改文字，步骤、答案、
  批改痕迹只读展示；置信度低的题会标「识别把握不大，请核对」。
  一张图里有多道题时**必须挑一道**，确认后只讲这一道。
- 点「确认，开始讲这道题」进入引导，之后直接在下面的输入框里对话即可；
  点「换一张图」会复用同一次分析重新识别（不必先放弃再来一次）；
  点「放弃」结束这次分析。
- 引导阶段同样受教学规则约束：第一次说「直接告诉我答案」**不会**拿到完整答案。
- 上传的原图在确认进入引导（或放弃）后就从服务端删除——引导是纯文本对话，
  不需要原图。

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

当前共 **2484 项**（其中 12 项为标记了 `real_model` 的真实模型质量测试，默认跳过、不混入普通运行），其余全部不依赖真实模型、真实网络或真实 API Key：

| 文件 | 覆盖内容 |
| --- | --- |
| `test_health.py` | 健康检查 |
| `test_errors.py` | 统一错误结构、**422 `details` 脱敏（凭据不回显、诊断不丢失）** |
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
| `test_teaching_taxonomy.py` | 教学词表不变量：枚举与规定逐字一致、`HintLevel` 只能是 0～6、**合法性表覆盖全部策略**、**词表只有一份** |
| `test_teaching_models.py` | `TeachingDecision` 契约：枚举外取值拒绝、**非法组合拒绝**、`allow_final_answer` 必须是布尔、**序列化稳定并可回环** |
| `test_teaching_engine.py` | `TeachingEngine` 抽象契约（不可实例化 / 签名稳定）、**聊天链路不得引用教学包**、**依赖白名单**、**唯一对外口子只有 `reset`** |
| `test_teaching_selector.py` | 策略选择器：**12 类问题逐条对上固定映射**、spec 钉死的三条默认决策、**与 V0.5"需要引导"语义的一致性守卫**、非法输入抛错不静默、纯函数与序列化回环、不调模型 / 不引分类器 |
| `test_teaching_state.py` | `TeachingState` 契约：枚举外取值拒绝、**`ACTIVE` 必须带策略**、提示等级与策略合法匹配、计数器拒绝布尔与负数、锚点消息必须为正整数、序列化稳定并可回环 |
| `test_teaching_relation.py` | 回合关系判定器：规则命中 / **`CONTROL` 优先于 `FOLLOW_UP`**、不许单字与过泛关键词、模型严格 JSON + 枚举校验、**失败降级不抛**、混合路由与取消传播 |
| `test_teaching_state_service.py` | 教学状态服务：开题 / 重置幂等 / **一个 Session 只有一个 `ACTIVE`**（局部唯一索引）、外键约束、**跨重启持久化**、v1→v2 迁移 |
| `test_teaching_api.py` | `POST /api/sessions/{id}/teaching/reset`：正常 / **幂等** / 不碰消息、404 / 403 / 409、非法路径统一 404、错误结构 |
| `test_teaching_evaluation.py` | 学生回答评估：`STUCK` / `REQUEST_ANSWER` 规则逐条覆盖、**`REQUEST_ANSWER` 优先于 `STUCK`**、正确性判断**交给模型**（不收宽泛词 / 无单字）、模型枚举强约束与**降级不抛**、取消原样上抛、混合路由只在该调模型时才调 |
| `test_teaching_state_machine.py` | Hint 状态机：**固定升级链 L1→L2→L3→L5→L6**、L4 只在检查步骤时出现、连续卡住 / 正确中间步骤 / 最终正确 / 错误步骤、**过早要答案被挡**、计数器口径、`allow_final_answer` 只在 L6 放开、纯函数与确定性、V0.6.6 人工验收链路 |
| `test_teaching_prompt_compiler.py` | 教学 Prompt 编译器：**9 策略 × 7 等级的必要指令与禁止项逐条断言**、L0 也有指令、三层结构与**用户消息覆盖不了指令**、**内部抽象不外泄**（逐合法组合扫描）、答案权限只有一处渲染、历史的三级截断（锚点 → 条数 → 字符）、题面去重、全部错误路径、纯函数与同步性 |
| `test_orchestration.py` | 聊天编排层（V0.6.6）：**开新题才分类 / 追问才评估并推进等级**、新题不带旧题历史、**过早要答案不给 L6**、失败 ≥2 次才放开、**消息元数据 + 教学状态同一事务**、没带 session 一条都不写、`prepare()` 不调生成模型、分类器 / 评估器失败降级、**取消原样上抛**、调试元数据开关、**分类器与教学引擎只能在编排层相遇**（源码级守卫） |
| `test_llm_local.py` | 本地客户端（一次性调用、错误映射、非思考过滤、空白回答判定、**可选覆盖项**） |
| `test_guard_input.py` | **Input Guard（V0.8）**：Prompt Injection / 规则覆盖 / 成人 / 危险违法逐条 BLOCK；**正常生物知识、青春期教育、学科内容不误杀**；findings 不携带原文 |
| `test_guard_output.py` | **Output Guard（V0.8）**：answer_leak（L1 泄露最终答案 → REWRITE；认的是**结论形状**——答案短语、数值+单位、所求量+数值+句读、改正引导词+词形，不靠固定答案字符串，并有"变量式中间步骤 / 题面数量 / 同位语复述"三条反误杀用例）、思考标签 / 系统 Prompt 泄露 → REWRITE、敏感配置泄露 / 严重内容 / 注入成功 → BLOCK、`allow_final_answer=True` 时同样的话不算泄露 |
| `test_guard_api.py` | **接口层验收（V0.8）**：注入消息 400 + 零写入（"忽略规则"改不动教学行为）、L1 泄露被改写重答（`guard.rewrites=1`，落库为干净回答）、改写次数用完 503 `guard_rewrite_exhausted`、流式泄露**就地截断**（`replace` delta + `done.guard`）且落库为安全版本、流式严重内容中断流、**图片带注入文本在引导问答处被拦**、护栏关闭全放行 |
| `test_profile_models.py` | **学习事件契约（V0.9）**：事件类型枚举、等级范围、挡布尔、幂等键非空、缺失知识点允许（进「未标注」）、未知类型/非法等级一律拒绝、知识点映射与 schema 常量同源 |
| `test_profile_stats.py` | **统计逐项对账（V0.9）**：32 条固定事件 + 4 条错题灌入后，今日学习时间 / Session 数 / 问题数 / 科目分布 / 提示分布 / 独立完成比例 / 薄弱知识点 / 重复错误**全部与人工计数一致**；外加空数据、坏时间戳、本地跨天边界等边界用例 |
| `test_profile_api.py` | **家长后台接口验收（V0.9）**：同一份固定数据走 HTTP 与人工计数逐项对账、重复上报同一回合只算一次、失败请求零统计、空 Session 清理不改数字、错题结果回填幂等、画像写入失败不打断对话、未知科目原样成桶、`/dashboard` 页面可达、事件随会话级联删除 |
| `test_llm_router.py` | **Model Router（V0.7）**：三选一决策逐格穷举（云端关闭 / 本地被关闭 / 视觉能力不匹配钉死本地 / 本地优先允许兜底）、原因码唯一、纯函数无状态 |
| `test_llm_cloud.py` | 云端客户端（V0.7）：OpenAI-compatible 请求体（**不带 Qwen 专用字段**）、**思考内容过滤**（`reasoning_content` 字段 + `<think>` 跨帧切分）、瞬时故障按配置重试且**空回答不重试**、能力声明（未配视觉模型时带图任务直接拒绝） |
| `test_llm_fallback.py` | 兜底组合客户端（V0.7）：本地成功不碰云端、本地失败换云端、**两端都失败给明确错误**、**循环保护（一次请求最多兜底一次）**、流式只在首个增量前兜底、每日上限（本地失败+配额尽要报两件事）、兜底事件记录（时间/session_id/原因/provider/模型） |
| `test_vision_fallback.py` | 视觉兜底提取器（V0.7）：没认出题/低置信度才换云端再试、两次结果留更好的、**云端失败保留本地诚实结果**、装配按能力声明分层 |
| `test_fallback_api.py` | **接口层验收（V0.7）**：云端关闭行为不变、本地失败自动换云端（**学生无需重新发送**，回答照常落库）、`LOCAL_LLM_ENABLED=false` 直走云端、SSE `meta` 如实报告 provider=cloud、两端失败 502 + 零写入、**云端没配视觉模型时图片绝不外发** |
| `test_llm_multimodal.py` | 带图请求体（V0.6.7）：**文字 + 图片数组**且文字在前、data URI 内嵌、**纯文本路径一个字节不变**、**带图时非思考约束不丢**、`response_format` 与带图共存 |
| `test_vision_models.py` | 识别结果契约（V0.6.7）：**布尔 confidence 拒绝**、越界拒绝、空题干拒绝、数组剥空白与截断、单字符串等价写法、**空结果合法**、低置信度下标、只收已校验成员、不可变 |
| `test_vision_images.py` | 图片校验与存储（V0.6.7）：真 PNG/JPEG/WebP 通过、**文件头判型**、MIME 交叉核对与别名归一、空 / 超大 / GIF / 伪造 / 截断逐类拒绝、**校验顺序**、校验失败零落盘、**恶意工作流 id 无法越出存储根目录**、按前缀删不误删同前缀工作流、TTL 清理 |
| `test_vision_extractor.py` | 视觉提取器（V0.6.7）：**带图 + 强制 JSON + 低温**的请求形状、指令点名全部结构字段并禁止改写、围栏剥离、非法 JSON / 空回复的明确原因、上游故障照抛、**取消原样上抛**、**日志不落回答正文**、`VISION_ENABLED=false` 得到明确的"不可用"占位（503 + 下一步动作） |
| `test_mistake_states.py` | 阶段迁移表（V0.6.7）：**7×7 逐格断言**、无原地迁移、终态无出口、失败退回等待上传、**可换图重来**、只有确认能进引导、非枚举入参拒绝 |
| `test_mistake_models.py` | 工作流契约（V0.6.7）：阶段必须是枚举、**图片名与元信息必须成对**、extraction 只收受校验对象、**布尔 selected_index / confirmed 拒绝**、下标越界拒绝、`to_dict()` **不泄漏服务端文件名** |
| `test_mistake_service.py` | 工作流服务（V0.6.7）：开始即放弃同 Session 未完成分析、**先存图再识别**、非法文件不动状态、上游失败退回等待上传并删图、**"没识别到"是结果不是故障**、多题必须显式选题、**人工修正整体替换**、确认 / 放弃 / 完成都删图并清掉图片信息、**坏数据整份降级不锁死**（下标不前移）、终态无出口 |
| `test_mistake_api.py` | 错题分析 7 端点（V0.6.7）：全流程 200、404 / 403 / 409 / 422 逐类、**空结果 200 + 提示**、视觉不可用 503、多题未选题 422、**引导轮次的策略由入口固定**（落库元数据为 `MISTAKE_ANALYSIS` + `mistake_analysis`）、**题面真的送进了模型**、追问推进提示等级、**第一次要答案拿不到 L6**、错误信封与 `X-Request-ID`、响应不泄漏文件名 |
| `test_mistake_cases.py` | **人工图片测试集自洽**：spec 点名的五类齐全、图片真实存在且为合法 PNG、预期可经识别结果契约构造、多题用例必须声明"不许自动连续讲解"、模糊图必须允许"诚实的空结果" |
| `test_llm_stream.py` | 本地客户端（流式帧解析、真流式验证、跨帧思考过滤、断流判定） |
| `test_reasoning_filter.py` | 思考内容过滤（含**穷举所有切片长度**验证不泄漏） |
| `test_freeze_teaching_cases.py` | **V0.6.8 冻结基线**：59 条普通教学案例逐条走「规则分类 → 选择器 → 编译器」三层断言（覆盖事实/概念/数学/英语/作文/错误分析/练习生成等 9 类）；**假客户端一碰就炸**，证明确定性案例零模型调用；模型宕机也不受影响 |
| `test_freeze_regressions.py` | **V0.6.8 十条必测反例**：事实问题不许反问、解题首轮不许泄露答案、**多次卡住后到 L6 必须放开**、答对即 SOLVED、PARTIAL 不判完成、首次要答案不进 L6、错题不许跳过确认、多题不许连讲、流式思考零泄漏、**数据库无思考列且落库前剥净** |
| `test_real_model_quality.py` | **真实模型质量测试（`real_model` 标记，默认跳过）**：7 个策略代表案例走完整编排的生成质量 + 人工图片集 5 张真识别对照（置信度只记录不判）；`RUN_REAL_MODEL_TESTS=1` 且 8080 在线才运行 |
| `test_chat_api.py` | `POST /api/chat` |
| `test_chat_stream.py` | `POST /api/chat/stream`（事件顺序 / 取消 / 错误 / 思考过滤 / 入参校验） |
| `test_admin_password.py` | **家长密码哈希（V1.0）**：scrypt 自描述格式、**库里没有明文**、同一密码每次哈希都不同（独立盐）、常量时间校验、**非法/超大参数直接判非法而不是照算**、"密码错"与"哈希坏了"耗时接近、弱密码判定不回显原文 |
| `test_admin_auth.py` | **家长权限（V1.0）**：**没有默认密码**、首次设置即登录、`ADMIN_PASSWORD` 引导/恢复、401/409/422/429 语义、**锁定期内连正确密码也拒**、滑窗过后自动放行、改密作废旧令牌、**学生端聊天与学习记录不受任何影响** |
| `test_admin_settings.py` | **配置页面（V1.0）**：6 项自描述（页面不抄第二份可选值）、读写回环、重启保持、**非法值整份不写**、库里脏值单项降级、**回答长度真的改到生成上限**、**云开关真的决定云端是否被装配**、无密钥时如实报 not ready、**没保存过的项继续跟随 .env**、每日上限落到共享计数器、**严格程度经编排层进状态机**、年级只补追问学段且没填就不猜 |
| `test_teaching_strictness.py` | **教学严格程度（V1.0）**：三档枚举与标签、**标准档与 V0.6.4 冻结行为穷举逐格相同**、宽松走 2 级 / 严格 2 次卡住才走 1 级、落点恒在固定升级链上且不回退、**策略/failed_attempts/L6 门槛/非 STUCK 分支一律不受影响**、传字符串直接抛错不静默回落 |
| `test_backup_store.py` | **备份与恢复（V1.0）**：在线备份含 WAL 未合并的提交、清单与 `integrity_check`、**校验不过当场删除**、同秒多份不互相覆盖、**发布顺序：清单先落地、库才可见**（临时 `.part` 对列表与清理都不可见、失败不留半成品、两个线程同秒备份不撞名）、**清理只删备份目录内规范命名的过期文件**（数据库本体/图片/别人的文件都不碰）、带路径的文件名一律拒绝、恢复回到备份时点、**恢复前先做安全副本**、**库被占用时拒绝恢复** |
| `test_backup_api.py` | 备份接口与调度（V1.0）：全部要求家长令牌、**没有 HTTP 恢复口子**（钉住路径面）、手动备份一次、**备份失败不带崩学生问答**、启动补跑与"最近备份不过期就不重复跑"（**列出来的每一份都必须已验证**）、关掉自动备份时看得见、`python -m app.backup` 真能跑 |
| `test_stability_invariants.py` | **稳定性不变量（V1.0，8 小时方案的可自动化内核）**：100 回合 × 20 Session 不重不丢、事件幂等键唯一、`integrity_check`/`foreign_key_check` 全程干净、失败与取消零写入、**并发写入不丢行且只有一个 ACTIVE 教学状态**、重启后历史/教学状态/画像数字一致、后台数字连读两次不漂、长跑后备份→再写→恢复回到快照 |
| `test_chat_persistence.py` | 落库行为：10 轮、重启后可读、取消与失败零写入、**空白回答零写入**、无重复消息 |

> 几个关键用例：
> `test_first_text_delta_arrives_long_before_the_upstream_finishes` 证明"增量是真流式
> 而不是攒完再吐"；`test_streaming_matches_batch_for_every_chunk_size` 穷举每一种切片长度，
> 证明 `<think>` 被切在相邻两段之间时也不会泄漏；
> `test_append_turn_rolls_back_completely_when_the_answer_cannot_be_stored`
> 用触发器故意让第二条消息写失败，证明不会留下半截记录；
> `test_chat_guard_rejects_a_blank_reply_that_slips_past_the_client`
> 证明即使调用方忘了判空，数据层也不会把空白存进库；
> `test_stream_persist_failure_emits_error_instead_of_done` 让**写消息**故意失败，
> 证明报出来的是 `storage_error` 而**不是** `teaching_state_conflict`
> （把"消息没存上"错报成"教学状态冲突"会把排查带偏，V0.6.6 实现时真踩到过）；
> `test_every_pattern_alone_hits_its_own_rule` 把词表里每个关键词单独跑一遍，
> 专抓"规则顺序写反"（真的抓到过：`你是谁` 被事实问答的 `谁` 抢走）；
> `test_chat_route_does_not_reference_the_classifier` 直接读源码断言聊天接口
> 没有引用分类器，守住 V0.5「分类不改变回答策略」；
> `test_hint_level_is_rejected_for_direct_answer_strategies` 把两个"直接给内容"的
> 策略 × 七个提示等级全跑一遍，证明非法组合**一条都进不来**（不是抽样）；
> `test_chat_layer_does_not_reference_the_teaching_package` 断言聊天路由
> **不引用教学包的任何类型**——V0.6.6 接入之后这条守卫反而更有意义：
> 教法只能走编排层，路由不能自己拿教学类型拼一套；
> `test_orchestration_is_the_only_bridge_between_classifier_and_teaching`
> 逐文件扫 import，证明「分类器 + 教学引擎」**只在 `app/orchestration/` 相遇**；
> `test_only_the_reset_route_exposes_teaching_state` 把 OpenAPI 路径集合逐一钉住，
> 证明 V0.6.3 只多了一条 `reset`，而 V0.6.4 / V0.6.5 / **V0.6.6 一条都没多**；
> `test_premature_answer_request_is_deferred` 与 `test_early_answer_request_is_deferred`
> 一个守纯逻辑、一个守真实链路，证明"还没真的尝试过就要答案"时**拿不到 L6**；
> `test_defaults_follow_the_projects_guidance_semantics` 把 12 个问题类型全跑一遍，
> 证明"给不给最终答案"与 V0.5 的 `needs_guidance` 语义逐条一致（不是抽样）；
> `test_unknown_question_type_is_rejected` 把拼错的大小写、带空格、空串等 11 种
> 非法输入全跑一遍，证明选择器**不会静默落回某个策略**；
> `test_question_text_does_not_affect_the_decision_in_this_version` 用同一类型、
> 五种不同问法（含"完全不会""答案是多少"）证明 V0.6.2 **没有提前实现**追问识别；
> `test_stuck_never_lands_on_l4` 把七个提示等级全跑一遍，证明**普通升级链永远
> 碰不到 L4**（L4 只属于"检查学生步骤"）；
> `test_premature_request_answer_is_deferred` 证明"还没真的尝试过就要答案"时
> **拿不到 L6**——`STUCK` 不计入 `failed_attempts` 正是为了堵住这条捷径。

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
| `TEACHING_DEBUG` | `false` | 是否在 `/api/chat` 响应与 SSE 的 `meta` 里附上教学决策调试元数据（`teaching`）；学生正式使用时应保持关闭 |
| `VISION_ENABLED` | `true` | 是否启用错题图片识别（V0.6.7）；关闭时上传图片会得到 503 `vision_unavailable` 与"重新上传或人工确认"的明确提示 |
| `VISION_LOW_CONFIDENCE_THRESHOLD` | `0.6` | 识别置信度低于它的题会在结果里标记，前端提示"请核对" |
| `MISTAKE_IMAGE_DIR` | `data/mistake_images` | 错题图片的临时目录（相对路径按 `backend/` 解析） |
| `MISTAKE_IMAGE_MAX_BYTES` | `10485760` | 单张图片上限（字节），超过返回 422 `image_too_large` |
| `MISTAKE_IMAGE_TTL_SECONDS` | `7200` | 未确认图片的保留时长；启动时按它清理残留 |
| `ADMIN_PASSWORD` | 空 | **可选**的家长密码引导 / 恢复通道：启动时 scrypt 哈希后写入数据库，设好后建议删掉这一行。**后台没有默认密码** |
| `ADMIN_SESSION_TTL_SECONDS` | `7200` | 家长登录令牌有效期（秒）；令牌只在服务进程内存里，重启需重新登录 |
| `ADMIN_MAX_FAILED_LOGINS` | `5` | 防暴力：窗口内最多允许这么多次失败登录 |
| `ADMIN_LOGIN_WINDOW_SECONDS` | `900` | 登录失败计数滑窗长度（秒） |
| `BACKUP_ENABLED` | `true` | 自动备份总开关（关掉后家长仍可在后台手动备份一次） |
| `BACKUP_DIR` | `data/backups` | 备份目录；清理只删本目录内符合命名规范且过期的文件 |
| `BACKUP_INTERVAL_HOURS` | `12` | 两次备份的最小间隔；启动时若已超期会立刻补一份 |
| `BACKUP_RETENTION_DAYS` | `14` | 备份保留期（天），家庭场景按 spec 取 14 或 30 |
| `BACKUP_VERIFY` | `true` | 备份后是否立刻做 `integrity_check` + 逐表行数核对 |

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

**422 的 `details` 不含提交值中的凭据**：请求参数校验失败时，`details` 保留
`loc`（哪个字段）、`type` 与 `msg`（为什么不行），但落在 `password` / `token` /
`api_key` 一类字段上的 `input` 与 `ctx` 会换成 `"[已脱敏]"`，整个请求体级别的错误
则递归掩掉其中的敏感键值。响应体与日志同一标准——密码不会进浏览器历史、
Kiosk 日志或截图。非敏感字段（如 `subject`）的提交值照旧回显，家长看得懂错在哪。

## 家庭部署（V1.0）

V1.0 不加新能力，做的是"这台机器交给家里用，出事能恢复、数字不会说谎"：
自动备份、家长权限、配置页面、端到端验收。

### 手机与 Fully Kiosk

```text
1) 手机与电脑连同一片 Wi-Fi（或直接用手机热点，电脑连上去）
2) 电脑上看本机局域网 IP：ipconfig → 例 192.168.1.23
3) 后端改监听地址：.env 里 APP_HOST=0.0.0.0（只在内网开，不要暴露到公网）
4) Fully Kiosk Browser → 设置 → 起始网址：http://192.168.1.23:8000/
5) 打开 kiosk 模式，地址栏与系统状态栏隐藏
```

需要人工核对的行为（逐条记在 `docs/V1.0-验收记录.md`）：文字输入、输入法
语音转文字（手机输入法，系统只收文本）、发送、停止生成、流式逐字输出、
长回答滚动、公式/列表渲染、错题图片上传与确认、断线恢复。

不追求军事级防逃逸：正式管控仍是 Fully Kiosk + 华为应用锁 + 大人在场。
**孩子知道怎么退出 kiosk 也不该能读到家长后台**——这才是 V1.0 的锁法（见下）。

### 家长后台与权限

入口：`http://<电脑IP>:8000/dashboard`（学生端页面上没有任何入口指向它）。

- **没有默认密码**。第一次打开会让你设一个（至少 8 位）；之后所有后台数据
  都只认这个密码换到的令牌。
- 库里只存 **scrypt 哈希**（自描述格式，含随机盐）。明文不进数据库、不进日志、
  不进任何接口响应。
- 令牌存手机浏览器的 `sessionStorage`，关标签页就失效；有效期由
  `ADMIN_SESSION_TTL_SECONDS` 决定。刻意不用 Cookie（避免 CSRF 面）。
- 连错 `ADMIN_MAX_FAILED_LOGINS` 次会锁 `ADMIN_LOGIN_WINDOW_SECONDS` 秒，
  锁定期内**连正确密码也先拒绝**。
- **密码忘了怎么办**：在 `backend/.env` 里临时写 `ADMIN_PASSWORD=新密码`，
  重启后端即可覆盖回去（随后把那行删掉）。
- 学生端不受影响：`/api/chat`、`/api/sessions`、`/api/health` 的公开性与 V0.9 一致。

### 配置页面（家长能改的五件事）

| 配置项 | 取值 | 影响什么 |
| --- | --- | --- |
| 学生姓名与年级 | 姓名 + 五年级~高三 | 姓名只在后台显示；年级在**追问回合**补上"学段"，让讲解用词对得上 |
| 云模型启用/关闭 | 开 / 关 | 本地失败或超时时是否换云端。密钥只能在服务端 `.env` 里配，页面读不到 |
| 每日最大云端调用次数 | 0~1000（0=不限） | **跨请求共用一份今日计数**，不是每次请求重新计 |
| 默认回答长度 | 简短 / 标准 / 详细 | 单次生成 token 上限（512 / 跟随 `LOCAL_LLM_MAX_TOKENS` / 1600） |
| 教学严格程度 | 宽松 / 标准 / 严格 | **只**改「学生卡住几次才升一级提示」。标准档与 V0.6.4 冻结行为逐格相同 |

保存即生效，不需要重启。规则是「环境变量给默认，页面改的值优先」；
页面上从没碰过的项继续跟随 `.env`（改姓名不会把 `CLOUD_ENABLED=true` 冲掉）。

### 备份与恢复

自动备份：启动时若距上次超过 `BACKUP_INTERVAL_HOURS` 就**立刻补一份**（家用的机器
经常是关着的），之后按间隔循环，每次顺带清理 `BACKUP_RETENTION_DAYS`（默认 14 天）
之前的旧备份。备份落在 `backend/data/backups/`，每份带一个 `.json` 清单，
里面是 `integrity_check` 结论 + 逐表行数——**校验不过的文件会被当场删掉**，
不会留下"看着有、其实是废的"备份。

**列表里出现的每一份备份，它的清单一定已经在磁盘上**：备份与校验都在
`app-…-….db.part` 这个临时名上完成，然后先写 `.json` 清单、再把库换名发布。
顺序反过来（先让 `.db` 可见、后补清单）就会留出一个真实窗口——后台在那一刻刷新，
一份马上要通过校验的备份会被显示成"未验证"。点"校验一次"重写清单同样走换名，
不是原地截断重写，所以并发的那次读取不会看到半截 JSON。临时文件对列表与清理
都不可见，命名规范之外它们不会被误认成备份。

```cmd
cd D:\AIstudy\project\backend
..\.venv\Scripts\python.exe -m app.backup list                :: 看有哪些备份
..\.venv\Scripts\python.exe -m app.backup create              :: 立刻备份一次
..\.venv\Scripts\python.exe -m app.backup verify app-20260925-080000.db
:: 恢复：**必须先停后端**（否则服务下次写库会把恢复成果盖掉）
..\.venv\Scripts\python.exe -m app.backup restore app-20260925-080000.db
```

恢复会先把**当前**的库复制成 `safety-*.db` 放进备份目录，再动手；备份文件没通过
校验、或数据库还被别的进程占用，都会直接拒绝而不是硬来。清理逻辑只删备份目录里
符合 `app-*.db` / `safety-*.db` 命名的过期文件，`app.db` 本体与错题图片目录不会被碰到。

### 稳定性与端到端验收

```cmd
cd D:\AIstudy\project\backend
:: 10 条端到端场景（需要本地模型在跑）
..\.venv\Scripts\python.exe tools\e2e_acceptance.py --spawn --expect-debug --admin-password 你的家长密码 --database data\e2e-run.db

::   ↑ `--database` 必须显式给一个隔离库：脚本默认值是 backend/data/app.db，
::   而场景 10 会真的执行命令行恢复去覆盖那个文件——用默认值跑一次，
::   就等于把手头在用的开发库回滚到备份时点。跑完删掉 data\e2e-run.db*。

:: 8 小时长跑（方案与判据见 docs/V1.0-稳定性方案.md）
..\.venv\Scripts\python.exe tools\stability_probe.py --hours 8 --sessions 20
```

长跑期间人为扰动（停模型、拔网线、重启后端、连点发送、中途停止），
脚本继续跑并记录：它盯的是"不重复消息、不重复事件、库不损坏、取消零写入"这几条不变量。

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

V0.6.1 已实现：教学引擎**数据契约**——`TeachingStrategy`（9 个）与
`HintLevel`（L0～L6，数值 0～6）两套固定枚举、`TeachingDecision` 结构
（`strategy` / `hint_level` / `allow_final_answer` / `reason_code`）与唯一的校验构造入口
`build_decision()`、以及 `TeachingEngine.decide()` 的抽象接口。
应用版本号统一为 **0.6.1**。**本版本没有任何决策逻辑，也没有接进生成流程**：
`app/api/` 不引用教学包，未新增对外接口，真实聊天行为与 V0.5 完全一致。

V0.6.2 已实现：**确定性教学策略选择器**（`app/teaching/selector.py`）——
`QUESTION_TYPE_STRATEGY` 把 12 种问题类型逐一映射到 9 个策略；
`STRATEGY_DEFAULTS` 给出每个策略的初始决策；纯函数 `select_decision()`
加 `TeachingEngine` 的第一个实现 `StrategySelector`。非法输入抛
`UnknownQuestionTypeError` 而不是静默兜底。
应用版本号统一为 **0.6.2**。**全流程无模型调用**，也**没有接进生成流程**：
`app/api/` 仍不引用教学包，未新增对外接口，真实聊天行为与 V0.5 完全一致。

V0.6.3 已实现：**教学状态 + 回合关系 + 持久化**——`TeachingState` 契约与唯一的校验
构造入口 `build_state()`；词表新增 `TeachingStateStatus`
（`IDLE`/`ACTIVE`/`SOLVED`/`ABANDONED`）与 `TurnRelation`
（`FOLLOW_UP`/`NEW_QUESTION`/`CONTROL`）；SQLite `teaching_states` **台账表**
（每次流转追加一行，局部唯一索引保证一个 Session 只有一个 `ACTIVE`）；回合关系**三级
降级判定器**（规则 → 可替换模型 → 安全降级）；`TeachingStateService`
（load / begin_question / reset / resolve_turn）。对外只多一条
`POST /api/sessions/{id}/teaching/reset`（幂等，只动教学状态）。
应用版本号统一为 **0.6.3**，数据库 schema 升到 **v2**。**聊天链路仍然一字未改**：
教学状态不参与生成，`resolve_turn` 也还没有被任何路由调用（那要等 V0.6.6）。

V0.6.4 已实现：**学生回答评估 + Hint 状态机**——词表新增 `StudentResponseStatus`
（`CORRECT`/`PARTIAL`/`INCORRECT`/`STUCK`/`REQUEST_ANSWER`/`OFF_TOPIC`/`UNKNOWN`）；
`StudentResponseEvaluator`（规则优先：`STUCK` / `REQUEST_ANSWER` 直接判定，
"步骤对不对"交可替换的模型，失败降级不抛）；`TeachingStateMachine`（固定链
`L1→L2→L3→L5→L6`、L4 只用于检查学生步骤、`REQUEST_ANSWER` 按 `failed_attempts`
门槛决定是否给 L6）。应用版本号统一为 **0.6.4**。**两个组件都是纯逻辑、未被调用**：
不新增路由、不改聊天、schema 不变（仍是 v2）——接入是 V0.6.6 的事。

V0.6.5 已实现：**教学 Prompt 编译器**——`TeachingPromptCompiler` 把一次
`TeachingDecision`（策略 / hint 级别 / 是否允许给最终答案）翻译成给模型看的、
最小且无歧义的教学指令。**纯字符串装配**：不调模型、不读库、不碰网络，整个模块
只依赖 `app.teaching`（`compiler.py` 在源码级被断言不得 import
httpx / fastapi / asyncio / sqlite3 / app.llm / app.db / app.api / app.classifier）。
指令分**三层**：①简短常驻系统规则 ②本回合教学指令 ③本题历史 + 学生这条消息；
①②进 system 角色、③进 user 角色，**结构上保证学生消息无法覆盖教学指令**。
策略表 `STRATEGY_DIRECTIVES`（9 条）与 hint 级别表 `HINT_LEVEL_DIRECTIVES`
（7 条，含规格未列但合法的 L0）各自给出人话指令与禁令；「是否允许给答案」只有
**唯一渲染点**（`allow_final_answer` 为假 → 禁令；为真且策略默认不给 → 明说放开），
避免与策略禁令自相矛盾。历史按三级顺序裁剪：锚点切片 → 回合数上限
`MAX_HISTORY_TURNS=6` → 字符预算 `MAX_HISTORY_CHARS=1200`（整轮丢弃，绝不切半句）。
内部抽象（L1、`allow_final_answer`、枚举名）**不得泄漏**进编译结果，模型只看人话。
应用版本号统一为 **0.6.5**。编译器当时纯逻辑、未被调用：不新增路由、不改聊天、
schema 不变（仍是 v2）。

V0.6.6 已实现：**把教学引擎接进聊天**——新增编排层 `app/orchestration/`
（`ChatOrchestrator.prepare()` / `save()`、`PreparedTurn`、`TeachingDebug`），
普通与流式聊天共用它，所以"怎么教"只有一份实现。`prepare()` 走完
"关系判定 → 分类 / 评估 → 决策 → Prompt 编译"且**不调生成模型**；
`save()` 把**消息元数据与教学状态在同一个事务**里落库
（`Repository.append_turn_with_state()`）。`messages` 表加四个**可空**的
回合级元数据列（`question_type` / `teaching_strategy` / `hint_level` /
`allow_final_answer`），老师与学生这两行写同一份，`GET …/messages` 一并返回。
新增 `TEACHING_DEBUG` 开关：打开时 `/api/chat` 响应与 SSE `meta` 事件附带
这一轮的决策（策略 / 提示等级 / 答案权限 / 原因码 + 中文名），默认关闭，
学生界面看不到内部抽象。行为上的三条硬保证：**只有接着这道题讲才走状态机**
（开新题才分类）、**新题不带旧题历史**、**任何一环降级都不把问答带崩**
（`CancelledError` 除外，原样上抛）。守卫也相应加强：聊天路由仍不引用教学包，
并新增"分类器与教学引擎只能在编排层相遇"的源码级守卫。
应用版本号统一为 **0.6.6**，数据库 schema 升到 **v3**；
**一条新路由都没有多**（接入搭在既有聊天路径上）。

V0.6.7 已实现：**错题分析——第二个顶层入口**。前端顶部新增「学习问答 / 错题分析」
两个页签（共用对话区与输入框）；后端新增 `app/vision/`（视觉契约 + 本地多模态
提取器 + 图片校验与存储）与 `app/mistake/`（7 阶段工作流，**一张显式迁移表**），
以及 `app/api/mistake.py` 的 7 个端点；SQLite 新增 `mistake_workflows` 表
（schema **v4**）。图片按**文件头**校验（PNG/JPEG/WebP，空 / 超大 / 损坏 / 类型
不符逐类 422），文件名由服务端生成、确认 / 放弃即删、启动按 TTL 清残留——
最小生命周期。识别走 `LLMClient` 的多模态扩展（`LLMChatOptions.images`，
纯文本路径不变）+ 非思考 + `response_format=json_object`，输出全部过构造校验
（拒绝布尔置信度、允许诚实的空结果、低置信度标记）。确认前**必须**学生核对或
修正（多题必须自己挑一道，不许自动连讲）；引导阶段策略由**入口**固定为
`MISTAKE_ANALYSIS`（不跑分类器），题面由识别结果承担（`problem_context`），
**答案权限不放宽**。为 V0.7 预留了统一视觉 fallback 接口：
`VISION_ENABLED=false` 时装配显式的"不可用"占位（503 + "重新上传或人工确认"）。
应用版本号统一为 **0.6.7**，数据库 schema 升到 **v4**；
新增 5 张人工图片测试集（印刷 / 手写步骤 / 多题 / 模糊 / 批改痕迹）。

V0.6.8 已实现：**教学回归与版本冻结**——不开发新功能，只做测试、修复与冻结。

- **59 条普通教学案例固定测试集**（`tests/data/teaching_cases.json`）：覆盖事实、概念、
  数学、英语、作文、错误分析、练习生成等 9 类；每条都断言「规则分类 → 选择器 →
  编译器」三层结果，并用一碰就炸的假客户端证明**零模型调用**。
- **十条必测反例**逐条钉死（见 `docs/V0.6-验收矩阵.md` 第三节）。
- **确定性 / 真实模型分层**：`pytest.ini` 注册 `real_model` 标记，
  `conftest.py` 默认跳过这些用例，不混入普通运行；真实模型质量测试
  （`test_real_model_quality.py`，12 项）只在 `RUN_REAL_MODEL_TESTS=1`
  且 8080 在线时运行，实测 12/12（结果见验收矩阵）。
- **交付物**：`docs/V0.6-验收矩阵.md`——测试案例目录和说明、自动与人工测试结果、
  已知失败案例清单、V0.6 验收矩阵、V0.6.1→V0.6.8 范围核对结果。
- **修复（由冻结套件逼出）**：`Database` 增加**守门连接**——Windows 下 WAL 的
  `-wal/-shm` 侧车文件在最后一个连接关闭时被删，多个新连接并发重建时可能被
  环境干扰判成只读（并发教学状态测试可稳定复现）；守门连接让侧车文件常在，
  竞争窗口消失（5×4 线程复现全过）。

应用版本号统一为 **0.6.8**，schema 不变（仍是 v4）；
确定性测试 2012 项全绿，真实模型质量测试 12/12（单独标记）。

V0.7.0 已实现：**Model Router 与云端 fallback**。新增 `app/llm/router.py`
（纯函数路由器：LOCAL / CLOUD / LOCAL_THEN_CLOUD 三选一 + 原因码；云端没配视觉
模型时带图任务钉死本地）、`app/llm/cloud.py`（`CloudLLMClient`，OpenAI-compatible，
重试只针对瞬时故障，思考内容同样过滤）、`app/llm/fallback.py`
（`RoutingLLMClient`：本地失败换云端、**一次请求最多兜底一次**、流式只在首个
增量前兜底、每日调用上限、兜底事件记录时间/session_id/原因/provider/模型）。
云端关闭（默认）时装配**裸本地客户端**，行为与 V0.6 一字不差。
`LOCAL_LLM_ENABLED=false` 时一切直走云端。教学决策与 Prompt 编译发生在路由**上游**，
云端模型无法提升 Hint Level 或绕过答案权限。错题识别"没认出题/低置信度"时
由 `FallbackVisionExtractor` 换云端视觉再试（取更好的结果，需配置
`CLOUD_VISION_MODEL`）。`/api/health` 增加 `cloud_ready` 字段。
应用版本号统一为 **0.7.0**，schema 不变（仍是 v4）；确定性测试 2093 项全绿，
真实模型质量测试 12/12（单独标记）。

V0.8.0 已实现：**Input Guard 与 Output Guard**。新包 `app/guard/`：
`input.py`（注入 / 规则覆盖 / 成人 / 危险违法，按"诉求"匹配，教育词不进清单）、
`output.py`（answer_leak / 思考泄露 / 系统提示泄露 → REWRITE；严重内容 /
敏感配置泄露 / 注入成功 → BLOCK）、`pipeline.py`（批量路径的"改写一次再复检"，
次数有限、失败即停，杜绝生成循环）。结果固定为 ALLOW / REWRITE / BLOCK。
`answer_leak` 认的是**结论形状**而不是"答案是……"这种固定短语：数值带单位、
所求量 + 数值 + 句读、改正引导词 + 词形（`过去式是 went`）、推导箭头 + 变量赋值
（`\Rightarrow x = 5`）都算，且不被 `$…$` / `**…**` 打断；
变量式中间步骤、题面复述、同位语三类正常教学语言有专门的反误杀用例钉住。
Guard 接在**路由边界**（chat 两个端点 + 错题引导问答），Teaching Engine 一行未改；
图片绕过规则的拦截点在错题引导问答——题面文本与学生附言过同一套输入护栏。
流式改写是**就地截断**：`replace` delta 覆盖已下发的正文 + 固定提示，
`done.guard` 让前端显示"已被安全护栏改写"。
应用版本号统一为 **0.8.0**，schema 不变（仍是 v4）；确定性测试 2171 项全绿，
真实模型质量测试 12/12（单独标记）。

V0.9.0 已实现：**Learning Profile 与家长后台**。

- 数据（schema v5）：`learning_events`（事件流水，画像的唯一事实来源，`dedup_key`
  唯一索引保证幂等）、`knowledge_points`（受控知识点词表）、`mistakes`（错题长期记录，
  **只存文字与判定，不存图片**）；
- 画像口径：知识点粒度 = **科目 × 题型**（分类器给的确定性映射，缺维度 → 「未标注」）；
  提示分布分 L0-L2 / L3-L4 / L5-L6 三桶（缺失进「未标注」）；今日学习时间 = 今日
  作答耗时之和；独立完成比例 = 低提示（L0-L2）下答对数 ÷ 有判定的作答数；
  薄弱知识点 = 作答失败数 + 错题数；重复错误 = 同一（知识点, 错误类型）≥ 2 次；
- 写入：回合落库后由 `LearningEventRecorder` 幂等补记（键挂在助手消息 id 上），
  错题分析在确认 / 订正完成 / 放弃三个节点写 `mistakes` 与事件；
  **画像写入失败只记日志，不影响学生正在进行的对话**；
- 读取：`GET /api/profile/summary`（今日 + 累计 + 薄弱点 + 重复错误 + 口径说明）、
  `GET /api/profile/sessions`、`GET /api/profile/sessions/{id}/messages`（次级查看）；
- 页面：**`/dashboard`**（家长后台）——今日学习时间 / Session 数 / 问题数、各科目数量、
  提示分布、高频薄弱知识点、重复错误、独立完成比例；完整聊天是次级查看，
  首页只回答「最近学得怎么样」。不引入任何图表库（纯 CSS 条形）。
- 统计全部由确定性聚合产生（`app/profile/stats.py` 纯函数），**不让 LLM 参与**。

应用版本号统一为 **0.9.0**，schema 升到 **v5**（新增三张表，历史迁移未改动）；
确定性测试 2243 项全绿，真实模型质量测试 12/12（单独标记）。

V1.0.0 已实现：**家庭部署与集成验收**（不加新能力，只补稳定性、安全、备份、权限、配置与验收）。

- 备份（schema 不变）：`app/backup` 用 SQLite **在线备份 API** 复制活库，备份后立刻
  `integrity_check` + 逐表行数并写 `.json` 清单；**校验不过当场删除**；启动超期补跑 +
  按 `BACKUP_RETENTION_DAYS`（14/30）清理，**只删备份目录内符合规范的文件**；
  恢复走 `python -m app.backup restore`（先抢写锁、先做 `safety-*.db` 副本，**不开 HTTP 口子**）；
- 家长权限：**没有默认密码**，第一次打开 `/dashboard` 必须自己设（scrypt 哈希，明文
  不落库/不落日志/不进响应）；登录滑窗限速、锁定期内连正确密码也先拒；令牌在
  `sessionStorage` + `X-Admin-Token` 头（不用 Cookie）；`/api/profile/*` 与
  `/api/admin/*` 全部要令牌，**学生链路一字未改**；
- 配置页面：学生姓名与年级、云模型开关、每日最大云端调用次数、默认回答长度、
  教学严格程度——存 `app_settings`（schema v6），**保存即生效不用重启**；
  规则是「`.env` 给默认，页面改的优先」，**API Key 不走这条通道**；
- 教学严格程度只改 `STUCK` 的升级节奏（`HINT_CADENCES`），标准档与 V0.6.4 冻结行为
  **逐格相同**（穷举比对测试钉住）；不触碰策略选择、`failed_attempts` 口径与 Prompt；
- 验收工具：`tools/e2e_acceptance.py`（10 条端到端场景，PASS/FAIL/SKIP 各带判据）、
  `tools/stability_probe.py`（8 小时长跑，不变量违反即非零退出）；
  `tests/test_stability_invariants.py` 把"不重复消息 / 不重复事件 / 库不损坏 /
  取消零写入 / 重启后数字一致"变成每次 `pytest` 都跑的确定性测试；
- 修掉的两个真问题：① 每日云端上限原来是**每请求新建计数器**（等于没有上限），
  改成应用级共享；② V0.9 画像夹具的日期是写死的，**一过午夜就误报**，
  现在 `tests/learning_events.py` 按天平移到"今天"。

应用版本号统一为 **1.0.0**，schema 升到 **v6**（只新增 `app_settings`，历史迁移未改动）。

**尚未实现**（禁止提前实现）：家长端图表库、AI 自动周报、积分、排名、推荐系统、
多用户平台与账号体系、角色皮肤、动画商城、更细粒度的知识点标注、
面向任意题目的拍照直接给答案。

## 版本路线

```text
V0.1 骨架 → V0.2 → V0.3 → V0.4 → V0.5 → V0.6.1 → V0.6.2 → V0.6.3 → V0.6.4 → V0.6.5 → V0.6.6 → V0.6.7 → V0.6.8 → V0.7 → V0.8 → V0.9 → **V1.0 ← 当前**
```

每次只实现一个版本，详见 `prompts/deepseek-v4.1-flash/`。
