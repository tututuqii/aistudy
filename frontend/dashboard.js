/*
 * 家长后台的登录、数据获取与渲染（V0.9 画像；V1.0 登录 + 配置 + 备份）。
 *
 * 只做四件事：登录换令牌、调接口、把后端返回的数字与表单元数据画到页面上、
 * 把家长的改动提交回去。**页面不做任何二次统计**——所有聚合都在后端由
 * 确定性查询算出，这里只负责显示，避免「页面上算的和库里数的不一样」。
 *
 * 学生身份沿用学生端 localStorage 的 aiStudy.studentId：同一台设备上，
 * 家长看到的就是这个学生的画像；没有则回落到后端默认学生 local。
 *
 * 家长令牌存 sessionStorage（**不是** localStorage）：关标签页就失效，
 * 孩子重新打开页面只会看到登录框。所有后台请求都带 X-Admin-Token；
 * 收到 401 一律退回登录框，不弹「密码错误」之类的猜测。
 */
(function () {
  'use strict';

  var STUDENT_STORAGE_KEY = 'aiStudy.studentId';
  var ADMIN_TOKEN_KEY = 'aiStudy.adminToken';
  var ADMIN_HEADER = 'X-Admin-Token';

  var el = function (id) {
    return document.getElementById(id);
  };

  var gate = null;
  var gateStatus = null;
  var settingsItems = [];

  function apiBase() {
    // 与 app.js 同一套解析顺序：?api= → localStorage → 同源
    var params = new URLSearchParams(window.location.search);
    var fromQuery = params.get('api');
    if (fromQuery) {
      localStorage.setItem('aiStudy.apiBase', fromQuery);
      return fromQuery.replace(/\/$/, '');
    }
    var stored = localStorage.getItem('aiStudy.apiBase');
    if (stored) {
      return stored.replace(/\/$/, '');
    }
    return '';
  }

  function studentId() {
    var stored = localStorage.getItem(STUDENT_STORAGE_KEY);
    if (stored) {
      return stored;
    }
    return 'local';
  }

  function adminToken() {
    try {
      return sessionStorage.getItem(ADMIN_TOKEN_KEY) || '';
    } catch (error) {
      return '';
    }
  }

  function setAdminToken(token) {
    try {
      if (token) {
        sessionStorage.setItem(ADMIN_TOKEN_KEY, token);
      } else {
        sessionStorage.removeItem(ADMIN_TOKEN_KEY);
      }
    } catch (error) {
      // 隐私模式下 sessionStorage 会抛。后台这时仍然能用，只是每次打开页面
      // 都要重新登录一次——不该因此让页面白屏。
    }
  }

  function headers(extra) {
    var out = { 'X-Student-Id': studentId() };
    var token = adminToken();
    if (token) {
      out[ADMIN_HEADER] = token;
    }
    if (extra) {
      Object.keys(extra).forEach(function (key) {
        out[key] = extra[key];
      });
    }
    return out;
  }

  function request(path, method, body) {
    var options = { method: method || 'GET', headers: headers() };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    return fetch(apiBase() + path, options).then(function (response) {
      return response
        .json()
        .catch(function () {
          return {};
        })
        .then(function (payload) {
          if (!response.ok) {
            var error = new Error(
              (payload.error && payload.error.message) || '接口返回 ' + response.status
            );
            error.status = response.status;
            error.code = payload.error && payload.error.code;
            error.details = payload.error && payload.error.details;
            throw error;
          }
          return payload;
        });
    });
  }

  function get(path) {
    return request(path, 'GET');
  }

  function send(path, method, body) {
    return request(path, method, body === undefined ? {} : body);
  }

  function text(node, value) {
    if (node) {
      node.textContent = value;
    }
  }

  function showNotice(message) {
    var box = el('notice');
    if (!box) return;
    box.hidden = !message;
    box.textContent = message || '';
  }

  function showAt(id, message, kind) {
    var box = el(id);
    if (!box) return;
    box.textContent = message || '';
    box.className = box.className.replace(/\b(err|ok)\b/g, '').trim();
    if (kind) {
      box.className = (box.className + ' ' + kind).trim();
    }
  }

  function renderBars(containerId, items, options) {
    var container = el(containerId);
    if (!container) return;
    container.innerHTML = '';
    var visible = items.filter(function (item) {
      return item.count > 0 || (options && options.keepZero);
    });
    if (!visible.length) {
      container.innerHTML = '<div class="empty">还没有数据。</div>';
      return;
    }
    var max = visible.reduce(function (best, item) {
      return Math.max(best, item.count);
    }, 1);
    visible.forEach(function (item) {
      var row = document.createElement('div');
      row.className = 'bar-row';
      var label = document.createElement('span');
      label.textContent = item.label;
      var bar = document.createElement('span');
      bar.className = 'bar';
      var fill = document.createElement('i');
      fill.style.width = Math.round((item.count / max) * 100) + '%';
      bar.appendChild(fill);
      var count = document.createElement('span');
      count.className = 'count';
      count.textContent = String(item.count);
      row.appendChild(label);
      row.appendChild(bar);
      row.appendChild(count);
      container.appendChild(row);
    });
  }

  function renderTable(containerId, headers, rows, emptyText) {
    var container = el(containerId);
    if (!container) return;
    if (!rows.length) {
      container.innerHTML = '<div class="empty">' + emptyText + '</div>';
      return;
    }
    var table = document.createElement('table');
    var thead = document.createElement('thead');
    var headRow = document.createElement('tr');
    headers.forEach(function (name) {
      var th = document.createElement('th');
      th.textContent = name;
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);
    var tbody = document.createElement('tbody');
    rows.forEach(function (cells) {
      var tr = document.createElement('tr');
      cells.forEach(function (value) {
        var td = document.createElement('td');
        td.textContent = String(value);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    container.innerHTML = '';
    container.appendChild(table);
  }

  function renderSummary(summary) {
    var today = summary.today || {};
    var overall = summary.overall || {};

    text(el('generated'), '更新于 ' + (summary.generated_at || '').slice(11, 16));
    text(el('today-time'), today.study_display || '0 分钟');
    text(el('today-sessions'), today.session_count || 0);
    text(el('today-questions'), today.question_count || 0);
    if (today.active_window) {
      text(
        el('today-window'),
        '活跃时段：' + today.active_window.first + ' — ' + today.active_window.last
      );
    } else {
      text(el('today-window'), '今天还没有学习记录。');
    }

    text(el('overall-questions'), overall.question_count || 0);
    text(el('overall-sessions'), overall.session_count || 0);
    var independent = overall.independent_completion || {};
    if (independent.total) {
      text(el('overall-independent'), Math.round((independent.rate || 0) * 100) + '%');
    } else {
      text(el('overall-independent'), '—');
    }
    text(
      el('independent-caption'),
      '独立完成 ' + (independent.completed || 0) + ' / ' + (independent.total || 0) +
        ' 次有判定的作答'
    );

    renderBars('subjects', overall.subject_counts || []);
    renderBars('hints', overall.hint_distribution || [], { keepZero: true });
    text(el('hint-caption'), '提示等级越高，说明越依赖提示；L5-L6 包含直接给答案。');

    renderTable(
      'weak',
      ['知识点', '出错过', '作答', '错题'],
      (summary.weak_knowledge_points || []).map(function (item) {
        return [item.label, item.failures, item.attempts, item.mistakes];
      }),
      '还没有出错记录，继续保持。'
    );

    renderTable(
      'repeated',
      ['知识点', '错误类型', '次数'],
      (summary.repeated_errors || []).map(function (item) {
        return [item.knowledge_point, item.error_type, item.count];
      }),
      '暂时没有重复出现两次以上的错误。'
    );

    var definitions = el('definitions');
    if (definitions) {
      definitions.innerHTML = '';
      var labels = {
        study_time: '学习时间',
        independent_completion: '独立完成比例',
        knowledge_point_granularity: '知识点粒度',
      };
      Object.keys(summary.definitions || {}).forEach(function (key) {
        var li = document.createElement('li');
        li.textContent = (labels[key] || key) + '：' + summary.definitions[key];
        definitions.appendChild(li);
      });
    }
  }

  function renderSessions(sessions) {
    var list = el('sessions');
    if (!list) return;
    list.innerHTML = '';
    if (!sessions.length) {
      list.innerHTML = '<li class="empty">还没有学习记录。</li>';
      return;
    }
    sessions.forEach(function (session) {
      var item = document.createElement('li');
      var button = document.createElement('button');
      var when = (session.created_at || '').slice(0, 16).replace('T', ' ');
      button.textContent =
        when + ' · ' + (session.subject || '未标注科目') + ' · ' +
        session.message_count + ' 条消息';
      var box = document.createElement('div');
      box.className = 'messages';
      box.hidden = true;
      button.addEventListener('click', function () {
        if (!box.hidden) {
          box.hidden = true;
          return;
        }
        box.hidden = false;
        if (box.dataset.loaded) {
          return;
        }
        box.textContent = '加载中…';
        get('/api/profile/sessions/' + session.id + '/messages')
          .then(function (payload) {
            box.dataset.loaded = '1';
            box.innerHTML = '';
            (payload.messages || []).forEach(function (message) {
              var role = document.createElement('div');
              role.className = 'role';
              role.textContent = message.role === 'user' ? '学生' : '助手';
              var body = document.createElement('p');
              body.textContent = message.content;
              box.appendChild(role);
              box.appendChild(body);
            });
            if (!payload.messages || !payload.messages.length) {
              box.textContent = '这段学习还没有消息。';
            }
          })
          .catch(function () {
            box.textContent = '读取失败，请稍后重试。';
          });
      });
      item.appendChild(button);
      item.appendChild(box);
      list.appendChild(item);
    });
  }

  // ------------------------------------------------------------ V1.0 家长身份门

  function setPanelVisible(visible) {
    if (el('panel')) el('panel').hidden = !visible;
    if (gate) gate.hidden = visible;
    if (el('logout')) el('logout').hidden = !visible;
  }

  function configureGate(status) {
    var setup = !status.password_configured;
    if (!el('gate-title')) return;
    el('gate-title').textContent = setup ? '第一次使用：设置家长密码' : '家长登录';
    el('gate-label').textContent = setup ? '设置家长密码' : '家长密码';
    el('gate-submit').textContent = setup ? '设置并进入' : '登录';
    el('gate-hint').textContent = setup
      ? '这台设备还没有家长密码（系统里不存在默认密码，这是刻意的）。'
        + '请设一个至少 ' + (status.min_password_chars || 8) + ' 位的密码，之后由家长保管。'
      : '学习数据、设置与备份都只认这个密码；忘记时可在服务端 .env 里临时指定后重启。';
    if (el('gate-confirm-field')) el('gate-confirm-field').hidden = !setup;
    if (status.retry_after_seconds > 0) {
      showAt('gate-msg', '尝试次数过多，请 ' + status.retry_after_seconds + ' 秒后再试。', 'err');
    }
  }

  function onGateSubmit(event) {
    if (event) event.preventDefault();
    var password = (el('gate-password').value || '').trim();
    var setup = !(gateStatus && gateStatus.password_configured);
    if (!password) {
      showAt('gate-msg', '请输入密码。', 'err');
      return;
    }
    if (setup && el('gate-confirm') && el('gate-confirm').value.trim() !== password) {
      showAt('gate-msg', '两次输入的密码不一样。', 'err');
      return;
    }
    var path = setup ? '/api/admin/password' : '/api/admin/login';
    if (el('gate-submit')) el('gate-submit').disabled = true;
    send(path, 'POST', { password: password })
      .then(function (payload) {
        setAdminToken(payload.token);
        el('gate-password').value = '';
        if (el('gate-confirm')) el('gate-confirm').value = '';
        showAt('gate-msg', '', '');
        gateStatus = null;
        enterPanel();
      })
      .catch(function (error) {
        if (error.status === 409) {
          // 还没设密码却走到了登录表单：切回设置形态，让家长直接设
          gateStatus = { password_configured: false, min_password_chars: 8 };
          configureGate(gateStatus);
          showAt('gate-msg', '这台设备还没有密码，请先设置一个。', 'err');
        } else if (error.details && error.details.retry_after_seconds) {
          showAt(
            'gate-msg',
            '尝试次数过多，请 ' + error.details.retry_after_seconds + ' 秒后再试。',
            'err'
          );
        } else {
          showAt('gate-msg', error.message || '登录失败', 'err');
        }
      })
      .then(function () {
        if (el('gate-submit')) el('gate-submit').disabled = false;
      });
  }

  function enterPanel() {
    setPanelVisible(true);
    load();
    loadSettings();
    loadBackups();
  }

  function start() {
    get('/api/admin/status')
      .then(function (status) {
        gateStatus = status;
        if (status.authenticated) {
          enterPanel();
          return;
        }
        configureGate(status);
        setPanelVisible(false);
        if (!status.password_configured) {
          showNotice('这台设备还没有设置家长密码：请家长本人先设一个。学生端不受影响。');
        } else {
          showNotice('');
        }
      })
      .catch(function () {
        setPanelVisible(false);
        showNotice('连不上后端服务。请确认它已经启动（默认 http://127.0.0.1:8000）。');
      });
  }

  // ------------------------------------------------------------ V1.0 配置页面

  function fieldId(key) {
    return 'setting-' + key;
  }

  function settingsHint(item) {
    if (item.key === 'cloud_daily_call_limit') {
      return '0 表示不限制。计数在服务进程内存里，重启当天会从零开始。';
    }
    if (item.key === 'teaching_strictness') {
      return '只调节「卡住几次才升一级提示」，不会替换教学引擎，也不会放宽给完整答案的条件。';
    }
    if (item.key === 'answer_length') {
      return '单次生成的长度上限：简短约 750 字，标准跟随服务器配置，详细约 2400 字。';
    }
    if (item.key === 'student_grade') {
      return '追问回合会按这个学段调整讲解用词；未设置时不推断学段。';
    }
    if (item.key === 'cloud_enabled') {
      return '本地模型失败或超时才换云端；API Key 只能在服务端环境变量里配置，页面读不到它。';
    }
    return item.source === 'saved' ? '已保存。' : '当前跟随服务器配置。';
  }

  function renderSettings(payload) {
    settingsItems = payload.items || [];
    var form = el('settings-form');
    if (!form) return;
    form.innerHTML = '';
    settingsItems.forEach(function (item) {
      var wrap = document.createElement('div');
      wrap.className = 'field';
      var label = document.createElement('label');
      label.textContent = item.label;
      label.setAttribute('for', fieldId(item.key));
      wrap.appendChild(label);

      var input;
      if (item.kind === 'choice') {
        input = document.createElement('select');
        (item.choices || []).forEach(function (choice) {
          var option = document.createElement('option');
          option.value = choice.value;
          option.textContent = choice.label;
          input.appendChild(option);
        });
      } else if (item.kind === 'bool') {
        input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = !!item.value;
      } else {
        input = document.createElement('input');
        input.type = item.kind === 'int' ? 'number' : 'text';
        if (item.kind === 'int') {
          input.min = String(item.minimum === undefined ? 0 : item.minimum);
          if (item.maximum !== undefined && item.maximum !== null) {
            input.max = String(item.maximum);
          }
        }
        if (item.max_chars) input.maxLength = item.max_chars;
      }
      input.id = fieldId(item.key);
      input.name = item.key;
      if (item.kind !== 'bool') {
        input.value = item.value === null || item.value === undefined ? '' : String(item.value);
      }
      wrap.appendChild(input);

      var hint = document.createElement('span');
      hint.className = 'hint';
      hint.textContent = settingsHint(item);
      wrap.appendChild(hint);
      form.appendChild(wrap);
    });

    var cloud = payload.cloud || {};
    if (cloud.enabled && !cloud.ready) {
      showAt(
        'settings-msg',
        '云模型已打开，但服务端还没有配置 API Key，因此仍然只用本地模型。',
        'err'
      );
    }
    var who = el('who');
    if (who) {
      var name = (payload.student && payload.student.display_name) || '';
      who.textContent = name ? '学生：' + name : '';
    }
  }

  function collectChanges() {
    var changes = {};
    settingsItems.forEach(function (item) {
      var input = el(fieldId(item.key));
      if (!input) return;
      if (item.kind === 'bool') {
        changes[item.key] = input.checked;
      } else if (item.kind === 'int') {
        changes[item.key] = input.value === '' ? Number(item.default) : Number(input.value);
      } else {
        changes[item.key] = input.value;
      }
    });
    return changes;
  }

  function saveSettings(event) {
    if (event) event.preventDefault();
    if (el('settings-save')) el('settings-save').disabled = true;
    showAt('settings-msg', '正在保存…', '');
    send('/api/admin/settings', 'PUT', { settings: collectChanges() })
      .then(function (payload) {
        renderSettings(payload);
        showAt('settings-msg', '已保存并生效，不需要重启。', 'ok');
      })
      .catch(function (error) {
        showAt('settings-msg', '保存失败：' + (error.message || '未知错误'), 'err');
      })
      .then(function () {
        if (el('settings-save')) el('settings-save').disabled = false;
      });
  }

  function saveNewPassword() {
    var box = el('new-password');
    var password = box ? (box.value || '').trim() : '';
    if (!password) {
      showAt('password-msg', '请输入新密码。', 'err');
      return;
    }
    send('/api/admin/password', 'POST', { password: password })
      .then(function (payload) {
        setAdminToken(payload.token);
        box.value = '';
        el('password-box').hidden = true;
        showAt('password-msg', '已更新；其它设备上的登录状态已全部作废（本页已重新登录）。', 'ok');
      })
      .catch(function (error) {
        showAt('password-msg', error.message || '更新失败', 'err');
      });
  }

  // ------------------------------------------------------------ V1.0 备份

  function loadBackups() {
    get('/api/admin/backups')
      .then(renderBackups)
      .catch(function (error) {
        showAt('backup-state', '读取备份状态失败：' + (error.message || '未知错误'));
      });
  }

  function renderBackups(payload) {
    var status = payload.status || {};
    var parts = [];
    parts.push(payload.enabled ? '自动备份已开启' : '自动备份已关闭');
    if (status.interval_hours) parts.push('每 ' + status.interval_hours + ' 小时一次');
    if (status.retention_days) parts.push('保留 ' + status.retention_days + ' 天');
    if (status.last_success) {
      parts.push('上次成功：' + status.last_success);
    } else if (payload.enabled) {
      parts.push('还没有成功备份过');
    }
    if (status.newest_age_hours !== undefined && status.newest_age_hours !== null) {
      parts.push('最新一份距今 ' + status.newest_age_hours + ' 小时');
    }
    showAt('backup-state', parts.join(' · '));
    if (status.last_error) {
      showAt('backup-msg', '最近一次备份失败：' + status.last_error, 'err');
    }
    var hint = el('restore-hint');
    if (hint) hint.textContent = payload.restore_hint || '';

    renderTable(
      'backups',
      ['文件', '时间', '大小', '校验'],
      (payload.backups || []).map(function (item) {
        return [
          item.name,
          (item.created_at || '').replace('T', ' '),
          Math.round(item.size_bytes / 1024) + ' KB',
          item.verified ? '通过' : '未验证',
        ];
      }),
      '还没有备份文件。'
    );
  }

  function backupNow() {
    if (el('backup-now')) el('backup-now').disabled = true;
    showAt('backup-msg', '正在备份…', '');
    send('/api/admin/backups', 'POST', {})
      .then(function (result) {
        if (result.ok) {
          showAt(
            'backup-msg',
            '已备份 ' + (result.name || '') + (result.verified ? '（校验通过）' : ''),
            'ok'
          );
        } else {
          showAt('backup-msg', '备份失败：' + (result.error || '未知原因'), 'err');
        }
        loadBackups();
      })
      .catch(function (error) {
        showAt('backup-msg', error.message || '备份失败', 'err');
      })
      .then(function () {
        if (el('backup-now')) el('backup-now').disabled = false;
      });
  }

  // ------------------------------------------------------------ 数据加载

  function load() {
    get('/api/profile/summary')
      .then(function (summary) {
        showNotice('');
        renderSummary(summary);
      })
      .catch(function (error) {
        if (error.status === 401) {
          setAdminToken('');
          setPanelVisible(false);
          start();
          return;
        }
        showNotice('读取学习画像失败：' + error.message + '。请确认后端已启动。');
      });
    get('/api/profile/sessions?limit=10')
      .then(function (payload) {
        renderSessions(payload.sessions || []);
      })
      .catch(function () {
        renderSessions([]);
      });
  }

  function loadSettings() {
    get('/api/admin/settings')
      .then(renderSettings)
      .catch(function (error) {
        if (error.status === 401) {
          setAdminToken('');
          setPanelVisible(false);
          start();
        }
      });
  }

  function boot() {
    gate = el('gate');
    if (el('gate-form')) el('gate-form').addEventListener('submit', onGateSubmit);
    if (el('logout')) {
      el('logout').addEventListener('click', function () {
        send('/api/admin/logout', 'POST', {}).catch(function () {});
        setAdminToken('');
        gateStatus = null;
        setPanelVisible(false);
        start();
      });
    }
    if (el('password-toggle')) {
      el('password-toggle').addEventListener('click', function () {
        var box = el('password-box');
        box.hidden = !box.hidden;
      });
    }
    if (el('password-save')) el('password-save').addEventListener('click', saveNewPassword);
    if (el('backup-now')) el('backup-now').addEventListener('click', backupNow);
    if (el('settings-form')) el('settings-form').addEventListener('submit', saveSettings);
    setPanelVisible(false);
    start();
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
