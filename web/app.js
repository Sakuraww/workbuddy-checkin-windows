/* WorkBuddy 签到中心 v1.9 · Windows 本地控制台 */
'use strict';

const TOKEN = document.querySelector('meta[name="wb-token"]').content;
const $ = (id) => document.getElementById(id);

let state = { accounts: [], schedule: false, busy: false, count: 0, done: 0 };
let logSeq = 0;
let selectedKey = null;
let settingsLoaded = false;
let lastRunning = false;
let pointsAsked = false;
let sortKey = null;
let sortDir = 0;            // 0 = 默认顺序（配置里的顺序），1 = 升序，-1 = 降序

async function api(path, data) {
  const opts = {
    headers: { 'X-WB-Token': TOKEN },
  };
  if (data !== undefined) {
    opts.method = 'POST';
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(data);
  }
  const resp = await fetch('/api/' + path, opts);
  return await resp.json();
}

function setStatus(el, text, kind) {
  el.textContent = text || '';
  el.className = 'status' + (kind ? ' ' + kind : '');
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* 整数不带小数点，小数保留两位；和原版 _num / fmt_credits 同一口径 */
function fmt(value) {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  if (!isFinite(n)) return '—';
  if (Math.abs(n - Math.round(n)) < 0.005) return Math.round(n).toLocaleString('en-US');
  return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function signed(value) {
  if (value === null || value === undefined) return '—';
  return (value > 0 ? '+' : '−') + fmt(Math.abs(value));
}

function shortStamp(value) {
  if (!value) return '—';
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(String(value));
  return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : '—';
}

function shortDay(value) {
  if (!value) return '';
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(String(value));
  return m ? `${m[1]}-${m[2]}` : '';
}

function keyOf(a) { return a.platformLabel + '\u0000' + a.name; }

/* ---------------- 排序 ---------------- */
function sortValue(a, key) {
  switch (key) {
    case 'seq': return a.seq == null ? 1e9 : Number(a.seq);
    case 'platform': return a.platformLabel;
    case 'name': return a.alias || a.name || '';
    case 'today': return a.today ? 1 : 0;
    case 'streak': return a.streak == null ? -1 : Number(a.streak);
    case 'balance': return a.balance == null ? -1 : Number(a.balance);
    case 'gain': return a.gain == null ? -1e9 : Number(a.gain);
    case 'expire': return a.expireAt || '9999-99-99';
    case 'checkin': return a.checkinAt || '';
    default: return 0;
  }
}

function sortedAccounts() {
  const rows = (state.accounts || []).slice();
  if (!sortKey || sortDir === 0) return rows;
  rows.sort((x, y) => {
    const a = sortValue(x, sortKey);
    const b = sortValue(y, sortKey);
    if (typeof a === 'string' || typeof b === 'string') {
      return String(a).localeCompare(String(b), 'zh-CN') * sortDir;
    }
    return (a - b) * sortDir;
  });
  return rows;
}

/* ---------------- 账号列表 / 状态 ---------------- */
function renderAccounts() {
  const rows = sortedAccounts();
  const tbody = $('accountRows');

  tbody.innerHTML = rows.map((a) => {
    const key = keyOf(a);
    const expire = a.expireAt && a.expireCredits != null
      ? `<span class="expire-day${a.expireDays <= 3 ? ' urgent' : ''}">${esc(shortDay(a.expireAt))}</span>` +
        `<span class="expire-sep">·</span><span class="expire-num">${esc(fmt(a.expireCredits))}</span>`
      : '<span class="mute">—</span>';
    const name = a.alias
      ? `<b>${esc(a.alias)}</b><span class="raw-name">${esc(a.name)}</span>`
      : `<span class="mono">${esc(a.name)}</span>`;
    const warn = a.tokenOk ? '' : '<span class="tag-bad">缺令牌</span>';
    return `
    <tr data-key="${esc(key)}" class="${selectedKey === key ? 'selected' : ''}">
      <td class="num mono mute">${a.seq == null ? '—' : esc(a.seq)}</td>
      <td><span class="tag">${esc(a.platformLabel)}</span></td>
      <td class="name-cell">${name}${warn}</td>
      <td class="center ${a.today ? 'badge-ok' : 'badge-mute'}">${a.today ? '已签到' : '待签到'}${a.keepalive ? ' · 已保活' : ''}</td>
      <td class="num mono ${a.streak ? '' : 'mute'}">${a.streak ? esc(a.streak) : '—'}</td>
      <td class="num mono">${esc(fmt(a.balance))}</td>
      <td class="num mono ${a.gain > 0 ? 'gain-up' : (a.gain < 0 ? 'gain-down' : 'mute')}">${esc(signed(a.gain))}</td>
      <td class="num mono">${expire}</td>
      <td class="num mono ${a.checkinAt ? 'mute' : 'mute'}">${esc(shortStamp(a.checkinAt))}</td>
    </tr>`;
  }).join('');

  tbody.querySelectorAll('tr').forEach((tr) => {
    tr.addEventListener('click', () => {
      selectedKey = tr.dataset.key;
      renderAccounts();
    });
  });
  $('emptyHint').hidden = rows.length > 0;
  $('accountCount').textContent = rows.length + ' 个';
  renderHead();
}

function renderHead() {
  document.querySelectorAll('th.sortable').forEach((th) => {
    th.classList.toggle('sorted', th.dataset.key === sortKey && sortDir !== 0);
    th.dataset.dir = (th.dataset.key === sortKey && sortDir !== 0) ? (sortDir > 0 ? '↑' : '↓') : '';
  });
}

function renderStats(data) {
  const totals = data.totals || {};
  const parts = Object.keys(totals).map((k) => `${k} ${fmt(totals[k])}`);
  $('statTotal').textContent = parts.length ? fmt(data.totalAll) : '—';
  $('statTotalFoot').textContent = parts.length ? parts.join(' · ') : '还没有余额数据，点「刷新积分」';

  const gain = data.gainTotal;
  $('statGain').textContent = gain ? signed(gain) : '—';
  $('statGain').className = 'stat-value' +
    (gain > 0 ? ' good' : (gain < 0 ? ' bad' : ''));
  $('statGainFoot').textContent = data.missing
    ? `${data.missing} 个账号暂无余额数据`
    : (gain ? '今日已到账' : '今天还没有新增');

  $('statAccounts').textContent = `${data.count} · ${data.done}`;
  $('statAccountsFoot').textContent = data.schedule
    ? '定时已启用'
    : '定时未启用';
  $('pointsAt').textContent = data.balancesUpdated
    ? '积分更新于 ' + shortStamp(data.balancesUpdated)
    : '';
}

function renderState(data) {
  state = data;
  if (selectedKey && !(data.accounts || []).some((a) => keyOf(a) === selectedKey)) {
    selectedKey = null;
  }
  $('summary').textContent =
    `账号 ${data.count} 个 · 今日已签 ${data.done} · 定时 ${data.schedule ? '已启用' : '未启用'}`;
  $('btnSchedule').textContent = data.schedule ? '停用定时' : '启用定时';
  renderStats(data);
  renderAccounts();

  const accounts = data.accounts || [];
  let hint;
  if (!accounts.length) {
    hint = '还没有账号。点「添加账号」，每个号加一次。';
  } else if (!accounts.every((a) => a.tokenOk)) {
    hint = '有账号缺少有效令牌，签到时会跳过。';
  } else if (!data.schedule) {
    hint = '先点「立即签到」确认积分到账，再启用定时。';
  } else {
    hint = '每天 ' + (data.scheduleTimes || []).join(' / ') + ' 自动检查，已签账号跳过。';
    if (data.scheduleMode === 'resident') hint += '（常驻模式：已设置开机后台自启）';
  }
  $('hint').textContent = hint;

  if (!settingsLoaded && data.settings) {
    $('setJitter').value = data.settings.jitter;
    $('setGapMin').value = data.settings.gapMin;
    $('setGapMax').value = data.settings.gapMax;
    settingsLoaded = true;
  }
  updateBusy(data.busy);

  // 缓存超过 20 分钟就自己查一次，免得一打开全是旧数字（每个页面生命周期只做一次）
  if (!pointsAsked && !data.busy && data.count > 0 && data.balancesStale) {
    pointsAsked = true;
    askPoints(true);
  }
}

function updateBusy(busy) {
  ['btnRefresh', 'btnAdd', 'btnAlias', 'btnDel', 'btnCheckin', 'btnPoints', 'btnSchedule',
   'btnSave', 'btnSendSms', 'btnFinishSms', 'btnIntl', 'btnTrae'].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = !!busy;
  });
}

