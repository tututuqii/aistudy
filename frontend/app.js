/**
 * 前端探活脚本。
 *
 * 后端地址解析优先级：
 *   1. URL 参数 `?api=http://host:port`（会记到 localStorage，方便固定）
 *   2. localStorage 里记住的地址
 *   3. 同源地址（页面由后端托管时，如 http://127.0.0.1:8000/）
 *   4. http://127.0.0.1:8000
 *
 * 第 3 条是关键：后端已把 frontend/ 挂在根路径上，从 8000 端口打开页面就是
 * 同源请求，完全不经过跨域，可绕开浏览器扩展 / 安全软件对 localhost 跨端口
 * 请求的拦截。用独立静态服务器（如 5500）打开时，第 3 条会失败并自动回退到
 * 第 4 条，由后端 CORS 放行，两条路径都能用。
 *
 * 每次请求都带超时（AbortController），后端关闭时立刻提示异常，不会无限等待。
 */
(function () {
  'use strict';

  var DEFAULT_API_BASE = 'http://127.0.0.1:8000';
  var API_STORAGE_KEY = 'aiStudy.apiBase';
  var REQUEST_TIMEOUT_MS = 5000;
  var PROBE_TIMEOUT_MS = 3000;

  var DEFAULT_HINT =
    '后端未启动时本页会提示异常，不会一直等待。' +
    '后端已托管本页时直接用当前地址，否则回退到 <code>http://127.0.0.1:8000</code>，' +
    '也可用 <code>?api=http://127.0.0.1:8000</code> 指定。';

  var statusBox = document.getElementById('status');
  var statusText = document.getElementById('status-text');
  var apiBaseCell = document.getElementById('api-base');
  var versionCell = document.getElementById('version');
  var checkedAtCell = document.getElementById('checked-at');
  var hintBox = document.getElementById('hint');
  var recheckButton = document.getElementById('recheck');

  function stripTrailingSlash(value) {
    return value.replace(/\/+$/, '');
  }

  function readStoredApiBase() {
    try {
      return window.localStorage.getItem(API_STORAGE_KEY);
    } catch (err) {
      // 隐私模式下 localStorage 不可用，忽略
      return null;
    }
  }

  function rememberApiBase(value) {
    try {
      window.localStorage.setItem(API_STORAGE_KEY, value);
    } catch (err) {
      // 同上
    }
  }

  function forgetApiBase() {
    try {
      window.localStorage.removeItem(API_STORAGE_KEY);
    } catch (err) {
      // 同上
    }
  }

  /**
   * 返回按优先级排序的候选后端地址。
   * 显式指定（URL 参数 / localStorage）时只返回一个，不再猜测。
   * 用 `?api=auto` 可以忘掉记住的地址，回到自动探测。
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

  function describeBase(apiBase) {
    if (apiBase === window.location.origin) {
      return apiBase + '（同源）';
    }
    return apiBase;
  }

  function setStatus(state, text) {
    statusBox.dataset.state = state;
    statusText.textContent = text;
  }

  function setHint(html) {
    if (hintBox) {
      hintBox.innerHTML = html;
    }
  }

  function formatTime(date) {
    function pad(value) {
      return value < 10 ? '0' + value : String(value);
    }
    return (
      pad(date.getHours()) +
      ':' +
      pad(date.getMinutes()) +
      ':' +
      pad(date.getSeconds())
    );
  }

  function describeError(error) {
    if (!error) {
      return '未知错误';
    }
    var name = error.name || '';
    if (name === 'AbortError') {
      return '请求超时（超过 ' + REQUEST_TIMEOUT_MS / 1000 + ' 秒无响应）';
    }
    if (name === 'TypeError') {
      return '无法连接后端服务（未启动，或被浏览器 / 安全软件拦截）';
    }
    return error.message || '未知错误';
  }

  async function checkHealth(apiBase, timeoutMs) {
    var controller = new AbortController();
    var timer = window.setTimeout(function () {
      controller.abort();
    }, timeoutMs);

    try {
      var response = await fetch(apiBase + '/api/health', {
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
        throw new Error('后端状态异常：' + JSON.stringify(payload));
      }

      return payload;
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function refresh() {
    var candidates = resolveApiCandidates();
    var payload = null;
    var lastError = null;
    var usedBase = candidates[0];

    apiBaseCell.textContent = describeBase(candidates[0]);
    versionCell.textContent = '-';
    recheckButton.disabled = true;
    setStatus('checking', '正在检查后端服务…');

    for (var i = 0; i < candidates.length; i += 1) {
      var base = candidates[i];
      var isLast = i === candidates.length - 1;
      apiBaseCell.textContent = describeBase(base);
      try {
        payload = await checkHealth(
          base,
          isLast ? REQUEST_TIMEOUT_MS : PROBE_TIMEOUT_MS
        );
        usedBase = base;
        break;
      } catch (error) {
        lastError = error;
      }
    }

    if (payload) {
      apiBaseCell.textContent = describeBase(usedBase);
      versionCell.textContent = payload.version || '-';
      setStatus('ok', '后端正常（' + (payload.service || 'api') + '）');
      setHint(DEFAULT_HINT);
    } else {
      versionCell.textContent = '-';
      setStatus('error', '后端异常：' + describeError(lastError));
      setHint(
        '请确认后端已启动（双击 <code>start-backend.bat</code>），' +
          '并在浏览器直接打开 <code>http://127.0.0.1:8000/api/health</code> 验证。' +
          '若接口能打开但本页仍异常，按 <code>F12</code> 查看控制台与网络面板的具体报错。'
      );
    }

    checkedAtCell.textContent = formatTime(new Date());
    recheckButton.disabled = false;
  }

  recheckButton.addEventListener('click', refresh);
  document.addEventListener('DOMContentLoaded', refresh);
  if (document.readyState !== 'loading') {
    refresh();
  }
})();
