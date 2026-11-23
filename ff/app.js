(function () {
  'use strict';

  var STORAGE_KEY = 'ji zhang.insurance-policies.v1';
  var PERIODS_PER_YEAR = { yearly: 1, 'half-yearly': 2, quarterly: 4, monthly: 12 };
  var FREQUENCY_LABELS = { yearly: '每年', 'half-yearly': '每半年', quarterly: '每季度', monthly: '每月' };
  var PAYOUT_FREQUENCY_LABELS = { yearly: '每年', 'half-yearly': '每半年', quarterly: '每季度', monthly: '每月', once: '一次性' };
  var CONTRACT_FIELD_LABELS = {
    name: ['保险产品名称', '产品名称', '险种名称', 'Product Name'],
    company: ['承保公司', '保险公司', 'Insurance Company', 'Insurer'],
    policyNumber: ['保险合同号码', '保险单号', '保单号码', '保单号', 'Policy Number'],
    insured: ['被保险人姓名', '被保险人', 'Insured'],
    startDate: ['首期保险费交纳日', '首次缴费日', '合同生效日', '保险合同生效日', '生效日期', '投保始期', '起保日期', '生效日', 'Effective Date'],
    premium: ['年交保险费', '年缴保费', '期交保险费', '每期保险费', '保险费金额', '保险费', 'Annual Premium', 'Premium'],
    frequency: ['交费方式', '缴费方式', '交费频率', '缴费频率', 'Payment Frequency'],
    termYears: ['交费期间', '缴费期间', '缴费年限', '交费年限', '缴费期限', 'Premium Payment Term'],
    beneficiary: ['身故保险金受益人', '身故受益人', '受益人姓名', '指定受益人', '受益人', 'Beneficiary'],
    boundaries: ['投保始期', '受理时间', '申请人', '投保人', '投保人姓名', '印制日期', '打印日期', '生效日', '生效时间', '保险期间', '承保日期', '签单日期', '起保日期', '终保日期', '缴费期满日', '交费期满日', '缴费期数', '缴费期限', '受益顺位', '受益比例', '受益份额', '受益人类别', '被保险人年龄']
  };
  var policies = readPolicies();
  var members = [];
  var editingMemberId = null;
  var editingId = null;
  var selectedId = null;
  var toastTimer = null;
  var extractedContractText = '';
  var activeSort = { key: null, direction: 1 };

  var rows = document.getElementById('policy-rows');
  var policyDialog = document.getElementById('policy-dialog');
  var detailDialog = document.getElementById('detail-dialog');
  var form = document.getElementById('policy-form');
  var fields = form.elements;
  var contractPdf = document.getElementById('contract-pdf');
  var extractPdfButton = document.getElementById('extract-pdf-button');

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
      return response.json().then(function (result) {
        if (!response.ok) throw new Error(result.error || '服务请求失败。');
        return result;
      });
    });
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
    document.getElementById('empty-add-button').hidden = !noPolicies;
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

  function openForm(policy) {
    editingId = policy ? policy.id : null;
    form.reset();
    extractedContractText = '';
    contractPdf.value = '';
    extractPdfButton.disabled = true;
    document.getElementById('pdf-file-name').textContent = '尚未选择文件';
    document.getElementById('pdf-import-status').className = 'pdf-import-status';
    document.getElementById('pdf-import-status').textContent = 'PDF 会发送到本机的保无忧服务解析，不会上传到云端。';
    document.getElementById('pdf-text-details').hidden = true;
    document.getElementById('pdf-text-preview').textContent = '';
    document.getElementById('dialog-title').textContent = policy ? '编辑保单' : '新增保单';
    fields.startDate.value = policy ? policy.startDate || '' : new Date().toISOString().slice(0, 10);
    fields.paidInstallments.value = policy ? policy.paidInstallments : 0;
    ['name', 'company', 'policyNumber', 'insured', 'type', 'coverage', 'premium', 'frequency', 'termYears', 'paidInstallments', 'coverageEnd', 'beneficiary', 'bonusStart', 'payoutFrequency', 'payoutAmount', 'returnRate', 'notes'].forEach(function (name) {
      if (policy && policy[name] != null) fields[name].value = policy[name];
    });
    fields.insuredMemberId.value = policy ? policy.insuredMemberId || '' : '';
    fields.autoPaidInstallments.checked = policy ? policy.paidInstallmentsMode === 'auto' : true;
    updatePaidInstallmentEstimate();
    updateAnnuityFields();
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
      detailRow('给家人的备注', policy.notes, true) + '</div></section>';
    detailDialog.showModal();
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
      renderMembers();
      policyDialog.close();
      showToast(index >= 0 ? '保单信息已更新。' : '保单已保存到本机数据库。');
    }).catch(function (error) {
      showToast(error.message || '保单保存失败。');
    });
  }

  function labeledValue(text, labels) {
    var allLabels = Object.keys(CONTRACT_FIELD_LABELS).reduce(function (result, key) {
      return result.concat(CONTRACT_FIELD_LABELS[key]);
    }, []).sort(function (left, right) { return right.length - left.length; });
    function escapePattern(value) { return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
    var alternatives = labels.map(escapePattern).join('|');
    var nextLabel = allLabels.map(escapePattern).join('|');
    var pattern = new RegExp('(?:^|[\\r\\n]|\\s)(?:' + alternatives + ')\\s*[：:]\\s*(.+?)(?=\\s+(?:' + nextLabel + ')\\s*[：:]|\\r?\\n|$)', 'i');
    var match = pattern.exec(text);
    return match && match[1] && match[1].length <= 160 ? match[1].replace(/[；;，,。]+$/, '').trim() : '';
  }

  function normalizeContractDate(value) {
    var match = /(20\d{2})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})\s*日?/.exec(value);
    if (!match) return '';
    return match[1] + '-' + String(match[2]).padStart(2, '0') + '-' + String(match[3]).padStart(2, '0');
  }

  function applyContractFields(text) {
    var candidates = {
      name: labeledValue(text, CONTRACT_FIELD_LABELS.name),
      company: labeledValue(text, CONTRACT_FIELD_LABELS.company),
      policyNumber: labeledValue(text, CONTRACT_FIELD_LABELS.policyNumber),
      insured: labeledValue(text, CONTRACT_FIELD_LABELS.insured),
      startDate: labeledValue(text, CONTRACT_FIELD_LABELS.startDate),
      premium: labeledValue(text, CONTRACT_FIELD_LABELS.premium),
      frequency: labeledValue(text, CONTRACT_FIELD_LABELS.frequency),
      termYears: labeledValue(text, CONTRACT_FIELD_LABELS.termYears),
      beneficiary: labeledValue(text, CONTRACT_FIELD_LABELS.beneficiary)
    };
    var filled = [];
    Object.keys(candidates).forEach(function (name) {
      var value = candidates[name];
      if (!value) return;
      if (name === 'startDate') value = normalizeContractDate(value);
      if (name === 'premium') {
        var amount = /(?:人民币\s*)?([\d,]+(?:\.\d{1,2})?)\s*(?:元|人民币)?/.exec(value);
        value = amount ? amount[1].replace(/,/g, '') : '';
      }
      if (name === 'termYears') {
        var years = /(\d{1,2})\s*(?:年|years?)/i.exec(value);
        value = years ? years[1] : '';
      }
      if (name === 'frequency') {
        if (/月|month/i.test(value)) value = 'monthly';
        else if (/季|quarter/i.test(value)) value = 'quarterly';
        else if (/半年|half.year/i.test(value)) value = 'half-yearly';
        else if (/年|annual|year/i.test(value)) value = 'yearly';
        else value = '';
      }
      if (name === 'beneficiary' && /法定/.test(value)) value = '';
      if (name === 'beneficiary' && /顺位|比例|类别|份额/.test(value) && !/法定继承人|法定受益人/.test(value)) value = '';
      if (!value || !fields[name]) return;
      fields[name].value = value;
      filled.push(name);
    });
    if (candidates.name && !fields.name.value) {
      fields.name.value = candidates.name;
      filled.push('name');
    }
    if (candidates.insured && !fields.insured.value) {
      fields.insured.value = candidates.insured;
      filled.push('insured');
    }
    updatePaidInstallmentEstimate();
    return Array.from(new Set(filled));
  }

  function setPdfStatus(message, kind) {
    var status = document.getElementById('pdf-import-status');
    status.className = 'pdf-import-status' + (kind ? ' ' + kind : '');
    status.textContent = message;
  }

  function extractContractPdf() {
    var file = contractPdf.files && contractPdf.files[0];
    if (!file) return;
    if (file.type !== 'application/pdf' && !/\.pdf$/i.test(file.name)) {
      setPdfStatus('请选择 PDF 格式的保险合同。', 'error');
      return;
    }
    if (file.size > 20 * 1024 * 1024) {
      setPdfStatus('文件超过 20 MB，请压缩后再导入。', 'error');
      return;
    }
    extractPdfButton.disabled = true;
    extractPdfButton.textContent = '正在读取…';
    setPdfStatus('正在由本机 PDFKit 提取文字，请稍候…');
    fetch('/extract-pdf', {
        method: 'POST',
        headers: { 'Content-Type': 'application/pdf' },
        body: file
      }).then(function (response) {
        return response.json().then(function (result) {
          if (!response.ok) throw new Error(result.error || '本机解析服务返回错误。');
          return result;
        });
      }).then(function (result) {
      extractedContractText = result.text || '';
      if (!extractedContractText.trim()) {
        setPdfStatus('这个 PDF 没有可提取的文字，可能是扫描图片版。本版暂不含 OCR；请手动填写或先对文件做 OCR。', 'error');
        return;
      }
      document.getElementById('pdf-text-preview').textContent = extractedContractText;
      document.getElementById('pdf-text-details').hidden = false;
      var filled = applyContractFields(extractedContractText);
      var count = filled.length;
      setPdfStatus('已从 ' + result.pageCount + ' 页中提取文字并填入 ' + count + ' 个字段。请核对每项合同原文，受益人、日期和金额尤其要确认。', 'success');
    }).catch(function (error) {
      setPdfStatus(error.message || '无法连接本机解析服务。请确认已按 README 启动保无忧服务后刷新页面。', 'error');
    }).then(function () {
      extractPdfButton.disabled = false;
      extractPdfButton.textContent = '重新识别';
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
    bubble.textContent = content;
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
    document.getElementById('chat-status').textContent = '正在查询保单结构化数据并生成回答…';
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
    appendChatMessage('assistant', '已开始新对话。可以询问保费缴费安排或家庭保单概览。');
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
        '<button type="button" class="member-edit-button" data-member-id="' + escapeHtml(member.id) + '" aria-label="编辑' + escapeHtml(member.name) + '家庭档案"><span><span class="member-name">' + escapeHtml(member.name) + '</span><span class="member-relation">' + escapeHtml(member.relationship) + (member.isPrimary ? ' · 核心成员' : '') + '</span></span><span class="member-age">' + calculateMemberAge(member.birthDate) + '<span>岁</span></span></button>' +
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
      ['name', 'relationship', 'birthDate', 'gender', 'notes'].forEach(function (name) { memberForm.elements[name].value = member[name] || ''; });
      memberForm.elements.isPrimary.checked = !!member.isPrimary;
    }
    dialog.showModal();
  }

  function saveMember(event) {
    event.preventDefault();
    var memberForm = event.currentTarget;
    if (!memberForm.reportValidity()) return;
    var member = {
      name: memberForm.elements.name.value.trim(), relationship: memberForm.elements.relationship.value,
      birthDate: memberForm.elements.birthDate.value, gender: memberForm.elements.gender.value,
      isPrimary: memberForm.elements.isPrimary.checked, notes: memberForm.elements.notes.value.trim()
    };
    apiJson(editingMemberId ? '/api/members/' + encodeURIComponent(editingMemberId) : '/api/members', {
      method: editingMemberId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ member: member })
    }).then(function (result) {
      var index = members.findIndex(function (item) { return item.id === result.member.id; });
      if (index >= 0) members[index] = result.member; else members.push(result.member);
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

  document.getElementById('close-dialog').addEventListener('click', function () { policyDialog.close(); });
  document.getElementById('cancel-dialog').addEventListener('click', function () { policyDialog.close(); });
  contractPdf.addEventListener('change', function () {
    var file = contractPdf.files && contractPdf.files[0];
    document.getElementById('pdf-file-name').textContent = file ? file.name : '尚未选择文件';
    extractPdfButton.disabled = !file;
    extractPdfButton.textContent = '识别并填入';
  });
  extractPdfButton.addEventListener('click', extractContractPdf);
  document.getElementById('close-detail').addEventListener('click', function () { detailDialog.close(); });
  form.addEventListener('submit', saveForm);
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
  loadPolicies();
  loadMembers();
})();