async function refreshState() {
  try {
    renderState(await api('state'));
  } catch (e) {
    $('summary').textContent = '无法连接后台，请重新启动「启动签到中心.bat」';
  }
}

/* ---------------- 日志轮询 ---------------- */
function appendLines(lines) {
  const box = $('log');
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  lines.forEach((text) => {
    const div = document.createElement('div');
    div.className = 'line' + (/错误|失败|无法|缺少/.test(text) ? ' err' : '')
      + (/成功|已启用|已添加|完成/.test(text) ? ' ok' : '');
    div.textContent = text;
    box.appendChild(div);
  });
  if (atBottom) box.scrollTop = box.scrollHeight;
}

async function poll() {
  try {
    const job = await api('job?since=' + logSeq);
    if (job.lines && job.lines.length) {
      appendLines(job.lines);
      logSeq = job.seq;
    }
    updateBusy(job.running);
    $('jobStatus').textContent = job.running ? (job.kind + ' 运行中…') : (job.status || '');
    if (job.url) {
      $('authUrlBox').hidden = false;
      if ($('authUrl').value !== job.url) $('authUrl').value = job.url;
    }
    if (job.kind && job.kind.includes('国际版')) {
      setStatus($('intlStatus'), job.status || '', job.error ? 'err' : '');
      if (job.rc !== null && !job.running) {
        if (job.rc === 0) {
          setStatus($('intlStatus'), '登录完成，账号已写入配置。', 'ok');
          closeModal();
        } else if (job.error) {
          setStatus($('intlStatus'), '登录失败：' + job.error, 'err');
        }
      }
    }
    if (lastRunning && !job.running) await refreshState();
    lastRunning = job.running;
  } catch (e) { /* 后台暂时不可用时静默重试 */ }
}

