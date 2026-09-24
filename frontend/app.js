/**
 * AI 学习助手 · 前端聊天客户端（V0.4）。
 *
 * 职责：
 *   1. 解析后端地址（`?api=` → localStorage → 同源 → http://127.0.0.1:8000），
 *      并探活 `/api/health` 显示后端状态；
 *   2. 学习 Session：点「开始学习」先只选科目（**不立刻建后端记录**），
 *      等**第一次发出消息**时才 `POST /api/sessions` 真正创建；
 *      「结束本次学习」→ `POST /api/sessions/{id}/end`；
 *      重新打开页面时用 `GET /api/sessions/{id}/messages` 恢复记录；
 *   3. 把学生的问题 POST 到 `/api/chat/stream`，用 fetch + ReadableStream
 *      逐块解析 SSE（不用 EventSource：它只支持 GET，而我们要发 JSON）；
 *   4. 把 `delta` 事件逐步渲染成消息内容，支持基础 Markdown；
 *   5. 支持「停止生成」（AbortController）、错误提示与自动重探后端；
 *   6. 「新题」（V0.6.6）：`POST /api/sessions/{id}/teaching/reset`，
 *      放弃当前这道题回到空闲。**只动教学状态**，不改已保存的记录，
 *      也不清空屏幕上的对话（那不是重置，是抹掉历史）。
 *   7. 「错题分析」（V0.6.7）：第二个顶层入口。上传一张错题照片 →
 *      后端多模态识别 → 学生核对（题干与疑似错误步骤可以直接改）、
 *      多题时挑一道 → 确认后进入引导问答。等待图片由**后端阶段**驱动
 *      （`AWAITING_IMAGE`），界面上不会出现"模型在用文字假装等图片"。
 *
 * 「0 条记录不保存」在前端的两处落点
 * ----------------------------------
 * - **延迟创建**：选了科目但一条都没问时不建后端记录，数据库里就不会留下
 *   一个 0 条消息的空壳；
 * - **延迟记住**：`session_id` 只在**第一个回合确认落库之后**才写进
 *   localStorage，所以「建了记录但第一条就失败」的那种也不会在刷新后被
 *   恢复成一段空白对话（后端启动时还会全库清掉这类空 Session）。
 *
 * 学生身份：V0.4 没有登录。首次打开时生成一个随机 id 存在 localStorage，
 * 之后每个 /api 请求都带 `X-Student-Id` 请求头，后端按需建立 students 行。
 * 这只是一个「同一台设备」的匿名标识，不是账号，也没有密码。
 *
 * 会话历史仍然不发回给模型：本版本只是把每一轮存下来供页面恢复显示，
 * 模型依然只看到当前这一轮（多轮上下文属于后续版本）。
 */
