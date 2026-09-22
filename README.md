# AI 学习助手

面向小学五年级至高中阶段学生的学习工具与学习教练。当前版本 **V0.1 项目骨架**：
能启动、能测试、前后端职责清楚，**不接入模型，不建业务数据库表**。

## 目录结构

```text
project/
├── setup-env.bat             一键：建/修虚拟环境 + 装依赖
├── start-backend.bat         一键：启动后端
├── start-frontend.bat        一键：启动前端
├── run-tests.bat             一键：运行测试
├── AGENTS.md                 AI 助手的仓库约定（改代码前先读）
├── .env.example              环境变量示例（不含真实密钥）
├── backend/
│   ├── app/
│   │   ├── main.py           FastAPI 入口，create_app() 工厂 + uvicorn 启动
│   │   ├── core/
│   │   │   ├── config.py     基于环境变量的配置系统
│   │   │   ├── logging.py    统一日志
│   │   │   ├── errors.py     统一错误响应结构 + 全局异常处理器
│   │   │   └── middleware.py request_id / 访问日志中间件
│   │   └── api/health.py     GET /api/health
│   ├── tests/                自动测试（health / 错误结构 / 配置）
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
| `start-backend.bat` | 启动后端 → <http://127.0.0.1:8000> |
| `start-frontend.bat` | 启动前端 → <http://127.0.0.1:5500> |
| `run-tests.bat` | 运行后端测试 |

首次使用顺序：`setup-env.bat` → `start-backend.bat` → `start-frontend.bat`。
两个启动窗口都要保持开着，`Ctrl+C` 停止。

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

- 健康检查：<http://127.0.0.1:8000/api/health>
- 接口文档：<http://127.0.0.1:8000/docs>

预期响应：

```json
{ "status": "ok", "version": "0.1.0", "service": "ai-study-companion" }
```

## 前端启动

前端与后端解耦，用任意静态服务器托管即可：

```cmd
cd frontend
python -m http.server 5500 --bind 127.0.0.1
```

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

浏览器打开 <http://127.0.0.1:5500>，页面会：
显示标题「AI 学习助手」，调用后端 `/api/health`，并显示后端正常或异常。
后端未启动时会在 5 秒超时内提示异常，**不会无限等待**。

指定后端地址（可选）：

```text
http://127.0.0.1:5500/?api=http://192.168.1.10:8000
```

该值会写入 `localStorage`，后续访问自动生效。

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
| `DATABASE_PATH` | `data/app.db` | 预留，V0.1 不创建业务表 |
| `LOCAL_LLM_BASE_URL` | `http://127.0.0.1:8080/v1` | 预留，本地 llama-server 地址 |
| `LOCAL_LLM_MODEL` | `Qwen3.5-4B-Q4_K_M` | 预留，本地模型名 |
| `DEEPSEEK_API_KEY` | 空 | 预留，云端兜底密钥，仅存服务端 |
| `CORS_ALLOW_ORIGINS` | `*` | 允许的前端来源，逗号分隔 |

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

> `user.name` / `user.email` **尚未设置**，未设置前 `git commit` 会报
> “Please tell me who you are”。设置方法：
> ```cmd
> git config --global user.name  "你的名字"
> git config --global user.email "你的邮箱"
> ```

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

## V0.1 明确未实现

LLM 调用、聊天接口、SQLite 业务表、Teaching Engine、DeepSeek 集成、登录、
Dashboard、内容安全过滤。这些属于后续版本，请勿在本版本提前实现。

## 版本路线

```text
V0.1 骨架 → V0.2 → V0.3 → V0.4 → V0.5
→ V0.6.1 ~ V0.6.8 → V0.7 → V0.8 → V0.9 → V1.0
```

每次只实现一个版本，详见 `prompts/deepseek-v4.1-flash/`。
