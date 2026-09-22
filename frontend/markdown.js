/**
 * 最小 Markdown 渲染器（零依赖，纯前端）。
 *
 * 为什么不引第三方库：本项目前端没有构建步骤，而且要能在离线环境
 * （Fully Kiosk Browser）里跑，所以不引 CDN。只实现学生回答里真正会用到的语法。
 *
 * 支持范围（基础 Markdown）：
 *   围栏代码块 ``` 、行内代码 `x`、加粗 **x** / __x__、斜体 *x* / _x_、
 *   删除线 ~~x~~、标题 #~######、无序列表（- 或 * 或 +）、有序列表 1.、
 *   引用 >、分隔线 ---、链接 [文字](地址)、段内软换行（保留为 <br>）
 *
 * 公式（`$...$` 与 `$$...$$`）**只做预留**：原样保留并加一层 `md-math` 样式，
 * 不做 LaTeX 排版。位号留给后续版本，本版本不引入公式编辑器。
 *
 * 安全：先整体转义 HTML，再做结构替换，因此正文里不可能注入标签；
 * 链接地址额外做协议白名单，挡掉 `javascript:` 一类。
 *
 * 用法：`AIStudyMarkdown.render(text)` → HTML 字符串。
 */
(function (global) {
  'use strict';

  /** 允许出现在 href 里的地址前缀 */
  var SAFE_URL = /^(?:https?:\/\/|mailto:|#|\/)/i;

  var PLACEHOLDER_RE = /\u0000(\d+)\u0000/g;

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function sanitizeUrl(url) {
    var trimmed = String(url).trim();
    return SAFE_URL.test(trimmed) ? trimmed : '#';
  }

  /**
   * 行内元素渲染。输入必须是**已经转义过**的文本。
   *
   * 代码 span 与公式 span 先抽成占位符，避免它们的内容被后续的
   * 加粗 / 斜体规则误伤（例如 `$a*b*c$` 或 `` `**x**` ``）。
   */
  function renderInline(text) {
    var stash = [];

    function keep(html) {
      stash.push(html);
      return '\u0000' + (stash.length - 1) + '\u0000';
    }

    var working = String(text)
      .replace(/`([^`\n]+)`/g, function (match, code) {
        return keep('<code class="md-code-inline">' + code + '</code>');
      })
      .replace(/\$\$([^$\n]+?)\$\$/g, function (match) {
        return keep('<span class="md-math">' + match + '</span>');
      })
      .replace(/\$([^\s$][^$\n]*?)\$/g, function (match) {
        return keep('<span class="md-math">' + match + '</span>');
      });

    working = working
      .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
      .replace(/__([^_\n]+)__/g, '<strong>$1</strong>')
      .replace(/\*([^*\s][^*\n]*?)\*/g, '<em>$1</em>')
      .replace(/(^|[\s(（])_([^_\s][^_\n]*?)_(?=[\s)）.,，。！？!?]|$)/g, '$1<em>$2</em>')
      .replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
      .replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, function (match, label, url) {
        return (
          '<a class="md-link" href="' +
          sanitizeUrl(url) +
          '" target="_blank" rel="noopener noreferrer">' +
          label +
          '</a>'
        );
      });

    return working.replace(PLACEHOLDER_RE, function (match, index) {
      return stash[Number(index)] !== undefined ? stash[Number(index)] : '';
    });
  }

  var RE_FENCE = /^\s*```/;
  var RE_FENCE_CLOSE = /^\s*```\s*$/;
  var RE_HEADING = /^(#{1,6})\s+(.*)$/;
  var RE_HR = /^\s*(-{3,}|\*{3,}|_{3,})\s*$/;
  var RE_QUOTE = /^\s*&gt;\s?/;
  var RE_BULLET = /^\s*[-*+]\s+(.*)$/;
  var RE_ORDERED = /^\s*(\d+)[.)]\s+(.*)$/;

  function isBlank(line) {
    return !line || !line.trim();
  }

  /** 判断一行是否会开启一个新的块级元素（段落循环靠它收尾） */
  function isBlockStart(line) {
    return (
      RE_FENCE.test(line) ||
      RE_HEADING.test(line) ||
      RE_HR.test(line) ||
      RE_QUOTE.test(line) ||
      RE_BULLET.test(line) ||
      RE_ORDERED.test(line)
    );
  }

  function withBreaks(html) {
    return html.replace(/\n/g, '<br />');
  }

  /**
   * 渲染 Markdown 为 HTML。
   *
   * 注意：入参先整体转义，因此块级识别里「引用」要匹配的是转义后的 `&gt;`。
   */
  function render(source) {
    if (source === null || source === undefined || source === '') {
      return '';
    }

    var normalized = String(source).replace(/\r\n?/g, '\n');
    var lines = escapeHtml(normalized).split('\n');
    var out = [];
    var index = 0;

    while (index < lines.length) {
      var line = lines[index];

      if (isBlank(line)) {
        index += 1;
        continue;
      }

      // ---- 围栏代码块（未闭合也要能渲染，流式中间态很常见）
      if (RE_FENCE.test(line)) {
        index += 1;
        var codeLines = [];
        while (index < lines.length && !RE_FENCE_CLOSE.test(lines[index])) {
          codeLines.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) {
          index += 1;
        }
        out.push(
          '<pre class="md-pre"><code>' + codeLines.join('\n') + '</code></pre>'
        );
        continue;
      }

      // ---- 标题（降一级：聊天里的 `###` 不应比页面标题还大）
      var heading = RE_HEADING.exec(line);
      if (heading) {
        var rawLevel = heading[1].length;
        var level = Math.min(rawLevel + 1, 6);
        var headingText = heading[2].replace(/\s+#+\s*$/, '');
        out.push(
          '<h' +
            level +
            ' class="md-heading md-heading-' +
            rawLevel +
            '">' +
            renderInline(headingText) +
            '</h' +
            level +
            '>'
        );
        index += 1;
        continue;
      }

      // ---- 分隔线
      if (RE_HR.test(line)) {
        out.push('<hr class="md-hr" />');
        index += 1;
        continue;
      }

      // ---- 引用
      if (RE_QUOTE.test(line)) {
        var quoteLines = [];
        while (index < lines.length && RE_QUOTE.test(lines[index])) {
          quoteLines.push(lines[index].replace(RE_QUOTE, ''));
          index += 1;
        }
        out.push(
          '<blockquote class="md-quote">' +
            withBreaks(renderInline(quoteLines.join('\n'))) +
            '</blockquote>'
        );
        continue;
      }

      // ---- 列表
      var bullet = RE_BULLET.exec(line);
      var ordered = RE_ORDERED.exec(line);
      if (bullet || ordered) {
        var isOrdered = Boolean(ordered);
        var items = [];
        while (index < lines.length) {
          var match = isOrdered
            ? RE_ORDERED.exec(lines[index])
            : RE_BULLET.exec(lines[index]);
          if (!match) {
            break;
          }
          items.push(isOrdered ? match[2] : match[1]);
          index += 1;
        }
        var tag = isOrdered ? 'ol' : 'ul';
        out.push(
          '<' +
            tag +
            ' class="md-list">' +
            items
              .map(function (item) {
                return '<li>' + renderInline(item) + '</li>';
              })
              .join('') +
            '</' +
            tag +
            '>'
        );
        continue;
      }

      // ---- 段落（连续非空行合并，段内保留换行）
      var paragraph = [];
      while (
        index < lines.length &&
        !isBlank(lines[index]) &&
        !isBlockStart(lines[index])
      ) {
        paragraph.push(lines[index]);
        index += 1;
      }
      if (paragraph.length === 0) {
        // 兜底：任何情况下都必须前进，避免死循环
        index += 1;
        continue;
      }
      out.push(
        '<p class="md-p">' + withBreaks(renderInline(paragraph.join('\n'))) + '</p>'
      );
    }

    return out.join('');
  }

  global.AIStudyMarkdown = {
    render: render,
    escapeHtml: escapeHtml,
  };
})(window);