/* ---------------- 按钮 ---------------- */
$('btnRefresh').onclick = refreshState;

$('btnCheckin').onclick = async () => {
  const r = await api('checkin', {});
  if (!r.ok) setStatus($('hint'), r.msg, 'err');
};

function askPoints(auto) {
  return api('points', {}).then((r) => {
    if (!r.ok) {
      if (!auto) setStatus($('hint'), r.msg || '已有任务在运行', 'err');
      return;
    }
    if (auto) setStatus($('hint'), '正在后台刷新积分 …');
  }).catch(() => {});
}

$('btnPoints').onclick = () => askPoints(false);

$('btnSchedule').onclick = async () => {
  const enable = !state.schedule;
  if (enable && !confirm('将启用定时签到：每天 5 个时间点自动检查，已完成的账号会跳过。是否继续？')) return;
  await api('schedule', { enable });
};

$('btnSave').onclick = async () => {
  const r = await api('settings', {
    jitter: $('setJitter').value,
    gapMin: $('setGapMin').value,
    gapMax: $('setGapMax').value,
  });
  if (!r.ok) alert(r.msg);
  else await refreshState();
};

/* 表头排序：升序 → 降序 → 恢复默认顺序 */
document.querySelectorAll('th.sortable').forEach((th) => {
  th.addEventListener('click', () => {
    const key = th.dataset.key;
    if (sortKey !== key) { sortKey = key; sortDir = 1; }
    else if (sortDir === 1) sortDir = -1;
    else { sortKey = null; sortDir = 0; }
    renderAccounts();
  });
});

function selectedAccount() {
  return (state.accounts || []).find((a) => keyOf(a) === selectedKey) || null;
}

$('btnDel').onclick = async () => {
  const a = selectedAccount();
  if (!a) {
    alert('请先在左侧选中一个账号。');
    return;
  }
  if (!confirm(`删除账号「${a.platformLabel} / ${a.name}」？只会移除本地配置，不影响云端账号。`)) return;
  await api('account/delete', { platformLabel: a.platformLabel, name: a.name });
  selectedKey = null;
  await refreshState();
};

/* ---------------- 备注名 ---------------- */
let aliasTarget = null;

