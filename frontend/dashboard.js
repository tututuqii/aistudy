/*
 * 家长后台的数据获取与渲染（V0.9）。
 *
 * 只做两件事：调 `/api/profile/summary` 与 `/api/profile/sessions*`，把返回的数字
 * 画到页面上。**页面不做任何二次统计**——所有聚合都在后端由确定性查询算出，
 * 这里只负责显示，避免"页面上算的和库里数的不一样"。
 *
 * 学生身份沿用学生端 localStorage 的 `aiStudy.studentId`：同一台设备上，
 * 家长看到的就是这个学生的画像；没有则回落到后端默认学生 `local`。
 */
(function () {
  'use strict';

  var STUDENT_STORAGE_KEY = 'aiStudy.studentId';
  var STUDENT_HEADER = 'X-Student-Id';

  var el = function (id) {
    return document.getElementById(id);
  };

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

  function request(path) {
    return fetch(apiBase() + path, {
      headers: { 'X-Student-Id': studentId() },
    }).then(function (response) {
      if (!response.ok) {
        throw new Error('接口返回 ' + response.status);
      }
      return response.json();
    });
  }

  function text(node, value) {
    if (node) {
      node.textContent = value;
    }
  }

  function showNotice(message) {
    var box = el('notice');
    if (!box) return;
    box.hidden = false;
    box.textContent = message;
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
        request('/api/profile/sessions/' + session.id + '/messages')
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

  function load() {
    request('/api/profile/summary')
      .then(renderSummary)
      .catch(function (error) {
        showNotice('读取学习画像失败：' + error.message + '。请确认后端已启动。');
      });
    request('/api/profile/sessions?limit=10')
      .then(function (payload) {
        renderSessions(payload.sessions || []);
      })
      .catch(function () {
        renderSessions([]);
      });
  }

  document.addEventListener('DOMContentLoaded', load);
})();
