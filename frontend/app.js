/**
 * AI 学习助手 · 前端聊天客户端（V0.3）。
 *
 * 职责：
 *   1. 解析后端地址（`?api=` → localStorage → 同源 → http://127.0.0.1:8000），
 *      并探活 `/api/health` 显示后端状态；
 *   2. 把学生的问题 POST 到 `/api/chat/stream`，用 fetch + ReadableStream
 *      逐块解析 SSE（不用 EventSource：它只支持 GET，而我们要发 JSON）；
 *   3. 把 `delta` 事件逐步渲染成消息内容，支持基础 Markdown；
 *   4. 支持「停止生成」（AbortController）、错误提示与自动重探后端。
 *
 * 为什么不用 EventSource：EventSource 只能发 GET，且无法自定义请求体与
 * 请求头，也无法中途 abort。fetch + ReadableStream 两者都能做。
 *
 * 本版本没有会话历史：每次只把当前这一轮消息发给后端，模型看不到上一轮。
 * 这是 V0.3 的既定范围（Session 属于后续版本），不是缺陷。
 */
(function () {
  'use strict';

  var DEFAULT_API_BASE = 'http://127.0.0.1:8000';
  var API_STORAGE_KEY = 'aiStudy.apiBase';
  var HEALTH_TIMEOUT_MS = 5000;
  var PROBE_TIMEOUT_MS = 3000;
  var STREAM_PATH = '/api/chat/stream';

  var TYPING_HTML =
    '<span class="typing" role="status" aria-label="正在生成回答">' +
    '<i></i><i></i><i></i></span>';

  /** 错误码 → 学生/家长看得懂的下一步动作 */
  var ERROR_HINTS = {
    network:
      '连不上后端服务。请确认后端窗口还开着（双击 D:\\AIstudy\\project\\start-backend.bat）。',
    llm_unavailable:
      '本地模型服务没在运行。双击 D:\\AIstudy\\run-qwen3.5-4b-vision.bat，' +
      '等窗口出现 listening 字样后再发一次。',
    llm_timeout:
      '模型这一次超时了（默认 120 秒）。稍等一下再试，或者把问题拆短一点。',
    llm_upstream_error:
      '模型服务返回了异常。看一眼模型服务窗口的日志，确认它还在正常运行。',
    llm_invalid_response: '模型返回的内容无法解析，请重试一次。',
    llm_empty_response: '模型这次没有答上来，请再发一次。',
    llm_upstream_cancelled:
      '模型服务在回答途中断开了。请确认它还在运行，然后重试。',
    validation_error: '问题为空或太长了（最长 4000 字），调整一下再发。',
    stream_incomplete: '回答没有正常结束，请重试。',
    stream_unsupported: '当前浏览器不支持流式读取，请换用较新的浏览器。',
    bad_stream_data: '收到的流式数据无法解析，请重试。',
    internal_error: '后端内部出错了。请看后端窗口的输出，里面会有具体原因。',
  };

  // ---------------------------------------------------------------- DOM

  var logBox = document.getElementById('chat-log');
  var welcome = document.getElementById('welcome');
  var examples = document.getElementById('examples');
  var form = document.getElementById('composer');
  var input = document.getElementById('input');
  var sendButton = document.getElementById('send');
  var stopButton = document.getElementById('stop');
  var statusButton = document.getElementById('backend-status');
  var statusText = document.getElementById('status-text');
  var footerApi = document.getElementById('footer-api');

  var state = {
    apiBase: null,
    streaming: false,
    controller: null,
  };

  var composing = false;

  var markdown =
    window.AIStudyMarkdown || {
      render: function (text) {
        var div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
      },
    };

  // ---------------------------------------------------------------- 后端地址

  function stripTrailingSlash(value) {
    return value.replace(/\/+$/, '');
  }

  function readStoredApiBase() {
    try {
      return window.localStorage.getItem(API_STORAGE_KEY);
    } catch (err) {
      return null; // 隐私模式下 localStorage 不可用
    }
  }

  function rememberApiBase(value) {
    try {
      window.localStorage.setItem(API_STORAGE_KEY, value);
    } catch (err) {
      // 同上，忽略
    }
  }

  function forgetApiBase() {
    try {
      window.localStorage.removeItem(API_STORAGE_KEY);
    } catch (err) {
      // 同上，忽略
    }
  }

  /**
   * 候选后端地址，按优先级排列。
   * 显式指定（`?api=` 或 localStorage）时只返回一个；`?api=auto` 清掉记住的地址。
   */
  function resolveApiCandidates() {
    var fromQuery = new URLSearchParams(window.location.search).get('api');
    var explicit = '';

    if (fromQuery && fromQuery.trim()) {
      explicit = stripTrailingSlash(fromQuery.trim());
      if (explicit.toLowerCase() === 'auto') {
        forgetApiBase();
        explicit = '';
      }
    }

    if (!explicit) {
      var stored = readStoredApiBase();
      if (stored && stored.trim()) {
        explicit = stripTrailingSlash(stored.trim());
      }
    }

    if (explicit) {
      rememberApiBase(explicit);
      return [explicit];
    }

    var candidates = [];
    var protocol = window.location.protocol;
    if (protocol === 'http:' || protocol === 'https:') {
      candidates.push(window.location.origin);
    }
    if (candidates.indexOf(DEFAULT_API_BASE) === -1) {
      candidates.push(DEFAULT_API_BASE);
    }
    return candidates;
  }

  function apiBaseFor() {
    return state.apiBase || DEFAULT_API_BASE;
  }

  function describeBase(base) {
    return base === window.location.origin ? base + '（同源）' : base;
  }

  // ---------------------------------------------------------------- 后端状态

  async function checkHealth(base, timeoutMs) {
    var controller = new AbortController();
    var timer = window.setTimeout(function () {
      controller.abort();
    }, timeoutMs);

    try {
      var response = await fetch(base + '/api/health', {
        method: 'GET',
        headers: { Accept: 'application/json' },
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!response.ok) {
        throw new Error('后端返回 HTTP ' + response.status);
      }
      var payload = await response.json();
      if (!payload || payload.status !== 'ok') {
        throw new Error('后端状态异常');
      }
      return payload;
    } finally {
      window.clearTimeout(timer);
    }
  }

  function setFooter(base, version) {
    footerApi.textContent = describeBase(base) + (version ? ' · v' + version : '');
  }

  async function refreshHealth() {
    var candidates = resolveApiCandidates();

    statusButton.dataset.state = 'checking';
    statusText.textContent = '检查中';

    for (var index = 0; index < candidates.length; index += 1) {
      var base = candidates[index];
      var isLast = index === candidates.length - 1;
      try {
        var payload = await checkHealth(
          base,
          isLast ? HEALTH_TIMEOUT_MS : PROBE_TIMEOUT_MS
        );
        state.apiBase = base;
        statusButton.dataset.state = 'ok';
        statusText.textContent = '后端正常';
        statusButton.title =
          '点击重新检查 · ' + describeBase(base) + ' · v' + (payload.version || '-');
        setFooter(base, payload.version);
        return;
      } catch (error) {
        // 试下一个候选
      }
    }

    state.apiBase = candidates.length ? candidates[0] : DEFAULT_API_BASE;
    statusButton.dataset.state = 'error';
    statusText.textContent = '后端未连接';
    statusButton.title = '点击重新检查后端';
    setFooter(state.apiBase, null);
  }

  // ---------------------------------------------------------------- 消息区

  function atBottom() {
    return logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 72;
  }

  function scrollToBottom() {
    logBox.scrollTop = logBox.scrollHeight;
  }

  function hideWelcome() {
    if (welcome && welcome.parentNode) {
      welcome.parentNode.removeChild(welcome);
      welcome = null;
    }
  }

  function createBubble(role) {
    var wrapper = document.createElement('div');
    wrapper.className = 'message message-' + role;

    var body = document.createElement('div');
    body.className = 'message-body';
    if (role === 'assistant') {
      body.className += ' md-body';
    }

    wrapper.appendChild(body);
    logBox.appendChild(wrapper);
    return { wrapper: wrapper, body: body };
  }

  function appendUserMessage(text) {
    var bubble = createBubble('user');
    bubble.body.textContent = text;
    scrollToBottom();
    return bubble;
  }

  function appendNotice(wrapper, text, kind) {
    var note = document.createElement('p');
    note.className = 'message-notice' + (kind ? ' message-notice-' + kind : '');
    note.textContent = text;
    wrapper.appendChild(note);
    scrollToBottom();
  }

  // ---------------------------------------------------------------- 流式读取

  function chatError(code, message, details) {
    var error = new Error(message);
    error.chatCode = code;
    error.details = details || null;
    return error;
  }

  function describeChatError(error) {
    if (error && error.chatCode) {
      return {
        code: error.chatCode,
        text: ERROR_HINTS[error.chatCode] || error.message || '生成失败',
      };
    }
    if (!error) {
      return { code: 'unknown', text: '未知错误' };
    }
    if (error.name === 'TypeError') {
      // fetch 抛 TypeError 基本都是连不上或跨域被拦
      return { code: 'network', text: ERROR_HINTS.network };
    }
    return { code: 'unknown', text: error.message || '未知错误' };
  }

  /**
   * 逐块读取 SSE 响应体。
   *
   * `onEvent(name, payload)` 抛出的异常会向外传播，并主动断开连接，
   * 避免服务端继续白跑一遍生成。
   */
  async function consumeStream(body, onEvent) {
    var reader = body.getReader();
    var decoder = new TextDecoder('utf-8');
    var buffer = '';

    function dispatch(block) {
      var name = '';
      var dataLines = [];
      var lines = block.split('\n');

      for (var index = 0; index < lines.length; index += 1) {
        var line = lines[index];
        if (!line || line.charAt(0) === ':') {
          continue; // 空行与注释行（心跳）
        }
        if (line.indexOf('event:') === 0) {
          name = line.slice(6).trim();
        } else if (line.indexOf('data:') === 0) {
          dataLines.push(line.slice(5).replace(/^ /, ''));
        }
      }

      if (!name) {
        return;
      }

      var payload = {};
      if (dataLines.length) {
        try {
          payload = JSON.parse(dataLines.join('\n'));
        } catch (err) {
          throw chatError('bad_stream_data', '收到的流式数据无法解析');
        }
      }
      onEvent(name, payload || {});
    }

    try {
      while (true) {
        var chunk = await reader.read();
        if (chunk.done) {
          break;
        }
        buffer += decoder.decode(chunk.value, { stream: true });
        buffer = buffer.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

        var boundary = buffer.indexOf('\n\n');
        while (boundary !== -1) {
          var block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          dispatch(block);
          boundary = buffer.indexOf('\n\n');
        }
      }

      buffer += decoder.decode();
      if (buffer.trim()) {
        dispatch(buffer);
      }
    } catch (error) {
      try {
        await reader.cancel();
      } catch (ignored) {
        // 连接可能已经断了
      }
      throw error;
    }
  }

  // ---------------------------------------------------------------- 发送流程

  function setStreaming(value) {
    state.streaming = value;
    sendButton.hidden = value;
    stopButton.hidden = !value;
    document.body.dataset.streaming = value ? '1' : '0';

    if (examples) {
      var buttons = examples.querySelectorAll('.example');
      for (var index = 0; index < buttons.length; index += 1) {
        buttons[index].disabled = value;
      }
    }
  }

  function resetInput() {
    input.value = '';
    autosizeInput();
  }

  function autosizeInput() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 148) + 'px';
  }

  async function sendMessage(text) {
    var message = (text || '').trim();
    if (state.streaming || !message) {
      return;
    }

    hideWelcome();
    appendUserMessage(message);
    resetInput();

    var bubble = createBubble('assistant');
    var raw = '';
    var sawDelta = false;
    var sawDone = false;
    var finishReason = null;
    var finished = false;
    var renderScheduled = false;

    function renderNow() {
      renderScheduled = false;
      if (finished) {
        return;
      }
      var follow = atBottom();
      bubble.body.innerHTML = raw ? markdown.render(raw) : TYPING_HTML;
      if (follow) {
        logBox.scrollTop = logBox.scrollHeight;
      }
    }

    function scheduleRender() {
      if (renderScheduled) {
        return;
      }
      renderScheduled = true;
      window.requestAnimationFrame(renderNow);
    }

    renderNow();
    setStreaming(true);

    var controller = new AbortController();
    state.controller = controller;

    try {
      var response = await fetch(apiBaseFor() + STREAM_PATH, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'text/event-stream',
        },
        body: JSON.stringify({ message: message }),
        signal: controller.signal,
      });

      if (!response.ok) {
        var errorPayload = null;
        try {
          errorPayload = await response.json();
        } catch (err) {
          errorPayload = null;
        }
        var code = errorPayload && errorPayload.error ? errorPayload.error.code : null;
        throw chatError(
          code || 'internal_error',
          (errorPayload && errorPayload.error && errorPayload.error.message) ||
            '后端返回 HTTP ' + response.status,
          errorPayload && errorPayload.error ? errorPayload.error.details : null
        );
      }

      if (!response.body) {
        throw chatError('stream_unsupported', '当前浏览器不支持流式读取');
      }

      await consumeStream(response.body, function (name, payload) {
        if (name === 'delta') {
          if (typeof payload.text === 'string' && payload.text) {
            raw += payload.text;
            sawDelta = true;
            scheduleRender();
          }
          return;
        }
        if (name === 'done') {
          sawDone = true;
          finishReason = payload.finish_reason || null;
          return;
        }
        if (name === 'error') {
          throw chatError(
            payload.code || 'internal_error',
            payload.message || '生成失败',
            payload.details
          );
        }
        // meta：本版本不展示模型信息，忽略即可
      });

      if (!sawDone) {
        throw chatError('stream_incomplete', '回答没有正常结束');
      }

      finished = true;
      bubble.body.innerHTML = raw ? markdown.render(raw) : '';
      if (finishReason === 'length') {
        appendNotice(bubble.wrapper, '回答到长度上限被截断了，可以让我接着讲。');
      } else if (!sawDelta) {
        appendNotice(bubble.wrapper, '模型这次没有给出内容，请再发一次。', 'warn');
      }
    } catch (error) {
      finished = true;

      if (error && error.name === 'AbortError') {
        // 学生点了「停止生成」
        if (raw) {
          bubble.body.innerHTML = markdown.render(raw);
          appendNotice(bubble.wrapper, '已停止生成');
        } else {
          bubble.wrapper.parentNode.removeChild(bubble.wrapper);
        }
      } else {
        var info = describeChatError(error);
        if (raw) {
          bubble.body.innerHTML = markdown.render(raw);
        } else {
          bubble.body.innerHTML = '';
          bubble.wrapper.classList.add('message-failed');
        }
        appendNotice(bubble.wrapper, info.text, 'error');
        refreshHealth();
      }
    } finally {
      setStreaming(false);
      state.controller = null;
    }
  }

  function stopStreaming() {
    if (state.controller) {
      state.controller.abort();
    }
  }

  // ---------------------------------------------------------------- 事件绑定

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    if (state.streaming) {
      return;
    }
    sendMessage(input.value);
  });

  input.addEventListener('compositionstart', function () {
    composing = true;
  });

  input.addEventListener('compositionend', function () {
    composing = false;
  });

  input.addEventListener('input', autosizeInput);

  input.addEventListener('keydown', function (event) {
    if (event.key !== 'Enter') {
      return;
    }
    // 中文输入法选词时的回车不能当成发送
    if (event.shiftKey || event.isComposing || composing) {
      return;
    }
    event.preventDefault();
    if (state.streaming) {
      return;
    }
    sendMessage(input.value);
  });

  stopButton.addEventListener('click', stopStreaming);
  statusButton.addEventListener('click', refreshHealth);

  if (examples) {
    examples.addEventListener('click', function (event) {
      var button = event.target.closest ? event.target.closest('.example') : null;
      if (!button || state.streaming) {
        return;
      }
      sendMessage(button.getAttribute('data-question') || button.textContent);
    });
  }

  // ---------------------------------------------------------------- 初始化

  autosizeInput();
  refreshHealth();
})();