$('btnAlias').onclick = () => {
  const a = selectedAccount();
  if (!a) {
    alert('请先在左侧选中一个账号。');
    return;
  }
  aliasTarget = a;
  $('aliasTip').textContent = `给「${a.name}」起个好认的名字。留空表示清除备注。`;
  $('aliasInput').value = a.alias || '';
  setStatus($('aliasStatus'), '');
  $('aliasModal').hidden = false;
  $('aliasInput').focus();
  $('aliasInput').select();
};

function closeAlias() { $('aliasModal').hidden = true; }

$('btnCloseAlias').onclick = closeAlias;
$('aliasModal').addEventListener('click', (e) => { if (e.target.id === 'aliasModal') closeAlias(); });

$('btnAliasSave').onclick = async () => {
  if (!aliasTarget) return;
  setStatus($('aliasStatus'), '正在保存 …');
  const r = await api('account/rename', {
    platformLabel: aliasTarget.platformLabel,
    name: aliasTarget.name,
    alias: $('aliasInput').value.trim(),
  });
  if (!r.ok) {
    setStatus($('aliasStatus'), r.msg || '保存失败', 'err');
    return;
  }
  setStatus($('aliasStatus'), '已保存', 'ok');
  await refreshState();
  setTimeout(closeAlias, 350);
};

$('aliasInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') $('btnAliasSave').click();
});

$('btnClear').onclick = async () => {
  $('log').innerHTML = '';
  logSeq = 0;
  await api('log/clear', {});
};

/* ---------------- 添加账号弹窗 ---------------- */
function openModal() { $('modal').hidden = false; }
function closeModal() { $('modal').hidden = true; }

$('btnAdd').onclick = openModal;
$('btnCloseModal').onclick = closeModal;
$('modal').addEventListener('click', (e) => { if (e.target.id === 'modal') closeModal(); });
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  closeModal();
  closeAlias();
});

document.querySelectorAll('.tab').forEach((tab) => {
  tab.onclick = () => {
    document.querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
    tab.classList.add('active');
    ['wb', 'intl', 'trae'].forEach((name) => {
      $('tab-' + name).hidden = name !== tab.dataset.tab;
    });
  };
});

$('btnSendSms').onclick = async () => {
  const phone = $('phone').value.trim();
  setStatus($('smsStatus'), '正在发送验证码 …');
  const r = await api('sms/send', { phone });
  setStatus($('smsStatus'), r.msg, r.ok ? 'ok' : 'err');
};

$('btnFinishSms').onclick = async () => {
  setStatus($('smsStatus'), '正在登录 …');
  const r = await api('sms/verify', {
    phone: $('phone').value.trim(),
    code: $('smsCode').value.trim(),
  });
  setStatus($('smsStatus'), r.msg, r.ok ? 'ok' : 'err');
  if (r.ok) {
    await refreshState();
    setTimeout(closeModal, 900);
  }
};

$('btnIntl').onclick = async () => {
  $('authUrlBox').hidden = true;
  $('authUrl').value = '';
  setStatus($('intlStatus'), '正在申请授权会话 …');
  const r = await api('intl/login', {});
  if (!r.ok) setStatus($('intlStatus'), r.msg || '已有任务在运行', 'err');
};

$('btnTrae').onclick = async () => {
  setStatus($('traeStatus'), '正在读取本机 Trae 客户端登录态 …');
  const r = await api('trae/import', {});
  if (r.ok) {
    setStatus($('traeStatus'), '导入任务已启动，结果见运行日志。');
    setTimeout(async () => { await refreshState(); closeModal(); }, 1500);
  } else {
    setStatus($('traeStatus'), r.msg || '已有任务在运行', 'err');
  }
};

$('btnCopyUrl').onclick = async () => {
  const url = $('authUrl').value;
  try {
    await navigator.clipboard.writeText(url);
  } catch (e) {
    $('authUrl').select();
    document.execCommand('copy');
  }
  setStatus($('intlStatus'), '链接已复制，可粘贴到浏览器打开。', 'ok');
};
$('btnOpenUrl').onclick = () => {
  if ($('authUrl').value) window.open($('authUrl').value, '_blank');
};

/* ---------------- 启动 ---------------- */
refreshState();
setInterval(poll, 700);
