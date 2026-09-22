/**
 * 前端探活脚本。
 *
 * 设计要点：
 * - 后端地址可配置：URL 参数 `?api=` > localStorage > 默认值。
 * - 请求带超时（AbortController），后端关闭时立刻显示异常，不会无限等待。
 */
(function () {
  'use strict';

  var DEFAULT_API_BASE = 'http://127.0.0.1:8000';
  var API_STORAGE_KEY = 'aiStudy.apiBase';
  var REQUEST_TIMEOUT_MS = 5000;

  var statusBox = document.getElementById('status');
  var statusText = document.getElementById('status-text');
  var apiBaseCell = document.getElementById('api-base');
  var versionCell = document.getElementById('version');
  var checkedAtCell = document.getElementById('checked-at');
  var recheckButton = document.getElementById('recheck');

  function resolveApiBase() {
    var fromQuery = new URLSearchParams(window.location.search).get('api');
    if (fromQuery) {
      try {
        window.localStorage.setItem(API_STORAGE_KEY, fromQuery);
      } catch (err) {
        /* 隐私模式下 localStorage 不可用，忽略 */
      }
      return stripTrailingSlash(fromQuery);
    }
    try {
      var stored = window.localStorage.getItem(API_STORAGE_KEY);
      if (stored) {
        return stripTrailingSlash(stored);
      }
    } catch (err) {
      /* 同上 */
    }
    return DEFAULT_API_BASE;
  }

  function stripTrailingSlash(value) {
    return value.replace(/\/+$/, '');
  }

  function setStatus(state, text) {
    statusBox.dataset.state = state;
    statusText.textContent = text;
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
    if (error && error.name === 'AbortError') {
      return '请求超时（' + REQUEST_TIMEOUT_MS / 1000 + ' 秒无响应）';
    }
    if (error instanceof TypeError) {
      return '无法连接后端服务';
    }
    return (error && error.message) || '未知错误';
  }

  async function checkHealth(apiBase) {
    var controller = new AbortController();
    var timer = window.setTimeout(function () {
      controller.abort();
    }, REQUEST_TIMEOUT_MS);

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
    var apiBase = resolveApiBase();
    apiBaseCell.textContent = apiBase;
    versionCell.textContent = '-';
    recheckButton.disabled = true;
    setStatus('checking', '正在检查后端服务…');

    try {
      var payload = await checkHealth(apiBase);
      versionCell.textContent = payload.version || '-';
      setStatus('ok', '后端正常（' + (payload.service || 'api') + '）');
    } catch (error) {
      versionCell.textContent = '-';
      setStatus('error', '后端异常：' + describeError(error));
    } finally {
      checkedAtCell.textContent = formatTime(new Date());
      recheckButton.disabled = false;
    }
  }

  recheckButton.addEventListener('click', refresh);
  document.addEventListener('DOMContentLoaded', refresh);
  if (document.readyState !== 'loading') {
    refresh();
  }
})();
