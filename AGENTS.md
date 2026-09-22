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
backend/app/main.py          FastAPI 入口（create_app 工厂 + 前端同源托管）
backend/app/core/            config / logging / errors / frontend / middleware
backend/app/llm/             模型调用层：base（接口）/ local（本地实现）/ errors / provider
backend/app/api/             路由层，按业务域拆分模块
backend/tests/               自动测试
frontend/                    静态页面（无构建步骤，可独立启动，也可由后端托管）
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
- 错误一律抛 `AppError` 或 `HTTPException`，由 `app.core.errors` 统一转成错误响应结构。
- 日志不得包含密码、API Key、完整思考内容或不必要的学生隐私。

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

:: 试一次问答
curl -X POST http://127.0.0.1:8000/api/chat -H "Content-Type: application/json" -d "{\"message\":\"1+1=?\"}"

:: 运行测试
run-tests.bat

:: 仅在需要独立调试前端时启动静态服务器
cd frontend && ..\.venv\Scripts\python.exe -m http.server 5500 --bind 127.0.0.1
```

前端探活地址解析顺序：`?api=` 参数 → `localStorage` → 同源 → `http://127.0.0.1:8000`。
改前端时必须保证两条路径（同源打开、独立服务器打开）都还能显示正常状态。

自动测试**不得**启动真实 llama-server，一律用 `httpx.MockTransport` 或依赖替换。

改动 `.bat` 脚本后必须确认四点：**CRLF 换行、无 BOM、内容为纯 ASCII、首部带
`chcp 65001 >nul`**。否则 `cmd.exe` 会出现「双击一闪而过」、路径解析错误或控制台中文乱码。

## 工作纪律

- 每次只实现一个版本，不得提前实现后续版本功能。
- 完成后必须给出 `00_GLOBAL.md` 规定的完成报告；验收项失败时状态写“当前版本未完成”。
- Git commit 与 tag 仅在用户明确授权后执行，否则只给建议命令。