(function () {
  'use strict';

  var DEFAULT_API_BASE = 'http://127.0.0.1:8000';
  var API_STORAGE_KEY = 'aiStudy.apiBase';
  var SESSION_STORAGE_KEY = 'aiStudy.sessionId';
  var STUDENT_STORAGE_KEY = 'aiStudy.studentId';
  var STUDENT_HEADER = 'X-Student-Id';
  var HEALTH_TIMEOUT_MS = 5000;
  var PROBE_TIMEOUT_MS = 3000;
  var STREAM_PATH = '/api/chat/stream';
  var SESSIONS_PATH = '/api/sessions';
  /** 「新题」：重置教学状态（V0.6.6）。只动教学状态，不碰消息。 */
  var TEACHING_RESET_SUFFIX = '/teaching/reset';

  /** 错题分析（V0.6.7） */
  var MISTAKE_WORKFLOWS_PATH = '/api/mistake/workflows';
  /** 与后端默认上限一致：前端先挡一道，省得白传十几兆再被拒 */
  var MAX_MISTAKE_IMAGE_BYTES = 10 * 1024 * 1024;
  /** 只允许这三种；真实类型仍以文件头为准（后端会交叉核对） */
  var MISTAKE_ACCEPT_TYPES = ['image/png', 'image/jpeg', 'image/webp'];

  /** 科目代码 → 中文名（后端也会返回 subject_label，这里只作兜底） */
  var SUBJECT_LABELS = {
    math: '数学',
    chinese: '语文',
    english: '英语',
    other: '其他',
  };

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
    session_not_found:
      '这段学习记录已经不在了（可能数据库被重置）。点「开始学习」开一段新的。',
    session_finished:
      '本次学习已经结束了。点「开始学习」开一段新的，之前的记录不会被改动。',
    session_forbidden: '这段学习记录不属于当前设备，无法读写。',
    invalid_student_id:
      '本机标识不合法。清除这个站点的浏览器数据后刷新页面即可恢复。',
    storage_error: '后端读写数据库失败。请看后端窗口的输出，里面会有具体原因。',
    internal_error: '后端内部出错了。请看后端窗口的输出，里面会有具体原因。',
    // 错题分析（V0.6.7）
    mistake_workflow_not_found:
      '这次错题分析已经不在了（可能被清理过）。点「选择图片」重新开始一次。',
    mistake_workflow_forbidden: '这次错题分析不属于当前设备，无法操作。',
    mistake_stage_conflict:
      '这一步的顺序不对。先按上面的提示完成当前步骤，再试下一步。',
    image_type_not_allowed: '这个文件不是支持的图片，请选 PNG / JPG / WebP 格式的照片。',
    image_too_large: '图片太大了（上限 10 MB），压缩一下或者拍得小一点再传。',
    empty_image: '这个文件是空的，请重新选择一张图片。',
    corrupted_image: '这张图片好像没有传完，或者已经损坏了，请重新拍一张。',
    invalid_extraction: '识别结果没能解析出结构，请换一张更清晰的照片再试。',
    vision_unavailable:
      '图片识别暂时用不了。可以重新上传一张，或者自己核对上面的文字后继续。',
    invalid_question_selection: '请先选一道要讲的题。',
  };

  /** 这几种错误说明「本地的 session id 已经作废」，必须清掉本地记录 */
  var DEAD_SESSION_CODES = {
    session_not_found: true,
    session_forbidden: true,
    session_finished: true,
  };

  // ---------------------------------------------------------------- DOM

  var logBox = document.getElementById('chat-log');
  var welcome = document.getElementById('welcome');
  var welcomeNote = document.getElementById('welcome-note');
  var examples = document.getElementById('examples');
  var form = document.getElementById('composer');
  var input = document.getElementById('input');
  var sendButton = document.getElementById('send');
  var stopButton = document.getElementById('stop');
  var statusButton = document.getElementById('backend-status');
  var statusText = document.getElementById('status-text');
  var footerApi = document.getElementById('footer-api');
  var sessionBar = document.getElementById('session-bar');
  var sessionText = document.getElementById('session-text');
  var startButton = document.getElementById('start-session');
  var newQuestionButton = document.getElementById('new-question');
  var endButton = document.getElementById('end-session');
  var subjectPicker = document.getElementById('subject-picker');

  // 顶层入口与错题分析面板（V0.6.7）
  var modeTabs = document.getElementById('mode-tabs');
  var mistakePanel = document.getElementById('mistake-panel');
  var mistakeUploadStep = document.getElementById('mistake-upload-step');
  var mistakeResultStep = document.getElementById('mistake-result-step');
  var mistakeTitle = document.getElementById('mistake-title');
  var mistakeHint = document.getElementById('mistake-hint');
  var mistakePick = document.getElementById('mistake-pick');
  var mistakeFile = document.getElementById('mistake-file');
  var mistakePreview = document.getElementById('mistake-preview');
  var mistakeQuestions = document.getElementById('mistake-questions');
  var mistakeResultHint = document.getElementById('mistake-result-hint');
  var mistakeConfirm = document.getElementById('mistake-confirm');
  var mistakeRetry = document.getElementById('mistake-retry');
  var mistakeAbandon = document.getElementById('mistake-abandon');
  var mistakeAbandon2 = document.getElementById('mistake-abandon-2');
  var mistakeStatus = document.getElementById('mistake-status');

  var state = {
    apiBase: null,
    streaming: false,
    controller: null,
    studentId: '',
    // 已经和后端对上的那段学习（session_id 会随每轮问答发上去）
    sessionId: null,
    // 只选了科目、还没发出第一条消息时，科目先放在这里（**只在内存里**）
    pendingSubject: null,
    session: null,
    // 这段学习的 id 是否已经写进 localStorage（0 条消息时不写）
    sessionPersisted: false,
    // 顶层入口：'chat'（学习问答）/ 'mistake'（错题分析）
    mode: 'chat',
    // 当前错题分析（后端返回的完整状态）；还没开始时为 null
    mistake: null,
    // 面板正在等后端（上传 / 识别 / 确认），期间禁止重复操作
    mistakeBusy: false,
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

  // ---------------------------------------------------------------- 本地存储

  function readStored(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (err) {
      return null; // 隐私模式下 localStorage 不可用
    }
  }

  function writeStored(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (err) {
      // 同上，忽略
    }
  }

  function removeStored(key) {
    try {
      window.localStorage.removeItem(key);
    } catch (err) {
      // 同上，忽略
    }
  }

  function randomHex(bytes) {
    var array = new Uint8Array(bytes);
    if (window.crypto && window.crypto.getRandomValues) {
      window.crypto.getRandomValues(array);
    } else {
      for (var index = 0; index < bytes; index += 1) {
        array[index] = Math.floor(Math.random() * 256);
      }
    }
    var out = '';
    for (var cursor = 0; cursor < array.length; cursor += 1) {
      out += ('0' + array[cursor].toString(16)).slice(-2);
    }
    return out;
  }

  /** 本机匿名学生标识：只生成一次，之后一直复用。 */
  function ensureStudentId() {
    var existing = readStored(STUDENT_STORAGE_KEY);
    if (existing && existing.trim()) {
      return existing.trim();
    }
    var value = 'stu-' + randomHex(16);
    writeStored(STUDENT_STORAGE_KEY, value);
    return value;
  }

  function studentHeaders(extra) {
    var headers = extra || {};
    headers[STUDENT_HEADER] = state.studentId;
    return headers;
  }

  // ---------------------------------------------------------------- 后端地址

  function stripTrailingSlash(value) {
    return value.replace(/\/+$/, '');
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
        removeStored(API_STORAGE_KEY);
        explicit = '';
      }
    }

    if (!explicit) {
      var stored = readStored(API_STORAGE_KEY);
      if (stored && stored.trim()) {
        explicit = stripTrailingSlash(stored.trim());
      }
    }

    if (explicit) {
      writeStored(API_STORAGE_KEY, explicit);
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

  function showWelcome(visible) {
    if (welcome) {
      welcome.hidden = !visible;
    }
  }

  function showWelcomeNote(text, kind) {
    if (!welcomeNote) {
      return;
    }
    welcomeNote.textContent = text;
    welcomeNote.className = 'welcome-note' + (kind === 'error' ? ' welcome-note-error' : '');
    welcomeNote.hidden = false;
    showWelcome(true);
  }

  function hideWelcomeNote() {
    if (welcomeNote) {
      welcomeNote.hidden = true;
      welcomeNote.textContent = '';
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
    showWelcome(false);
    logBox.appendChild(wrapper);
    return { wrapper: wrapper, body: body };
  }

  function appendUserMessage(text) {
    var bubble = createBubble('user');
    bubble.body.textContent = text;
    scrollToBottom();
    return bubble;
  }

  function appendAssistantMessage(text) {
    var bubble = createBubble('assistant');
    bubble.body.innerHTML = text ? markdown.render(text) : '';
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

  function appendSystemNotice(text, kind) {
    var note = document.createElement('p');
    note.className = 'system-notice' + (kind ? ' system-notice-' + kind : '');
    note.textContent = text;
    showWelcome(false);
    logBox.appendChild(note);
    scrollToBottom();
    return note;
  }

  /** 清空消息区，回到欢迎页（开始新一段学习时用） */
  function clearMessages() {
    var nodes = logBox.querySelectorAll('.message, .system-notice');
    for (var index = 0; index < nodes.length; index += 1) {
      nodes[index].parentNode.removeChild(nodes[index]);
    }
    hideWelcomeNote();
    showWelcome(true);
  }

  function renderHistory(messages) {
    clearMessages();
    if (!messages || !messages.length) {
      return;
    }
    for (var index = 0; index < messages.length; index += 1) {
      var message = messages[index];
      if (message.role === 'user') {
        appendUserMessage(message.content);
      } else {
        appendAssistantMessage(message.content);
      }
    }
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
        text: ERROR_HINTS[error.chatCode] || error.message || '操作失败',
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

  function isDeadSession(code) {
    return Boolean(code && DEAD_SESSION_CODES[code]);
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

  // ---------------------------------------------------------------- 学习 Session

  function setButtonBusy(value) {
    startButton.disabled = value;
    endButton.disabled = value;
    if (newQuestionButton) {
      newQuestionButton.disabled = value;
    }
  }

  function renderSessionBar() {
    var active = Boolean(state.sessionId);
    var started = active || Boolean(state.pendingSubject);

    startButton.hidden = started;
    endButton.hidden = !started;
    // 「新题」只在真的有一段进行中的学习、且有东西可放弃时出现
    if (newQuestionButton) {
      newQuestionButton.hidden = !active;
    }
    subjectPicker.hidden = true;
    startButton.setAttribute('aria-expanded', 'false');

    if (!started) {
      sessionBar.dataset.state = 'idle';
      sessionText.textContent = '未开始学习 · 这次的问答不会被保存';
      return;
    }

    var code = state.session ? state.session.subject : state.pendingSubject;
    var subject = state.session
      ? state.session.subject_label || SUBJECT_LABELS[code] || '学习中'
      : SUBJECT_LABELS[code] || '学习中';

    if (!active) {
      // 只选了科目：后端还不知道这段学习，刷新页面就会回到「未开始学习」
      sessionBar.dataset.state = 'pending';
      sessionText.textContent =
        '准备学习：' + subject + ' · 发出第一条消息后才会保存';
      return;
    }

    sessionBar.dataset.state = 'active';
    var saved =
      state.session && typeof state.session.message_count === 'number'
        ? state.session.message_count
        : null;
    // 一条都没保存时换一种说法：那段内容本来就不该留在库里
    sessionText.textContent = saved
      ? '正在学习：' + subject + '，已保存 ' + saved + ' 条'
      : '正在学习：' + subject + ' · 还没有保存任何内容';
  }

  /** 后端已经建好这段记录；**先不写 localStorage**（0 条消息的记录不该被记住） */
  function adoptSession(session) {
    state.session = session;
    state.sessionId = session.id;
    state.pendingSubject = null;
    renderSessionBar();
  }

  /** 第一个回合确认落库之后，这段学习才值得被记住 */
  function persistSessionId() {
    if (!state.sessionId || state.sessionPersisted) {
      return;
    }
    writeStored(SESSION_STORAGE_KEY, state.sessionId);
    state.sessionPersisted = true;
  }

  function dropSession() {
    state.session = null;
    state.sessionId = null;
    state.pendingSubject = null;
    state.sessionPersisted = false;
    removeStored(SESSION_STORAGE_KEY);
    // 错题分析挂在 session 底下：session 没了，这次分析也就无处可依
    resetMistakeLocally();
    renderMistake();
    renderSessionBar();
  }

  /** 一个回合确认落库之后：更新条数、并让这段学习从此可以被恢复 */
  function noteSavedTurn() {
    if (state.session && typeof state.session.message_count === 'number') {
      state.session.message_count += 2;
    }
    // `done` 的语义是「这一回合已经落库」——到这一刻起它才有内容值得恢复
    persistSessionId();
    renderSessionBar();
  }

  async function apiRequest(path, options) {
    var config = options || {};
    config.headers = studentHeaders(config.headers || {});
    return fetch(apiBaseFor() + path, config);
  }

  async function readApiError(response) {
    var payload = null;
    try {
      payload = await response.json();
    } catch (err) {
      payload = null;
    }
    var info = payload && payload.error ? payload.error : null;
    return chatError(
      (info && info.code) || 'internal_error',
      (info && info.message) || '后端返回 HTTP ' + response.status,
      info ? info.details : null
    );
  }

  async function createSessionRequest(subject) {
    var response = await apiRequest(SESSIONS_PATH, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ subject: subject }),
    });
    if (!response.ok) {
      throw await readApiError(response);
    }
    return response.json();
  }

  async function endSessionRequest(sessionId) {
    var response = await apiRequest(
      SESSIONS_PATH + '/' + encodeURIComponent(sessionId) + '/end',
      { method: 'POST', headers: { Accept: 'application/json' } }
    );
    if (!response.ok) {
      throw await readApiError(response);
    }
    return response.json();
  }

  async function loadSessionMessages(sessionId) {
    var response = await apiRequest(
      SESSIONS_PATH + '/' + encodeURIComponent(sessionId) + '/messages',
      { method: 'GET', headers: { Accept: 'application/json' }, cache: 'no-store' }
    );
    if (!response.ok) {
      throw await readApiError(response);
    }
    return response.json();
  }

  /**
   * 「新题」（V0.6.6）：放弃当前这道题，回到空闲。
   *
   * 幂等；只动教学状态，不碰任何已保存的消息。
   */
  async function resetTeachingStateRequest(sessionId) {
    var response = await apiRequest(
      SESSIONS_PATH + '/' + encodeURIComponent(sessionId) + TEACHING_RESET_SUFFIX,
      { method: 'POST', headers: { Accept: 'application/json' } }
    );
    if (!response.ok) {
      throw await readApiError(response);
    }
    return response.json();
  }

  function openSubjectPicker() {
    subjectPicker.hidden = false;
    startButton.setAttribute('aria-expanded', 'true');
  }

  function closeSubjectPicker() {
    subjectPicker.hidden = true;
    startButton.setAttribute('aria-expanded', 'false');
  }

  /**
   * 「开始学习」：只记下科目，**不立刻建后端记录**。
   *
   * 一条消息都没问的时候，这段学习没有任何内容可恢复。如果在这里就
   * `POST /api/sessions`，数据库里会留下一个 0 条记录的空壳，刷新页面还会
   * 恢复出一段空白对话。所以真正的创建推迟到「发出第一条消息」时
   * （见 `ensureSessionId`）。
   */
  function beginStudy(subject) {
    closeSubjectPicker();
    state.session = null;
    state.sessionId = null;
    state.pendingSubject = subject;
    state.sessionPersisted = false;
    // 换一段学习 = 换一段记录：上一次的错题分析不再适用
    resetMistakeLocally();
    clearMessages();
    renderSessionBar();
    renderMistake();
    appendSystemNotice(
      '开始学习：' +
        (SUBJECT_LABELS[subject] || subject) +
        '。发出第一条消息后，这段问答会保存下来，下次打开还能接着看。',
      'ok'
    );
    input.focus();
  }

  /**
   * 取这一轮要用的 `session_id`。
   *
   * - 已经在同一段学习里 → 直接复用；
   * - 只有「刚点开始学习、还没发过消息」才会真的去建记录；
   * - 建失败（后端不可用等）就把异常抛出去：这一轮不发送，也不会留下空记录。
   */
  async function ensureSessionId() {
    if (state.sessionId) {
      return state.sessionId;
    }
    if (!state.pendingSubject) {
      return null; // 没开始学习：这一轮不保存（与 V0.3 一致）
    }
    var session = await createSessionRequest(state.pendingSubject);
    adoptSession(session);
    return session.id;
  }

  async function finishStudy() {
    if (!state.sessionId) {
      // 只选了科目、一条消息都没发：后端根本没有这段记录，本地清掉即可
      dropSession();
      appendSystemNotice(
        '已取消这次学习，没有需要保存的内容。点「开始学习」可以重新选科目。',
        'ok'
      );
      return;
    }

    var sessionId = state.sessionId;
    setButtonBusy(true);
    try {
      var session = await endSessionRequest(sessionId);
      var saved =
        session && typeof session.message_count === 'number'
          ? session.message_count
          : null;
      dropSession();
      appendSystemNotice(
        saved
          ? '本次学习已结束，记录已保存。点「开始学习」开一段新的。'
          : '本次学习已结束，没有需要保存的内容。点「开始学习」开一段新的。',
        'ok'
      );
    } catch (error) {
      var info = describeChatError(error);
      if (isDeadSession(info.code)) {
        // 服务端说这段记录已经不能用了，本地也别再惦记它
        dropSession();
      }
      appendSystemNotice(info.text, 'error');
    } finally {
      setButtonBusy(state.streaming);
    }
  }

  /**
   * 「新题」：放弃当前这道题，回到空闲，接着可以问下一道。
   *
   * 刻意**不清空屏幕上的对话**：那些消息已经保存在记录里了，抹掉它等于抹历史。
   * 只是插一条分隔提示，让学生知道"从这条往上是一道题，往下是另一道"。
   * 教学状态回到空闲之后，下一条消息会被当成**新题**重新判断策略。
   */
  async function startNewQuestion() {
    if (state.streaming || !state.sessionId) {
      return;
    }

    var sessionId = state.sessionId;
    setButtonBusy(true);
    try {
      await resetTeachingStateRequest(sessionId);
      appendSystemNotice('开始新题：上一道题先放到一边，下面这条会重新判断怎么讲。', 'ok');
      input.focus();
    } catch (error) {
      var info = describeChatError(error);
      if (isDeadSession(info.code)) {
        dropSession();
      }
      appendSystemNotice(info.text, 'error');
    } finally {
      setButtonBusy(state.streaming);
    }
  }

  /**
   * 重新打开页面时恢复当前 Session 的记录。
   *
   * 只有服务端**明确**说「这段记录不存在 / 不属于本机 / 已结束」时才丢弃本地 id；
   * 网络不通、后端没起来这类临时故障必须保留——否则一次抖动就把记录弄丢了。
   *
   * 另外：0 条消息的 Session 不恢复。正常流程下这种 id 根本不会被写进
   * localStorage（要等到第一个回合落库才写），这里兜住旧版本或异常情况
   * 留下的空记录。
   */
  async function restoreSession() {
    var stored = readStored(SESSION_STORAGE_KEY);
    if (!stored || !stored.trim()) {
      renderSessionBar();
      return;
    }

    var sessionId = stored.trim();
    try {
      var payload = await loadSessionMessages(sessionId);
      if (!payload.messages || !payload.messages.length) {
        dropSession();
        showWelcomeNote(
          '上次那段学习没有留下内容，已经清掉了。点「开始学习」开一段新的。',
          'error'
        );
        return;
      }
      state.session = payload.session;
      state.sessionId = sessionId;
      state.sessionPersisted = true;
      renderHistory(payload.messages);
      renderSessionBar();
    } catch (error) {
      var info = describeChatError(error);
      if (isDeadSession(info.code)) {
        dropSession();
        showWelcomeNote(info.text, 'error');
        return;
      }
      state.session = null;
      state.sessionId = sessionId;
      renderSessionBar();
      showWelcomeNote(
        '暂时读不到上次的学习记录（' + info.text + '）点右上角可以重新检查后端。',
        'error'
      );
    }
  }

  // ---------------------------------------------------------------- 错题分析

  var UPLOAD_HINT =
    '支持 PNG / JPG / WebP，单张不超过 10 MB。一张图里有几道题都可以，识别完你自己挑一道。';

  function mistakeApi(path, options) {
    var config = options || {};
    config.headers = studentHeaders(config.headers || {});
    return fetch(apiBaseFor() + MISTAKE_WORKFLOWS_PATH + path, config);
  }

  function setMistakeStatus(text, kind) {
    if (!mistakeStatus) {
      return;
    }
    if (!text) {
      mistakeStatus.hidden = true;
      mistakeStatus.textContent = '';
      return;
    }
    mistakeStatus.textContent = text;
    mistakeStatus.className = 'mistake-status' + (kind ? ' mistake-status-' + kind : '');
    mistakeStatus.hidden = false;
  }

  function setMistakeBusy(value) {
    state.mistakeBusy = Boolean(value);
    var buttons = [mistakeConfirm, mistakeRetry, mistakeAbandon, mistakeAbandon2];
    for (var index = 0; index < buttons.length; index += 1) {
      if (buttons[index]) {
        buttons[index].disabled = state.mistakeBusy;
      }
    }
  }

  /**
   * 切顶层入口。
   *
   * 错题分析同样要挂在**一段学习记录**上（消息与教学状态都在它下面），
   * 所以还没开始学习时会先把科目选择器摆出来——选完科目再传图。
   */
  function setMode(mode) {
    state.mode = mode === 'mistake' ? 'mistake' : 'chat';

    if (modeTabs) {
      var tabs = modeTabs.querySelectorAll('.mode-tab');
      for (var index = 0; index < tabs.length; index += 1) {
        var isActive = tabs[index].getAttribute('data-mode') === state.mode;
        tabs[index].className = 'mode-tab' + (isActive ? ' mode-tab-active' : '');
        tabs[index].setAttribute('aria-selected', isActive ? 'true' : 'false');
      }
    }

    if (state.mode === 'mistake') {
      renderMistake();
      if (!state.sessionId && !state.pendingSubject) {
        setMistakeStatus('先在下面选一个科目，再上传错题照片。', 'warn');
        openSubjectPicker();
      }
    } else {
      mistakePanel.hidden = true;
      closeSubjectPicker();
    }
  }

  function showUploadStep(title, hint, disablePick, showAbandon) {
    mistakeTitle.textContent = title;
    mistakeHint.textContent = hint;
    mistakePick.hidden = Boolean(disablePick);
    mistakeFile.disabled = Boolean(disablePick);
    mistakeAbandon.hidden = !showAbandon;
  }

  /** 按后端给的阶段渲染面板——**等待图片由阶段驱动**，不靠文字模拟。 */
  function renderMistake() {
    if (!mistakePanel) {
      return;
    }
    if (state.mode !== 'mistake') {
      mistakePanel.hidden = true;
      return;
    }
    mistakePanel.hidden = false;

    if (state.mistakeBusy) {
      showUploadStep('正在处理…', '本地 CPU 上大概要一分钟左右，请稍等。', true, true);
      return;
    }

    var workflow = state.mistake;
    if (!workflow) {
      mistakeResultStep.hidden = true;
      mistakeUploadStep.hidden = false;
      showUploadStep('拍一张错题照片', UPLOAD_HINT, false, false);
      return;
    }

    if (workflow.stage === 'AWAITING_CONFIRMATION') {
      mistakeUploadStep.hidden = true;
      mistakeResultStep.hidden = false;
      renderMistakeQuestions(workflow);
      return;
    }

    mistakeResultStep.hidden = true;
    mistakeUploadStep.hidden = false;

    if (workflow.stage === 'EXTRACTING') {
      showUploadStep('正在识别这张图…', '请稍等，别关页面。', true, true);
    } else if (workflow.stage === 'GUIDING') {
      showUploadStep(
        '正在讲这道错题',
        '直接在下面输入你的想法。讲完了点「结束这次分析」。',
        true,
        true
      );
    } else if (workflow.stage === 'SOLVED' || workflow.stage === 'ABANDONED') {
      showUploadStep(
        workflow.stage_label,
        '这次分析已经结束。点「选择图片」可以再开一次。',
        false,
        false
      );
    } else {
      showUploadStep('拍一张错题照片', UPLOAD_HINT, false, false);
    }
  }

  function makeField(labelText, fieldName, value, rows) {
    var wrap = document.createElement('div');
    wrap.className = 'mistake-field';

    var label = document.createElement('span');
    label.className = 'mistake-field-label';
    label.textContent = labelText;

    var area = document.createElement('textarea');
    area.className = 'mistake-input';
    area.rows = rows || 2;
    area.value = value;
    area.setAttribute('data-field', fieldName);

    wrap.appendChild(label);
    wrap.appendChild(area);
    return wrap;
  }

  function makeReadonly(text) {
    var box = document.createElement('div');
    box.className = 'mistake-readonly';
    box.textContent = text;
    return box;
  }

  function markSelectedCard() {
    var cards = mistakeQuestions.querySelectorAll('.mistake-card');
    for (var index = 0; index < cards.length; index += 1) {
      var input = cards[index].querySelector('input[type="radio"]');
      cards[index].className =
        'mistake-card' + (input && input.checked ? ' mistake-card-selected' : '');
    }
  }

  /**
   * 画识别结果。
   *
   * 只有**题干**与**最早出错的那一步**可编辑：这两处决定"讲什么题、从哪一步讲"，
   * 学生看错了最该改它们。步骤、答案、批改痕迹只做展示——允许改反而会让人
   * 以为"改了就等于做对了"，而那不是这次分析要解决的事。
   */
  function renderMistakeQuestions(workflow) {
    var extraction = workflow.extraction || {};
    var questions = extraction.questions || [];
    var lowIndexes = extraction.low_confidence_indexes || [];
    var lowSet = {};
    for (var cursor = 0; cursor < lowIndexes.length; cursor += 1) {
      lowSet[lowIndexes[cursor]] = true;
    }

    mistakeResultHint.textContent =
      questions.length > 1
        ? '这张图里有 ' + questions.length + ' 道题。挑一道要讲的，确认后我只讲这一道。'
        : '看看题干和你写的步骤对不对。题干可以直接改，确认之后我就按这道题来问。';

    mistakeQuestions.innerHTML = '';

    for (var index = 0; index < questions.length; index += 1) {
      var question = questions[index];
      var card = document.createElement('div');
      card.className = 'mistake-card';
      card.setAttribute('data-index', String(index));

      var head = document.createElement('label');
      head.className = 'mistake-card-head';

      var radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'mistake-question';
      radio.value = String(index);
      if (questions.length === 1 || index === workflow.selected_index) {
        radio.checked = true;
      }
      radio.addEventListener('change', markSelectedCard);
      head.appendChild(radio);

      var headText = document.createElement('span');
      headText.textContent =
        '第 ' + (index + 1) + ' 题' + (lowSet[index] ? ' · 识别把握不大，请核对' : '');
      head.appendChild(headText);
      card.appendChild(head);

      card.appendChild(
        makeField('题干', 'question_text', question.question_text || '', 2)
      );

      var steps = question.student_steps || [];
      if (steps.length) {
        card.appendChild(makeReadonly('你写的步骤：' + steps.join('  →  ')));
      }
      if (question.student_answer) {
        card.appendChild(makeReadonly('你写的答案：' + question.student_answer));
      }
      var marks = question.teacher_marks || [];
      if (marks.length) {
        card.appendChild(makeReadonly('老师的批改：' + marks.join('；')));
      }

      card.appendChild(
        makeField(
          '最早出错的那一步（看不出就留空）',
          'suspected_error_step',
          question.suspected_error_step || '',
          2
        )
      );

      var confidence =
        typeof question.confidence === 'number' ? question.confidence : 0;
      var meta = document.createElement('div');
      meta.className = 'mistake-meta';
      // 识别没给把握（缺字段按 0 处理）时不说"0%"——那像是算错了；
      // 如实说"没给出"，反正上面的标题已经提示"请核对"。
      meta.textContent =
        (confidence > 0
          ? '识别把握 ' + Math.round(confidence * 100) + '%'
          : '识别把握：识别没有给出') +
        (question.error_type ? ' · 判断的错误类型：' + question.error_type : '');
      card.appendChild(meta);

      mistakeQuestions.appendChild(card);
    }

    markSelectedCard();
  }

  function selectedMistakeIndex() {
    var input = mistakeQuestions.querySelector('input[name="mistake-question"]:checked');
    return input ? parseInt(input.value, 10) : null;
  }

  /** 以识别结果为底，覆盖学生在文本框里改过的字段。 */
  function collectMistakeQuestions() {
    var extraction = state.mistake && state.mistake.extraction;
    var origin = (extraction && extraction.questions) || [];
    var cards = mistakeQuestions.querySelectorAll('.mistake-card');
    var out = [];

    for (var index = 0; index < cards.length; index += 1) {
      var base = origin[index] || {};
      var item = {
        question_text: base.question_text || '',
        student_steps: base.student_steps || [],
        student_answer: base.student_answer || '',
        teacher_marks: base.teacher_marks || [],
        suspected_error_step: base.suspected_error_step || '',
        error_type: base.error_type || '',
        confidence: typeof base.confidence === 'number' ? base.confidence : 0,
      };
      var fields = cards[index].querySelectorAll('[data-field]');
      for (var cursor = 0; cursor < fields.length; cursor += 1) {
        item[fields[cursor].getAttribute('data-field')] = fields[cursor].value;
      }
      out.push(item);
    }
    return out;
  }

  /** 学生是否真的动过可编辑的两个字段（没动就不必声称"人工修正"）。 */
  function mistakeQuestionsEdited(list) {
    var extraction = state.mistake && state.mistake.extraction;
    var origin = (extraction && extraction.questions) || [];
    if (list.length !== origin.length) {
      return true;
    }
    for (var index = 0; index < list.length; index += 1) {
      if ((list[index].question_text || '') !== (origin[index].question_text || '')) {
        return true;
      }
      if (
        (list[index].suspected_error_step || '') !==
        (origin[index].suspected_error_step || '')
      ) {
        return true;
      }
    }
    return false;
  }

  function readFileAsBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var result = String(reader.result || '');
        var comma = result.indexOf(',');
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = function () {
        reject(chatError('corrupted_image', '图片读取失败，请换一张试试'));
      };
      reader.readAsDataURL(file);
    });
  }

  async function startMistakeWorkflowRequest(sessionId) {
    var response = await mistakeApi('', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ session_id: sessionId }),
    });
    if (!response.ok) {
      throw await readApiError(response);
    }
    return response.json();
  }

  async function uploadMistakeImageRequest(workflowId, body) {
    var response = await mistakeApi('/' + encodeURIComponent(workflowId) + '/image', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      throw await readApiError(response);
    }
    return response.json();
  }

  /** 选图 → 建记录（首次）→ 上传识别。 */
  async function selectMistakeImage(file) {
    if (!file || state.mistakeBusy || state.streaming) {
      return;
    }
    if (MISTAKE_ACCEPT_TYPES.indexOf(file.type) === -1) {
      setMistakeStatus(ERROR_HINTS.image_type_not_allowed, 'error');
      return;
    }
    if (file.size > MAX_MISTAKE_IMAGE_BYTES) {
      setMistakeStatus(ERROR_HINTS.image_too_large, 'error');
      return;
    }

    hideWelcomeNote();
    mistakePreview.hidden = false;
    mistakePreview.textContent =
      '已选：' + (file.name || '图片') + '（' + Math.round(file.size / 1024) + ' KB）';

    setMistakeBusy(true);
    renderMistake();
    setMistakeStatus('正在识别这张图…本地 CPU 上大概要一分钟左右。', 'warn');

    try {
      var sessionId = state.sessionId;
      if (!sessionId) {
        if (!state.pendingSubject) {
          setMistakeStatus('先在下面选一个科目，再上传错题照片。', 'warn');
          openSubjectPicker();
          return;
        }
        sessionId = await ensureSessionId();
      }

      if (!state.mistake) {
        state.mistake = await startMistakeWorkflowRequest(sessionId);
      }

      var base64 = await readFileAsBase64(file);
      var workflow = await uploadMistakeImageRequest(state.mistake.id, {
        image_base64: base64,
        filename: file.name || '',
        mime_type: file.type || null,
      });
      state.mistake = workflow;

      if (workflow.stage === 'AWAITING_CONFIRMATION') {
        setMistakeStatus('识别完成，请核对下面的内容。', 'ok');
      } else if (workflow.last_error) {
        // 后端把"没认出题目"也当成一种结果返回，这里照原话展示
        setMistakeStatus(workflow.last_error, 'error');
      } else {
        setMistakeStatus('');
      }
    } catch (error) {
      var info = describeChatError(error);
      if (isDeadSession(info.code)) {
        dropSession();
      }
      setMistakeStatus(info.text, 'error');
      refreshHealth();
    } finally {
      setMistakeBusy(false);
      if (mistakeFile) {
        mistakeFile.value = '';
      }
      renderMistake();
    }
  }

  /** 确认（必要时连同修正）并选定一道题。 */
  async function confirmMistake() {
    var workflow = state.mistake;
    if (!workflow || state.mistakeBusy) {
      return;
    }
    if (workflow.stage !== 'AWAITING_CONFIRMATION') {
      setMistakeStatus('现在还不能确认——先上传一张错题照片。', 'warn');
      return;
    }

    var questions = collectMistakeQuestions();
    var index = selectedMistakeIndex();

    if (questions.length > 1 && index === null) {
      setMistakeStatus('这张图里有好几道题，请先选一道要讲的。', 'error');
      return;
    }
    for (var cursor = 0; cursor < questions.length; cursor += 1) {
      if (!String(questions[cursor].question_text || '').trim()) {
        setMistakeStatus('第 ' + (cursor + 1) + ' 题的题干不能是空的。', 'error');
        return;
      }
    }

    var edited = mistakeQuestionsEdited(questions);
    var body = {};
    if (index !== null) {
      body.selected_index = index;
    }
    if (edited) {
      body.questions = questions;
    }

    setMistakeBusy(true);
    setMistakeStatus('正在按这道题准备…', 'warn');
    try {
      var response = await mistakeApi(
        '/' + encodeURIComponent(workflow.id) + '/confirm',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify(body),
        }
      );
      if (!response.ok) {
        throw await readApiError(response);
      }
      state.mistake = await response.json();
      setMistakeStatus('');
      appendSystemNotice(
        (edited ? '已按你改过的内容' : '已') +
          '开始讲这道题。先说说你的想法——我不会一上来就给答案。',
        'ok'
      );
      input.focus();
    } catch (error) {
      var info = describeChatError(error);
      if (isDeadSession(info.code)) {
        dropSession();
      }
      setMistakeStatus(info.text, 'error');
    } finally {
      setMistakeBusy(false);
      renderMistake();
    }
  }

  function resetMistakeLocally() {
    state.mistake = null;
    mistakeQuestions.innerHTML = '';
    mistakePreview.hidden = true;
    mistakePreview.textContent = '';
    if (mistakeFile) {
      mistakeFile.value = '';
    }
  }

  /**
   * 结束这次错题分析。
   *
   * 走的是 `abandon`（放弃）而不是 `solve`（标记完成）：我们并不知道学生
   * 是不是真的弄懂了，替他标一个"已完成"是过度声明。库里留下 `ABANDONED`
   * 才是诚实的记录。
   */
  async function endMistakeAnalysis() {
    var workflow = state.mistake;
    if (!workflow) {
      resetMistakeLocally();
      setMistakeStatus('');
      renderMistake();
      return;
    }
    if (state.mistakeBusy) {
      return;
    }

    setMistakeBusy(true);
    try {
      var response = await mistakeApi(
        '/' + encodeURIComponent(workflow.id) + '/abandon',
        { method: 'POST', headers: { Accept: 'application/json' } }
      );
      if (!response.ok) {
        throw await readApiError(response);
      }
      resetMistakeLocally();
      setMistakeStatus('这次错题分析已经结束。想再来一道，点「选择图片」。', 'ok');
    } catch (error) {
      var info = describeChatError(error);
      if (isDeadSession(info.code)) {
        dropSession();
      }
      setMistakeStatus(info.text, 'error');
    } finally {
      setMistakeBusy(false);
      renderMistake();
    }
  }

  /**
   * 引导阶段的一轮问答。
   *
   * 走 `/turns`（非流式）：错题引导的教学策略由**入口**固定为
   * `MISTAKE_ANALYSIS`，不能让它经过分类器再猜一遍。
   */
  async function sendMistakeTurn(text) {
    var workflow = state.mistake;
    if (state.streaming || state.mistakeBusy) {
      return;
    }
    if (!workflow || workflow.stage !== 'GUIDING') {
      setMistakeStatus('先确认识别结果，我们才能开始讲这道题。', 'warn');
      return;
    }

    hideWelcomeNote();
    appendUserMessage(text);
    resetInput();

    var bubble = createBubble('assistant');
    bubble.body.innerHTML = TYPING_HTML;
    setStreaming(true);

    try {
      var response = await mistakeApi(
        '/' + encodeURIComponent(workflow.id) + '/turns',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
          body: JSON.stringify({ message: text }),
        }
      );
      if (!response.ok) {
        throw await readApiError(response);
      }
      var payload = await response.json();
      bubble.body.innerHTML = markdown.render(payload.reply || '');
      if (payload.workflow) {
        state.mistake = payload.workflow;
      }
      // 这一轮已经在后端落库（消息 + 教学状态同一个事务）
      noteSavedTurn();
    } catch (error) {
      var info = describeChatError(error);
      bubble.body.innerHTML = '';
      bubble.wrapper.className += ' message-failed';
      appendNotice(bubble.wrapper, info.text, 'error');
      if (isDeadSession(info.code)) {
        dropSession();
      }
      refreshHealth();
    } finally {
      setStreaming(false);
      renderMistake();
    }
  }

  // ---------------------------------------------------------------- 发送流程

  function setStreaming(value) {
    state.streaming = value;
    sendButton.hidden = value;
    stopButton.hidden = !value;
    document.body.dataset.streaming = value ? '1' : '0';
    setButtonBusy(value);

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

    // 错题分析的引导阶段：走 /turns（教学策略由入口固定为错题分析，
    // 不能让它经过分类器再猜一遍，否则策略会被冲掉）
    if (state.mode === 'mistake') {
      sendMistakeTurn(message);
      return;
    }

    hideWelcomeNote();

    // 已经选了科目但还没建记录（刚点「开始学习」）：这一刻才真正创建。
    // 建不成就直接不发——宁可这一轮不用，也不要留下一段 0 条记录的空壳。
    var sessionId = state.sessionId;
    if (!sessionId && state.pendingSubject) {
      try {
        sessionId = await ensureSessionId();
      } catch (error) {
        appendSystemNotice(describeChatError(error).text, 'error');
        refreshHealth();
        return;
      }
    }

    appendUserMessage(message);
    resetInput();

    var bubble = createBubble('assistant');
    var raw = '';
    var guardNotice = '';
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

    var payloadBody = sessionId
      ? { message: message, session_id: sessionId }
      : { message: message };

    try {
      var response = await fetch(apiBaseFor() + STREAM_PATH, {
        method: 'POST',
        headers: studentHeaders({
          'Content-Type': 'application/json',
          Accept: 'text/event-stream',
        }),
        body: JSON.stringify(payloadBody),
        signal: controller.signal,
      });

      if (!response.ok) {
        throw await readApiError(response);
      }

      if (!response.body) {
        throw chatError('stream_unsupported', '当前浏览器不支持流式读取');
      }

      await consumeStream(response.body, function (name, payload) {
        if (name === 'delta') {
          if (typeof payload.text === 'string' && payload.text) {
            if (payload.replace) {
              // V0.8 输出护栏的"就地改写"：用安全版本**替换**已累积的正文
              raw = payload.text;
            } else {
              raw += payload.text;
            }
            sawDelta = true;
            scheduleRender();
          }
          return;
        }
        if (name === 'done') {
          sawDone = true;
          finishReason = payload.finish_reason || null;
          if (payload.guard && payload.guard.action === 'output') {
            guardNotice =
              payload.guard.verdict === 'REWRITE'
                ? '这条回答触及了教学约束，已被安全护栏改写。'
                : '这条回答被安全护栏拦截了。';
          }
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
      if (guardNotice) {
        appendNotice(bubble.wrapper, guardNotice, 'warn');
      } else if (finishReason === 'length') {
        appendNotice(bubble.wrapper, '回答到长度上限被截断了，可以让我接着讲。');
      } else if (!sawDelta) {
        appendNotice(bubble.wrapper, '模型这次没有给出内容，请再发一次。', 'warn');
      }
      // done 的语义是「这一回合已经落库」
      if (sessionId) {
        noteSavedTurn();
      }
    } catch (error) {
      finished = true;

      if (error && error.name === 'AbortError') {
        // 学生点了「停止生成」。这一回合没有落库（后端只在完整回答后写库），
        // 所以会话条上的条数也不该增加。
        if (raw) {
          bubble.body.innerHTML = markdown.render(raw);
          appendNotice(
            bubble.wrapper,
            sessionId ? '已停止生成（这一轮没有保存）' : '已停止生成'
          );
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
        if (isDeadSession(info.code)) {
          // 本地记的 session 已作废：清掉，避免后面每一次都失败
          dropSession();
        }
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

  startButton.addEventListener('click', function () {
    if (state.streaming) {
      return;
    }
    if (subjectPicker.hidden) {
      openSubjectPicker();
    } else {
      closeSubjectPicker();
    }
  });

  endButton.addEventListener('click', function () {
    if (state.streaming) {
      return;
    }
    finishStudy();
  });

  if (newQuestionButton) {
    newQuestionButton.addEventListener('click', function () {
      if (state.streaming) {
        return;
      }
      startNewQuestion();
    });
  }

  subjectPicker.addEventListener('click', function (event) {
    var button = event.target.closest ? event.target.closest('button') : null;
    if (!button) {
      return;
    }
    if (button.getAttribute('data-cancel')) {
      closeSubjectPicker();
      return;
    }
    var subject = button.getAttribute('data-subject');
    if (subject) {
      beginStudy(subject);
    }
  });

  if (examples) {
    examples.addEventListener('click', function (event) {
      var button = event.target.closest ? event.target.closest('.example') : null;
      if (!button || state.streaming) {
        return;
      }
      sendMessage(button.getAttribute('data-question') || button.textContent);
    });
  }

  // 顶层入口切换（V0.6.7）：学习问答 / 错题分析
  if (modeTabs) {
    modeTabs.addEventListener('click', function (event) {
      var button = event.target.closest ? event.target.closest('.mode-tab') : null;
      if (!button) {
        return;
      }
      var mode = button.getAttribute('data-mode');
      if (mode && mode !== state.mode) {
        setMode(mode);
      }
    });
  }

  // 错题分析（V0.6.7）。选图用的是 <label for="mistake-file">，
  // 浏览器自己就能唤起选择器，不必额外绑 click。
  if (mistakeFile) {
    mistakeFile.addEventListener('change', function () {
      var file = mistakeFile.files && mistakeFile.files[0];
      if (file) {
        selectMistakeImage(file);
      }
    });
  }

  if (mistakeConfirm) {
    mistakeConfirm.addEventListener('click', function () {
      confirmMistake();
    });
  }

  // 「换一张图」不放弃这次分析：后端允许 AWAITING_CONFIRMATION → EXTRACTING，
  // 复用同一个工作流重新识别，学生不必先放弃再来一次。
  if (mistakeRetry) {
    mistakeRetry.addEventListener('click', function () {
      if (state.mistakeBusy || state.streaming || !mistakeFile) {
        return;
      }
      mistakeFile.value = '';
      mistakeFile.click();
    });
  }

  if (mistakeAbandon) {
    mistakeAbandon.addEventListener('click', function () {
      endMistakeAnalysis();
    });
  }

  if (mistakeAbandon2) {
    mistakeAbandon2.addEventListener('click', function () {
      endMistakeAnalysis();
    });
  }

  // ---------------------------------------------------------------- 初始化

  async function start() {
    state.studentId = ensureStudentId();
    autosizeInput();
    renderSessionBar();
    await refreshHealth();
    await restoreSession();
  }

  start();
})();
