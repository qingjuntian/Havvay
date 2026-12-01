(function () {
  'use strict';

  var STORAGE_KEY = 'ji zhang.insurance-policies.v1';
  var PERIODS_PER_YEAR = { yearly: 1, 'half-yearly': 2, quarterly: 4, monthly: 12 };
  var FREQUENCY_LABELS = { yearly: '每年', 'half-yearly': '每半年', quarterly: '每季度', monthly: '每月' };
  var PAYOUT_FREQUENCY_LABELS = { yearly: '每年', 'half-yearly': '每半年', quarterly: '每季度', monthly: '每月', once: '一次性' };
  var policies = readPolicies();
  var policyDocuments = [];
  var cashValueState = { policyId: '', records: [], projections: [] };
  var cashValueTimeline = null;
  var cashValueTimelineError = '';
  var cashValueTimelineRequestId = 0;
  var members = [];
  var editingMemberId = null;
  var editingCashValueRecordId = null;
  var editingCashValueProjectionId = null;
  var editingId = null;
  var policyFormDirty = false;
  var selectedId = null;
  var uploadPolicyId = '';
  var linkingPolicyId = '';
  var toastTimer = null;
  var activeSort = { key: null, direction: 1 };
  var canManageData = false;
  var currentUserEmail = '';
  var currentUserMemberId = '';

  var rows = document.getElementById('policy-rows');
  var policyDialog = document.getElementById('policy-dialog');
  var detailDialog = document.getElementById('detail-dialog');
  var form = document.getElementById('policy-form');
  var fields = form.elements;
  var policyDocumentFile = document.getElementById('policy-document-file');
  var uploadPolicyDocumentButton = document.getElementById('upload-policy-document-button');
  var policyDocumentLinkDialog = document.getElementById('policy-document-link-dialog');
  var policyDocumentLinkOptions = document.getElementById('policy-document-link-options');

  function readPolicies() {
    try {
      var value = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
      return Array.isArray(value) ? value : [];
    } catch (error) {
      return [];
    }
  }

  function persist() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(policies));
      document.getElementById('last-updated').textContent = '本机存储 · 已自动保存';
    } catch (error) {
      showToast('本机存储失败，请检查浏览器存储空间。');
    }
  }

  function apiJson(path, options) {
    return fetch(path, options).then(function (response) {
      if (response.status === 401) {
        window.location.assign('/auth/login');
        throw new Error('登录状态已失效，正在跳转登录。');
      }
      return response.json().then(function (result) {
        if (!response.ok) {
          var error = new Error(result.error || '服务请求失败。');
          error.document = result.document;
          throw error;
        }
        return result;
      });
    });
  }

  function setupAuthControls() {
    var accountMenu = document.getElementById('account-menu');
    var logoutButton = document.getElementById('logout-button');
    fetch('/auth/status').then(function (response) {
      return response.json();
    }).then(function (status) {
      if (!status.enabled) {
        applyRoleToControls('admin');
        return;
      }

      var accountName = document.getElementById('account-name');
      var accountEmail = document.getElementById('account-email');
      var accountMatch = document.getElementById('account-match');
      currentUserEmail = status.email;
      currentUserMemberId = status.familyMember ? status.familyMember.id : '';
      applyRoleToControls(status.role);
      accountMenu.hidden = false;
      accountName.textContent = status.name || status.email;
      accountEmail.textContent = status.email;
      accountMenu.querySelector('summary').setAttribute('aria-label', accountName.textContent + '，账户菜单');
      accountMatch.textContent = canManageData ? '管理员' : '只读';
      if (status.familyMatch === 'matched' && status.familyMember) {
        accountMatch.textContent += ' · 已识别家庭档案';
      } else if (status.familyMatch === 'ambiguous') {
        accountMatch.textContent += ' · 姓名对应多个档案';
      }
    }).catch(function () {});

    document.addEventListener('click', function (event) {
      if (!accountMenu.contains(event.target)) accountMenu.open = false;
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && accountMenu.open) {
        accountMenu.open = false;
        accountMenu.querySelector('summary').focus();
      }
    });

    logoutButton.addEventListener('click', function () {
      window.location.assign('/auth/logout');
    });
  }

  function applyRoleToControls(role) {
    canManageData = role === 'admin';
    document.body.classList.toggle('readonly-mode', !canManageData);
    ['import-button', 'add-button', 'empty-add-button'].forEach(function (id) {
      document.getElementById(id).hidden = !canManageData;
    });
    var addMemberButton = document.getElementById('add-member-button');
    addMemberButton.hidden = false;
    addMemberButton.disabled = !canManageData;
    addMemberButton.title = canManageData ? '' : '只读账号不能新增成员';
    setMemberFormAccess(canManageData);
    render();
    renderMembers();
  }

  function setMemberFormAccess(canEdit) {
    var memberForm = document.getElementById('member-form');
    memberForm.querySelectorAll('input:not([name="isAdmin"]), select, textarea, #delete-member, button[type="submit"]').forEach(function (control) {
      control.disabled = !canEdit;
    });
    memberForm.elements.isAdmin.disabled = !canEdit;
  }

  function loadMemberRole(member) {
    var memberForm = document.getElementById('member-form');
    var roleCheckbox = memberForm.elements.isAdmin;
    var roleNote = document.getElementById('member-admin-note');
    var roleField = document.getElementById('member-admin-field');
    roleField.hidden = !canManageData;
    roleCheckbox.checked = !!member && member.role === 'admin';
    roleCheckbox.disabled = !canManageData;
    roleNote.textContent = member && member.email
      ? '登录邮箱：' + member.email + '。修改权限后保存成员档案生效。'
      : '可选填登录邮箱；首次登录时也可按姓名唯一匹配。';
  }

  function persist() {
    document.getElementById('last-updated').textContent = '本机服务 · 已自动保存';
  }

  function loadPolicies() {
    return apiJson('/api/policies').then(function (result) {
      policies = result.policies || [];
      if (!policies.length) {
        var legacy = readPolicies();
        if (legacy.length && window.confirm('检测到此浏览器中的 ' + legacy.length + ' 份旧保单。是否迁移到 FF 本机数据库，以便 Agent 查询？')) {
          return apiJson('/api/policies/import', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ policies: legacy })
          }).then(function (imported) {
            policies = imported.policies || [];
            localStorage.removeItem(STORAGE_KEY);
            showToast('已迁移 ' + policies.length + ' 份保单。');
          });
        }
      }
    }).then(function () {
      render();
      renderMembers();
      document.getElementById('last-updated').textContent = '本机数据库 · ' + policies.length + ' 份档案';
    }).catch(function (error) {
      showToast(error.message || '无法读取保单数据库。');
      render();
    });
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (character) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character];
    });
  }

  function safeMarkdownHref(value) {
    var href = String(value || '').trim();
    return /^(https?:\/\/|mailto:)/i.test(href) ? href : '';
  }

  function formatInlineMarkdown(value) {
    var tokens = [];
    var text = String(value == null ? '' : value);
    function preserve(markup) {
      var token = '\u0000' + tokens.length + '\u0000';
      tokens.push(markup);
      return token;
    }

    text = text.replace(/`([^`\n]+)`/g, function (_match, code) {
      return preserve('<code>' + escapeHtml(code) + '</code>');
    });
    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+["']([^"']*)["'])?\)/g, function (_match, label, url) {
      var href = safeMarkdownHref(url);
      if (!href) return label;
      return preserve(
        '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer">' +
        formatInlineMarkdown(label) + '</a>'
      );
    });

    var formatted = escapeHtml(text)
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/__(.+?)__/g, '<strong>$1</strong>')
      .replace(/~~(.+?)~~/g, '<del>$1</del>')
      .replace(/\*([^*\n]+)\*/g, '<em>$1</em>')
      .replace(/(^|[^\w])_([^_\n]+)_(?!\w)/g, '$1<em>$2</em>');
    tokens.forEach(function (markup, index) {
      formatted = formatted.split('\u0000' + index + '\u0000').join(markup);
    });
    return formatted;
  }

  function markdownTableCells(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|')
      .map(function (cell) { return cell.trim(); });
  }

  function isMarkdownTable(lines, index) {
    if (index + 1 >= lines.length || lines[index].indexOf('|') < 0) return false;
    var cells = markdownTableCells(lines[index + 1]);
    return cells.length > 0 && cells.every(function (cell) {
      return /^:?-{3,}:?$/.test(cell);
    });
  }

  function isMarkdownBlockStart(lines, index) {
    var line = lines[index];
    return /^\s{0,3}(?:#{1,6}\s+|```|~~~|>)/.test(line) ||
      /^\s{0,3}(?:[-*_]\s*){3,}$/.test(line) ||
      /^\s{0,3}(?:[-+*]|\d+[.)])\s+/.test(line) ||
      isMarkdownTable(lines, index);
  }

  function formatAssistantMessage(content) {
    var lines = String(content == null ? '' : content).replace(/\r\n?/g, '\n').split('\n');
    var blocks = [];
    var index = 0;

    while (index < lines.length) {
      var line = lines[index];
      if (!line.trim()) {
        index += 1;
        continue;
      }

      var fence = line.match(/^\s{0,3}(```+|~~~+)\s*([A-Za-z0-9_+-]*)\s*$/);
      if (fence) {
        var closeFence = new RegExp(
          '^\\s{0,3}' + fence[1][0] + '{' + fence[1].length + ',}\\s*$'
        );
        var codeLines = [];
        index += 1;
        while (index < lines.length && !closeFence.test(lines[index])) {
          codeLines.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) index += 1;
        var languageClass = fence[2] ? ' class="language-' + fence[2] + '"' : '';
        blocks.push('<pre><code' + languageClass + '>' + escapeHtml(codeLines.join('\n')) + '</code></pre>');
        continue;
      }

      var heading = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
      if (heading) {
        var level = heading[1].length;
        blocks.push('<h' + level + '>' + formatInlineMarkdown(heading[2]) + '</h' + level + '>');
        index += 1;
        continue;
      }

      if (/^\s{0,3}(?:-{3,}|_{3,}|\*{3,})\s*$/.test(line)) {
        blocks.push('<hr>');
        index += 1;
        continue;
      }

      if (/^\s{0,3}>/.test(line)) {
        var quoteLines = [];
        while (index < lines.length && /^\s{0,3}>/.test(lines[index])) {
          quoteLines.push(lines[index].replace(/^\s{0,3}>\s?/, ''));
          index += 1;
        }
        blocks.push('<blockquote>' + formatAssistantMessage(quoteLines.join('\n')) + '</blockquote>');
        continue;
      }

      if (isMarkdownTable(lines, index)) {
        var headerCells = markdownTableCells(lines[index]);
        var separatorCells = markdownTableCells(lines[index + 1]);
        var alignments = separatorCells.map(function (cell) {
          return cell.charAt(0) === ':' && cell.charAt(cell.length - 1) === ':'
            ? 'center'
            : cell.charAt(cell.length - 1) === ':' ? 'right' : 'left';
        });
        var table = ['<table><thead><tr>'];
        headerCells.forEach(function (cell, cellIndex) {
          table.push('<th style="text-align:' + (alignments[cellIndex] || 'left') + '">' +
            formatInlineMarkdown(cell) + '</th>');
        });
        table.push('</tr></thead><tbody>');
        index += 2;
        while (index < lines.length && lines[index].trim() && lines[index].indexOf('|') >= 0) {
          var rowCells = markdownTableCells(lines[index]);
          table.push('<tr>');
          headerCells.forEach(function (_header, cellIndex) {
            table.push('<td style="text-align:' + (alignments[cellIndex] || 'left') + '">' +
              formatInlineMarkdown(rowCells[cellIndex] || '') + '</td>');
          });
          table.push('</tr>');
          index += 1;
        }
        table.push('</tbody></table>');
        blocks.push(table.join(''));
        continue;
      }

      var listMatch = line.match(/^\s{0,3}([-+*]|\d+[.)])\s+(.+)$/);
      if (listMatch) {
        var ordered = /^\d/.test(listMatch[1]);
        var listTag = ordered ? 'ol' : 'ul';
        var items = [];
        while (index < lines.length) {
          var item = lines[index].match(/^\s{0,3}([-+*]|\d+[.)])\s+(.+)$/);
          if (!item || /^\d/.test(item[1]) !== ordered) break;
          items.push('<li>' + formatInlineMarkdown(item[2]) + '</li>');
          index += 1;
        }
        blocks.push('<' + listTag + '>' + items.join('') + '</' + listTag + '>');
        continue;
      }

      var paragraphLines = [line.trim()];
      index += 1;
      while (index < lines.length && lines[index].trim() && !isMarkdownBlockStart(lines, index)) {
        paragraphLines.push(lines[index].trim());
        index += 1;
      }
      blocks.push('<p>' + paragraphLines.map(formatInlineMarkdown).join('<br>') + '</p>');
    }

    return blocks.join('');
  }

  function parseDate(value) {
    if (!value) return null;
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
    if (!match) return null;
    var date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
    return date.getUTCFullYear() === Number(match[1]) && date.getUTCMonth() === Number(match[2]) - 1 && date.getUTCDate() === Number(match[3]) ? date : null;
  }

  function addMonthsClamped(date, months) {
    var year = date.getUTCFullYear();
    var monthIndex = date.getUTCMonth() + months;
    var day = date.getUTCDate();
    var target = new Date(Date.UTC(year, monthIndex, 1));
    var lastDay = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate();
    target.setUTCDate(Math.min(day, lastDay));
    return target;
  }

  function formatDate(date) {
    if (!date) return '未填写';
    return date.getUTCFullYear() + '-' + String(date.getUTCMonth() + 1).padStart(2, '0') + '-' + String(date.getUTCDate()).padStart(2, '0');
  }

  function money(value) {
    return '¥' + Number(value || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  }

  function installmentCount(policy) {
    var perYear = PERIODS_PER_YEAR[policy.frequency] || 1;
    return Math.max(1, Number(policy.termYears || 1) * perYear);
  }

  function estimatePaidInstallments(startDate, frequency, termYears, asOfDate) {
    var start = parseDate(startDate);
    var asOf = asOfDate || localTodayUtc();
    var perYear = PERIODS_PER_YEAR[frequency] || 1;
    var total = Math.max(1, Number(termYears || 1) * perYear);
    if (!start || start > asOf) return 0;

    var estimate = 1;
    var intervalMonths = 12 / perYear;
    for (var installment = 1; installment < total; installment += 1) {
      if (addMonthsClamped(start, installment * intervalMonths) >= asOf) break;
      estimate += 1;
    }
    return estimate;
  }

  function paymentState(policy) {
    var total = installmentCount(policy);
    var paidValue = policy.paidInstallmentsMode === 'auto'
      ? estimatePaidInstallments(policy.startDate, policy.frequency, policy.termYears)
      : Number(policy.paidInstallments) || 0;
    var paid = Math.min(total, Math.max(0, paidValue));
    return { paid: paid, total: total, complete: paid >= total, percent: Math.min(100, Math.round(paid / total * 100)) };
  }

  function nextPayment(policy) {
    var start = parseDate(policy.startDate);
    var state = paymentState(policy);
    if (!start || state.complete) return null;
    var intervalMonths = 12 / (PERIODS_PER_YEAR[policy.frequency] || 1);
    return addMonthsClamped(start, state.paid * intervalMonths);
  }

  function annualPremium(policy) {
    return Number(policy.premium || 0) * (PERIODS_PER_YEAR[policy.frequency] || 1);
  }

  function dayDifference(dateA, dateB) {
    return Math.floor((Date.UTC(dateA.getUTCFullYear(), dateA.getUTCMonth(), dateA.getUTCDate()) - Date.UTC(dateB.getUTCFullYear(), dateB.getUTCMonth(), dateB.getUTCDate())) / 86400000);
  }

  function localTodayUtc() {
    var now = new Date();
    return new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()));
  }

  function isDueSoon(policy) {
    var date = nextPayment(policy);
    if (!date) return false;
    var days = dayDifference(date, localTodayUtc());
    return days >= 0 && days <= 30;
  }

  function upcomingPaymentMonths() {
    var today = localTodayUtc();
    var firstMonth = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), 1));
    var months = Array.from({ length: 24 }, function (_, index) {
      var date = addMonthsClamped(firstMonth, index);
      return { date: date, amount: 0, count: 0 };
    });
    policies.forEach(function (policy) {
      var start = parseDate(policy.startDate);
      var state = paymentState(policy);
      if (!start || state.complete) return;
      var intervalMonths = 12 / (PERIODS_PER_YEAR[policy.frequency] || 1);
      for (var installment = state.paid; installment < state.total; installment += 1) {
        var dueDate = addMonthsClamped(start, installment * intervalMonths);
        var offset = (dueDate.getUTCFullYear() - firstMonth.getUTCFullYear()) * 12 + dueDate.getUTCMonth() - firstMonth.getUTCMonth();
        if (offset >= 0 && offset < months.length) {
          months[offset].amount += Number(policy.premium) || 0;
          months[offset].count += 1;
        }
      }
    });
    return months;
  }

  function compactMoney(value) {
    if (value >= 10000) return (value / 10000).toFixed(value % 10000 ? 1 : 0) + '万';
    if (value >= 1000) return (value / 1000).toFixed(value % 1000 ? 1 : 0) + '千';
    return value ? String(Math.round(value)) : '';
  }

  function renderPaymentChart() {
    var months = upcomingPaymentMonths();
    var maxAmount = Math.max.apply(null, months.map(function (month) { return month.amount; }));
    document.getElementById('payment-chart').innerHTML = months.map(function (month) {
      var year = month.date.getUTCFullYear();
      var monthNumber = month.date.getUTCMonth() + 1;
      var label = String(year).slice(-2) + '/' + String(monthNumber).padStart(2, '0');
      var height = maxAmount ? Math.max(3, Math.round(month.amount / maxAmount * 100)) : 0;
      var description = year + ' 年 ' + monthNumber + ' 月 · ' + money(month.amount) + ' · ' + month.count + ' 笔';
      return '<div class="payment-chart-column" role="listitem" aria-label="' + escapeHtml(description) + '" title="' + escapeHtml(description) + '">' +
        '<span class="payment-chart-amount">' + escapeHtml(compactMoney(month.amount)) + '</span>' +
        '<div class="payment-chart-plot"><span class="payment-chart-bar' + (month.amount ? ' has-payment' : '') + '" style="--bar-height:' + height + '%"></span></div>' +
        '<span class="payment-chart-month">' + label + '</span></div>';
    }).join('');
  }

  function compactCashValue(value) {
    if (value == null) return '未知';
    var amount = Number(value);
    if (amount >= 100000000) return (amount / 100000000).toFixed(amount % 100000000 ? 1 : 0) + '亿';
    if (amount >= 10000) return (amount / 10000).toFixed(amount % 10000 ? 1 : 0) + '万';
    if (amount >= 1000) return (amount / 1000).toFixed(amount % 1000 ? 1 : 0) + '千';
    return amount.toLocaleString('zh-CN', { maximumFractionDigits: 0 });
  }

  function renderCashValueDashboardChart() {
    var container = document.getElementById('cash-value-timeline-charts');
    var projectionContainer = document.getElementById('cash-value-projection-timeline-charts');
    var message = cashValueTimelineError
      ? '<p class="cash-value-timeline-error">现金价值年度图读取失败：' + escapeHtml(cashValueTimelineError) + '</p>'
      : '';
    if (!cashValueTimeline) {
      container.innerHTML = message || '<div class="cash-value-empty">正在读取现金价值年度数据…</div>';
      projectionContainer.innerHTML = message || '<div class="cash-value-empty">正在读取已确认的未来预期…</div>';
      return;
    }
    if (!cashValueTimeline.currencies.length) {
      container.innerHTML = message + '<div class="cash-value-empty">还没有可展示的实际现金价值记录。</div>';
    } else {
      container.innerHTML = message + cashValueTimeline.currencies.map(function (series) {
        var maxAmount = Math.max.apply(null, series.points.map(function (point) {
          return point.total == null ? 0 : Number(point.total);
        }));
        var columns = series.points.map(function (point) {
          var amount = point.total == null ? null : Number(point.total);
          var hasUnknown = point.unknownPolicies.length > 0;
          var noData = amount == null && !hasUnknown;
          var height = amount == null || !maxAmount ? 0 : Math.max(amount ? 3 : 2, Math.round(amount / maxAmount * 100));
          var amountLabel = amount == null ? (hasUnknown ? '未知' : '—') : compactCashValue(point.total);
          var description = point.year + ' 年末 · ' + series.currency + ' · ' +
            (amount == null ? (hasUnknown ? '现金价值未知' : '暂无记录') : point.total) +
            ' · 已知 ' + point.policyCount + ' 份' +
            (hasUnknown ? ' · 未知 ' + point.unknownPolicies.length + ' 份' : '');
          var content = '<span class="cash-value-timeline-amount">' + escapeHtml(amountLabel) + '</span>' +
            '<span class="cash-value-timeline-plot"><span class="cash-value-timeline-bar' +
            (amount != null ? ' has-value' : hasUnknown ? ' unknown' : '') +
            '" style="--bar-height:' + height + '%"></span></span>' +
            '<span class="cash-value-timeline-year">' + point.year + '</span>';
          return noData
            ? '<div class="cash-value-timeline-column no-data" title="' + escapeHtml(description) + '">' + content + '</div>'
            : '<button type="button" class="cash-value-timeline-column" data-cash-value-timeline-year="' +
              point.year + '" data-cash-value-timeline-currency="' + escapeHtml(series.currency) +
              '" aria-label="' + escapeHtml(description) + '" title="' + escapeHtml(description) + '">' +
              content + '</button>';
        }).join('');
        return '<section class="cash-value-timeline-currency"><h4>' + escapeHtml(series.currency) +
          ' <span>已知实际现金价值合计 · 未知金额不按 0 计入</span></h4><div class="cash-value-timeline-scroll">' +
          '<div class="cash-value-timeline-chart" style="--year-count:' + series.points.length + '">' +
          columns + '</div></div></section>';
      }).join('');
    }
    renderCashValueProjectionTimeline();
  }

  function renderCashValueProjectionTimeline() {
    var container = document.getElementById('cash-value-projection-timeline-charts');
    if (!cashValueTimeline) return;
    if (!cashValueTimeline.projectionCurrencies.length) {
      container.innerHTML = '<div class="cash-value-empty">还没有已确认的未来现金价值预期。</div>';
      return;
    }
    container.innerHTML = cashValueTimeline.projectionCurrencies.map(function (series) {
      var currencyCharts = ['guaranteed', 'non_guaranteed'].map(function (basis) {
        var label = basis === 'guaranteed' ? '保证' : '非保证';
        var maxAmount = Math.max.apply(null, series.points.map(function (point) {
          return point[basis].total == null ? 0 : Number(point[basis].total);
        }));
        var columns = series.points.map(function (point) {
          var bucket = point[basis];
          var amount = bucket.total == null ? null : Number(bucket.total);
          var hasUnknown = bucket.unknownPolicies.length > 0;
          var noData = amount == null && !hasUnknown;
          var height = amount == null || !maxAmount ? 0 : Math.max(amount ? 3 : 2, Math.round(amount / maxAmount * 100));
          var amountLabel = amount == null ? (hasUnknown ? '未知' : '—') : compactCashValue(bucket.total);
          var description = point.year + ' 年 · ' + series.currency + ' · ' + label +
            '预期 · ' + (amount == null ? (hasUnknown ? '现金价值未知' : '暂无记录') : bucket.total) +
            ' · 已知 ' + bucket.policyCount + ' 份' +
            (hasUnknown ? ' · 未知 ' + bucket.unknownPolicies.length + ' 份' : '');
          var content = '<span class="cash-value-timeline-amount">' + escapeHtml(amountLabel) + '</span>' +
            '<span class="cash-value-timeline-plot"><span class="cash-value-timeline-bar ' + basis +
            (amount == null ? (hasUnknown ? ' unknown' : '') : ' has-value') +
            '" style="--bar-height:' + height + '%"></span></span>' +
            '<span class="cash-value-timeline-year">' + point.year + '</span>';
          return noData
            ? '<div class="cash-value-timeline-column no-data" title="' + escapeHtml(description) + '">' + content + '</div>'
            : '<button type="button" class="cash-value-timeline-column" data-cash-value-forecast-year="' +
              point.year + '" data-cash-value-forecast-currency="' + escapeHtml(series.currency) +
              '" data-cash-value-forecast-basis="' + basis + '" aria-label="' +
              escapeHtml(description) + '" title="' + escapeHtml(description) + '">' + content + '</button>';
        }).join('');
        return '<section class="cash-value-forecast-basis"><h5>' + label +
          '现金价值</h5><div class="cash-value-timeline-scroll"><div class="cash-value-timeline-chart" style="--year-count:' +
          series.points.length + '">' + columns + '</div></div></section>';
      }).join('');
      return '<section class="cash-value-timeline-currency"><h4>' + escapeHtml(series.currency) +
        '</h4>' + currencyCharts + '</section>';
    }).join('');
  }

  function renderCashValueTimelineBreakdown(currency, year) {
    var series = cashValueTimeline && cashValueTimeline.currencies.find(function (item) {
      return item.currency === currency;
    });
    var point = series && series.points.find(function (item) {
      return item.year === year;
    });
    var container = document.getElementById('cash-value-timeline-breakdown');
    if (!point) {
      container.textContent = '没有找到该年度的现金价值明细。';
      return;
    }
    var known = point.components.map(function (item) {
      return '<li><button type="button" data-open-cash-value-policy="' + escapeHtml(item.policyId) +
        '">' + escapeHtml(item.policyName) + '</button><span>' +
        escapeHtml(formatCashMoney(item.cashValue, currency)) + '</span><small>估值日 ' +
        escapeHtml(item.valuationDate) + '</small></li>';
    }).join('');
    var unknown = point.unknownPolicies.map(function (item) {
      return '<li><button type="button" data-open-cash-value-policy="' + escapeHtml(item.policyId) +
        '">' + escapeHtml(item.policyName) + '</button><span>未知</span><small>估值日 ' +
        escapeHtml(item.valuationDate) + ' · 不回填更早金额</small></li>';
    }).join('');
    container.innerHTML = '<h4>' + year + ' 年末 · ' + escapeHtml(currency) +
      ' · 已知金额合计 ' + escapeHtml(point.total == null ? '未知' : formatCashMoney(point.total, currency)) +
      '</h4>' + (known || unknown
        ? '<ul>' + known + unknown + '</ul>'
        : '<p>该年度没有此币种的实际现金价值记录。</p>');
  }

  function renderCashValueProjectionBreakdown(currency, year, basis) {
    var series = cashValueTimeline && cashValueTimeline.projectionCurrencies.find(function (item) {
      return item.currency === currency;
    });
    var point = series && series.points.find(function (item) {
      return item.year === year;
    });
    var bucket = point && point[basis];
    var container = document.getElementById('cash-value-timeline-breakdown');
    if (!bucket) {
      container.textContent = '没有找到该年度的未来预期明细。';
      return;
    }
    var basisLabel = basis === 'guaranteed' ? '保证' : '非保证';
    var known = bucket.components.map(function (item) {
      return '<li><button type="button" data-open-cash-value-policy="' + escapeHtml(item.policyId) +
        '">' + escapeHtml(item.policyName) + '</button><span>' +
        escapeHtml(formatCashMoney(item.cashValue, currency)) + '</span><small>目标日 ' +
        escapeHtml(item.targetDate) + ' · 版本演示日 ' + escapeHtml(item.projectionDate) + '</small></li>';
    }).join('');
    var unknown = bucket.unknownPolicies.map(function (item) {
      return '<li><button type="button" data-open-cash-value-policy="' + escapeHtml(item.policyId) +
        '">' + escapeHtml(item.policyName) + '</button><span>未知</span><small>目标日 ' +
        escapeHtml(item.targetDate) + ' · 版本演示日 ' + escapeHtml(item.projectionDate) +
        ' · 该点未记录现金价值</small></li>';
    }).join('');
    container.innerHTML = '<h4>' + year + ' 年 · ' + escapeHtml(currency) + ' · ' +
      basisLabel + '预期合计 ' +
      escapeHtml(bucket.total == null ? '未知' : formatCashMoney(bucket.total, currency)) +
      '</h4>' + (known || unknown
        ? '<ul>' + known + unknown + '</ul>'
        : '<p>该年度没有此币种和预期基础的有效点。</p>');
  }

  function renderPolicyCashValueTimeline(policyId) {
    if (!cashValueTimeline) {
      return '<div class="cash-value-empty">' +
        escapeHtml(cashValueTimelineError || '正在读取本保单的年度图表…') + '</div>';
    }
    var policyTimeline = cashValueTimeline.policies.find(function (item) {
      return item.policyId === policyId;
    });
    if (!policyTimeline || !policyTimeline.points.length) {
      return '<div class="cash-value-empty">暂无本保单的实际现金价值年末记录。</div>';
    }
    var currencies = Array.from(new Set(policyTimeline.points.map(function (point) {
      return point.currency;
    }))).sort();
    var charts = currencies.map(function (currency) {
      var points = policyTimeline.points.filter(function (point) {
        return point.currency === currency;
      });
      var maxAmount = Math.max.apply(null, points.map(function (point) {
        return point.cashValue == null ? 0 : Number(point.cashValue);
      }));
      var columns = points.map(function (point) {
        var amount = point.cashValue == null ? null : Number(point.cashValue);
        var height = amount == null || !maxAmount ? 0 : Math.max(amount ? 3 : 2, Math.round(amount / maxAmount * 100));
        var label = amount == null ? '未知' : compactCashValue(point.cashValue);
        var description = point.year + ' 年末 · ' + currency + ' · ' +
          (amount == null ? '现金价值未知' : point.cashValue) + ' · 原估值日 ' + point.valuationDate;
        return '<div class="cash-value-timeline-column' + (amount == null ? ' unknown-column' : '') +
          '" title="' + escapeHtml(description) + '"><span class="cash-value-timeline-amount">' +
          escapeHtml(label) + '</span><span class="cash-value-timeline-plot"><span class="cash-value-timeline-bar' +
          (amount == null ? ' unknown' : ' has-value') + '" style="--bar-height:' + height +
          '%"></span></span><span class="cash-value-timeline-year">' + point.year + '</span></div>';
      }).join('');
      return '<div class="cash-value-timeline-currency"><h5>' + escapeHtml(currency) +
        '</h5><div class="cash-value-timeline-scroll"><div class="cash-value-timeline-chart policy-cash-value-chart" style="--year-count:' +
        points.length + '">' + columns + '</div></div></div>';
    }).join('');
    return '<section class="policy-cash-value-timeline"><h4 class="cash-value-subheading">实际现金价值年度走势</h4>' +
      '<p>按每年年末最新实际记录；当年无新记录时沿用此前记录，并注明原估值日期。最新记录金额未知时不回填旧值。</p>' +
      charts + '</section>';
  }

  function loadCashValueTimeline() {
    var requestId = ++cashValueTimelineRequestId;
    cashValueTimelineError = '';
    renderCashValueDashboardChart();
    apiJson('/api/cash-value-timeline').then(function (result) {
      if (requestId !== cashValueTimelineRequestId) return;
      cashValueTimeline = result;
    }).catch(function (error) {
      if (requestId === cashValueTimelineRequestId) {
        cashValueTimelineError = error.message || '无法读取年度现金价值数据。';
      }
    }).then(function () {
      if (requestId !== cashValueTimelineRequestId) return;
      renderCashValueDashboardChart();
      if (selectedId && cashValueState.policyId === selectedId) {
        renderCashValueSection('cash-value-section', false);
        renderCashValueSection('policy-cash-value-section', canManageData);
      }
    });
  }

  function updateSummary() {
    var dueSoon = policies.filter(isDueSoon).sort(function (a, b) { return nextPayment(a) - nextPayment(b); });
    var paid = policies.filter(function (policy) { return paymentState(policy).complete; }).length;
    var premiumTotals = policies.reduce(function (totals, policy) {
      var state = paymentState(policy);
      var installmentPremium = Number(policy.premium) || 0;
      totals.total += state.total * installmentPremium;
      totals.paid += state.paid * installmentPremium;
      return totals;
    }, { total: 0, paid: 0 });
    document.getElementById('total-count').innerHTML = policies.length + '<span>份</span>';
    document.getElementById('annual-total').textContent = money(policies.reduce(function (sum, policy) {
      return sum + (paymentState(policy).complete ? 0 : annualPremium(policy));
    }, 0));
    document.getElementById('total-premium').textContent = money(premiumTotals.total);
    document.getElementById('paid-premium').textContent = money(premiumTotals.paid);
    document.getElementById('unpaid-premium').textContent = money(Math.max(0, premiumTotals.total - premiumTotals.paid));
    document.getElementById('due-count').innerHTML = dueSoon.length + '<span>笔</span>';
    document.getElementById('due-caption').textContent = dueSoon.length ? '最近一笔 ' + formatDate(nextPayment(dueSoon[0])) : '近期没有缴费安排';
    document.getElementById('paid-count').innerHTML = paid + '<span>份</span>';
    renderPaymentChart();
    renderCashValueDashboardChart();
  }

  function updatePolicyFilterOptions() {
    [
      { id: 'insured-filter', label: '全部被保险人', values: policies.map(function (policy) { return policy.insured; }) },
      { id: 'type-filter', label: '全部险种', values: policies.map(function (policy) { return policy.type || '其他'; }) }
    ].forEach(function (filter) {
      var select = document.getElementById(filter.id);
      var selected = select.value;
      var values = Array.from(new Set(filter.values.filter(Boolean))).sort(function (a, b) { return a.localeCompare(b, 'zh-CN'); });
      select.innerHTML = '<option value="">' + filter.label + '</option>' + values.map(function (value) {
        return '<option value="' + escapeHtml(value) + '">' + escapeHtml(value) + '</option>';
      }).join('');
      if (values.indexOf(selected) !== -1) select.value = selected;
    });
  }

  function render() {
    updatePolicyFilterOptions();
    var query = document.getElementById('search-input').value.trim().toLowerCase();
    var status = document.getElementById('status-filter').value;
    var insured = document.getElementById('insured-filter').value;
    var type = document.getElementById('type-filter').value;
    var filtered = policies.filter(function (policy) {
      var state = paymentState(policy);
      var matchesStatus = status === 'all' ||
        (status === 'paid' ? state.complete :
          status === 'due30' ? isDueSoon(policy) : !state.complete);
      var searchText = [policy.name, policy.company, policy.insured, policy.type, policy.policyNumber].join(' ').toLowerCase();
      return matchesStatus && (!insured || policy.insured === insured) &&
        (!type || (policy.type || '其他') === type) &&
        (!query || searchText.indexOf(query) !== -1);
    });
    if (activeSort.key === 'insured') {
      filtered.sort(function (a, b) {
        return activeSort.direction * (a.insured || '').localeCompare(b.insured || '', 'zh-CN');
      });
    } else if (activeSort.key === 'next-payment') {
      filtered.sort(function (a, b) {
        var dateA = nextPayment(a);
        var dateB = nextPayment(b);
        if (!dateA && !dateB) return 0;
        if (!dateA) return 1;
        if (!dateB) return -1;
        return activeSort.direction * (dateA - dateB);
      });
    } else if (status === 'due30') {
      filtered.sort(function (a, b) {
        var dateA = nextPayment(a);
        var dateB = nextPayment(b);
        if (!dateA && !dateB) return 0;
        if (!dateA) return 1;
        if (!dateB) return -1;
        return dateA - dateB;
      });
    }
    document.querySelectorAll('.sort-button').forEach(function (button) {
      var isActive = button.dataset.sort === activeSort.key;
      button.classList.toggle('active', isActive);
      button.setAttribute('aria-sort', isActive ? (activeSort.direction === 1 ? 'ascending' : 'descending') : 'none');
      button.querySelector('.sort-indicator').textContent = isActive ? (activeSort.direction === 1 ? '↑' : '↓') : '↕';
    });
    document.getElementById('list-count').textContent = filtered.length;
    document.getElementById('empty-state').classList.toggle('visible', filtered.length === 0);
    var emptyTitle = document.getElementById('empty-title');
    var emptyDescription = document.getElementById('empty-description');
    var noPolicies = policies.length === 0;
    emptyTitle.textContent = noPolicies ? '还没有保单档案' : (status === 'due30' ? '未来 30 天内没有待缴保单' : '没有符合条件的保单');
    emptyDescription.textContent = noPolicies
      ? '先录入一份保单，集中查看保障内容与缴费安排。'
      : (status === 'due30' ? '当前没有需要在未来 30 天缴费的保单。' : '试试调整搜索内容、成员、险种或缴费状态筛选。');
    document.getElementById('empty-add-button').hidden = !noPolicies || !canManageData;
    document.querySelector('table').style.display = filtered.length ? 'table' : 'none';
    rows.innerHTML = filtered.map(function (policy) {
      var state = paymentState(policy);
      var next = nextPayment(policy);
      var soon = next && dayDifference(next, localTodayUtc()) >= 0 && dayDifference(next, localTodayUtc()) <= 30;
      var progress = state.complete ? '<span class="paid-tag">已缴清</span>' : '<span class="progress-copy">' + state.paid + ' / ' + state.total + ' 期</span><div class="progress-track"><div class="progress-fill" style="width:' + state.percent + '%"></div></div>';
      return '<tr data-id="' + escapeHtml(policy.id) + '" tabindex="0" aria-label="查看' + escapeHtml(policy.name) + '详情">' +
        '<td><div class="policy-name">' + escapeHtml(policy.name) + '</div><div class="policy-company">' + escapeHtml(policy.company || '保险公司未填写') + '</div></td>' +
        '<td>' + escapeHtml(policy.insured) + '</td>' +
        '<td><span class="type-mark">' + escapeHtml(policy.type || '其他') + '</span><span class="coverage-cell" title="' + escapeHtml(policy.coverage || '保障概要未填写') + '">' + escapeHtml(policy.coverage || '保障概要未填写') + '</span></td>' +
        '<td class="money-cell">' + money(annualPremium(policy)) + '</td>' +
        '<td>' + progress + '</td>' +
        '<td>' + (next ? '<span class="next-date' + (soon ? ' next-date-soon' : '') + '">' + formatDate(next) + '</span>' : '<span class="paid-tag">无需续缴</span>') + '</td>' +
        '<td><button class="row-menu" type="button" title="查看详情" aria-label="查看详情">···</button></td></tr>';
    }).join('');
    updateSummary();
  }

  function showToast(message) {
    var toast = document.getElementById('toast');
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove('show'); }, 2600);
  }

  function activatePolicyTab(name, focusTab) {
    var tabs = Array.prototype.slice.call(
      document.querySelectorAll('#policy-dialog [data-policy-tab]')
    );
    tabs.forEach(function (tab) {
      var selected = tab.dataset.policyTab === name;
      tab.setAttribute('aria-selected', selected ? 'true' : 'false');
      tab.tabIndex = selected ? 0 : -1;
    });
    document.querySelectorAll('#policy-dialog [data-policy-tab-panel]').forEach(function (panel) {
      panel.hidden = panel.dataset.policyTabPanel !== name;
    });
    var activeTab = tabs.find(function (tab) { return tab.dataset.policyTab === name; });
    if (focusTab && activeTab) activeTab.focus();
    var formBody = document.querySelector('#policy-dialog .form-body');
    if (formBody) formBody.scrollTop = 0;
  }

  function closePolicyForm() {
    if (policyFormDirty && !window.confirm('有尚未保存的保单资料，确定放弃修改并离开吗？')) return;
    policyFormDirty = false;
    policyDialog.close();
  }

  function openForm(policy) {
    editingId = policy ? policy.id : null;
    selectedId = policy ? policy.id : null;
    policyFormDirty = false;
    form.reset();
    document.getElementById('dialog-title').textContent = policy ? '编辑保单' : '新增保单';
    fields.startDate.value = policy ? policy.startDate || '' : new Date().toISOString().slice(0, 10);
    fields.paidInstallments.value = policy ? policy.paidInstallments : 0;
    ['name', 'company', 'policyNumber', 'insured', 'type', 'coverage', 'cashValueStatus', 'premium', 'frequency', 'termYears', 'paidInstallments', 'coverageEnd', 'beneficiary', 'bonusStart', 'payoutFrequency', 'payoutAmount', 'returnRate', 'notes'].forEach(function (name) {
      if (policy && policy[name] != null) fields[name].value = policy[name];
    });
    fields.insuredMemberId.value = policy ? policy.insuredMemberId || '' : '';
    fields.autoPaidInstallments.checked = policy ? policy.paidInstallmentsMode === 'auto' : true;
    updatePaidInstallmentEstimate();
    updateAnnuityFields();
    activatePolicyTab('basic');
    document.getElementById('policy-cash-value-new-policy').hidden = !!policy;
    if (policy) {
      renderPolicyDocumentsForPolicy(policy.id);
      loadCashValueData(policy.id);
    } else {
      cashValueState = { policyId: '', records: [], projections: [] };
      document.getElementById('policy-cash-value-section').innerHTML = '';
      renderPolicyDocumentsForPolicy('');
    }
    policyDialog.showModal();
  }

  function updatePaidInstallmentEstimate() {
    var automatic = fields.autoPaidInstallments.checked;
    fields.paidInstallments.readOnly = automatic;
    if (automatic) {
      fields.paidInstallments.value = estimatePaidInstallments(
        fields.startDate.value,
        fields.frequency.value,
        fields.termYears.value
      );
    }
    document.getElementById('paid-estimate-note').textContent = automatic
      ? '按生效日和缴费频率估算；当前应缴期不计为已缴。请以实际缴费记录核对。'
      : '手动模式：请根据实际缴费记录填写。';
  }

  function updateAnnuityFields() {
    var visible = fields.type.value === '年金险';
    Array.prototype.forEach.call(document.querySelectorAll('.annuity-field'), function (field) {
      field.hidden = !visible;
    });
  }

  function detailRow(label, value, full) {
    var content = value ? escapeHtml(value) : '<span class="detail-value subtle">未填写</span>';
    return '<div class="detail-field' + (full ? ' full' : '') + '"><div class="detail-label">' + label + '</div><div class="detail-value">' + content + '</div></div>';
  }

  function formatCashMoney(value, currency) {
    if (value == null || value === '') return '未记录';
    var parts = String(value).split('.');
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return escapeHtml(currency) + ' ' + parts.join('.');
  }

  function cashValueStatusLabel(status) {
    return status === 'available' ? '有现金价值' : status === 'not_available' ? '无现金价值' : '现金价值状态未知';
  }

  function cashValueSourceLabel(sourceType) {
    return {
      manual: '手工记录',
      insurer_statement: '保险公司对账单',
      insurer_quotation: '保险公司查询/报价',
      policy_document: '保单文件',
      insurer_illustration: '保险公司利益演示',
      policy_cash_value_table: '保单现金价值表',
      other: '其他'
    }[sourceType] || '未注明';
  }

  function latestRecordsByCurrency(records) {
    var latest = {};
    records.forEach(function (record) {
      var previous = latest[record.currency];
      if (!previous || record.valuationDate > previous.valuationDate ||
          (record.valuationDate === previous.valuationDate &&
            (record.createdAt > previous.createdAt ||
              (record.createdAt === previous.createdAt && record.id > previous.id)))) {
        latest[record.currency] = record;
      }
    });
    return Object.keys(latest).sort().map(function (currency) {
      return latest[currency];
    });
  }

  function linkedCashValueDocuments(policyId, selectedDocumentId) {
    var documents = policyDocuments.filter(function (document) {
      return (document.policyIds || []).indexOf(policyId) >= 0 ||
        document.id === selectedDocumentId;
    });
    return '<option value="">不关联</option>' + documents.map(function (document) {
      return '<option value="' + escapeHtml(document.id) + '"' +
        (document.id === selectedDocumentId ? ' selected' : '') + '>' +
        escapeHtml(document.filename) + '</option>';
    }).join('');
  }

  function renderCashValueSection(containerId, editable) {
    var container = document.getElementById(containerId);
    if (!container || cashValueState.policyId !== selectedId) return;
    var policy = policies.find(function (item) { return item.id === selectedId; });
    if (!policy) return;
    var records = cashValueState.records;
    var latestActualRecords = latestRecordsByCurrency(records);
    var projections = cashValueState.projections;
    function actualValueCard(title, field) {
      var values = latestActualRecords.length
        ? latestActualRecords.map(function (record) {
          var missing = record[field] == null;
          return '<div class="cash-value-latest-entry"><strong>' +
            formatCashMoney(record[field], record.currency) + '</strong><small>' +
            escapeHtml(record.currency) + ' · 估值日 ' + escapeHtml(record.valuationDate) +
            (missing ? ' · 此估值日未记录该值，不继承早期金额' : '') +
            '</small></div>';
        }).join('')
        : '<strong>未录入</strong><small>暂无记录，不按 0 处理</small>';
      return '<div class="cash-value-card"><span>' + title + '</span>' +
        values + '</div>';
    }
    var latestConfirmed = projections.find(function (projection) {
      return projection.status === 'confirmed';
    });
    var latestConfirmedPoint = latestConfirmed && latestConfirmed.points.length
      ? latestConfirmed.points[latestConfirmed.points.length - 1] : null;
    var latestProjectionValues = latestConfirmedPoint
      ? latestConfirmed.points.filter(function (point) {
        return point.targetDate === latestConfirmedPoint.targetDate;
      }).map(function (point) {
        var basis = point.projectionBasis === 'guaranteed' ? '保证' : '非保证';
        var values = [];
        if (point.cashValue != null) values.push('现金 ' + formatCashMoney(point.cashValue, latestConfirmed.currency));
        if (point.surrenderValue != null) values.push('退保 ' + formatCashMoney(point.surrenderValue, latestConfirmed.currency));
        return basis + ' ' + values.join(' / ');
      }).join(' · ') : '';
    var projectionSummary = latestConfirmed
      ? {
        currency: latestConfirmed.currency,
        projectionDate: latestConfirmed.projectionDate,
        summary: latestProjectionValues || latestConfirmed.points.length + ' 个预期值点'
      }
      : null;
    var projectionCard = '<div class="cash-value-card projected"><span>最新已确认的未来现金价值预期</span><strong>' +
      (projectionSummary ? escapeHtml(projectionSummary.currency) + ' · ' +
        escapeHtml(projectionSummary.summary) : '暂无已确认的未来现金价值预期') +
      '</strong><small>' + (projectionSummary
        ? '演示日期 · ' + escapeHtml(projectionSummary.projectionDate) + ' · 不计入当前资产'
        : '未来现金价值预期与实际记录分开展示') + '</small></div>';
    var actualRows = records.length ? records.map(function (record) {
      var sourceDocument = policyDocuments.find(function (document) {
        return document.id === record.sourceDocumentId;
      });
      var source = record.sourceDocumentId
        ? (sourceDocument
          ? '<a href="/api/policy-documents/' + encodeURIComponent(sourceDocument.id) +
            '/file">' + escapeHtml(sourceDocument.filename) + '</a>'
          : '关联文档')
        : '—';
      return '<tr><td>' + escapeHtml(record.valuationDate) + '</td><td>' +
        escapeHtml(record.currency) + '</td><td>' +
        formatCashMoney(record.cashValue, record.currency) + '</td><td>' +
        formatCashMoney(record.surrenderValue, record.currency) + '</td><td>' +
        escapeHtml(cashValueSourceLabel(record.sourceType)) + ' · ' + source +
        (record.notes ? '<small>' + escapeHtml(record.notes) + '</small>' : '') +
        '</td>' + (editable
          ? '<td><button type="button" class="text-button" data-edit-cash-value="' +
            escapeHtml(record.id) + '">编辑</button></td>'
          : '') + '</tr>';
    }).join('') : '<tr><td colspan="' + (editable ? '6' : '5') +
      '"><div class="cash-value-empty">还没有实际现金价值记录；状态为“未知”不代表没有现金价值。</div></td></tr>';
    var projectionCards = projections.length ? projections.map(function (projection) {
      var statusLabel = projection.status === 'confirmed' ? '已确认' :
        projection.status === 'superseded' ? '已替代' : '草稿';
      var points = projection.points.map(function (point) {
        return '<tr><td>' + escapeHtml(point.targetDate) + '</td><td>' +
          (point.policyYear == null ? '—' : escapeHtml(point.policyYear)) + '</td><td>' +
          (point.projectionBasis === 'guaranteed' ? '保证' : '非保证') + '</td><td>' +
          formatCashMoney(point.cashValue, projection.currency) + '</td><td>' +
          formatCashMoney(point.surrenderValue, projection.currency) + '</td></tr>';
      }).join('');
      var actions = '';
      if (editable && projection.status === 'draft') {
        actions = '<button type="button" class="text-button" data-edit-cash-projection="' +
          escapeHtml(projection.id) + '">编辑草稿</button> <button type="button" class="text-button" data-confirm-cash-projection="' +
          escapeHtml(projection.id) + '">确认</button> <button type="button" class="text-button" data-supersede-cash-projection="' +
          escapeHtml(projection.id) + '">标记为已替代</button>';
      } else if (editable && projection.status === 'confirmed') {
        actions = '<button type="button" class="text-button" data-supersede-cash-projection="' +
          escapeHtml(projection.id) + '">标记为已替代</button>';
      }
      return '<article class="cash-value-projection"><div class="cash-value-projection-head"><div><strong>' +
        escapeHtml(cashValueSourceLabel(projection.sourceType)) + ' · ' +
        escapeHtml(projection.currency) + '</strong><small>演示日期 ' +
        escapeHtml(projection.projectionDate) + (projection.sourceDocumentId
          ? ' · 已关联来源文档' : '') + (projection.notes
          ? ' · ' + escapeHtml(projection.notes) : '') +
        '</small></div><div><span class="cash-value-badge ' +
        (projection.status === 'confirmed' ? 'confirmed' :
          projection.status === 'superseded' ? 'superseded' : '') + '">' +
        statusLabel + '</span> ' + actions + '</div></div>' +
        (points ? '<div class="cash-value-table-wrap"><table class="cash-value-table"><thead><tr><th>目标日期</th><th>保单年度</th><th>演示基础</th><th>现金价值</th><th>退保价值</th></tr></thead><tbody>' +
          points + '</tbody></table></div>' : '<div class="cash-value-empty">此预期版本尚无预期值点。</div>') +
        '<p class="cash-value-disclaimer">非保证利益为基于假设的估算，并非保证给付。未来现金价值预期不计入当前资产。</p></article>';
    }).join('') : '<div class="cash-value-empty">还没有未来现金价值预期。</div>';
    container.innerHTML =
      '<p class="cash-value-status-note">现金价值状态：' +
      escapeHtml(cashValueStatusLabel(policy.cashValueStatus)) +
      '。状态表示保单是否具有现金价值，不代表已录入金额。</p>' +
      '<div class="cash-value-overview">' +
      actualValueCard('最新实际现金价值', 'cashValue') +
      actualValueCard('最新实际退保价值', 'surrenderValue') +
      projectionCard + '</div>' +
      renderPolicyCashValueTimeline(policy.id) +
      (editable ? '<div class="cash-value-section-actions"><button type="button" class="button button-outline" data-add-cash-value>新增实际记录</button><button type="button" class="button button-outline" data-add-cash-projection>新增未来现金价值预期</button></div>' : '') +
      '<h4 class="cash-value-subheading">实际历史记录</h4>' +
      '<div class="cash-value-table-wrap"><table class="cash-value-table"><thead><tr><th>估值日期</th><th>币种</th><th>现金价值</th><th>退保价值</th><th>来源 / 备注</th>' +
      (editable ? '<th>操作</th>' : '') + '</tr></thead><tbody>' +
      actualRows + '</tbody></table></div>' +
      '<h4 class="cash-value-subheading">未来现金价值预期版本 <span>仅供参考，不计入当前资产</span></h4>' +
      projectionCards;
  }

  function loadCashValueData(policyId) {
    cashValueState = { policyId: policyId, records: [], projections: [] };
    [document.getElementById('cash-value-section'),
      document.getElementById('policy-cash-value-section')].forEach(function (container) {
      if (container) container.innerHTML = '<div class="cash-value-empty">正在读取现金价值记录…</div>';
    });
    Promise.all([
      apiJson('/api/policies/' + encodeURIComponent(policyId) + '/cash-values'),
      apiJson('/api/policies/' + encodeURIComponent(policyId) + '/cash-value-projections')
    ]).then(function (results) {
      if (selectedId !== policyId) return;
      cashValueState.records = results[0].records || [];
      cashValueState.projections = results[1].projections || [];
      renderCashValueSection('cash-value-section', false);
      renderCashValueSection('policy-cash-value-section', canManageData);
    }).catch(function (error) {
      if (selectedId === policyId) {
        [document.getElementById('cash-value-section'),
          document.getElementById('policy-cash-value-section')].forEach(function (container) {
          if (container) {
            container.innerHTML = '<div class="cash-value-empty">' +
              escapeHtml(error.message || '无法读取现金价值记录。') + '</div>';
          }
        });
      }
    });
  }

  function setCurrencyOption(select, currency) {
    if (!currency) return;
    var exists = Array.prototype.some.call(select.options, function (option) {
      return option.value === currency;
    });
    if (!exists) select.add(new Option(currency, currency));
    select.value = currency;
  }

  function openCashValueRecordForm(record) {
    var cashForm = document.getElementById('cash-value-record-form');
    editingCashValueRecordId = record ? record.id : null;
    cashForm.reset();
    cashForm.elements.valuationDate.value = record ? record.valuationDate :
      new Date().toISOString().slice(0, 10);
    cashForm.elements.cashValue.value = record && record.cashValue != null
      ? record.cashValue : '';
    cashForm.elements.surrenderValue.value = record && record.surrenderValue != null
      ? record.surrenderValue : '';
    cashForm.elements.sourceType.value = record ? record.sourceType : 'manual';
    cashForm.elements.notes.value = record ? record.notes || '' : '';
    setCurrencyOption(cashForm.elements.currency, record ? record.currency : 'CNY');
    cashForm.elements.sourceDocumentId.innerHTML =
      linkedCashValueDocuments(selectedId, record ? record.sourceDocumentId : '');
    document.getElementById('cash-value-record-title').textContent =
      record ? '编辑实际现金价值' : '新增实际现金价值';
    document.getElementById('cash-value-record-error').textContent = '';
    document.getElementById('cash-value-record-dialog').showModal();
  }

  function saveCashValueRecord(event) {
    event.preventDefault();
    var cashForm = document.getElementById('cash-value-record-form');
    if (!cashForm.reportValidity()) return;
    var cashValue = cashForm.elements.cashValue.value.trim();
    var surrenderValue = cashForm.elements.surrenderValue.value.trim();
    var errorMessage = document.getElementById('cash-value-record-error');
    if (!cashValue && !surrenderValue) {
      errorMessage.textContent = '现金价值和退保价值至少填写一项。';
      return;
    }
    var submit = cashForm.querySelector('button[type="submit"]');
    submit.disabled = true;
    errorMessage.textContent = '';
    var payload = {
      valuationDate: cashForm.elements.valuationDate.value,
      currency: cashForm.elements.currency.value,
      cashValue: cashValue || null,
      surrenderValue: surrenderValue || null,
      sourceType: cashForm.elements.sourceType.value,
      sourceDocumentId: cashForm.elements.sourceDocumentId.value || null,
      notes: cashForm.elements.notes.value.trim() || null
    };
    apiJson(editingCashValueRecordId
      ? '/api/cash-value-records/' + encodeURIComponent(editingCashValueRecordId)
      : '/api/policies/' + encodeURIComponent(selectedId) + '/cash-values', {
      method: editingCashValueRecordId ? 'PATCH' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ record: payload })
    }).then(function () {
      document.getElementById('cash-value-record-dialog').close();
      showToast(editingCashValueRecordId ? '实际记录已更新。' : '实际记录已保存。');
      loadCashValueTimeline();
      loadCashValueData(selectedId);
    }).catch(function (error) {
      errorMessage.textContent = error.message || '保存实际记录失败。';
    }).finally(function () {
      submit.disabled = false;
    });
  }

  function addCashValueProjectionPoint(point) {
    var value = point || {};
    document.getElementById('cash-value-projection-points').insertAdjacentHTML(
      'beforeend',
      '<tr><td><input name="targetDate" type="date" required value="' +
      escapeHtml(value.targetDate || '') + '"></td><td><input name="policyYear" type="number" min="1" step="1" value="' +
      escapeHtml(value.policyYear == null ? '' : value.policyYear) + '"></td><td><select name="projectionBasis"><option value="guaranteed">保证</option><option value="non_guaranteed">非保证</option></select></td><td><input name="cashValue" type="text" inputmode="decimal" value="' +
      escapeHtml(value.cashValue == null ? '' : value.cashValue) + '"></td><td><input name="surrenderValue" type="text" inputmode="decimal" value="' +
      escapeHtml(value.surrenderValue == null ? '' : value.surrenderValue) + '"></td><td><input name="notes" type="text" maxlength="240" value="' +
      escapeHtml(value.notes || '') + '"></td><td><button type="button" class="remove-cash-value-point" aria-label="删除此行">×</button></td></tr>'
    );
    if (value.projectionBasis) {
      var row = document.getElementById('cash-value-projection-points').lastElementChild;
      row.querySelector('[name="projectionBasis"]').value = value.projectionBasis;
    }
  }

  function openCashValueProjectionForm(projection) {
    var projectionForm = document.getElementById('cash-value-projection-form');
    editingCashValueProjectionId = projection ? projection.id : null;
    projectionForm.reset();
    projectionForm.elements.projectionDate.value = projection ? projection.projectionDate :
      new Date().toISOString().slice(0, 10);
    projectionForm.elements.sourceType.value = projection
      ? projection.sourceType : 'insurer_illustration';
    projectionForm.elements.notes.value = projection ? projection.notes || '' : '';
    setCurrencyOption(projectionForm.elements.currency, projection ? projection.currency : 'CNY');
    projectionForm.elements.sourceDocumentId.innerHTML =
      linkedCashValueDocuments(selectedId, projection ? projection.sourceDocumentId : '');
    var points = document.getElementById('cash-value-projection-points');
    points.innerHTML = '';
    (projection && projection.points.length ? projection.points : [{}]).forEach(
      addCashValueProjectionPoint
    );
    document.getElementById('cash-value-projection-title').textContent =
      projection ? '编辑未来价值草稿' : '新增未来价值演示';
    document.getElementById('cash-value-projection-error').textContent = '';
    document.getElementById('cash-value-projection-dialog').showModal();
  }

  function saveCashValueProjection(event) {
    event.preventDefault();
    var projectionForm = document.getElementById('cash-value-projection-form');
    if (!projectionForm.reportValidity()) return;
    var errorMessage = document.getElementById('cash-value-projection-error');
    var rows = Array.prototype.slice.call(
      document.getElementById('cash-value-projection-points').querySelectorAll('tr')
    );
    if (!rows.length) {
      errorMessage.textContent = '未来现金价值预期至少需要一个预期值点。';
      return;
    }
    var points = rows.map(function (row) {
      return {
        targetDate: row.querySelector('[name="targetDate"]').value,
        policyYear: row.querySelector('[name="policyYear"]').value || null,
        projectionBasis: row.querySelector('[name="projectionBasis"]').value,
        cashValue: row.querySelector('[name="cashValue"]').value.trim() || null,
        surrenderValue: row.querySelector('[name="surrenderValue"]').value.trim() || null,
        notes: row.querySelector('[name="notes"]').value.trim() || null
      };
    });
    var submit = projectionForm.querySelector('button[type="submit"]');
    submit.disabled = true;
    errorMessage.textContent = '';
    var payload = {
      projectionDate: projectionForm.elements.projectionDate.value,
      currency: projectionForm.elements.currency.value,
      sourceType: projectionForm.elements.sourceType.value,
      sourceDocumentId: projectionForm.elements.sourceDocumentId.value || null,
      notes: projectionForm.elements.notes.value.trim() || null,
      points: points
    };
    apiJson(editingCashValueProjectionId
      ? '/api/cash-value-projections/' + encodeURIComponent(editingCashValueProjectionId)
      : '/api/policies/' + encodeURIComponent(selectedId) + '/cash-value-projections', {
      method: editingCashValueProjectionId ? 'PATCH' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ projection: payload })
    }).then(function () {
      document.getElementById('cash-value-projection-dialog').close();
      showToast(editingCashValueProjectionId ? '未来现金价值预期草稿已更新。' : '未来现金价值预期已保存为草稿。');
      loadCashValueData(selectedId);
    }).catch(function (error) {
      errorMessage.textContent = error.message || '保存未来现金价值预期失败。';
    }).finally(function () {
      submit.disabled = false;
    });
  }

  function confirmCashValueProjection(projectionId) {
    if (!window.confirm('确认此未来现金价值预期？确认后不能修改金额，后续请创建新版本。')) return;
    apiJson('/api/cash-value-projections/' + encodeURIComponent(projectionId) + '/confirm', {
      method: 'POST'
    }).then(function () {
      showToast('未来现金价值预期已确认。');
      loadCashValueData(selectedId);
    }).catch(function (error) {
      showToast(error.message || '确认未来现金价值预期失败。');
    });
  }

  function supersedeCashValueProjection(projectionId) {
    if (!window.confirm('将此未来现金价值预期标记为已替代？原始预期数据会保留。')) return;
    apiJson('/api/cash-value-projections/' + encodeURIComponent(projectionId), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'superseded' })
    }).then(function () {
      showToast('未来现金价值预期已标记为已替代。');
      loadCashValueData(selectedId);
    }).catch(function (error) {
      showToast(error.message || '更新未来现金价值预期状态失败。');
    });
  }

  function openDetails(policy) {
    if (!policy) return;
    selectedId = policy.id;
    var state = paymentState(policy);
    var next = nextPayment(policy);
    document.getElementById('detail-title').textContent = policy.name;
    document.getElementById('detail-content').innerHTML =
      '<div class="detail-overview"><div class="detail-overview-meta"><span class="detail-type">' + escapeHtml(policy.type || '其他') + '</span><span>被保险人 · ' + escapeHtml(policy.insured || '未填写') + '</span></div>' +
      '<div class="detail-summary-grid"><div class="detail-summary-item"><span>年度保费估算</span><strong>' + money(annualPremium(policy)) + '</strong></div>' +
      '<div class="detail-summary-item"><span>缴费进度 · ' + (policy.paidInstallmentsMode === 'auto' ? '日期估算' : '手动确认') + '</span><strong>' + state.paid + ' <small>/ ' + state.total + ' 期</small></strong><div class="detail-progress"><span style="width:' + state.percent + '%"></span></div></div>' +
      '<div class="detail-summary-item"><span>下次缴费</span><strong>' + (next ? formatDate(next) : '已缴清') + '</strong></div></div></div>' +
      '<section class="detail-group"><h3>保单信息</h3><div class="detail-grid">' +
      detailRow('保险公司', policy.company) + detailRow('保单号', policy.policyNumber) +
      detailRow('合同生效 / 首次缴费日', formatDate(parseDate(policy.startDate))) + detailRow('保障到期日', formatDate(parseDate(policy.coverageEnd))) +
      detailRow('保障概要', policy.coverage, true) + '</div></section>' +
      '<section class="detail-group"><h3>缴费安排</h3><div class="detail-grid">' +
      detailRow('每期保费', money(policy.premium) + ' · ' + (FREQUENCY_LABELS[policy.frequency] || '每年')) +
      detailRow('缴费年限', (policy.termYears || '未填写') + (policy.termYears ? ' 年' : '')) +
      '</div></section>' +
      '<section class="detail-group"><h3>受益与回馈</h3><div class="detail-grid">' +
      detailRow('受益人', policy.beneficiary) + detailRow('分红 / 回馈开始日', formatDate(parseDate(policy.bonusStart))) +
      (policy.type === '年金险' ? detailRow('领取频次', PAYOUT_FREQUENCY_LABELS[policy.payoutFrequency] || '未填写') + detailRow('每次领取额度', policy.payoutAmount !== '' && policy.payoutAmount != null ? money(policy.payoutAmount) : '未填写') : '') +
      detailRow('记录的预期收益率', policy.returnRate !== '' && policy.returnRate != null ? policy.returnRate + '%（仅供记录，非收益承诺）' : '未填写') +
      detailRow('给家人的备注', policy.notes, true) + '</div></section>' +
      '<section class="detail-group"><h3>现金价值</h3><div id="cash-value-section" aria-live="polite"></div></section>' +
      '<section class="detail-group"><h3>关联条款</h3>' +
      '<div id="policy-detail-documents" class="policy-detail-documents"></div></section>';
    renderPolicyDocumentsForPolicy(policy.id);
    loadCashValueData(policy.id);
    detailDialog.showModal();
  }

  function renderPolicyDocumentsForPolicy(policyId) {
    var detailContainer = document.getElementById('policy-detail-documents');
    var editorContainer = document.getElementById('policy-editor-documents');
    var linked = policyDocuments.filter(function (item) {
      return (item.policyIds || []).indexOf(policyId) >= 0;
    });
    var documentsHtml = linked.length ? linked.map(function (item) {
      var indexStatus = item.indexStatus === 'indexed'
        ? 'Agent 已索引：' + (item.indexCollection || '知识库')
        : item.indexStatus === 'pending'
          ? '等待 Agent 索引'
          : '索引失败：' + (item.indexError || '未索引');
      return '<div class="policy-detail-document"><a href="/api/policy-documents/' + encodeURIComponent(item.id) + '/file">' +
        escapeHtml(item.filename) + '</a><small>' + escapeHtml(item.pageCount) + ' 页 · ' +
        escapeHtml(indexStatus) + '</small></div>';
    }).join('') : '<div class="detail-field"><div class="detail-value subtle">尚未关联产品条款。</div></div>';
    if (detailContainer) detailContainer.innerHTML = documentsHtml;
    if (editorContainer) {
      editorContainer.innerHTML = documentsHtml + (policyId && canManageData
        ? '<div class="policy-document-actions"><button type="button" class="button button-outline" data-manage-policy-documents="' +
          escapeHtml(policyId) + '">关联已有条款</button><button type="button" class="button button-primary" data-upload-policy-document="' +
          escapeHtml(policyId) + '">上传条款 PDF</button></div>'
        : '');
    }
  }

  function renderSelectedPolicyDocuments() {
    if (selectedId) renderPolicyDocumentsForPolicy(selectedId);
  }

  function saveForm(event) {
    event.preventDefault();
    if (!form.reportValidity()) return;
    var policy = {
      id: editingId || 'policy-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8),
      name: fields.name.value.trim(), company: fields.company.value.trim(), policyNumber: fields.policyNumber.value.trim(),
      insured: fields.insured.value.trim(), insuredMemberId: '', type: fields.type.value, coverage: fields.coverage.value.trim(),
      premium: Number(fields.premium.value), frequency: fields.frequency.value, startDate: fields.startDate.value,
      termYears: Number(fields.termYears.value), paidInstallments: Number(fields.paidInstallments.value),
      paidInstallmentsMode: fields.autoPaidInstallments.checked ? 'auto' : 'manual',
      cashValueStatus: fields.cashValueStatus.value,
      coverageEnd: fields.coverageEnd.value, beneficiary: fields.beneficiary.value.trim(), bonusStart: fields.bonusStart.value,
      payoutFrequency: fields.payoutFrequency.value, payoutAmount: fields.payoutAmount.value,
      returnRate: fields.returnRate.value, notes: fields.notes.value.trim()
    };
    var insuredMember = members.find(function (member) { return member.name === policy.insured; });
    policy.insuredMemberId = insuredMember ? insuredMember.id : '';
    var index = policies.findIndex(function (item) { return item.id === editingId; });
    apiJson(editingId ? '/api/policies/' + encodeURIComponent(editingId) : '/api/policies', {
      method: editingId ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ policy: policy })
    }).then(function (result) {
      if (index >= 0) policies[index] = result.policy;
      else policies.unshift(result.policy);
      persist();
      render();
      loadCashValueTimeline();
      renderMembers();
      policyFormDirty = false;
      policyDialog.close();
      showToast(index >= 0 ? '保单信息已更新。' : '保单已保存到本机数据库。');
    }).catch(function (error) {
      showToast(error.message || '保单保存失败。');
    });
  }

  function renderPolicyDocuments() {
    var rows = document.getElementById('policy-document-rows');
    var empty = document.getElementById('policy-document-empty');
    document.getElementById('policy-document-count').textContent = policyDocuments.length;
    rows.innerHTML = policyDocuments.map(function (item) {
      var metadata = item.metadata || {};
      var extraction = item.extractionStatus === 'complete'
        ? '已提取'
        : '失败：' + (item.extractionError || '未提取');
      var indexStatus = item.indexStatus === 'indexed'
        ? (item.indexCollection || 'Agent 知识库')
        : item.indexStatus === 'pending'
          ? '等待索引'
          : '失败：' + (item.indexError || '未索引');
      var retry = item.extractionStatus === 'complete' && item.indexStatus !== 'indexed'
        ? '<button type="button" class="text-button" data-index-document="' + escapeHtml(item.id) + '">重试索引</button>'
        : item.extractionStatus !== 'complete'
          ? '<button type="button" class="text-button" data-extract-document="' + escapeHtml(item.id) + '">重试提取</button>'
          : '';
      var linkedPolicyNames = (item.policyIds || []).map(function (policyId) {
        var policy = policies.find(function (entry) { return entry.id === policyId; });
        return policy ? policy.name : '';
      }).filter(Boolean);
      return '<tr>' +
        '<td><strong>' + escapeHtml(item.filename) + '</strong></td>' +
        '<td>' + escapeHtml(metadata.productName || '未识别产品名称') +
          '<small>' + escapeHtml(metadata.company || '未识别保险公司') + '</small></td>' +
        '<td>' + escapeHtml(linkedPolicyNames.length ? linkedPolicyNames.join('、') : '未关联') + '</td>' +
        '<td>' + escapeHtml(item.pageCount) + '</td>' +
        '<td>' + escapeHtml(extraction) + '</td>' +
        '<td>' + escapeHtml(indexStatus) + '</td>' +
        '<td><a href="/api/policy-documents/' + encodeURIComponent(item.id) + '/file">下载</a></td>' +
        '<td>' + retry + '</td>' +
        '</tr>';
    }).join('');
    empty.classList.toggle('visible', policyDocuments.length === 0);
    rows.closest('table').style.display = policyDocuments.length ? 'table' : 'none';
  }

  function openPolicyDocumentLinkDialog(policyId) {
    var policy = policies.find(function (item) { return item.id === policyId; });
    if (!policy) return;
    linkingPolicyId = policyId;
    document.getElementById('policy-document-link-title').textContent = '关联条款 · ' + policy.name;
    policyDocumentLinkOptions.innerHTML = policyDocuments.length
      ? policyDocuments.map(function (item) {
        var checked = (item.policyIds || []).indexOf(policyId) >= 0 ? ' checked' : '';
        var metadata = item.metadata || {};
        var product = metadata.productName || '未识别产品名称';
        var company = metadata.company || '未识别保险公司';
        return '<label class="policy-document-choice"><input type="checkbox" name="policy-document-link" value="' +
          escapeHtml(item.id) + '"' + checked + '><span><strong>' + escapeHtml(item.filename) +
          '</strong><small>' + escapeHtml(product) + ' · ' + escapeHtml(company) + ' · ' +
          escapeHtml(item.pageCount) + ' 页</small></span></label>';
      }).join('')
      : '<div class="detail-field"><div class="detail-value subtle">条款库中还没有 PDF。可以先关闭此窗口，再从保单详情上传条款。</div></div>';
    policyDocumentLinkDialog.showModal();
  }

  function savePolicyDocumentLinks() {
    if (!linkingPolicyId) return;
    var documentIds = Array.prototype.map.call(
      policyDocumentLinkOptions.querySelectorAll('input[name="policy-document-link"]:checked'),
      function (input) { return input.value; }
    );
    apiJson('/api/policies/' + encodeURIComponent(linkingPolicyId) + '/documents', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ documentIds: documentIds })
    }).then(function () {
      return apiJson('/api/policy-documents');
    }).then(function (result) {
      policyDocuments = result.documents || [];
      renderPolicyDocuments();
      renderSelectedPolicyDocuments();
      policyDocumentLinkDialog.close();
      showToast('保单条款关联已保存。');
    }).catch(function (error) {
      showToast(error.message || '保存条款关联失败。');
    });
  }

  function loadPolicyDocuments() {
    return apiJson('/api/policy-documents').then(function (result) {
      policyDocuments = result.documents || [];
      renderPolicyDocuments();
      renderSelectedPolicyDocuments();
    }).catch(function (error) {
      document.getElementById('policy-document-status').textContent =
        error.message || '无法读取条款文档库。';
    });
  }

  function uploadPolicyDocument(file, policyId) {
    if (!file) return;
    var status = document.getElementById('policy-document-status');
    uploadPolicyDocumentButton.disabled = true;
    uploadPolicyDocumentButton.textContent = '正在归档与索引…';
    status.className = 'document-status';
    status.textContent = '正在将 PDF 上传到 baoview；提取后保存到 NAS，并把分页文本提交给 Agent 建立向量索引。';
    var uploadUrl = '/api/policy-documents';
    if (policyId) uploadUrl += '?policyId=' + encodeURIComponent(policyId);
    apiJson(uploadUrl, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/pdf',
        'X-Contract-Filename': encodeURIComponent(file.name)
      },
      body: file
    }).then(function (result) {
      var index = policyDocuments.findIndex(function (item) { return item.id === result.document.id; });
      if (index >= 0) policyDocuments[index] = result.document;
      else policyDocuments.unshift(result.document);
      renderPolicyDocuments();
      renderSelectedPolicyDocuments();
      status.textContent = result.message || '条款文档处理完成。';
      status.className = 'document-status' +
        (result.document.extractionStatus !== 'complete' || result.document.indexStatus === 'failed' ? ' error' : ' success');
    }).catch(function (error) {
      status.textContent = error.message || '条款 PDF 上传失败。';
      status.className = 'document-status error';
    }).then(function () {
      uploadPolicyDocumentButton.disabled = false;
      uploadPolicyDocumentButton.textContent = '上传条款 PDF';
      policyDocumentFile.value = '';
    });
  }

  function reindexPolicyDocument(documentId) {
    var status = document.getElementById('policy-document-status');
    status.className = 'document-status';
    status.textContent = '正在重新提交已保存的分页文本给 Agent 建立向量索引…';
    apiJson('/api/policy-documents/' + encodeURIComponent(documentId) + '/index', {
      method: 'POST'
    }).then(function (result) {
      var index = policyDocuments.findIndex(function (item) { return item.id === result.document.id; });
      if (index >= 0) policyDocuments[index] = result.document;
      renderPolicyDocuments();
      status.textContent = 'Agent 向量索引已完成。';
      status.className = 'document-status success';
    }).catch(function (error) {
      if (error.document) {
        var index = policyDocuments.findIndex(function (item) { return item.id === error.document.id; });
        if (index >= 0) policyDocuments[index] = error.document;
        renderPolicyDocuments();
      }
      status.textContent = error.message || 'Agent 索引失败。';
      status.className = 'document-status error';
    });
  }

  function reextractPolicyDocument(documentId) {
    var status = document.getElementById('policy-document-status');
    status.className = 'document-status';
    status.textContent = '正在读取 NAS 上已归档的 PDF 并重新提取…';
    apiJson('/api/policy-documents/' + encodeURIComponent(documentId) + '/extract', {
      method: 'POST'
    }).then(function (result) {
      var index = policyDocuments.findIndex(function (item) { return item.id === result.document.id; });
      if (index >= 0) policyDocuments[index] = result.document;
      renderPolicyDocuments();
      renderSelectedPolicyDocuments();
      status.textContent = result.message || 'PDF 已重新提取。';
      status.className = 'document-status' +
        (result.document.extractionStatus !== 'complete' || result.document.indexStatus === 'failed' ? ' error' : ' success');
    }).catch(function (error) {
      if (error.document) {
        var index = policyDocuments.findIndex(function (item) { return item.id === error.document.id; });
        if (index >= 0) policyDocuments[index] = error.document;
        renderPolicyDocuments();
        renderSelectedPolicyDocuments();
      }
      status.textContent = error.message || '重新提取 PDF 失败。';
      status.className = 'document-status error';
    });
  }

  function appendChatMessage(role, content, extraClass) {
    var messages = document.getElementById('chat-messages');
    var article = document.createElement('article');
    article.className = 'chat-message ' + role + (extraClass ? ' ' + extraClass : '');
    var avatar = document.createElement('div');
    avatar.className = 'chat-avatar';
    avatar.textContent = role === 'user' ? '我' : '家';
    var bubble = document.createElement('div');
    bubble.className = 'chat-bubble';
    if (role === 'assistant') bubble.innerHTML = formatAssistantMessage(content);
    else bubble.textContent = content;
    article.appendChild(avatar);
    article.appendChild(bubble);
    messages.appendChild(article);
    messages.scrollTop = messages.scrollHeight;
  }

  var chatSessionId = 'ff-' + Date.now().toString(36);

  function sendChat(event) {
    event.preventDefault();
    var input = document.getElementById('chat-input');
    var button = document.getElementById('chat-send-button');
    var message = input.value.trim();
    if (!message) return;
    appendChatMessage('user', message);
    input.value = '';
    button.disabled = true;
    button.textContent = '思考中…';
    document.getElementById('chat-status').textContent = '正在调用 Agent 检索知识库并查询相关保单数据…';
    apiJson('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: message, sessionId: chatSessionId })
    }).then(function (result) {
      chatSessionId = result.sessionId || chatSessionId;
      appendChatMessage('assistant', result.message || 'Agent 没有返回内容。');
      document.getElementById('chat-status').textContent = '回答已返回 · 请以正式合同和保险公司记录为准';
    }).catch(function (error) {
      appendChatMessage('assistant', error.message || '暂时无法连接解语无忧。', 'error');
      document.getElementById('chat-status').textContent = 'Agent 请求失败，请稍后重试。';
    }).then(function () {
      button.disabled = false;
      button.textContent = '发送';
    });
  }

  function clearChat() {
    var messages = document.getElementById('chat-messages');
    messages.innerHTML = '';
    appendChatMessage('assistant', '已开始新对话。可以询问家庭保障概览、缴费安排或保险合同条款。');
    chatSessionId = 'ff-' + Date.now().toString(36);
    document.getElementById('chat-status').textContent = '已清空当前对话';
  }

  function calculateMemberAge(birthDate) {
    var born = parseDate(birthDate);
    if (!born) return '';
    var today = localTodayUtc();
    var age = today.getUTCFullYear() - born.getUTCFullYear();
    if (today.getUTCMonth() < born.getUTCMonth() || (today.getUTCMonth() === born.getUTCMonth() && today.getUTCDate() < born.getUTCDate())) age -= 1;
    return age;
  }

  function renderMembers() {
    document.getElementById('member-count').textContent = members.length;
    document.getElementById('member-empty').hidden = members.length > 0;
    document.getElementById('member-grid').innerHTML = members.map(function (member) {
      var linked = policies.filter(function (policy) { return policy.insuredMemberId === member.id || (!policy.insuredMemberId && policy.insured === member.name); });
      var typeCounts = linked.reduce(function (counts, policy) {
        var type = policy.type || '其他';
        counts[type] = (counts[type] || 0) + 1;
        return counts;
      }, {});
      var categorySummary = Object.keys(typeCounts).sort(function (a, b) { return a.localeCompare(b, 'zh-CN'); }).map(function (type) {
        return '<span class="member-category"><span>' + escapeHtml(type) + '</span><strong>' + typeCounts[type] + '</strong></span>';
      }).join('') || '<span class="member-category-empty">暂无关联保单</span>';
      return '<article class="member-card" data-member-card="' + escapeHtml(member.id) + '">' +
        '<button type="button" class="member-edit-button" data-member-id="' + escapeHtml(member.id) + '" aria-label="查看' + escapeHtml(member.name) + '家庭档案"><span class="member-name">' + escapeHtml(member.name) + '</span><span class="member-age">' + calculateMemberAge(member.birthDate) + '<span>岁</span></span></button>' +
        '<div class="member-meta"><span class="member-meta-label">关联保单</span><button type="button" class="member-policy-count" data-member-policy-filter="' + escapeHtml(member.name) + '" aria-label="查看' + escapeHtml(member.name) + '的' + linked.length + '份保单">' + linked.length + '<span>份</span></button></div>' +
        '<div class="member-category-popover" aria-label="' + escapeHtml(member.name) + '的保单分类统计"><strong>保单分类</strong>' + categorySummary + '</div>' +
        '</article>';
    }).join('');
    document.getElementById('member-options').innerHTML = members.map(function (member) { return '<option value="' + escapeHtml(member.name) + '"></option>'; }).join('');
  }

  function loadMembers() {
    return apiJson('/api/members').then(function (result) {
      members = result.members || [];
      renderMembers();
    }).catch(function (error) { showToast(error.message || '无法读取家庭成员。'); });
  }

  function openMemberForm(member) {
    editingMemberId = member ? member.id : null;
    var dialog = document.getElementById('member-dialog');
    var memberForm = document.getElementById('member-form');
    memberForm.reset();
    document.getElementById('member-dialog-title').textContent = member ? '编辑家庭成员' : '新增家庭成员';
    document.getElementById('delete-member').hidden = !member;
    if (member) {
      ['name', 'email', 'birthDate', 'gender', 'notes'].forEach(function (name) { memberForm.elements[name].value = member[name] || ''; });
      memberForm.elements.isPrimary.checked = !!member.isPrimary;
    }
    setMemberFormAccess(canManageData);
    loadMemberRole(member);
    dialog.showModal();
  }

  function saveMember(event) {
    event.preventDefault();
    var memberForm = event.currentTarget;
    if (!memberForm.reportValidity()) return;
    var member = {
      name: memberForm.elements.name.value.trim(),
      email: memberForm.elements.email.value.trim(),
      role: memberForm.elements.isAdmin.checked ? 'admin' : 'readonly',
      birthDate: memberForm.elements.birthDate.value, gender: memberForm.elements.gender.value,
      isPrimary: memberForm.elements.isPrimary.checked, notes: memberForm.elements.notes.value.trim()
    };
    apiJson(editingMemberId ? '/api/members/' + encodeURIComponent(editingMemberId) : '/api/members', {
      method: editingMemberId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ member: member })
    }).then(function (result) {
      var index = members.findIndex(function (item) { return item.id === result.member.id; });
      if (index >= 0) members[index] = result.member; else members.push(result.member);
      if (result.member.id === currentUserMemberId || result.member.email === currentUserEmail) {
        currentUserMemberId = result.member.id;
        applyRoleToControls(result.member.role);
      }
      renderMembers();
      document.getElementById('member-dialog').close();
      showToast(index >= 0 ? '家庭成员已更新。' : '家庭成员已添加。');
    }).catch(function (error) { showToast(error.message || '家庭成员保存失败。'); });
  }

  function exportBackup() {
    var data = JSON.stringify({ app: '保无忧 Family Insurance', exportedAt: new Date().toISOString(), policies: policies, members: members }, null, 2);
    var blob = new Blob([data], { type: 'application/json' });
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = '保无忧-保险备份-' + new Date().toISOString().slice(0, 10) + '.json';
    document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    showToast('备份已导出到下载目录。');
  }

  function importBackup(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      try {
        var backup = JSON.parse(String(reader.result || ''));
        var incoming = Array.isArray(backup) ? backup : backup.policies;
        if (!Array.isArray(incoming)) throw new Error('invalid');
        if (!window.confirm('导入将替换当前保单档案。继续吗？')) return;
        apiJson('/api/policies/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ policies: incoming }) }).then(function (result) {
          policies = result.policies || [];
          render();
          renderMembers();
          showToast('已从备份恢复 ' + policies.length + ' 份保单。');
        }).catch(function (error) { showToast(error.message || '导入失败。'); });
      } catch (error) { showToast('无法读取备份文件。'); }
    };
    reader.readAsText(file);
  }

  function setChatOpen(open) {
    var panel = document.getElementById('agent-chat-panel');
    var launcher = document.getElementById('agent-launcher');
    panel.classList.toggle('open', open);
    panel.setAttribute('aria-hidden', open ? 'false' : 'true');
    launcher.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) document.getElementById('chat-input').focus();
  }

  document.getElementById('agent-launcher').addEventListener('click', function () {
    var panel = document.getElementById('agent-chat-panel');
    setChatOpen(!panel.classList.contains('open'));
  });
  document.getElementById('close-chat-button').addEventListener('click', function () { setChatOpen(false); });
  document.getElementById('chat-form').addEventListener('submit', sendChat);
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') setChatOpen(false);
  });
  document.getElementById('add-member-button').addEventListener('click', function () { openMemberForm(null); });
  document.getElementById('member-form').addEventListener('submit', saveMember);
  document.getElementById('close-member-dialog').addEventListener('click', function () { document.getElementById('member-dialog').close(); });
  document.getElementById('cancel-member-dialog').addEventListener('click', function () { document.getElementById('member-dialog').close(); });
  document.getElementById('member-grid').addEventListener('click', function (event) {
    var policyFilter = event.target.closest('[data-member-policy-filter]');
    if (policyFilter) {
      document.getElementById('status-filter').value = 'all';
      document.getElementById('type-filter').value = '';
      document.getElementById('search-input').value = '';
      document.getElementById('insured-filter').value = policyFilter.dataset.memberPolicyFilter;
      render();
      var policySection = document.getElementById('policies');
      policySection.scrollIntoView({ behavior: 'instant', block: 'start' });
      document.getElementById('insured-filter').focus({ preventScroll: true });
      return;
    }
    var card = event.target.closest('[data-member-id]');
    if (card) openMemberForm(members.find(function (member) { return member.id === card.dataset.memberId; }));
  });
  document.getElementById('delete-member').addEventListener('click', function () {
    if (!editingMemberId || !window.confirm('删除该家庭成员档案？已关联保单仍会保留姓名。')) return;
    apiJson('/api/members/' + encodeURIComponent(editingMemberId), { method: 'DELETE' }).then(function () {
      members = members.filter(function (member) { return member.id !== editingMemberId; });
      renderMembers();
      document.getElementById('member-dialog').close();
      showToast('家庭成员已删除。');
    }).catch(function (error) { showToast(error.message || '删除成员失败。'); });
  });

  document.getElementById('close-dialog').addEventListener('click', closePolicyForm);
  document.getElementById('cancel-dialog').addEventListener('click', closePolicyForm);
  uploadPolicyDocumentButton.addEventListener('click', function () {
    uploadPolicyId = '';
    policyDocumentFile.click();
  });
  policyDocumentFile.addEventListener('change', function () {
    var file = policyDocumentFile.files && policyDocumentFile.files[0];
    var policyId = uploadPolicyId;
    uploadPolicyId = '';
    uploadPolicyDocument(file, policyId);
  });
  form.addEventListener('click', function (event) {
    var addCashValue = event.target.closest('[data-add-cash-value]');
    if (addCashValue) {
      openCashValueRecordForm(null);
      return;
    }
    var editCashValue = event.target.closest('[data-edit-cash-value]');
    if (editCashValue) {
      var record = cashValueState.records.find(function (item) {
        return item.id === editCashValue.dataset.editCashValue;
      });
      if (record) openCashValueRecordForm(record);
      return;
    }
    var addProjection = event.target.closest('[data-add-cash-projection]');
    if (addProjection) {
      openCashValueProjectionForm(null);
      return;
    }
    var editProjection = event.target.closest('[data-edit-cash-projection]');
    if (editProjection) {
      var projection = cashValueState.projections.find(function (item) {
        return item.id === editProjection.dataset.editCashProjection;
      });
      if (projection && projection.status === 'draft') openCashValueProjectionForm(projection);
      return;
    }
    var confirmProjection = event.target.closest('[data-confirm-cash-projection]');
    if (confirmProjection) {
      confirmCashValueProjection(confirmProjection.dataset.confirmCashProjection);
      return;
    }
    var supersedeProjection = event.target.closest('[data-supersede-cash-projection]');
    if (supersedeProjection) {
      supersedeCashValueProjection(supersedeProjection.dataset.supersedeCashProjection);
      return;
    }
    var manage = event.target.closest('[data-manage-policy-documents]');
    if (manage) {
      openPolicyDocumentLinkDialog(manage.dataset.managePolicyDocuments);
      return;
    }
    var upload = event.target.closest('[data-upload-policy-document]');
    if (upload) {
      uploadPolicyId = upload.dataset.uploadPolicyDocument;
      policyDocumentFile.click();
    }
  });
  document.getElementById('close-policy-document-link-dialog').addEventListener('click', function () {
    policyDocumentLinkDialog.close();
  });
  document.getElementById('close-cash-value-record-dialog').addEventListener('click', function () {
    document.getElementById('cash-value-record-dialog').close();
  });
  document.getElementById('cancel-cash-value-record-dialog').addEventListener('click', function () {
    document.getElementById('cash-value-record-dialog').close();
  });
  document.getElementById('cash-value-record-form').addEventListener('submit', saveCashValueRecord);
  document.getElementById('close-cash-value-projection-dialog').addEventListener('click', function () {
    document.getElementById('cash-value-projection-dialog').close();
  });
  document.getElementById('cancel-cash-value-projection-dialog').addEventListener('click', function () {
    document.getElementById('cash-value-projection-dialog').close();
  });
  document.getElementById('cash-value-projection-form').addEventListener('submit', saveCashValueProjection);
  document.getElementById('add-cash-value-point').addEventListener('click', function () {
    addCashValueProjectionPoint();
  });
  document.getElementById('cash-value-projection-points').addEventListener('click', function (event) {
    var remove = event.target.closest('.remove-cash-value-point');
    if (remove) remove.closest('tr').remove();
  });
  document.getElementById('cancel-policy-document-links').addEventListener('click', function () {
    policyDocumentLinkDialog.close();
  });
  document.getElementById('save-policy-document-links').addEventListener('click', savePolicyDocumentLinks);
  document.getElementById('policy-document-rows').addEventListener('click', function (event) {
    var button = event.target.closest('[data-index-document]');
    if (button) reindexPolicyDocument(button.dataset.indexDocument);
    var extractionButton = event.target.closest('[data-extract-document]');
    if (extractionButton) reextractPolicyDocument(extractionButton.dataset.extractDocument);
  });
  document.getElementById('close-detail').addEventListener('click', function () { detailDialog.close(); });
  var pendingInvalidTabChange = false;
  form.addEventListener('invalid', function (event) {
    if (pendingInvalidTabChange) return;
    var panel = event.target.closest('[data-policy-tab-panel]');
    if (panel) {
      pendingInvalidTabChange = true;
      activatePolicyTab(panel.dataset.policyTabPanel);
      window.setTimeout(function () { pendingInvalidTabChange = false; }, 0);
    }
  }, true);
  form.addEventListener('input', function () { policyFormDirty = true; });
  form.addEventListener('change', function () { policyFormDirty = true; });
  form.addEventListener('submit', saveForm);
  policyDialog.addEventListener('cancel', function (event) {
    if (!policyFormDirty) return;
    event.preventDefault();
    closePolicyForm();
  });
  fields.type.addEventListener('change', updateAnnuityFields);
  fields.autoPaidInstallments.addEventListener('change', updatePaidInstallmentEstimate);
  ['startDate', 'frequency', 'termYears'].forEach(function (name) {
    fields[name].addEventListener('input', updatePaidInstallmentEstimate);
    fields[name].addEventListener('change', updatePaidInstallmentEstimate);
  });
  rows.addEventListener('click', function (event) {
    var row = event.target.closest('tr[data-id]');
    if (row) openDetails(policies.find(function (policy) { return policy.id === row.dataset.id; }));
  });
  rows.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' || event.key === ' ') {
      var row = event.target.closest('tr[data-id]');
      if (row) { event.preventDefault(); openDetails(policies.find(function (policy) { return policy.id === row.dataset.id; })); }
    }
  });
  document.getElementById('delete-policy').addEventListener('click', function () {
    if (!window.confirm('删除这份保单档案？此操作无法撤销，请确认已导出需要的资料。')) return;
    apiJson('/api/policies/' + encodeURIComponent(selectedId), { method: 'DELETE' }).then(function () {
      policies = policies.filter(function (policy) { return policy.id !== selectedId; });
      persist();
      render();
      loadCashValueTimeline();
      renderMembers();
      detailDialog.close();
      showToast('保单档案已删除。');
    }).catch(function (error) {
      showToast(error.message || '删除保单失败。');
    });
  });
  document.getElementById('edit-policy').addEventListener('click', function () {
    var policy = policies.find(function (item) { return item.id === selectedId; });
    detailDialog.close();
    openForm(policy);
  });
  document.getElementById('view-reminders').addEventListener('click', function () {
    document.getElementById('status-filter').value = 'due30';
    document.getElementById('search-input').value = '';
    render();
    var policySection = document.getElementById('policies');
    window.scrollTo({ top: window.scrollY + policySection.getBoundingClientRect().top, behavior: 'instant' });
  });
  document.getElementById('cash-value-timeline-charts').addEventListener('click', function (event) {
    var column = event.target.closest('[data-cash-value-timeline-year]');
    if (column) {
      renderCashValueTimelineBreakdown(
        column.dataset.cashValueTimelineCurrency,
        Number(column.dataset.cashValueTimelineYear)
      );
    }
  });
  document.getElementById('cash-value-projection-timeline-charts').addEventListener('click', function (event) {
    var column = event.target.closest('[data-cash-value-forecast-year]');
    if (column) {
      renderCashValueProjectionBreakdown(
        column.dataset.cashValueForecastCurrency,
        Number(column.dataset.cashValueForecastYear),
        column.dataset.cashValueForecastBasis
      );
    }
  });
  document.getElementById('cash-value-timeline-breakdown').addEventListener('click', function (event) {
    var policyButton = event.target.closest('[data-open-cash-value-policy]');
    if (policyButton) {
      openDetails(policies.find(function (policy) {
        return policy.id === policyButton.dataset.openCashValuePolicy;
      }));
    }
  });
  var policyTabList = document.getElementById('policy-tab-list');
  policyTabList.addEventListener('click', function (event) {
    var tab = event.target.closest('[data-policy-tab]');
    if (tab) activatePolicyTab(tab.dataset.policyTab);
  });
  policyTabList.addEventListener('keydown', function (event) {
    var tabs = Array.prototype.slice.call(policyTabList.querySelectorAll('[data-policy-tab]'));
    var currentIndex = tabs.indexOf(event.target.closest('[data-policy-tab]'));
    if (currentIndex < 0) return;
    var nextIndex = currentIndex;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (currentIndex + 1) % tabs.length;
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (currentIndex + tabs.length - 1) % tabs.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = tabs.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    activatePolicyTab(tabs[nextIndex].dataset.policyTab, true);
  });
  document.getElementById('status-filter').addEventListener('change', render);
  document.getElementById('insured-filter').addEventListener('change', render);
  document.getElementById('type-filter').addEventListener('change', render);
  document.getElementById('search-input').addEventListener('input', render);
  document.querySelectorAll('.sort-button').forEach(function (button) {
    button.addEventListener('click', function () {
      var key = button.dataset.sort;
      if (activeSort.key === key) activeSort.direction *= -1;
      else activeSort = { key: key, direction: 1 };
      render();
    });
  });
  document.getElementById('export-button').addEventListener('click', exportBackup);
  document.getElementById('add-button').addEventListener('click', function () { openForm(null); });
  document.getElementById('empty-add-button').addEventListener('click', function () { openForm(null); });

  document.getElementById('last-updated').textContent = '正在连接本机数据库…';
  render();
  setupAuthControls();
  loadPolicies();
  loadCashValueTimeline();
  loadPolicyDocuments();
  loadMembers();
})();