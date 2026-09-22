# AI 学习助手

面向小学五年级至高中阶段学生的学习工具与学习教练。当前版本 **V0.2**：
在 V0.1 骨架上接通本地 Qwen3.5-4B（通过 llama-server 的 OpenAI-compatible 接口，
全链路非思考模式）。**仍不建业务数据库表，不含会话历史、流式输出与教学策略。**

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
│   │   │   ├── frontend.py   前端静态挂载（不接管 /api 前缀）
│   │   │   └── middleware.py request_id / 访问日志中间件
│   │   ├── llm/              模型调用层（可替换接口 + 本地实现）
│   │   │   ├── base.py       LLMClient 接口与 LLMReply
│   │   │   ├── local.py      LocalLLMClient（llama-server / 非思考模式）
│   │   │   ├── errors.py     结构化异常（未启动 / 超时 / 上游错误 …）
│   │   │   └── provider.py   按配置装配客户端（依赖注入点）
│   │   └── api/
│   │       ├── health.py     GET /api/health
│   │       └── chat.py       POST /api/chat
│   ├── tests/                自动测试（health / 错误 / 配置 / 前端 / 模型 / 聊天）
│   ├── requirements.txt
│   └── pytest.ini
├── frontend/                 静态页面，无构建步骤，可独立启动
│   ├── index.html
│   ├── styles.css
│   └── app.js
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
{ "status": "ok", "version": "0.1.0", "service": "ai-study-companion" }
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

### 接口示例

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

> CPU 推理约 9 tokens/秒，一句话回答通常几秒；`LOCAL_LLM_TIMEOUT_SECONDS` 默认 120 秒。
> **本版本没有流式输出**，前端页面也还没有聊天入口（V0.3 做）。

## 前端启动（两种方式，任选一种）

### 方式一：同源打开（推荐，不需要跨域）

后端已经把 `frontend/` 挂在根路径上，所以**启动后端就够了**：

```text
http://127.0.0.1:8000/
```

页面会显示标题「AI 学习助手」，调用 `/api/health` 并显示后端正常或异常。
同源请求不经过跨域，最不容易被浏览器设置、扩展或安全软件干扰。
页面的「后端地址」一栏会显示 `http://127.0.0.1:8000（同源）`。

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

### 后端关闭时的表现

页面会显示红色「后端异常：…」，并在 5 秒超时内给出结论，**不会无限等待**。
失败原因会尽量说清是超时、连接不上，还是后端返回了错误状态码。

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
..\.venv\Scripts\python.exe -m pytest tests/test_health.py
```

自动测试不依赖真实模型、真实网络或真实 API Key。

## 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST` | `127.0.0.1` | 服务监听地址 |
| `APP_PORT` | `8000` | 服务监听端口 |
| `LOG_LEVEL` | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` |
| `DATABASE_PATH` | `data/app.db` | 预留，至今不创建业务表 |
| `LOCAL_LLM_BASE_URL` | `http://127.0.0.1:8080/v1` | 本地 llama-server 的 OpenAI-compatible 地址 |
| `LOCAL_LLM_MODEL` | `Qwen3.5-4B-Q4_K_M` | 本地模型名，会随请求一起发给 llama-server |
| `LOCAL_LLM_TIMEOUT_SECONDS` | `120` | 单次调用超时（1~600 秒） |
| `LOCAL_LLM_MAX_TOKENS` | `1024` | 单次生成上限（1~8192） |
| `LOCAL_LLM_TEMPERATURE` | `0.7` | 采样温度（0~2） |
| `LOCAL_LLM_API_KEY` | 空 | 仅当 llama-server 用 `--api-key` 启动时需要，只存服务端 |
| `DEEPSEEK_API_KEY` | 空 | 预留，云端兜底密钥，仅存服务端（V0.2 不调用云端） |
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

**尚未实现**（禁止提前实现）：流式输出（SSE）、会话历史（Session）、SQLite 业务表、
问题分类、Teaching Engine、图片上传、云端 fallback、Guard、登录、Dashboard。

## 版本路线

```text
V0.1 骨架 → V0.2 → V0.3 → V0.4 → V0.5
→ V0.6.1 ~ V0.6.8 → V0.7 → V0.8 → V0.9 → V1.0
```

每次只实现一个版本，详见 `prompts/deepseek-v4.1-flash/`。
