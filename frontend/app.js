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
 *   5. 支持「停止生成」（AbortController）、错误提示与自动重探后端。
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
  var endButton = document.getElementById('end-session');
  var subjectPicker = document.getElementById('subject-picker');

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
  }

  function renderSessionBar() {
    var active = Boolean(state.sessionId);
    var started = active || Boolean(state.pendingSubject);

    startButton.hidden = started;
    endButton.hidden = !started;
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
    clearMessages();
    renderSessionBar();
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
