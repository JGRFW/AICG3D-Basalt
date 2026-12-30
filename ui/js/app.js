/* ==========================================================================
   AICG3D-Basalt 启动器 · 前端逻辑（原生 JS，零依赖、可离线运行）
   ========================================================================== */
(() => {
  'use strict';

  // ------------------------------------------------------------------ 工具

  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const icon = (id, cls = '') => `<svg class="${cls}"><use href="#i-${id}"/></svg>`;
  const pad2 = (n) => String(n).padStart(2, '0');

  const fmtSize = (n) => {
    n = Number(n) || 0;
    if (!n) return '大小未知';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return `${n.toFixed(i === 0 || n >= 100 ? 0 : 1)} ${units[i]}`;
  };
  const fmtLogTime = (ts) => {
    const d = new Date(ts * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  };
  const fmtClock = (ts) => {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  };
  const fmtDate = (iso) => {
    if (!iso) return '—';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  };
  const basename = (p) => String(p || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || '';
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  // 局部重绘用的签名缓存：签名未变时跳过整块 innerHTML 重建，避免闪烁与动画重启
  const sigChanged = (state, key, sig) => {
    if (!state.sigs) state.sigs = {};
    if (state.sigs[key] === sig) return false;
    state.sigs[key] = sig;
    return true;
  };

  // 上下文长度档位（按模型原生上限裁剪后展示给用户选择）
  const CTX_TIERS = [512, 1024, 2048, 4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576, 2097152, 4194304];
  const fmtCtx = (n) => {
    n = Number(n) || 0;
    if (!n) return '—';
    if (n >= 1048576 && n % 1048576 === 0) return (n / 1048576) + 'M';
    if (n >= 1024 && n % 1024 === 0) return (n / 1024) + 'K';
    return String(n);
  };
  const fmtCtxFull = (n) => Number(n || 0).toLocaleString('en-US');
  // 上下文 / 提示词 token 的紧凑展示（12.3K / 64K / 1.5M）
  const fmtTok = (n) => {
    n = Number(n) || 0;
    if (n >= 1048576) return (n / 1048576).toFixed(n >= 10485760 ? 0 : 1).replace(/\.0$/, '') + 'M';
    if (n >= 1024) return (n / 1024).toFixed(n >= 10240 ? 0 : 1).replace(/\.0$/, '') + 'K';
    return String(Math.round(n));
  };
  const fmtDur = (sec) => {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    if (sec < 60) return sec + 's';
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    if (m < 60) return `${m}m ${pad2(s)}s`;
    return `${Math.floor(m / 60)}h ${pad2(m % 60)}m`;
  };
  const fmtGB = (mib) => {
    const v = Number(mib);
    if (!isFinite(v) || v <= 0) return '0';
    const g = v / 1024;
    return g >= 100 ? g.toFixed(0) : g.toFixed(1);
  };
  const ctxOptionsFor = (max) => {
    if (!max) return [];
    let list = CTX_TIERS.filter((t) => t <= max);
    if (!list.includes(max)) list.push(max);
    if (!list.length) list = [max];
    return list.sort((a, b) => a - b);
  };

  const modelsSignature = (ms) => JSON.stringify([
    ms && ms.dir, ms && ms.exists, ms && ms.selected, ms && ms.active, ms && ms.active_alias,
    ms && ms.selected_context, ms && ms.active_context, ms && ms.selected_max_context,
    ms && ms.active_gpu, ms && ms.active_gpu_all, ms && ms.active_gpu_mode, ms && ms.active_gpu_share,
    ms && ms.active_perf,
    ms && !!ms.configured_ok,
    ((ms && ms.models) || []).map((m) => [m.name, m.size, m.mtime, m.active ? 1 : 0, m.max_context || 0, m.context || 0,
      (m.gpu || []).join(','), m.gpu_all ? 1 : 0, m.gpu_mode || '', m.gpu_share || '',
      m.perf || null, m.perf_caps || null]),
  ]);

  // ------------------------------------------------------------------ 多显卡协同

  const detectedGpus = () => {
    const doc = S.state && S.state.doctor;
    const raw = doc && Array.isArray(doc.gpus) ? doc.gpus : [];
    const out = [];
    raw.forEach((g) => {
      if (!g || g.index === undefined || g.index === null) return;
      const idx = Number(g.index);
      if (!Number.isFinite(idx)) return;
      out.push({ index: idx, name: String(g.name || `GPU ${idx}`), vram_mib: Number(g.vram_mib) || 0, arch: String(g.arch || '') });
    });
    out.sort((a, b) => a.index - b.index);
    return out;
  };

  const GPU_MODE_INFO = {
    peer: { short: '协同', label: '协同 · peer（推荐）', hint: '协同（peer）：主卡推理，副卡分担专家与长提示词，最通用' },
    split: { short: '分层', label: '分层 · split', hint: '分层（split）：按层切分到各卡，适合显存不足以单卡运行模型时' },
    tensor: { short: '张量', label: '张量 · tensor（2 卡）', hint: '张量（tensor）：每层对半切分到两张卡，仅支持 2 张同代卡与特定模型' },
    pool: { short: '请求池', label: '请求池 · pool', hint: '请求池（pool）：每张卡各加载一份完整模型并分摊请求，显存占用更高' },
  };

  const gpuSelection = (m, gpus) => {
    let list = [];
    if (m && m.gpu_all && gpus.length) list = gpus.map((g) => g.index);
    else if (m && Array.isArray(m.gpu) && m.gpu.length) list = m.gpu.map(Number).filter(Number.isFinite);
    if (!list.length) list = [0];
    list = Array.from(new Set(list)).sort((a, b) => a - b);
    let mode = m && m.gpu_mode ? String(m.gpu_mode) : (list.length > 1 ? 'peer' : '');
    if (list.length <= 1) mode = '';
    else if (!GPU_MODE_INFO[mode]) mode = 'peer';
    else if (mode === 'tensor' && list.length !== 2) mode = 'peer';
    let share = m && m.gpu_share ? String(m.gpu_share) : '';
    if (list.length <= 1 || mode === 'pool') share = '';
    return { gpus: list, mode, share };
  };

  const gpuLabel = (list, mode) => {
    const n = (list || []).length;
    if (n <= 1) return '单卡';
    return `${n} 卡 ${((GPU_MODE_INFO[mode] || {}).short || mode || '协同')}`;
  };

  // ------------------------------------------------------------------ 性能加速

  const PERF_PROFILE_INFO = {
    smart: { label: '智能', short: '智能', icon: 'spark', hint: '推荐方案：KV 量化释放显存、内存表加速预填充，兼顾速度与上下文' },
    fast: { label: '极速', short: '极速', icon: 'bolt', hint: '低延迟优先：更小上下文 + KV 量化，日常对话响应更快' },
    long: { label: '长文本', short: '长文本', icon: 'layers', hint: '长上下文优先：更大上下文 + NVFP4 KV，适合长文档与长对话' },
    custom: { label: '自定义', short: '自定义', icon: 'sliders', hint: '手动调优：按模型能力控制 KV、预填充、推测解码、并发与会话缓存' },
  };
  const PERF_KV_LABELS = {
    auto: '自动（内核默认）', fp16: 'FP16（原精度）', fp8: 'FP8',
    int8: 'INT8（推荐）', nvfp4: 'NVFP4（更省显存）',
  };
  const PERF_PLE_LABELS = { auto: '自动（内核默认）', direct: '直读（省内存）', ram: '内存表加速（更快）' };
  const PERF_SPEC_LABELS = { auto: '自动（内核默认）', off: '关闭（省显存）' };
  const PERF_DRAFTER_LABELS = { auto: '自动选择', dmtp: 'DMTP（MTP + 块草稿）', dflash2: 'DFlash2（块草稿）', mtp: 'MTP（单标记草稿）' };
  const PERF_BOOL_LABELS = { 1: '1 路（默认）', 2: '2 路并发', 4: '4 路并发' };

  const perfConfigOf = (m) => {
    const fallback = {
      profile: 'smart', kv: 'auto', ple_io: 'auto', spec: 'auto', drafter: 'auto',
      max_running: 1, conv_cache_mib: 0, target_context: null, inherited: true,
    };
    const p = m && m.perf && typeof m.perf === 'object' ? m.perf : null;
    return p ? Object.assign({}, fallback, p) : fallback;
  };
  const perfCapsOf = (m) => {
    const c = m && m.perf_caps && typeof m.perf_caps === 'object' ? m.perf_caps : null;
    return c || { family: 'generic', label: '通用模型', kv: ['auto'], ple_io: [], drafter: [], max_running: [1], conv_cache: [0, 1024, 2048, 4096] };
  };
  const perfCtxText = (n) => (n ? fmtCtx(Number(n)) : '—');
  const perfCapsText = (n) => {
    n = Number(n) || 0;
    if (!n) return '关闭';
    if (n >= 1024) return `${Math.round(n / 1024)}G`;
    return `${n}M`;
  };
  const libFmtNum = (n) => {
    n = Number(n) || 0;
    if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(n);
  };

  // ------------------------------------------------------------------ 全局状态

  const S = {
    state: null,
    sigs: {},             // 各区块渲染签名（用于跳过无变化的重绘）
    jobUi: null,          // 当前任务弹窗的局部更新缓存
    modalKind: null,      // null | 'confirm' | 'job' | 'doctor' | 'library'
    confirm: null,
    agentsOpen: false,
    agentsSig: '',
    lib: { open: false, loading: false, error: '', data: null, loadedAt: 0, tab: 'official', query: '', token: 0, reopen: false },
    job: null,
    jobPrevState: null,
    doctorRunning: false,
    doctorFailed: false,
    doctorTimer: null,
    checking: { kernel: false, ui: false },
    busy: {},
    drawerOpen: false,
    logRenderedSeq: 0,
    logSeq: 0,
    autoScroll: true,
    bootUiVersion: '',
    suppressVersionReload: false,
    es: null,
    hadSseError: false,
    modelsSig: '',
    modelTimer: 0,
    ctxTimer: 0,
    tele: null,           // 遥测采样（/api/telemetry）
    teleErr: false,
    teleTs: 0,
    teleHist: { util: [], power: [] },   // 最近 48 次采样（约 1.5 分钟）用于绘制负载曲线
  };

  async function api(path, body) {
    const init = { method: body === undefined ? 'GET' : 'POST', headers: {}, cache: 'no-store' };
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body || {});
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (e) {
      const err = new Error('无法连接启动器本地服务');
      err.code = 'NETWORK';
      throw err;
    }
    let data;
    try {
      data = await res.json();
    } catch (e) {
      const err = new Error('本地服务返回了无效响应');
      err.code = 'BAD_RESPONSE';
      throw err;
    }
    if (data && data.ok === false) {
      const err = new Error(data.error || '操作失败');
      err.code = data.code || 'ERROR';
      throw err;
    }
    return data;
  }

  // ------------------------------------------------------------------ Toast

  function toast(html, type = 'info', opts = {}) {
    const root = $('#toast-root');
    if (!root) return;
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    const ico = type === 'success' ? 'check' : (type === 'error' || type === 'warn') ? 'alert' : 'info';
    el.innerHTML = `<span class="t-ico">${icon(ico)}</span><div>${html}</div>`;
    root.appendChild(el);
    while (root.children.length > 4) root.firstElementChild.remove();
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 280);
    }, opts.duration || 4200);
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) { /* fallthrough */ }
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;left:-999px;top:0;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch (e) { return false; }
  }

  // ------------------------------------------------------------------ SSE

  function connectSSE() {
    if (!window.EventSource) return;
    try {
      S.es = new EventSource('/api/events');
    } catch (e) { return; }
    S.es.onopen = () => {
      setConn(true);
      if (S.hadSseError) {
        S.hadSseError = false;
        resyncAfterReconnect();
      }
    };
    S.es.onerror = () => {
      setConn(false);
      S.hadSseError = true;
    };
    S.es.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); } catch (err) { return; }
      handleEvent(ev);
    };
  }

  function setConn(ok) {
    const dot = $('#conn-dot');
    const txt = $('#conn-text');
    if (dot) dot.className = `foot-dot ${ok ? 'ok' : 'err'}`;
    if (txt) txt.textContent = ok ? '本地服务已连接 · 数据仅在本机流转' : '与本地服务的连接中断，正在重连…';
  }

  async function resyncAfterReconnect() {
    try {
      await refreshState();
      const lg = await api(`/api/logs?after=${S.logRenderedSeq}`);
      if (lg && Array.isArray(lg.lines)) lg.lines.forEach(appendLog);
    } catch (e) { /* ignore */ }
  }

  function handleEvent(ev) {
    if (!ev || !ev.type) return;
    if (ev.type === 'state') applyState(ev.state);
    else if (ev.type === 'log') appendLog(ev.entry);
    else if (ev.type === 'job') handleJob(ev.job);
  }

  async function refreshState() {
    const st = await api('/api/state');
    applyState(st);
  }

  // ------------------------------------------------------------------ 状态应用

  function applyState(st) {
    if (!st || !st.ui) return;
    if (!S.bootUiVersion) S.bootUiVersion = st.ui.version;
    else if (st.ui.version !== S.bootUiVersion && !S.suppressVersionReload) {
      if (!(S.job && S.job.state === 'running')) {
        location.reload();
        return;
      }
    }
    S.state = st;
    if (st.models) S.modelsSig = modelsSignature(st.models);
    renderHeader();
    renderApiBar();
    renderHero();
    // 工作监视由遥测定时器刷新；状态事件不再整块重建它（首次渲染除外）
    if (!S.tele) renderMonitor();
    renderCheck();
    renderUpdates();
    if (S.agentsOpen) {
      const sig = agentsSigOf();
      if (sig !== S.agentsSig) { S.agentsSig = sig; renderAgentMenu(); }
    }
    if (!st.doctor && !S.doctorRunning && !S.doctorFailed) scheduleDoctor();
  }

  function scheduleDoctor() {
    if (S.doctorTimer) return;
    S.doctorTimer = setTimeout(() => {
      S.doctorTimer = null;
      runDoctor(false);
    }, 380);
  }

  function setBusy(key, val) {
    S.busy[key] = !!val;
  }

  // ------------------------------------------------------------------ 顶栏

  const IDLE_PRESETS = [0, 2, 5, 10, 30, 60, 120];
  const fmtIdleMinutes = (m) => (m >= 60 && m % 60 === 0) ? `${m / 60} 小时` : `${m} 分钟`;

  function renderIdleControl() {
    const sel = $('#idle-select');
    if (!sel || !S.state) return;
    const raw = S.state.settings ? S.state.settings.idle_unload_minutes : 0;
    const cur = Math.max(0, Math.min(10080, parseInt(raw, 10) || 0));
    const opts = IDLE_PRESETS.slice();
    if (!opts.includes(cur)) { opts.push(cur); opts.sort((a, b) => a - b); }
    const sig = opts.join(',') + '|' + cur;
    if (sel.dataset.sig !== sig) {
      sel.innerHTML = opts.map((v) => `<option value="${v}">${v === 0 ? '关闭' : fmtIdleMinutes(v)}</option>`).join('')
        + '<option value="custom">自定义…</option>';
      sel.dataset.sig = sig;
      sel.value = String(cur);
    } else if (document.activeElement !== sel) {
      sel.value = String(cur);
    }
    const ctl = $('#idle-ctl');
    if (ctl) {
      ctl.classList.toggle('is-on', cur > 0);
      ctl.title = cur > 0
        ? `引擎连续空闲 ${fmtIdleMinutes(cur)} 后自动停止，释放显存与内存`
        : '空闲自动卸载已关闭；选择时间后引擎空闲超时会自动停止并释放显存与内存';
    }
  }

  async function onIdleSelect(value) {
    if (value === 'custom') {
      const cur = Math.max(0, Math.min(10080, parseInt(S.state && S.state.settings ? S.state.settings.idle_unload_minutes : 0, 10) || 0));
      const sel = $('#idle-select');
      if (sel) { sel.blur(); sel.value = String(cur); }
      renderIdleControl();
      openDrawer();
      const inp = document.querySelector('#settings-form input[name="idle_unload_minutes"]');
      if (inp) { inp.focus(); inp.select(); }
      return;
    }
    const minutes = Math.max(0, Math.min(10080, parseInt(value, 10) || 0));
    try {
      const r = await api('/api/settings', { idle_unload_minutes: minutes });
      if (S.state && r.settings) S.state.settings = r.settings;
      renderHeader();
      toast(minutes > 0
        ? `已开启空闲自动卸载：连续空闲 ${fmtIdleMinutes(minutes)} 后自动停止引擎`
        : '已关闭空闲自动卸载', 'success', { duration: 3600 });
    } catch (e) {
      toast('保存空闲卸载设置失败：' + esc(e.message), 'error', { duration: 4500 });
      renderIdleControl();
    }
  }

  function renderHeader() {
    const st = S.state;
    if (!st) return;
    renderIdleControl();
    const vu = $('#ver-ui');
    const vk = $('#ver-kernel');
    if (vu) vu.textContent = 'v' + st.ui.version;
    if (vk) {
      vk.textContent = st.kernel.installed ? 'v' + st.kernel.version : '未安装';
      vk.parentElement.classList.toggle('accent', st.kernel.installed);
    }
    const ag = st.agents || {};
    const paired = AGENT_DEFS.filter((d) => ag[d.key] && ag[d.key].paired).length;
    const badge = $('#agent-badge');
    if (badge) {
      badge.hidden = paired === 0;
      badge.textContent = String(paired);
      badge.title = `已配对 ${paired} 个 Agent`;
    }
  }

  // ------------------------------------------------------------------ Hero

  const ENGINE_VIEWS = {
    stopped: {
      tone: '', badge: '已停止',
      title: '引擎<em>未运行</em>',
      sub: '一切就绪。点击「启动引擎」拉起 Basalt 推理服务，模型加载完成后即可在控制台对话。',
    },
    starting: {
      tone: 'amber', badge: '启动中',
      title: '正在<em>启动引擎</em>…',
      sub: '正在拉起 Basalt 服务进程并完成启动自检，稍候片刻。',
    },
    loading: {
      tone: 'amber', badge: '加载模型',
      title: '正在<em>加载模型</em>…',
      sub: '服务已响应，模型权重正在载入显存，完成后即可开始推理。',
    },
    running: {
      tone: 'ok', badge: '运行中',
      title: '引擎<em>运行中</em>',
      sub: 'Basalt 服务已就绪。',
    },
    error: {
      tone: 'danger', badge: '异常退出',
      title: '引擎<em>异常退出</em>',
      sub: '引擎进程异常退出，请查看下方运行日志定位原因，或重新启动。',
    },
  };

  function coreSvg(state) {
    return `
      <div class="core" data-state="${esc(state)}" aria-hidden="true">
        <svg viewBox="0 0 140 140">
          <defs>
            <linearGradient id="core-grad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0" stop-color="#7df2ff"/><stop offset="0.55" stop-color="#4fb7ff"/><stop offset="1" stop-color="#8a7dff"/>
            </linearGradient>
          </defs>
          <path class="ring ring-outer" d="M70 6 L125.4 38 L125.4 102 L70 134 L14.6 102 L14.6 38 Z"/>
          <path class="ring ring-mid" d="M70 22 L111.6 46 L111.6 94 L70 118 L28.4 94 L28.4 46 Z"/>
          <path class="ring ring-inner" d="M70 40 L96 55 L96 85 L70 100 L44 85 L44 55 Z"/>
          <circle class="core-glow" cx="70" cy="70" r="23"/>
          <circle class="core-dot" cx="70" cy="70" r="8"/>
        </svg>
      </div>`;
  }

  function heroProgress(eng) {
    const state = eng.state;
    const since = Number(eng.since) || 0;
    const elapsed = since ? Math.max(0, Date.now() / 1000 - since) : 0;
    const elapsedText = since ? '已用时 ' + fmtDur(elapsed) : '';
    if (state === 'running') {
      return { cls: 'is-done', bar: 'done', width: 100, num: '100', sym: false, msg: '模型已加载 · 服务就绪', hint: since ? '加载 ' + fmtDur(elapsed) : '已就绪' };
    }
    if (state === 'loading') {
      const has = typeof eng.percent === 'number' && isFinite(eng.percent);
      const p = has ? clamp(eng.percent, 0, 100) : 0;
      return {
        cls: 'is-busy', bar: has ? '' : 'indeterminate', width: has ? Math.max(2, p) : 38,
        num: has ? String(Math.round(p)) : '···', sym: !has,
        msg: has ? '正在加载模型权重到显存…' : '正在加载模型权重…', hint: elapsedText,
      };
    }
    if (state === 'starting') {
      return { cls: 'is-busy', bar: 'indeterminate', width: 38, num: '0', sym: false, msg: '正在拉起引擎服务进程…', hint: elapsedText };
    }
    if (state === 'error') {
      return { cls: 'is-error', bar: 'err', width: 0, num: '—', sym: true, msg: '引擎异常退出，加载未完成', hint: '' };
    }
    return { cls: 'is-idle', bar: '', width: 0, num: '0', sym: false, msg: '待机 · 点击「启动引擎」开始加载模型', hint: '' };
  }

  // 仅更新加载进度条（不重建 Hero DOM，避免进度刷新时闪烁、动画重启）
  function syncHeroProgress() {
    const st = S.state;
    const root = $('#hero');
    if (!st || !root) return;
    const k = st.kernel;
    const eng = st.engine || {};
    const engState = !k.installed ? 'stopped' : (eng.state || 'stopped');
    const pr = heroProgress({ state: engState, percent: eng.percent, since: eng.since });
    const lb = root.querySelector('.loadbar');
    if (!lb) return;
    const lbCls = `loadbar ${pr.cls}`;
    if (lb.className !== lbCls) lb.className = lbCls;
    if (lb.dataset.state !== engState) lb.dataset.state = engState;
    const msg = lb.querySelector('.load-msg');
    if (msg && msg.textContent !== pr.msg) msg.textContent = pr.msg;
    const elapsed = lb.querySelector('#load-elapsed');
    if (elapsed && elapsed.textContent !== pr.hint) elapsed.textContent = pr.hint;
    const pct = lb.querySelector('.load-pct');
    const pctKey = pr.num + (pr.sym ? 's' : '');
    if (pct && pct.dataset.v !== pctKey) {
      pct.dataset.v = pctKey;
      pct.innerHTML = pr.sym ? `<b class="sym">${esc(pr.num)}</b>` : `<b>${esc(pr.num)}</b><i>%</i>`;
    }
    const track = lb.querySelector('.load-track');
    if (track) {
      const trackCls = `progress load-track ${pr.bar}`;
      if (track.className !== trackCls) track.className = trackCls;
      const fill = track.querySelector('i');
      if (fill) fill.style.width = pr.width + '%';
    }
  }

  // 推理速度一律显示实际数值（整数，不带 k / 小数点）：42 / 150 / 3072 / 12300
  function fmtTps(v) {
    const n = Number(v);
    if (!isFinite(n) || n < 0) return '—';
    return String(Math.round(n));
  }

  // 仅更新运行时的解码 / 预填充速度（遥测每 2 秒刷新，不重建 Hero DOM）
  function syncHeroSpeeds() {
    const root = $('#hero');
    if (!root) return;
    const ctx = S.tele && S.tele.context;
    const sp = ctx && ctx.available && ctx.speed ? ctx.speed : null;
    const apply = (sel, val, src, hints) => {
      const el = root.querySelector(sel);
      if (!el) return;
      const n = val === null || val === undefined || !isFinite(Number(val)) || Number(val) < 0 ? null : Number(val);
      const txt = n === null ? '—' : fmtTps(n);
      const b = el.querySelector('[data-val]');
      if (b && b.textContent !== txt) b.textContent = txt;
      el.classList.toggle('is-live', !!sp && src === 'live' && n !== null);
      el.classList.toggle('is-empty', n === null);
      el.title = !sp ? '等待遥测数据'
        : src === 'live' ? hints.live : src === 'last' ? hints.last : src === 'best' ? hints.best : hints.none;
    };
    apply('#hero-speed-decode', sp && sp.decode_tok_s, sp && sp.decode_source, {
      live: '实时解码速度（最近采样窗口内的生成速率）',
      last: '上次请求的解码速度',
      best: '本次会话最佳解码速度',
      none: '引擎运行中，等待推理请求',
    });
    apply('#hero-speed-prefill', sp && sp.prefill_tok_s, sp && sp.prefill_source, {
      live: '实时预填充速度（正在读取提示词）',
      last: '最近一次请求的预填充速度（未命中缓存 token ÷ 预填充耗时）',
      best: '本次会话最佳预填充速度',
      none: '引擎运行中，等待推理请求',
    });
  }

  function renderHero() {
    const st = S.state;
    const root = $('#hero');
    if (!st || !root) return;
    const k = st.kernel;
    const eng = st.engine;
    const doc = st.doctor;
    const cfg = k.config;
    const busy = !!S.busy.engine;
    // 模型选择框数据（操作按钮与选择框共用，需先于按钮声明）
    const ms = st.models || { dir: 'models', exists: false, count: 0, models: [], selected: '', active: '', active_alias: '', configured_ok: false };
    const mlist = Array.isArray(ms.models) ? ms.models : [];
    const selName = ms.selected || (mlist[0] ? mlist[0].name : '');
    const running = eng.state === 'running';

    // 结构签名：不包含加载百分比（百分比走 syncHeroProgress 局部更新）
    const gpuName = doc && doc.gpus && doc.gpus[0] ? doc.gpus[0].name : '';
    const heroSig = JSON.stringify([
      k, eng.state, eng.since, eng.port, eng.pid, eng.external, eng.last_error, running,
      ms, gpuName, busy,
    ]);
    if (!sigChanged(S, 'hero', heroSig)) { syncHeroProgress(); syncHeroSpeeds(); return; }

    let view;
    let engState = eng.state;
    if (!k.installed) {
      view = {
        tone: '', badge: '未安装内核',
        title: '尚未安装 <em>Basalt 内核</em>',
        sub: '本机还没有推理引擎。点击「安装内核」，启动器会自动从 GitHub 上游下载最新版本并完成部署。',
      };
      engState = 'stopped';
    } else {
      view = ENGINE_VIEWS[eng.state] || ENGINE_VIEWS.stopped;
      if (eng.external && eng.state === 'running') {
        view = Object.assign({}, view, { badge: '运行中 · 外部', sub: '检测到外部启动的 Basalt 服务正在该端口运行，可直接打开浏览器使用。' });
      }
      if (eng.state === 'error' && eng.last_error) {
        view = Object.assign({}, view, { sub: esc(eng.last_error) });
      }
    }

    // 元信息
    const meta = [];
    if (gpuName) meta.push(`<span>${icon('chip')}${esc(gpuName)}</span>`);
    if (k.installed) meta.push(`<span>${icon('activity')}端口 ${eng.port || 8080}</span>`);
    if (eng.pid) meta.push(`<span>PID ${eng.pid}</span>`);
    if (!meta.length) meta.push(`<span>${icon('activity')}启动后自动探测硬件环境</span>`);

    // 操作按钮
    const actions = [];
    const dis = busy ? ' disabled' : '';
    if (!k.installed) {
      actions.push(`<button class="btn primary lg" data-action="update-kernel"${dis}>${icon('download')}安装内核</button>`);
      actions.push(`<button class="btn ghost lg" data-action="run-doctor"${dis}>${icon('activity')}诊断</button>`);
    } else if (eng.state === 'stopped' || eng.state === 'error') {
      const noModel = !mlist.length && !ms.configured_ok;
      actions.push(`<button class="btn primary lg" data-action="engine-start"${busy || noModel ? ' disabled' : ''}${noModel ? ' title="请先把 .basalt 模型放入模型目录"' : ''}>${icon('play')}${eng.state === 'error' ? '重新启动引擎' : '启动引擎'}</button>`);
      actions.push(`<button class="btn ghost lg" data-action="run-doctor"${dis}>${icon('activity')}诊断</button>`);
    } else if (eng.state === 'starting' || eng.state === 'loading') {
      actions.push(`<button class="btn danger lg" data-action="engine-stop"${dis}>${icon('stop')}停止引擎</button>`);
      const busyHint = eng.state === 'loading'
        ? `模型加载中${typeof eng.percent === 'number' ? `（${Math.round(eng.percent)}%）` : ''}，完成后即可打开浏览器对话`
        : '正在拉起 Basalt 服务进程，请稍候…';
      actions.push(`<span class="action-hint">${esc(busyHint)}</span>`);
    } else {
      // 打开浏览器入口统一放在顶部 API 接入条，避免与主操作区重复；运行时主操作区提供停止/重启
      actions.push(`<button class="btn danger lg" data-action="engine-stop"${dis}>${icon('stop')}停止引擎</button>`);
      if (eng.external) {
        actions.push(`<span class="muted" style="margin-left:4px">该服务由外部进程启动，启动器仅作监控</span>`);
      } else if (eng.state === 'running') {
        actions.push(`<button class="btn ghost lg" data-action="engine-restart"${dis} title="停止后重新启动">${icon('restart')}重启</button>`);
      }
    }

    // 启动配置（模型 + 上下文长度）：自动扫描 models/ 目录；上下文选项按模型原生上限生成
    const transient = eng.state === 'starting' || eng.state === 'loading';
    const selLocked = !!busy || transient || (eng.external && running);
    const selDisabled = selLocked || !mlist.length;
    const optionsHTML = mlist.length
      ? mlist.map((m) => `<option value="${esc(m.name)}"${m.name === selName ? ' selected' : ''}>${esc(m.label)} · ${fmtSize(m.size)}</option>`).join('')
      : `<option value="">未扫描到 .basalt 模型</option>`;

    const selModel = mlist.find((m) => m.name === selName) || null;
    const maxCtx = selModel && selModel.max_context ? Number(selModel.max_context) : null;
    const selCtx = selModel && selModel.context ? Number(selModel.context) : null;
    let ctxList = ctxOptionsFor(maxCtx);
    if (selCtx && !ctxList.includes(selCtx)) ctxList = ctxList.concat([selCtx]).sort((a, b) => a - b);
    const ctxDisabled = selLocked || !selModel || !ctxList.length;
    const ctxOptionsHTML = ctxList.length
      ? ctxList.map((c) => `<option value="${c}"${c === selCtx ? ' selected' : ''} title="${fmtCtxFull(c)} tokens">${fmtCtx(c)}${c === maxCtx ? ' · 上限' : ''}</option>`).join('')
      : `<option value="">模型默认（上限未知）</option>`;

    // 多显卡协同（显卡来源：basalt doctor --json 的 gpus；多卡时选择协同模式与可选占比）
    const gpus = detectedGpus();
    const gpuState = gpuSelection(selModel, gpus);
    const selGpuList = gpuState.gpus;
    const selGpuMode = gpuState.mode;
    const selGpuShare = gpuState.share;
    const multiActive = selGpuList.length > 1;
    const gpuChipsHTML = gpus.length
      ? gpus.map((g) => {
          const on = selGpuList.includes(g.index);
          const tip = `GPU ${g.index}${g.arch ? ` · 架构 ${g.arch}` : ''}${g.vram_mib ? ` · ${fmtSize(g.vram_mib * 1024 * 1024)}` : ''}`;
          return `<button type="button" class="gpu-chip${on ? ' is-on' : ''}" data-action="toggle-gpu" data-gpu="${g.index}"
            aria-pressed="${on}"${selLocked ? ' disabled' : ''} title="${esc(tip)}（${on ? '已启用，点击取消' : '点击启用'}）">
            <span class="gpu-idx">GPU ${g.index}</span>
            <span class="gpu-name">${esc(g.name)}</span>
            ${g.vram_mib ? `<em class="gpu-vram">${fmtSize(g.vram_mib * 1024 * 1024)}</em>` : ''}
            <span class="gpu-tick">${icon('check')}</span>
          </button>`;
        }).join('')
      : `<span class="gpu-empty">${doc ? '未检测到可用 NVIDIA 显卡信息' : '正在检测显卡…'}</span>`;
    const gpuModeOptions = Object.keys(GPU_MODE_INFO).map((k) => {
      const disabled = k === 'tensor' && selGpuList.length !== 2 ? ' disabled' : '';
      return `<option value="${k}"${k === selGpuMode ? ' selected' : ''}${disabled}>${esc(GPU_MODE_INFO[k].label)}</option>`;
    }).join('');
    const gpuShareHTML = multiActive && selGpuMode !== 'pool'
      ? `<label class="gpu-share" title="显卡占比，按显卡顺序用逗号分隔（如 3,1）；留空自动分配"><span>占比</span><input id="gpu-share-input" type="text" value="${esc(selGpuShare)}" placeholder="自动"${selLocked ? ' disabled' : ''} inputmode="decimal" autocomplete="off"></label>`
      : '';
    let gpuHint = '';
    if (gpus.length > 1) {
      gpuHint = multiActive
        ? `<div class="gpu-hint">${icon('info')}<span>${esc((GPU_MODE_INFO[selGpuMode] || GPU_MODE_INFO.peer).hint)} · 主卡 GPU ${selGpuList[0]}</span></div>`
        : `<div class="gpu-hint">${icon('info')}<span>再启用一张显卡即可开启多卡协同（主卡为编号最小的已选显卡）</span></div>`;
    } else if (gpus.length === 1) {
      gpuHint = `<div class="gpu-hint">${icon('info')}<span>仅检测到 1 张显卡；多卡协同需 2 张及以上 NVIDIA 显卡（主卡需 Blackwell）</span></div>`;
    }
    const gpuDock = `
        <div class="dock-gpu">
          <div class="gpu-head">
            <span class="dock-flabel" title="多张 NVIDIA 显卡协同推理；槽位（slots）是并发请求数，不是显卡数量">${icon('chip')}显卡协同 <em>${gpus.length ? (multiActive ? `${selGpuList.length} 卡 · ${(GPU_MODE_INFO[selGpuMode] || {}).short || selGpuMode}` : '单卡') : '检测中'}</em></span>
            ${gpus.length ? `<div class="gpu-controls">
              ${gpuShareHTML}
              <div class="select-wrap gpu-mode-wrap">
                <select id="gpu-mode-select" aria-label="显卡协同模式"${selLocked || !multiActive ? ' disabled' : ''}>
                  <option value=""${selGpuMode ? '' : ' selected'}${multiActive ? ' disabled' : ''}>单卡运行</option>${gpuModeOptions}
                </select>
                <span class="select-chev">${icon('chev')}</span>
              </div>
            </div>` : ''}
          </div>
          <div class="gpu-list">${gpuChipsHTML}</div>
          ${gpuHint}
        </div>`;

    // 性能加速（KV 量化 / 上下文规划 / 预填充内存表 / 推测解码 / 并发 / 会话缓存）
    const selPerf = perfConfigOf(selModel);
    const perfCaps = perfCapsOf(selModel);
    const perfProfile = PERF_PROFILE_INFO[selPerf.profile] ? selPerf.profile : 'smart';
    const perfInfo = PERF_PROFILE_INFO[perfProfile] || PERF_PROFILE_INFO.smart;
    const perfDisabled = selLocked || !selModel;
    const perfProfileBtn = (key) => {
      const info = PERF_PROFILE_INFO[key];
      const on = perfProfile === key;
      return `<button type="button" class="perf-mode${on ? ' is-on' : ''}" data-action="perf-profile" data-profile="${key}"
        aria-pressed="${on}"${perfDisabled ? ' disabled' : ''} title="${esc(info.hint)}（点击应用并更新推荐上下文）">
        ${icon(info.icon)}<span>${esc(info.label)}</span></button>`;
    };
    const perfModesHTML = ['smart', 'fast', 'long'].map(perfProfileBtn).join('');
    const perfSummaryItems = [];
    const kvLabel = selPerf.kv === 'auto' ? '自动' : String(selPerf.kv || 'auto').toUpperCase();
    perfSummaryItems.push(`<span class="perf-chip" title="KV Cache 精度：${esc(PERF_KV_LABELS[selPerf.kv] || selPerf.kv)}"><i>KV</i><b>${esc(kvLabel)}</b></span>`);
    const recCtx = selPerf.target_context ? Number(selPerf.target_context) : 0;
    const needCtxTip = !!(selCtx && recCtx && selCtx > recCtx * 2 && perfProfile !== 'custom');
    perfSummaryItems.push(`<span class="perf-chip${needCtxTip ? ' is-warn' : ''}" title="${needCtxTip ? `当前 ${fmtCtx(selCtx)} 偏大；模式推荐 ${fmtCtx(recCtx)}，点击模式按钮可应用` : '启动时使用的上下文长度'}"><i>上下文</i><b>${selCtx ? fmtCtx(selCtx) : '—'}</b>${needCtxTip ? `<em>建议 ${fmtCtx(recCtx)}</em>` : ''}</span>`);
    if (selPerf.ple_io && selPerf.ple_io !== 'auto') {
      perfSummaryItems.push(`<span class="perf-chip${selPerf.ple_io === 'ram' ? ' is-on' : ''}" title="${selPerf.ple_io === 'ram' ? 'n-gram 表常驻内存，预填充读取更快' : 'n-gram 表按需直读，节省内存'}"><i>内存表</i><b>${selPerf.ple_io === 'ram' ? 'RAM' : '直读'}</b></span>`);
    }
    if (selPerf.spec) {
      perfSummaryItems.push(`<span class="perf-chip${selPerf.spec === 'off' ? '' : ' is-on'}" title="推测解码：内核自动选择 MTP / DFlash2 草稿以提升解码速度"><i>推测</i><b>${selPerf.spec === 'off' ? '关闭' : '自动'}</b></span>`);
    }
    if (Number(selPerf.max_running) > 1) {
      perfSummaryItems.push(`<span class="perf-chip is-on" title="并发槽位：同时处理多个请求"><i>并发</i><b>${selPerf.max_running} 路</b></span>`);
    }
    if (Number(selPerf.conv_cache_mib) > 0) {
      perfSummaryItems.push(`<span class="perf-chip is-on" title="RAM 会话缓存：继续对话时减少重复预填充"><i>会话缓存</i><b>${perfCapsText(selPerf.conv_cache_mib)}</b></span>`);
    }
    if (!selModel) perfSummaryItems.push('<span class="perf-chip muted">选择模型后配置加速</span>');
    const perfDock = `
        <div class="dock-perf">
          <div class="perf-head">
            <span class="dock-flabel" title="${esc(perfInfo.hint)}">${icon('bolt')}性能加速 <em>${esc(perfInfo.label)}${perfCaps.family !== 'generic' ? ` · ${esc(perfCaps.label)}` : ''}</em></span>
            <div class="perf-modes" role="group" aria-label="性能加速模式">${perfModesHTML}</div>
            <button type="button" class="perf-adv${perfProfile === 'custom' ? ' is-on' : ''}" data-action="open-perf"${perfDisabled ? ' disabled' : ''} title="手动调整 KV、预填充、推测解码、并发与会话缓存">${icon('sliders')}高级调优</button>
          </div>
          <div class="perf-summary" aria-label="当前加速配置">${perfSummaryItems.join('')}</div>
        </div>`;

    const activeName = ms.active_alias || basename(ms.active || '');
    const activeCtx = ms.active_context ? Number(ms.active_context) : null;
    const ctxChanged = !!(selCtx && activeCtx && selCtx !== activeCtx);
    const activeGpuState = gpuSelection({
      gpu: ms.active_gpu, gpu_all: ms.active_gpu_all, gpu_mode: ms.active_gpu_mode, gpu_share: ms.active_gpu_share,
    }, gpus);
    const gpuChanged = running && !eng.external && gpus.length > 0 && (
      activeGpuState.gpus.join(',') !== selGpuList.join(',') ||
      (selGpuList.length > 1 && (activeGpuState.mode !== selGpuMode || activeGpuState.share !== selGpuShare))
    );
    const activeGpuLabel = gpuLabel(activeGpuState.gpus, activeGpuState.mode);
    const selectedGpuLabel = gpuLabel(selGpuList, selGpuMode);
    const activePerf = ms.active_perf || { kv: 'auto', ple_io: 'auto', spec: 'auto', drafter: 'auto', max_running: 1, conv_cache_mib: 0 };
    const perfChanged = running && !eng.external && ['kv', 'ple_io', 'spec', 'drafter', 'max_running', 'conv_cache_mib']
      .some((key) => String(activePerf[key] === undefined ? '' : activePerf[key]) !== String(selPerf[key] === undefined ? '' : selPerf[key]));
    let dockNote = '';
    if (!mlist.length) {
      dockNote = `<span class="dock-note warn">${icon('alert')}未在 <code>${esc(ms.dir || 'models')}</code> 中发现 .basalt 模型${ms.exists ? '' : '（目录不存在）'}，把模型文件放入该目录后会自动出现 <span class="link" data-action="choose-models-dir">选择模型目录 →</span></span>`;
    } else if (transient) {
      dockNote = `<span class="dock-note">${icon('info')}引擎${eng.state === 'starting' ? '正在启动' : '正在加载模型'}，完成后可切换模型与上下文长度</span>`;
    } else if (running && eng.external) {
      dockNote = `<span class="dock-note">${icon('info')}检测到外部启动的服务正在运行，启动器无法切换其模型</span>`;
    } else if (running && ms.active && (ms.active !== selName || ctxChanged || gpuChanged || perfChanged)) {
      dockNote = `<span class="dock-note accent">${icon('info')}当前运行 <b>${esc(activeName)}</b>${activeCtx ? ` · 上下文 <b>${fmtCtx(activeCtx)}</b>` : ''}${activeGpuState.gpus.length > 1 ? ` · 显卡 <b>${esc(activeGpuLabel)}</b>` : ''} · 加速 <b>${esc(perfInfo.label)}</b>，点击「重启」切换为所选配置</span>`;
    } else if (running && ms.active) {
      dockNote = `<span class="dock-note ok">${icon('check')}当前运行：<b>${esc(activeName)}</b>${activeCtx ? ` · 上下文 <b>${fmtCtx(activeCtx)}</b>` : (selCtx ? ` · 上下文 <b>${fmtCtx(selCtx)}</b>` : '')}${multiActive ? ` · 显卡 <b>${esc(selectedGpuLabel)}</b>` : ''} · 加速 <b>${esc(perfInfo.label)}</b></span>`;
    } else if (selModel && (ms.active !== selName || ctxChanged)) {
      dockNote = `<span class="dock-note">${icon('info')}启动引擎时将加载 <b>${esc(selModel.label)}</b>${selCtx ? ` · 上下文 <b>${fmtCtx(selCtx)}</b>` : ''}${multiActive ? ` · 显卡 <b>${esc(selectedGpuLabel)}</b>` : ''}</span>`;
    } else if (selModel && selCtx) {
      dockNote = `<span class="dock-note ok">${icon('check')}就绪：<b>${esc(selModel.label)}</b> · 上下文 <b>${fmtCtx(selCtx)}</b>（模型上限 ${maxCtx ? fmtCtx(maxCtx) : '未知'}）${multiActive ? ` · 显卡 <b>${esc(selectedGpuLabel)}</b>` : ''}</span>`;
    }
    const dock = `
      <div class="model-dock${mlist.length ? '' : ' is-empty'}">
        <div class="dock-head">
          <span class="dock-title">${icon('cube')}启动配置</span>
          <span class="dock-tools">
            <span class="dock-meta" data-action="choose-models-dir" title="点击选择模型目录：${esc(ms.dir || '')}">${mlist.length ? `<b>${mlist.length}</b> 个 · ${esc(ms.dir || 'models')}` : esc(ms.dir || 'models')}</span>
            <button class="icon-btn" data-action="refresh-models" title="重新扫描模型目录"${busy ? ' disabled' : ''}>${icon('refresh')}</button>
            <button class="icon-btn" data-action="choose-models-dir" title="选择模型目录">${icon('folder')}</button>
          </span>
        </div>
        <div class="dock-grid">
          <div class="dock-field">
            <label class="dock-flabel" for="model-select">模型</label>
            <div class="select-wrap">
              <select id="model-select" aria-label="启动模型"${selDisabled ? ' disabled' : ''}>${optionsHTML}</select>
              <span class="select-chev">${icon('chev')}</span>
            </div>
          </div>
          <div class="dock-field">
            <label class="dock-flabel" for="ctx-select">上下文长度 <em title="模型原生最大上下文长度">${maxCtx ? '上限 ' + fmtCtx(maxCtx) : '上限未知'}</em></label>
            <div class="select-wrap">
              <select id="ctx-select" aria-label="上下文长度"${ctxDisabled ? ' disabled' : ''}>${ctxOptionsHTML}</select>
              <span class="select-chev">${icon('chev')}</span>
            </div>
          </div>
        </div>
        ${dockNote ? `<div class="dock-foot">${dockNote}</div>` : ''}
        ${gpuDock}
        ${perfDock}
      </div>`;

    // 底部：仅在配置需要处理时显示（正常时模型与上下文信息已在上方「启动配置」中呈现）
    let foot = '';
    if (cfg.error) {
      foot = `<span class="hero-note">${icon('alert')}配置文件解析失败：${esc(cfg.error)}
        <button class="btn text" data-action="config-open">打开配置</button></span>`;
    } else if (!cfg.exists) {
      foot = `<span class="hero-note info">${icon('info')}尚未创建 <code>basalt_config.json</code>，启动引擎时会按所选模型与上下文长度自动生成
        <button class="btn text" data-action="config-init">新建配置</button></span>`;
    } else if (!cfg.models.length) {
      foot = `<span class="hero-note info">${icon('info')}配置中还没有模型，启动引擎时会自动写入所选模型
        <button class="btn text dim" data-action="config-open">编辑配置</button></span>`;
    } else if (cfg.models.some((m) => !m.exists)) {
      foot = `<span class="hero-note">${icon('alert')}配置中部分模型文件缺失（${cfg.models.filter((m) => !m.exists).map((m) => esc(m.alias)).join('、')}）
        <button class="btn text dim" data-action="config-open">编辑配置</button></span>`;
    }

    // 加载进度条：启动时 0% → 100%
    const pr = heroProgress({ state: engState, percent: eng.percent, since: eng.since });
    const loadbar = `
      <div class="loadbar ${pr.cls}" data-state="${esc(engState)}">
        <div class="load-head">
          <span class="load-title">${icon('download')}加载进度</span>
          <span class="load-msg">${esc(pr.msg)}</span>
          <span class="load-right">
            <span id="load-elapsed">${esc(pr.hint)}</span>
            <span class="load-pct">${pr.sym ? `<b class="sym">${esc(pr.num)}</b>` : `<b>${esc(pr.num)}</b><i>%</i>`}</span>
          </span>
        </div>
        <div class="progress load-track ${pr.bar}"><i style="width:${pr.width}%"></i></div>
      </div>`;

    const focusedId = document.activeElement && document.activeElement.id && root.contains(document.activeElement)
      ? document.activeElement.id : '';
    root.innerHTML = `
      <div class="hero-top">
        <span class="eyebrow"><b>01</b>ENGINE · 引擎状态</span>
        <span class="state-pill ${view.tone ? 'tone-' + view.tone : ''}"><i class="dot"></i>${view.badge}</span>
      </div>
      <div class="hero-main">
        <div class="hero-copy">
          <div class="hero-head">
            <div class="hero-headline">
              <h2 class="hero-title">${view.title}</h2>
              <p class="hero-sub">${view.sub}</p>
            </div>
            ${running ? `
            <div class="hero-speeds" aria-label="推理速度">
              <div class="hero-speed" id="hero-speed-decode">
                <span class="hs-label">${icon('activity')}解码速度</span>
                <span class="hs-val"><b data-val>—</b><em>tok/s</em></span>
              </div>
              <div class="hero-speed" id="hero-speed-prefill">
                <span class="hs-label">${icon('bolt')}预填充速度</span>
                <span class="hs-val"><b data-val>—</b><em>tok/s</em></span>
              </div>
            </div>` : ''}
          </div>
          <div class="hero-meta">${meta.join('')}</div>
        </div>
        ${coreSvg(engState)}
      </div>
      ${loadbar}
      ${dock}
      <div class="hero-actions">${actions.join('')}</div>
      ${foot ? `<div class="hero-foot">${foot}</div>` : ''}`;
    if (focusedId) {
      const el = document.getElementById(focusedId);
      if (el && typeof el.focus === 'function') {
        try { el.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
      }
    }
    syncHeroSpeeds();
  }

  // ------------------------------------------------------------------ 工作监视（遥测面板）

  function telemetryRing(util) {
    const R = 41;
    const C = 2 * Math.PI * R;
    const pct = util === null ? 0 : clamp(util, 0, 100);
    const dash = (C * pct / 100).toFixed(2);
    return `
      <div class="mon-gauge${util === null ? ' off' : ''}${util !== null && util >= 90 ? ' hot' : ''}">
        <svg viewBox="0 0 100 100" aria-hidden="true">
          <defs>
            <linearGradient id="mg-grad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0" stop-color="#6bf1ff"/><stop offset="0.6" stop-color="#4fb7ff"/><stop offset="1" stop-color="#8a7dff"/>
            </linearGradient>
          </defs>
          <circle class="mg-track" cx="50" cy="50" r="${R}"/>
          <circle class="mg-val" cx="50" cy="50" r="${R}" stroke-dasharray="${dash} ${C.toFixed(2)}"/>
        </svg>
        <div class="mg-center">
          <span class="mg-num"><b>${util === null ? '—' : Math.round(util)}</b><i>%</i></span>
          <span class="mg-cap">GPU 使用率</span>
        </div>
      </div>`;
  }

  function segBar(segs, total) {
    const tot = Number(total) || 0;
    if (tot <= 0) return `<div class="segbar"></div>`;
    const parts = segs.map((s) => {
      const w = clamp((Number(s.v) || 0) / tot * 100, 0, 100);
      return w > 0.1 ? `<i class="seg ${s.cls}" style="width:${w.toFixed(2)}%"></i>` : '';
    }).join('');
    return `<div class="segbar">${parts}</div>`;
  }

  function sparkline(vals, max, cls) {
    const W = 100;
    const H = 28;
    const list = Array.isArray(vals) ? vals : [];
    const pts = [];
    const n = Math.max(list.length, 2);
    list.forEach((v, i) => {
      if (v === null || v === undefined || !isFinite(v)) return;
      const x = list.length === 1 ? (i === 0 ? 0 : W) : (i / (n - 1)) * W;
      const y = H - 1 - clamp(Number(v) / (max || 100), 0, 1) * (H - 3);
      pts.push([x, y]);
    });
    if (pts.length === 1) pts.push([W, pts[0][1]]);
    if (!pts.length) {
      return `<svg class="spark-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="0" y1="${H - 1}" x2="${W}" y2="${H - 1}" class="spark-base"/></svg>`;
    }
    const line = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
    const area = `${line} L${pts[pts.length - 1][0].toFixed(1)} ${H} L${pts[0][0].toFixed(1)} ${H} Z`;
    return `<svg class="spark-svg ${cls}" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
      <path class="spark-area" d="${area}"/>
      <path class="spark-line" d="${line}"/>
    </svg>`;
  }

  function renderContext(tele) {
    const c = tele && tele.context && typeof tele.context === 'object' ? tele.context : null;
    const offText = (reason) => {
      if (reason === 'engine_stopped' || reason === 'stopped' || reason === 'error') return '引擎未运行';
      if (reason === 'starting') return '引擎启动中';
      if (reason === 'loading') return '模型加载中';
      if (reason === 'no_slots') return '暂无上下文槽位';
      if (reason === 'unreachable') return '等待内核响应';
      return '等待上下文数据';
    };
    if (!c || !c.available) {
      const msg = offText(c && c.reason);
      return `
        <div class="mon-context">
          <div class="ctx-card ctx-use is-off">
            <div class="ctx-head"><span class="ctx-label">${icon('layers')}上下文占用</span><b class="ctx-pct">—</b></div>
            <div class="ctx-main">—<em>tok</em></div>
            <div class="ctx-bar"><i style="width:0%"></i></div>
            <div class="ctx-sub">${esc(msg)}</div>
          </div>
          <div class="ctx-card ctx-read is-off">
            <div class="ctx-head"><span class="ctx-label">${icon('activity')}读取占比</span><b class="ctx-pct">—</b></div>
            <div class="ctx-main">—<em>tok</em></div>
            <div class="ctx-bar"><i style="width:0%"></i></div>
            <div class="ctx-sub">${esc(msg)}</div>
          </div>
        </div>`;
    }
    const nCtx = Number(c.n_ctx) || 0;
    const used = Math.max(0, Number(c.used) || 0);
    const pctRaw = c.pct === null || c.pct === undefined
      ? (nCtx > 0 ? used / nCtx * 100 : null)
      : Number(c.pct);
    const pct = pctRaw === null || !isFinite(pctRaw) ? null : clamp(pctRaw, 0, 100);
    const level = pctRaw === null ? '' : pctRaw >= 95 ? ' danger' : pctRaw >= 85 ? ' warn' : '';
    const stateTxt = ({ prefill: '正在读取提示词', decoding: '正在生成', idle: '空闲 · 保留上次上下文',
      asleep: '休眠', preempted: '等待显存' })[c.state] || (c.state || '');
    const warnTxt = pctRaw !== null && pctRaw >= 95 ? '即将超出上下文上限'
      : pctRaw !== null && pctRaw >= 85 ? '接近上下文上限' : '';
    const ctxSub = [warnTxt, stateTxt].filter(Boolean).join(' · ') || '等待请求';
    const useCard = `
      <div class="ctx-card ctx-use${level}" title="当前槽位已持有的上下文 token ÷ 上下文上限；达到 85% 预警、95% 危险">
        <div class="ctx-head"><span class="ctx-label">${icon('layers')}上下文占用</span><b class="ctx-pct">${pctRaw === null ? '—' : Math.round(pctRaw) + '%'}</b></div>
        <div class="ctx-main">${fmtTok(used)}<em>/ ${nCtx ? fmtTok(nCtx) : '—'} tok</em></div>
        <div class="ctx-bar"><i style="width:${pct === null ? 0 : pct.toFixed(1)}%"></i></div>
        <div class="ctx-sub">${esc(ctxSub)}</div>
      </div>`;

    const req = c.request || {};
    const pre = c.prefill || {};
    let readPctRaw = req.read_pct === null || req.read_pct === undefined ? null : Number(req.read_pct);
    let readPctText = readPctRaw === null || !isFinite(readPctRaw) ? '—' : Math.round(readPctRaw) + '%';
    let readMain = '—<em>tok</em>';
    let readSub = '暂无请求记录';
    let readTitle = '上次请求中未命中前缀缓存、需要实际读取的提示词 token ÷ 提示词总量';
    if (c.state === 'prefill' && pre.pct !== null && pre.pct !== undefined) {
      readPctRaw = Number(pre.pct);
      readPctText = Math.round(readPctRaw) + '%';
      readMain = `${fmtTok(pre.done)}<em>/ ${fmtTok(pre.total)} tok</em>`;
      readSub = '正在读取提示词 · 读取进度';
      readTitle = '当前请求提示词的读取进度：已读取 token ÷ 提示词总量';
    } else if (readPctRaw !== null && isFinite(readPctRaw) && Number(req.prompt) > 0) {
      readMain = `${fmtTok(req.read)}<em>/ ${fmtTok(req.prompt)} tok</em>`;
      readSub = `缓存命中 ${Math.round(Number(req.cached_pct) || 0)}% · ${req.source === 'current' ? '当前请求' : '上次请求'}`;
    }
    const readPct = readPctRaw === null || !isFinite(readPctRaw) ? null : clamp(readPctRaw, 0, 100);
    const readCard = `
      <div class="ctx-card ctx-read" title="${esc(readTitle)}">
        <div class="ctx-head"><span class="ctx-label">${icon('activity')}读取占比</span><b class="ctx-pct">${readPctText}</b></div>
        <div class="ctx-main">${readMain}</div>
        <div class="ctx-bar"><i style="width:${readPct === null ? 0 : readPct.toFixed(1)}%"></i></div>
        <div class="ctx-sub">${esc(readSub)}</div>
      </div>`;
    return `<div class="mon-context">${useCard}${readCard}</div>`;
  }

  function renderMonitor() {
    const track = $('#mon-track');
    const foot = $('#mon-foot');
    if (!track || !foot) return;
    const tele = S.tele;
    const head = `
      <div class="card-head mon-head">
        <span class="eyebrow"><b>02</b>MONITOR · 工作监视</span>
        <span class="mon-live" title="每 2 秒采样一次本机 GPU / 内存占用">
          <i class="live-dot${tele && !S.teleErr ? ' on' : ''}"></i>${tele ? (S.teleErr ? '数据滞后' : '实时 · 2s') : '连接中…'}
        </span>
      </div>`;
    if (!tele) {
      track.innerHTML = `${head}<div class="mon-empty">${icon('activity')}<span>正在读取本机资源占用…</span></div>`;
      foot.innerHTML = '';
      return;
    }
    const gpu = tele.gpu || {};
    const sys = tele.system || {};
    const e = tele.engine || {};
    const oth = tele.others || {};
    const gpuOk = !!gpu.available;
    const util = gpuOk && typeof gpu.util === 'number' ? gpu.util : null;
    const used = Number(gpu.mem_used_mib) || 0;
    const total = Number(gpu.mem_total_mib) || 0;
    const vramPct = total > 0 ? clamp(used / total * 100, 0, 100) : 0;
    const engVram = e.running ? (Number(e.vram_mib) || 0) : 0;
    const othVram = Number(oth.vram_mib) || 0;
    const ramUsed = Number(sys.ram_used_mib) || 0;
    const ramTotal = Number(sys.ram_total_mib) || 0;
    const ramPct = ramTotal > 0 ? clamp(ramUsed / ramTotal * 100, 0, 100) : 0;
    const engRam = e.running ? (Number(e.ram_mib) || 0) : 0;
    const othRam = Number(oth.ram_mib) || 0;

    const powerVal = gpuOk && typeof gpu.power_w === 'number'
      ? `${Math.round(gpu.power_w)}<i>W</i>`
      : '—';
    const powerSub = gpuOk && typeof gpu.power_limit_w === 'number'
      ? `上限 ${Math.round(gpu.power_limit_w)} W`
      : (gpuOk ? '功耗上限未知' : '不可用');
    const tempVal = gpuOk && typeof gpu.temp_c === 'number' ? `${Math.round(gpu.temp_c)}<i>°C</i>` : '—';
    const cpuVal = typeof sys.cpu_percent === 'number' ? `${Math.round(sys.cpu_percent)}<i>%</i>` : '—';
    const engRamVal = !e.running ? '—'
      : (engRam >= 1024 ? `${fmtGB(engRam)}<i>GB</i>` : `${Math.max(1, Math.round(engRam))}<i>MB</i>`);
    const engRamSub = e.running
      ? `${e.proc_count || 1} 个进程 · ${(e.names || []).slice(0, 2).join(' / ') || 'engine'}`
      : '引擎未运行';

    const gpuName = gpuOk ? (gpu.name || 'NVIDIA GPU') : '';
    const topHtml = gpuOk ? `
      <div class="mon-top">
        <div class="mon-gauge-wrap">
          ${telemetryRing(util)}
          <span class="mon-gpu-name" title="${esc(gpuName)}">${esc(gpuName)}</span>
        </div>
        <div class="mon-tiles">
          <div class="mon-tile">
            <span class="mt-label">${icon('bolt')}功耗</span>
            <span class="mt-val">${powerVal}</span>
            <span class="mt-sub" title="${esc(powerSub)}">${esc(powerSub)}</span>
          </div>
          <div class="mon-tile">
            <span class="mt-label">${icon('temp')}温度</span>
            <span class="mt-val">${tempVal}</span>
            <span class="mt-sub">${gpuOk ? (gpu.count > 1 ? `GPU 0 / 共 ${gpu.count} 块` : '核心温度') : '不可用'}</span>
          </div>
          <div class="mon-tile">
            <span class="mt-label">${icon('activity')}CPU · 本机</span>
            <span class="mt-val">${cpuVal}</span>
            <span class="mt-sub">整机处理器负载</span>
          </div>
          <div class="mon-tile">
            <span class="mt-label">${icon('mem')}引擎内存</span>
            <span class="mt-val">${engRamVal}</span>
            <span class="mt-sub" title="${esc((e.names || []).join(' / '))}">${esc(engRamSub)}</span>
          </div>
        </div>
      </div>` : `
      <div class="mon-nogpu">${icon('alert')}<span>${esc(gpu.error || '未检测到可用的 NVIDIA GPU')}，仅显示内存占用</span></div>
      <div class="mon-tiles mon-tiles-inline">
        <div class="mon-tile">
          <span class="mt-label">${icon('activity')}CPU · 本机</span>
          <span class="mt-val">${cpuVal}</span>
          <span class="mt-sub">整机处理器负载</span>
        </div>
        <div class="mon-tile">
          <span class="mt-label">${icon('mem')}引擎内存</span>
          <span class="mt-val">${engRamVal}</span>
          <span class="mt-sub">${esc(engRamSub)}</span>
        </div>
      </div>`;

    const vramBar = gpuOk ? `
      <div class="mbar"${e.running && !e.vram_attributed ? ' title="未能按进程归属引擎显存，引擎占用已计入「其它」"' : ''}>
        <div class="mbar-head">
          <span class="mb-left">${icon('chip')}<span class="mb-name">显存 VRAM</span><b>${fmtGB(used)} <em>/ ${fmtGB(total)} GB · ${Math.round(vramPct)}%</em></b></span>
          <span class="mb-legend"><span><i class="lgd eng"></i>引擎 ${fmtGB(engVram)} GB</span><span><i class="lgd oth"></i>其它 ${fmtGB(othVram)} GB</span></span>
        </div>
        ${segBar([{ cls: 'eng', v: engVram }, { cls: 'oth', v: othVram }], total)}
      </div>` : '';

    const ramBar = ramTotal > 0 ? `
      <div class="mbar">
        <div class="mbar-head">
          <span class="mb-left">${icon('mem')}<span class="mb-name">内存 RAM</span><b>${fmtGB(ramUsed)} <em>/ ${fmtGB(ramTotal)} GB · ${Math.round(ramPct)}%</em></b></span>
          <span class="mb-legend"><span><i class="lgd eng"></i>引擎 ${fmtGB(engRam)} GB</span><span><i class="lgd oth"></i>其它 ${fmtGB(othRam)} GB</span></span>
        </div>
        ${segBar([{ cls: 'eng', v: engRam }, { cls: 'oth', v: othRam }], ramTotal)}
      </div>` : '';

    const hist = S.teleHist || { util: [], power: [] };
    const powerLimit = gpuOk && typeof gpu.power_limit_w === 'number' && gpu.power_limit_w > 0 ? gpu.power_limit_w : 0;
    const powerPeak = Math.max(powerLimit, 0, ...hist.power.filter((v) => typeof v === 'number'), 100);
    const sparksHtml = gpuOk ? `
      <div class="mon-sparks">
        <div class="spark">
          <div class="sp-head"><span>${icon('activity')}GPU 负载曲线</span><b>${util === null ? '—' : Math.round(util) + '%'}</b></div>
          ${sparkline(hist.util, 100, 'sp-cyan')}
        </div>
        <div class="spark">
          <div class="sp-head"><span>${icon('bolt')}功耗曲线</span><b>${typeof gpu.power_w === 'number' ? Math.round(gpu.power_w) + ' W' : '—'}</b></div>
          ${sparkline(hist.power, powerPeak, 'sp-violet')}
        </div>
      </div>` : '';

    const apps = Array.isArray(oth.apps) ? oth.apps.filter((a) => a && a.vram_mib > 0) : [];
    const appsTitle = apps.length
      ? '其它显存进程：' + apps.map((a) => `${a.name || 'pid ' + a.pid} ${fmtGB(a.vram_mib)} GB`).join('、')
      : '除引擎外的显存占用';
    const othersHtml = `
      <div class="mon-others">
        <span class="mo-head">${icon('layers')}本机其它占用</span>
        <div class="mo-chips">
          ${gpuOk ? `<span class="mo-chip" title="${esc(appsTitle)}">${icon('chip')}显存 <b>${fmtGB(othVram)} GB</b>${apps.length ? `<em>${apps.length} 进程</em>` : ''}</span>` : ''}
          <span class="mo-chip" title="整机已用内存 − 引擎内存">${icon('mem')}内存 <b>${fmtGB(othRam)} GB</b></span>
          <span class="mo-chip" title="整机 CPU 使用率">${icon('activity')}CPU <b>${typeof sys.cpu_percent === 'number' ? Math.round(sys.cpu_percent) + '%' : '—'}</b></span>
        </div>
      </div>`;

    track.innerHTML = `${head}${topHtml}<div class="mon-bars">${vramBar}${ramBar}</div>${renderContext(tele)}${sparksHtml}`;
    foot.innerHTML = othersHtml;
  }

  async function fetchTelemetry() {
    if (document.hidden) return;
    try {
      const r = await api('/api/telemetry');
      if (r && r.telemetry) {
        const tele = r.telemetry;
        if (tele.ts !== S.teleTs) {
          S.teleTs = tele.ts;
          const g = tele.gpu || {};
          if (g.available) {
            const h = S.teleHist;
            h.util.push(typeof g.util === 'number' ? g.util : null);
            h.power.push(typeof g.power_w === 'number' ? g.power_w : null);
            while (h.util.length > 48) h.util.shift();
            while (h.power.length > 48) h.power.shift();
          }
        }
        S.tele = tele;
        S.teleErr = false;
      }
    } catch (e) {
      S.teleErr = true;
    }
    syncHeroSpeeds();
    renderMonitor();
  }

  function startTelemetry() {
    fetchTelemetry();
    setInterval(fetchTelemetry, 2000);
    // 加载计时：每秒刷新一次已用时
    setInterval(() => {
      const st = S.state;
      const el = document.getElementById('load-elapsed');
      if (!el || !st) return;
      const eng = st.engine;
      if (!eng || !eng.since || !(eng.state === 'starting' || eng.state === 'loading' || eng.state === 'running')) return;
      const sec = Math.max(0, Math.floor(Date.now() / 1000 - eng.since));
      el.textContent = eng.state === 'running' ? `加载 ${fmtDur(sec)}` : `已用时 ${fmtDur(sec)}`;
    }, 1000);
  }

  // ------------------------------------------------------------------ 环境检查

  function checkRows(st) {
    const doc = st.doctor;
    const k = st.kernel;
    const rows = [];
    const chk = (id) => (doc && Array.isArray(doc.checks) ? doc.checks.find((c) => c.id === id) : null);

    if (!k.installed) {
      ['显卡', '驱动 / CUDA', 'cuBLAS', '内存'].forEach((label) => rows.push({ label, value: '安装内核后检测', status: 'pending', dim: true }));
    } else if (!doc) {
      ['显卡', '驱动 / CUDA', 'cuBLAS', '内存'].forEach((label) => rows.push({ label, value: '正在检测硬件环境…', status: 'pending', dim: true }));
    } else {
      const gpu = (doc.gpus || [])[0];
      const gc = chk('gpu');
      rows.push({
        label: '显卡',
        value: gpu ? `${gpu.name} · ${Math.round(gpu.vram_mib / 1024)} GB 显存` : '未检测到受支持的 Blackwell 显卡',
        status: gc && gc.status === 'ok' ? 'ok' : 'fail',
        bad: !(gc && gc.status === 'ok'),
        title: gc ? gc.message : '',
      });
      const dc = chk('driver');
      rows.push({
        label: '驱动 / CUDA',
        value: doc.driver ? `${doc.driver.name} · CUDA ${doc.driver.cuda}` : (dc ? dc.message : '未知'),
        status: dc && dc.status === 'ok' ? 'ok' : 'fail',
        bad: !(dc && dc.status === 'ok'),
        title: dc ? dc.message : '',
      });
      const cc = chk('cublas');
      const cublasOk = doc.cuda && doc.cuda.cublas && doc.cuda.cublas.found;
      rows.push({
        label: 'cuBLAS',
        value: cublasOk ? `CUDA 13 运行库 ${doc.cuda.cublas.version || ''}`.trim() : '未找到 CUDA 13 cuBLAS',
        status: cc && cc.status === 'ok' ? 'ok' : 'fail',
        bad: !(cc && cc.status === 'ok'),
        title: cc ? cc.message : '',
      });
      const rc = chk('ram');
      rows.push({
        label: '内存',
        value: doc.ram ? `${Math.round(doc.ram.total_mib / 1024)} GB · 可用 ${Math.round(doc.ram.available_mib / 1024)} GB` : '—',
        status: rc && rc.status === 'ok' ? 'ok' : 'warn',
        warnv: rc && rc.status !== 'ok',
      });
    }

    // Python 环境
    const pyc = doc ? chk('python') : null;
    const pyOk = !!k.venv_ready && (!pyc || pyc.status === 'ok');
    let pyVal = '未初始化（需要 uv sync）';
    if (pyOk) {
      const m = (pyc && pyc.message ? pyc.message : '').match(/Python\s+([\d.]+)/i);
      pyVal = `就绪 · Python ${m ? m[1] : '3.x'}`;
    } else if (k.venv_ready && pyc) {
      pyVal = '依赖不完整，需要重新同步';
    }
    rows.push({
      label: 'Python 环境',
      value: pyVal,
      status: pyOk ? 'ok' : 'warn',
      warnv: !pyOk,
      action: pyOk ? null : { label: '初始化', action: 'deps-sync' },
      title: pyc ? pyc.message : '',
    });

    // 配置文件
    const cfg = k.config;
    if (!cfg.exists) {
      rows.push({ label: '配置文件', value: '未创建 · basalt_config.json', status: 'warn', warnv: true, action: { label: '新建', action: 'config-init' } });
    } else if (cfg.error) {
      rows.push({ label: '配置文件', value: cfg.error, status: 'fail', bad: true, action: { label: '打开', action: 'config-open' } });
    } else if (!cfg.models.length) {
      rows.push({ label: '配置文件', value: '已创建 · 尚无模型', status: 'warn', warnv: true, action: { label: '重新生成', action: 'config-regenerate' } });
    } else {
      rows.push({ label: '配置文件', value: `已就绪 · ${cfg.models.length} 个模型 · 端口 ${cfg.port}`, status: 'ok' });
    }
    return rows;
  }

  function renderCheck() {
    const st = S.state;
    const root = $('#syscheck');
    if (!st || !root) return;
    const checkSig = JSON.stringify([st.doctor, st.kernel.installed, st.kernel.version, st.kernel.venv_ready, st.kernel.uv]);
    if (!sigChanged(S, 'check', checkSig)) return;
    const rows = checkRows(st);
    const html = rows.map((r) => {
      const valCls = r.bad ? 'bad' : (r.warnv ? 'warnv' : (r.dim ? 'dim' : ''));
      return `
        <div class="check-row">
          <i class="check-dot ${r.status}"></i>
          <span class="check-label">${esc(r.label)}</span>
          <span class="check-value ${valCls}" title="${esc(r.title || '')}">${esc(r.value)}</span>
          ${r.action ? `<button class="btn text" data-action="${r.action.action}">${esc(r.action.label)}</button>` : ''}
        </div>`;
    }).join('');

    const uv = st.kernel.uv;
    root.innerHTML = `
      <div class="card-head">
        <span class="eyebrow"><b>04</b>SYSTEM · 运行环境</span>
        <span class="muted">${st.doctor ? 'basalt doctor' : '检测中…'}</span>
      </div>
      <div class="check-list">${html}</div>
      <div class="check-foot">
        <span class="muted" title="${esc(uv || '未找到 uv')}">uv · ${uv ? esc(basename(uv)) : '未找到'}</span>
        <span>
          <button class="btn text dim" data-action="run-doctor">重新诊断</button>
          <button class="btn text dim" data-action="doctor-detail">查看详情</button>
        </span>
      </div>`;
  }

  async function runDoctor(force = false) {
    if (S.doctorRunning) return;
    S.doctorRunning = true;
    try {
      const r = await api('/api/engine/doctor', {});
      if (S.state && r.doctor) {
        S.state.doctor = r.doctor;
        S.doctorFailed = false;
      }
    } catch (e) {
      S.doctorFailed = true;
      if (force) toast('诊断失败：' + esc(e.message), 'error');
    } finally {
      S.doctorRunning = false;
      if (S.state) renderCheck();
      if (S.modalKind === 'doctor') renderDoctorModal();
    }
  }

  function openDoctorModal() {
    S.modalKind = 'doctor';
    renderDoctorModal();
  }

  function renderDoctorModal() {
    const doc = S.state && S.state.doctor;
    const map = { ok: 'ok', warn: 'warn', fail: 'fail' };
    const rows = (doc && Array.isArray(doc.checks) ? doc.checks : []).map((c) => `
      <div class="doc-row">
        <i class="check-dot ${map[c.status] || 'pending'}"></i>
        <b>${esc(c.id)}</b>
        <span>${esc(c.message)}</span>
      </div>`).join('');
    $('#modal-root').innerHTML = `
      <div class="modal-layer" data-layer="doctor">
        <div class="modal wide" role="dialog" aria-modal="true">
          <div class="modal-head">
            <div class="modal-icon">${icon('activity')}</div>
            <div class="modal-head-text">
              <h3>环境诊断</h3>
              <p>basalt doctor 输出 · 驱动、GPU、cuBLAS、内存、Python 环境、端口与模型</p>
            </div>
            <button class="modal-close" data-action="modal-close" title="关闭">${icon('x')}</button>
          </div>
          <div class="modal-body">
            <div class="doc-list">${rows || '<p class="muted">暂无诊断数据，请点击「重新诊断」。</p>'}</div>
          </div>
          <div class="modal-foot">
            <button class="btn ghost" data-action="run-doctor" ${S.doctorRunning ? 'disabled' : ''}>${icon('refresh')}重新诊断</button>
            <button class="btn primary" data-action="modal-close">关闭</button>
          </div>
        </div>
      </div>`;
    bindLayerDismiss();
  }

  function closeDoctorModal() {
    if (S.modalKind !== 'doctor') return;
    S.modalKind = null;
    $('#modal-root').innerHTML = '';
  }

  // ------------------------------------------------------------------ 更新中心

  function updateRowHTML(kind) {
    const st = S.state;
    const isKernel = kind === 'kernel';
    const u = isKernel ? st.updates.kernel : st.updates.ui;
    const checking = !!S.checking[kind];
    const busy = !!S.busy[kind];
    const title = isKernel ? 'Basalt 内核' : '启动器界面';
    const sub = isKernel ? '推理引擎' : 'AICG3D-Basalt 启动器';
    const curText = isKernel ? (st.kernel.installed ? 'v' + st.kernel.version : '未安装') : 'v' + st.ui.version;
    const repo = isKernel ? st.settings.kernel_repo : st.settings.ui_repo;

    let badge = '尚未检查';
    let badgeCls = '';
    let rowCls = '';
    let nextText = '—';
    let nextDim = true;
    let desc = '';
    let descCls = '';
    let showUpdate = false;

    if (checking) {
      badge = '<span class="spin-dot"></span>检查中';
      badgeCls = 'busy';
    } else if (!u) {
      badge = '尚未检查';
    } else if (u.error) {
      badge = '检查失败';
      badgeCls = 'error';
      rowCls = 'error';
      desc = esc(u.error);
      descCls = 'warn';
      if (u.error_code === 'NO_REPO' || u.error_code === '404' || /不存在|仓库/.test(u.error || '')) {
        desc += ` <span class="link" data-action="open-settings">去设置填写仓库 →</span>`;
      } else if (/Token|频率/.test(u.error || '')) {
        desc += ` <span class="link" data-action="open-settings">填写 Token →</span>`;
      }
    } else if (u.has_update) {
      badge = (isKernel && !st.kernel.installed) ? '可安装' : '有可用更新';
      badgeCls = 'update';
      rowCls = 'available';
      nextText = 'v' + u.latest;
      nextDim = false;
      showUpdate = true;
      if (u.kind === 'branch') {
        desc = `检测到 <b>${esc(repo)}</b> 的 ${esc(u.branch || 'main')} 分支有新提交 · 将下载源码包替换 ui/ 与 app/`;
      } else if (isKernel) {
        desc = `更新包 ${fmtSize(u.asset && u.asset.size)} · 发布于 ${fmtDate(u.published_at)} · ${u.asset && u.asset.sha256 ? '校验 SHA-256' : '官方未提供校验值'}`;
      } else {
        desc = `更新包 ${fmtSize(u.size)} · 发布于 ${fmtDate(u.published_at)} · 整体替换界面与后端代码`;
      }
    } else {
      badge = '已是最新';
      badgeCls = 'ok';
      nextText = 'v' + (u.latest || (isKernel ? st.kernel.version : st.ui.version));
      nextDim = false;
      desc = `已是最新版本 · 上次检查 ${fmtClock(u.checked_at)}`;
    }

    if (isKernel && !st.kernel.installed && !u && !checking) {
      desc = `尚未安装 Basalt 内核 · 来自 ${esc(repo)} 的开源发布，一键下载安装`;
      showUpdate = true;
    }
    if (!desc) {
      desc = isKernel
        ? `来自 GitHub 上游发布 · 更新时自动保留 models/、配置与 .venv`
        : `来自 ${esc(repo || '未配置')} · 更新时保留 data/ 与 kernel/`;
    }

    const disCheck = (checking || busy) ? ' disabled' : '';
    const disUpd = busy ? ' disabled' : '';
    const buttons = [];
    if (showUpdate) {
      const label = isKernel ? (st.kernel.installed ? '立即更新内核' : '立即安装内核') : '立即更新界面';
      buttons.push(`<button class="btn primary sm" data-action="update-${kind}"${disUpd}>${icon('download')}${label}</button>`);
    }
    buttons.push(`<button class="btn ghost sm" data-action="check-${kind}"${disCheck}>${icon('refresh')}检查更新</button>`);

    const extra = [];
    if (u && u.html_url && !u.error) {
      extra.push(`<button class="btn text dim" data-action="open-url" data-url="${esc(u.html_url)}">${u.kind === 'branch' ? '查看提交' : '发布说明'} →</button>`);
    }
    if (isKernel && st.kernel.backup) {
      extra.push(`<button class="btn text danger-text" data-action="rollback-kernel"${busy || checking ? ' disabled' : ''}>回滚到 ${st.kernel.backup.version ? 'v' + esc(st.kernel.backup.version) : '上一版本'}</button>`);
    }

    return `
      <div class="ub-row ${rowCls}">
        <div class="ub-icon">${icon(isKernel ? 'chip' : 'layout')}</div>
        <div class="ub-main">
          <div class="ub-title">
            <h3>${title}</h3>
            <span class="badge ${badgeCls}">${badge}</span>
            <span class="ub-repo" title="${esc(sub)} · ${esc(repo || '未配置仓库')}">${esc(sub)} · ${esc(repo || '未配置仓库')}</span>
          </div>
          <div class="ub-desc ${descCls}">${desc}</div>
          <div class="ub-side">
            <div class="ub-vers">
              <div class="ver-box"><span>当前</span><b>${esc(curText)}</b></div>
              ${icon('arrow', 'ver-arrow')}
              <div class="ver-box next${nextDim ? ' dim' : ''}"><span>最新</span><b>${esc(nextText)}</b></div>
            </div>
            <div class="ub-actions">${buttons.join('')}${extra.length ? `<span class="ub-links">${extra.join('')}</span>` : ''}</div>
          </div>
        </div>
      </div>`;
  }

  function renderUpdates() {
    const st = S.state;
    const root = $('#updates');
    if (!st || !root) return;
    const updSig = JSON.stringify([
      st.updates, S.checking.kernel, S.checking.ui, S.busy.kernel, S.busy.ui,
      st.kernel.installed, st.kernel.version, st.kernel.backup,
      st.ui.version, st.settings.kernel_repo, st.settings.ui_repo,
    ]);
    if (!sigChanged(S, 'updates', updSig)) return;
    const times = [st.updates.kernel && st.updates.kernel.checked_at, st.updates.ui && st.updates.ui.checked_at].filter(Boolean);
    const latest = times.length ? Math.max(...times) : 0;
    const busy = S.checking.kernel || S.checking.ui;
    root.innerHTML = `
      <div class="card-head">
        <span class="eyebrow"><b>03</b>UPDATES · 更新中心</span>
        <div class="head-right">
          <span class="muted">${latest ? '上次检查 ' + fmtClock(latest) : '尚未检查更新'}</span>
          <button class="btn ghost sm" data-action="check-all" ${busy ? 'disabled' : ''}>${icon('refresh')}全部检查</button>
        </div>
      </div>
      <div class="update-box">
        ${updateRowHTML('kernel')}
        ${updateRowHTML('ui')}
      </div>`;
  }

  async function checkKernel(silent = false) {
    if (S.checking.kernel) return;
    S.checking.kernel = true;
    renderUpdates();
    try {
      const r = await api('/api/kernel/check-update', {});
      const res = r.result || {};
      if (S.state) S.state.updates.kernel = res;
      if (!silent) {
        if (res.error) toast('内核检查失败：' + esc(res.error), 'error', { duration: 6000 });
        else if (res.has_update) toast(`发现新内核版本 <b>v${esc(res.latest)}</b>，可立即更新`, 'info', { duration: 5200 });
        else toast('Basalt 内核已是最新版本', 'success');
      }
    } catch (e) {
      if (!silent) toast('内核检查失败：' + esc(e.message), 'error');
    } finally {
      S.checking.kernel = false;
      renderUpdates();
    }
  }

  async function checkUi(silent = false) {
    if (S.checking.ui) return;
    S.checking.ui = true;
    renderUpdates();
    try {
      const r = await api('/api/ui/check-update', {});
      const res = r.result || {};
      if (S.state) S.state.updates.ui = res;
      if (!silent) {
        if (res.error) toast('界面检查失败：' + esc(res.error), 'error', { duration: 6000 });
        else if (res.has_update) toast(`发现新界面版本 <b>v${esc(res.latest)}</b>，可立即更新`, 'info', { duration: 5200 });
        else toast('启动器界面已是最新版本', 'success');
      }
    } catch (e) {
      if (!silent) toast('界面检查失败：' + esc(e.message), 'error');
    } finally {
      S.checking.ui = false;
      renderUpdates();
    }
  }

  // ------------------------------------------------------------------ 模型选择

  function currentModelName() {
    const sel = document.getElementById('model-select');
    if (sel && sel.value) return sel.value;
    return (S.state && S.state.models && S.state.models.selected) || '';
  }

  function currentContextValue() {
    const sel = document.getElementById('ctx-select');
    const raw = sel ? sel.value : '';
    const n = raw ? Number(raw) : NaN;
    if (isFinite(n) && n > 0) return n;
    const ms = S.state && S.state.models;
    const cur = ms && ms.selected_context ? Number(ms.selected_context) : NaN;
    return isFinite(cur) && cur > 0 ? cur : null;
  }

  function onContextSelect(name, maxContext) {
    if (!name || !S.state) return;
    const ctx = Number(maxContext);
    if (!isFinite(ctx) || ctx <= 0) return;
    // 先乐观更新本地状态，避免重绘时下拉框回弹
    const ms = S.state.models;
    if (ms) {
      ms.selected_context = ctx;
      (ms.models || []).forEach((m) => { if (m.name === name) { m.context = ctx; m.context_source = 'user'; } });
    }
    clearTimeout(S.ctxTimer);
    S.ctxTimer = setTimeout(async () => {
      try {
        const r = await api('/api/model/context', { name, max_context: ctx });
        if (S.state && r.models) {
          S.state.models = r.models;
          S.modelsSig = modelsSignature(r.models);
          renderHero();
        }
      } catch (e) {
        toast('设置上下文长度失败：' + esc(e.message), 'error');
        refreshState().catch(() => {});
      }
    }, 120);
  }

  function currentGpuConfig() {
    const gpus = detectedGpus();
    if (!gpus.length) return null;
    const name = currentModelName();
    const ms = S.state && S.state.models;
    const model = ms && (ms.models || []).find((m) => m.name === name);
    const sel = gpuSelection(model, gpus);
    return { gpus: sel.gpus, mode: sel.mode, share: sel.share };
  }

  function onGpuSelect(name, gpus, mode, share) {
    if (!name || !S.state) return;
    const ms = S.state.models;
    const model = ms && (ms.models || []).find((m) => m.name === name);
    if (model) {
      model.gpu = gpus;
      model.gpu_all = false;
      model.gpu_mode = mode;
      model.gpu_share = share;
    }
    clearTimeout(S.gpuTimer);
    S.gpuTimer = setTimeout(async () => {
      try {
        const r = await api('/api/model/gpu', { name, gpu: gpus, gpu_mode: mode, gpu_share: share });
        if (S.state && r.models) {
          S.state.models = r.models;
          S.modelsSig = modelsSignature(r.models);
          renderHero();
        }
      } catch (e) {
        toast('设置显卡协同失败：' + esc(e.message), 'error');
        refreshState().catch(() => {});
      }
    }, 140);
  }

  function toggleGpu(rawIndex) {
    const idx = Number(rawIndex);
    if (!Number.isFinite(idx) || !S.state) return;
    const name = currentModelName();
    const cur = currentGpuConfig();
    if (!cur) return;
    const next = new Set(cur.gpus);
    if (next.has(idx)) next.delete(idx); else next.add(idx);
    if (!next.size) {
      toast('至少保留一张显卡', 'warn');
      return;
    }
    const list = Array.from(next).sort((a, b) => a - b);
    let mode = cur.mode || (list.length > 1 ? 'peer' : '');
    if (list.length <= 1) mode = '';
    else {
      if (!GPU_MODE_INFO[mode]) mode = 'peer';
      if (mode === 'tensor' && list.length !== 2) mode = 'peer';
    }
    let share = cur.share;
    if (list.length <= 1 || mode === 'pool') share = '';
    else if (share) {
      const parts = share.split(/[,，]/).map((x) => x.trim()).filter(Boolean);
      if (parts.length !== list.length) share = '';
    }
    onGpuSelect(name, list, mode, share);
    renderHero();
  }

  function onGpuModeChange(value) {
    const name = currentModelName();
    const cur = currentGpuConfig();
    if (!name || !cur) return;
    let mode = String(value || '');
    if (cur.gpus.length <= 1) mode = '';
    else {
      if (!GPU_MODE_INFO[mode]) mode = 'peer';
      if (mode === 'tensor' && cur.gpus.length !== 2) {
        toast('张量并行仅支持 2 张显卡', 'warn');
        mode = 'peer';
      }
    }
    const share = mode === 'pool' ? '' : cur.share;
    onGpuSelect(name, cur.gpus, mode, share);
    renderHero();
  }

  function onGpuShareChange(value) {
    const name = currentModelName();
    const cur = currentGpuConfig();
    if (!name || !cur || cur.gpus.length <= 1 || cur.mode === 'pool') return;
    const raw = String(value || '').trim();
    if (raw) {
      const parts = raw.replace(/，/g, ',').split(',').map((x) => x.trim()).filter(Boolean);
      if (parts.length !== cur.gpus.length) {
        toast(`占比需要填写 ${cur.gpus.length} 个正数（用逗号分隔，例如 3,1）`, 'warn');
        renderHero();
        return;
      }
    }
    onGpuSelect(name, cur.gpus, cur.mode || 'peer', raw);
  }

  function currentPerfConfig() {
    const name = currentModelName();
    const ms = S.state && S.state.models;
    const model = ms && (ms.models || []).find((m) => m.name === name);
    return model ? perfConfigOf(model) : null;
  }

  async function onPerfProfile(profile) {
    if (!PERF_PROFILE_INFO[profile] || profile === 'custom') return false;
    const name = currentModelName();
    if (!name) return false;
    try {
      const r = await api('/api/model/perf', { name, profile });
      if (S.state && r.models) {
        S.state.models = r.models;
        S.modelsSig = modelsSignature(r.models);
        renderHero();
      }
      const model = r.models && (r.models.models || []).find((m) => m.name === name);
      const p = perfConfigOf(model);
      const ctx = model && model.context ? ` · 上下文 ${fmtCtx(model.context)}` : '';
      toast(`已应用 <b>${PERF_PROFILE_INFO[profile].label}</b> 加速 · KV ${esc(String(p.kv === 'auto' ? '自动' : p.kv).toUpperCase())}${ctx}`, 'success', { duration: 3600 });
      return true;
    } catch (e) {
      toast('设置加速模式失败：' + esc(e.message), 'error', { duration: 5200 });
      refreshState().catch(() => {});
      return false;
    }
  }

  function perfOptionsHTML(options, labels, current, fallbackLabel) {
    const list = (options && options.length) ? options : ['auto'];
    return list.map((v) => {
      const label = labels[v] || fallbackLabel || v;
      return `<option value="${esc(v)}"${String(v) === String(current) ? ' selected' : ''}>${esc(label)}</option>`;
    }).join('');
  }

  function renderPerfModal() {
    const name = currentModelName();
    const ms = S.state && S.state.models;
    const model = ms && (ms.models || []).find((m) => m.name === name);
    if (!model) return;
    const p = perfConfigOf(model);
    const caps = perfCapsOf(model);
    const eng = S.state && S.state.engine ? S.state.engine : {};
    const running = eng.state === 'running' && !eng.external;
    const kvDisabled = caps.kv.length <= 1 ? ' disabled' : '';
    const pleDisabled = caps.ple_io.length ? '' : ' disabled';
    const drafterDisabled = caps.drafter.length > 1 ? '' : ' disabled';
    const maxRunDisabled = caps.max_running.length > 1 ? '' : ' disabled';
    const pleLabels = Object.assign({}, PERF_PLE_LABELS);
    if (!caps.ple_io.length) pleLabels.auto = '不适用（该模型无 n-gram 表）';
    const drafterLabels = Object.assign({}, PERF_DRAFTER_LABELS);
    if (caps.drafter.length <= 1) drafterLabels.auto = '自动（当前模型无多草稿可选）';
    const cacheLabels = {};
    caps.conv_cache.forEach((n) => { cacheLabels[n] = n ? `${perfCapsText(n)}（${n} MiB）` : '关闭'; });
    const maxRunLabels = {};
    caps.max_running.forEach((n) => { maxRunLabels[n] = n === 1 ? '1 路（单对话推荐）' : `${n} 路并发`; });
    const hintKV = caps.family === 'generic'
      ? '当前模型家族未开放手动 KV 选项，保持内核默认更安全。'
      : (caps.family === 'qwen4' ? 'INT8 约为 FP16 一半显存，Qwen4 推荐；NVFP4 更省显存。' : 'INT8 约省一半显存；NVFP4 最省显存。');
    const hintPle = caps.ple_io.length
      ? 'RAM：n-gram 表常驻内存，预填充读取更快（Qwen4 约 11 GB 内存）；直读：省内存。'
      : '仅 Qwen4 / DeepSeek / Hy4 等带 n-gram 表的模型支持此项。';
    const hintDrafter = caps.drafter.length > 1
      ? '自动由内核按 GPU 模式选择；DMTP 仅单卡或协同（peer），分层 / 张量会自动改用 DFlash2。'
      : '推测解码保持内核自动策略即可；关闭可节省显存用于排障。';
    $('#modal-root').innerHTML = `
      <div class="modal-layer" data-layer="perf">
        <div class="modal wide perf-modal" role="dialog" aria-modal="true" aria-label="性能加速高级调优">
          <div class="modal-head">
            <div class="modal-icon">${icon('sliders')}</div>
            <div class="modal-head-text">
              <h3>性能加速 · 高级调优</h3>
              <p>${esc(model.label)} · ${esc(caps.label)}${running ? ' · 保存后点击「重启」生效' : ' · 保存后下次启动生效'}</p>
            </div>
            <button class="modal-close" data-action="modal-close" title="关闭">${icon('x')}</button>
          </div>
          <div class="modal-body">
            <div class="perf-form">
              <div class="perf-field">
                <label for="perf-kv">KV Cache 精度</label>
                <div class="select-wrap"><select id="perf-kv"${kvDisabled}>${perfOptionsHTML(caps.kv, PERF_KV_LABELS, p.kv)}</select><span class="select-chev">${icon('chev')}</span></div>
                <p class="perf-hint">${esc(hintKV)}</p>
              </div>
              <div class="perf-field">
                <label for="perf-ple">预填充读取</label>
                <div class="select-wrap"><select id="perf-ple"${pleDisabled}>${perfOptionsHTML(caps.ple_io, pleLabels, p.ple_io)}</select><span class="select-chev">${icon('chev')}</span></div>
                <p class="perf-hint">${esc(hintPle)}</p>
              </div>
              <div class="perf-field">
                <label for="perf-spec">推测解码</label>
                <div class="select-wrap"><select id="perf-spec">${perfOptionsHTML(['auto', 'off'], PERF_SPEC_LABELS, p.spec)}</select><span class="select-chev">${icon('chev')}</span></div>
                <p class="perf-hint">保持自动即可获得 MTP / DFlash2 解码加速；关闭会降低速度，仅用于排障。</p>
              </div>
              <div class="perf-field">
                <label for="perf-drafter">推测解码器</label>
                <div class="select-wrap"><select id="perf-drafter"${drafterDisabled}>${perfOptionsHTML(caps.drafter, drafterLabels, p.drafter)}</select><span class="select-chev">${icon('chev')}</span></div>
                <p class="perf-hint">${esc(hintDrafter)}</p>
              </div>
              <div class="perf-field">
                <label for="perf-max-running">并发槽位</label>
                <div class="select-wrap"><select id="perf-max-running"${maxRunDisabled}>${perfOptionsHTML(caps.max_running, maxRunLabels, p.max_running)}</select><span class="select-chev">${icon('chev')}</span></div>
                <p class="perf-hint">多智能体 / 多请求同时调用时提高吞吐；单对话建议 1 路，更多槽位会占用额外显存。</p>
              </div>
              <div class="perf-field">
                <label for="perf-cache">会话缓存</label>
                <div class="select-wrap"><select id="perf-cache">${perfOptionsHTML(caps.conv_cache, cacheLabels, p.conv_cache_mib)}</select><span class="select-chev">${icon('chev')}</span></div>
                <p class="perf-hint">把多轮会话暂存在内存，继续对话可减少重复预填充；占用对应主机内存。</p>
              </div>
            </div>
            <div class="perf-note">${icon('info')}<span>这些是 Basalt 内核的真实运行参数，不会修改模型文件；保存后写入 <code>basalt_config.json</code>。不确定时保持「自动」即可，或点击「恢复智能推荐」。</span></div>
          </div>
          <div class="modal-foot">
            <button class="btn ghost left" data-action="perf-reset-smart">${icon('spark')}恢复智能推荐</button>
            <button class="btn ghost" data-action="modal-close">取消</button>
            <button class="btn primary" data-action="perf-apply">${icon('check')}应用设置</button>
          </div>
        </div>
      </div>`;
    bindLayerDismiss();
  }

  function openPerfModal() {
    const name = currentModelName();
    const ms = S.state && S.state.models;
    const model = ms && (ms.models || []).find((m) => m.name === name);
    if (!model) { toast('请先选择模型', 'warn'); return; }
    S.modalKind = 'perf';
    renderPerfModal();
  }

  function closePerfModal() {
    if (S.modalKind !== 'perf') return;
    S.modalKind = null;
    $('#modal-root').innerHTML = '';
  }

  async function applyPerfModal() {
    const name = currentModelName();
    if (!name) return;
    const val = (id) => { const el = document.getElementById(id); return el ? el.value : ''; };
    const payload = {
      name, profile: 'custom',
      kv: val('perf-kv'), ple_io: val('perf-ple'), spec: val('perf-spec'), drafter: val('perf-drafter'),
      max_running: Number(val('perf-max-running')) || 1,
      conv_cache_mib: Number(val('perf-cache')) || 0,
    };
    try {
      const r = await api('/api/model/perf', payload);
      if (S.state && r.models) {
        S.state.models = r.models;
        S.modelsSig = modelsSignature(r.models);
      }
      S.modalKind = null;
      $('#modal-root').innerHTML = '';
      renderHero();
      const eng = S.state && S.state.engine ? S.state.engine : {};
      const suffix = eng.state === 'running' && !eng.external ? '，点击「重启」后生效' : '，下次启动生效';
      toast('已保存高级调优' + suffix, 'success', { duration: 3600 });
    } catch (e) {
      toast('保存高级调优失败：' + esc(e.message), 'error', { duration: 5200 });
    }
  }

  async function resetPerfSmartFromModal() {
    const ok = await onPerfProfile('smart');
    if (ok) closePerfModal();
  }

  function onModelSelect(name) {
    if (!name || !S.state) return;
    if (S.state.models) {
      S.state.models.selected = name;
      (S.state.models.models || []).forEach((m) => { m.selected = m.name === name; });
    }
    clearTimeout(S.modelTimer);
    S.modelTimer = setTimeout(async () => {
      try {
        const r = await api('/api/model/select', { name });
        if (S.state && r.models) {
          S.state.models = r.models;
          S.modelsSig = modelsSignature(r.models);
          renderHero();
        }
      } catch (e) {
        toast('切换模型失败：' + esc(e.message), 'error');
        refreshState().catch(() => {});
      }
    }, 120);
  }

  async function chooseModelsDir() {
    const cur = (S.state && S.state.models && S.state.models.dir)
      || (S.state && S.state.settings && S.state.settings.models_dir_resolved) || '';
    if (!(window.pywebview && window.pywebview.api && typeof window.pywebview.api.choose_folder === 'function')) {
      openDrawer();
      const inp = document.querySelector('#settings-form input[name="models_dir"]');
      if (inp) { inp.focus(); inp.select(); }
      toast('请在“模型目录”中输入文件夹路径并保存设置', 'info', { duration: 4200 });
      return;
    }
    let picked = '';
    try {
      picked = await window.pywebview.api.choose_folder(cur);
    } catch (e) {
      toast('打开文件夹选择框失败：' + esc(e.message), 'error', { duration: 5200 });
      return;
    }
    picked = String(picked || '').trim();
    if (!picked) return;
    try {
      const r = await api('/api/settings', { models_dir: picked });
      if (S.state && r.settings) S.state.settings = r.settings;
      const inp = document.querySelector('#settings-form input[name="models_dir"]');
      if (inp) inp.value = r.settings && r.settings.models_dir ? r.settings.models_dir : picked;
      const ms = await refreshModels(true);
      const n = (ms && ms.models || []).length;
      if (n) toast(`已切换模型目录，扫描到 <b>${n}</b> 个模型`, 'success', { duration: 4200 });
      else toast(`已切换模型目录，但 ${esc(picked)} 中没有 .basalt 模型`, 'warn', { duration: 5400 });
      refreshState().catch(() => {});
      renderHero();
    } catch (e) {
      toast('切换模型目录失败：' + esc(e.message), 'error', { duration: 5200 });
    }
  }

  async function refreshModels(silent) {
    try {
      const r = await api('/api/models');
      const ms = r.models || {};
      const changed = modelsSignature(ms) !== S.modelsSig;
      if (S.state && (changed || !S.state.models)) {
        S.state.models = ms;
        S.modelsSig = modelsSignature(ms);
        renderHero();
        if (!silent) refreshState().catch(() => {});  // 手动刷新时同步刷新配置状态（模型文件是否仍存在）
      }
      if (!silent) {
        const n = (ms.models || []).length;
        if (n) toast(`已扫描到 <b>${n}</b> 个模型`, 'success');
        else toast(`未在 ${esc(ms.dir || 'models')} 中发现 .basalt 模型`, 'warn', { duration: 5200 });
      }
      return ms;
    } catch (e) {
      if (!silent) toast('扫描模型目录失败：' + esc(e.message), 'error');
    }
  }

  function startModelPoll() {
    setInterval(() => {
      if (document.hidden || S.drawerOpen) return;
      if (S.job && S.job.state === 'running') return;
      refreshModels(true);
    }, 4000);
  }

  // ------------------------------------------------------------------ 引擎操作

  async function startEngine() {
    if (S.busy.engine) return;
    const model = currentModelName();
    const maxContext = currentContextValue();
    const gpuCfg = currentGpuConfig();
    const perfCfg = currentPerfConfig();
    setBusy('engine', true);
    renderHero();
    try {
      const payload = {};
      if (model) payload.model = model;
      if (maxContext) payload.max_context = maxContext;
      if (gpuCfg && gpuCfg.gpus.length) {
        payload.gpu = gpuCfg.gpus;
        if (gpuCfg.gpus.length > 1) {
          payload.gpu_mode = gpuCfg.mode || 'peer';
          if (gpuCfg.mode !== 'pool' && gpuCfg.share) payload.gpu_share = gpuCfg.share;
        }
      }
      if (perfCfg) {
        payload.perf = {
          profile: perfCfg.profile, kv: perfCfg.kv, ple_io: perfCfg.ple_io, spec: perfCfg.spec,
          drafter: perfCfg.drafter, max_running: perfCfg.max_running, conv_cache_mib: perfCfg.conv_cache_mib,
        };
      }
      const r = await api('/api/engine/start', payload);
      if (S.state && r.engine) S.state.engine = r.engine;
      toast(model ? `正在启动引擎：<b>${esc(basename(model))}</b>${maxContext ? ` · 上下文 ${fmtCtx(maxContext)}` : ''}` : '启动指令已发送，正在拉起引擎…', 'info', { duration: 2600 });
    } catch (e) {
      if (e.code === 'CONFIG_MISSING') { openMissingConfigModal(); return; }
      if (e.code === 'VENV_MISSING') { openMissingVenvModal(); return; }
      if (e.code === 'MODEL_NOT_FOUND' || e.code === 'BAD_MODEL') {
        toast(esc(e.message), 'error', { duration: 6500 });
        refreshModels(true);
        return;
      }
      if (['BAD_CONTEXT', 'BAD_GPU', 'BAD_GPU_MODE', 'BAD_GPU_SHARE', 'BAD_PERF', 'BAD_PERF_KV',
        'BAD_PERF_PLE', 'BAD_PERF_SPEC', 'BAD_PERF_DRAFTER', 'BAD_PERF_MAX_RUNNING', 'BAD_PERF_CACHE'].includes(e.code)) {
        toast(esc(e.message), 'error', { duration: 6500 });
        refreshModels(true);
        return;
      }
      toast(esc(e.message), 'error', { duration: 6500 });
      return;
    } finally {
      setBusy('engine', false);
      renderHero();
      fetchTelemetry();
    }
  }

  async function stopEngine() {
    if (S.busy.engine) return;
    setBusy('engine', true);
    renderHero();
    try {
      const r = await api('/api/engine/stop', {});
      if (S.state && r.engine) S.state.engine = r.engine;
      toast('引擎已停止', 'success');
    } catch (e) {
      toast(esc(e.message), 'error');
    } finally {
      setBusy('engine', false);
      renderHero();
    }
  }

  async function restartEngine() {
    if (S.busy.engine) return;
    const model = currentModelName();
    const maxContext = currentContextValue();
    const gpuCfg = currentGpuConfig();
    const perfCfg = currentPerfConfig();
    setBusy('engine', true);
    renderHero();
    toast(model ? `正在重启引擎：<b>${esc(basename(model))}</b>${maxContext ? ` · 上下文 ${fmtCtx(maxContext)}` : ''}` : '正在重启引擎…', 'info', { duration: 2600 });
    try {
      const payload = {};
      if (model) payload.model = model;
      if (maxContext) payload.max_context = maxContext;
      if (gpuCfg && gpuCfg.gpus.length) {
        payload.gpu = gpuCfg.gpus;
        if (gpuCfg.gpus.length > 1) {
          payload.gpu_mode = gpuCfg.mode || 'peer';
          if (gpuCfg.mode !== 'pool' && gpuCfg.share) payload.gpu_share = gpuCfg.share;
        }
      }
      if (perfCfg) {
        payload.perf = {
          profile: perfCfg.profile, kv: perfCfg.kv, ple_io: perfCfg.ple_io, spec: perfCfg.spec,
          drafter: perfCfg.drafter, max_running: perfCfg.max_running, conv_cache_mib: perfCfg.conv_cache_mib,
        };
      }
      const r = await api('/api/engine/restart', payload);
      if (S.state && r.engine) S.state.engine = r.engine;
    } catch (e) {
      toast('重启失败：' + esc(e.message), 'error', { duration: 6000 });
    } finally {
      setBusy('engine', false);
      renderHero();
      fetchTelemetry();
    }
  }

  async function openBrowser() {
    try {
      const r = await api('/api/engine/open-browser', {});
      toast(`已在浏览器打开 Basalt 网页控制台：<code>${esc(r.url || '')}</code>`, 'success', { duration: 4500 });
    } catch (e) { toast('无法打开浏览器：' + esc(e.message), 'error', { duration: 5000 }); }
  }

  // ------------------------------------------------------------------ API 接入条 / 复制 / 打开浏览器

  async function copyApiUrl() {
    const st = S.state;
    const url = st && st.api && st.api.url;
    if (!url) return;
    const ok = await copyText(url);
    toast(ok ? `已复制 API 地址：<code>${esc(url)}</code>` : '复制失败，请手动选择地址复制', ok ? 'success' : 'error');
  }

  async function copyApiKey() {
    const st = S.state;
    const key = st && st.api && st.api.key;
    if (!key) { toast('API Key 暂不可用', 'warn'); return; }
    const ok = await copyText(key);
    toast(ok ? `已复制 API Key：<code>${esc(key)}</code>` : '复制失败，请手动选择 API Key 复制', ok ? 'success' : 'error');
  }

  async function copyModelId() {
    const st = S.state;
    const id = st && st.api && st.api.model;
    if (!id) { toast('尚未确定模型 ID：请先选择模型或启动引擎', 'warn'); return; }
    const ok = await copyText(id);
    toast(ok ? `已复制模型 ID：<code>${esc(id)}</code>` : '复制失败，请手动选择模型 ID 复制', ok ? 'success' : 'error');
  }

  function apiBarHTML() {
    const st = S.state;
    if (!st) return '';
    const api = st.api || {};
    const port = api.port || 8080;
    const url = api.url || `http://127.0.0.1:${port}/v1`;
    const apiKey = api.key || '12345678';
    const modelId = api.model || '';
    const ctx = api.context ? fmtCtx(api.context) : '';
    const serving = !!api.serving;
    const ready = !!api.ready;
    const engState = api.state || 'stopped';
    const stateCls = ready ? 'ok' : serving ? 'warn' : (engState === 'error' ? 'danger' : 'idle');
    const stateText = ready ? '服务就绪' : serving ? (engState === 'loading' ? '加载模型中' : '启动中') : (engState === 'error' ? '引擎异常' : '引擎未启动');
    const browserDis = serving ? '' : ' disabled';
    const browserTitle = serving ? '在浏览器中打开 Basalt 网页控制台（对话界面）' : '启动引擎后可用';
    return `
      <div class="api-head">
        <div class="api-lead">
          <span class="api-ico">${icon('bolt')}</span>
          <span class="api-lead-text">
            <b>API 接入</b>
            <i>OpenAI 兼容接口</i>
          </span>
        </div>
        <span class="api-state ${stateCls}" title="${esc(api.source === 'config-derived' || api.source === 'selected' ? '模型 ID 将在启动引擎时写入配置并固定' : '')}"><i class="dot"></i>${esc(stateText)}</span>
        <button class="btn primary sm api-open" data-action="open-browser" title="${esc(browserTitle)}"${browserDis}>${icon('globe')}打开浏览器</button>
      </div>
      <div class="api-url" title="点击右侧按钮复制，或手动选择文本">
        <code id="api-url-text">${esc(url)}</code>
        <button class="btn ghost sm" data-action="copy-api-url">${icon('copy')}复制地址</button>
      </div>
      <div class="api-key" title="API Key：填入客户端的密钥字段即可，点击右侧按钮复制">
        <span class="api-model-label">API Key</span>
        <code id="api-key-text">${esc(apiKey)}</code>
        <button class="icon-btn sm" data-action="copy-api-key" title="复制 API Key">${icon('copy')}</button>
      </div>
      <div class="api-model${modelId ? '' : ' is-empty'}" title="模型 ID：${esc(modelId || '尚未选择模型')}">
        <span class="api-model-label">模型 ID</span>
        <code id="api-model-text" title="${esc(modelId || '尚未选择模型')}">${esc(modelId || '尚未选择模型')}</code>
        <button class="icon-btn sm" data-action="copy-model-id" title="复制模型 ID"${modelId ? '' : ' disabled'}>${icon('copy')}</button>
        ${ctx ? `<span class="api-ctx" title="当前上下文长度（tokens）">${icon('layers')}${esc(ctx)}</span>` : ''}
      </div>`;
  }

  function renderApiBar() {
    const root = $('#api-bar');
    const st = S.state;
    if (!root || !st) return;
    const api = st.api || {};
    if (!sigChanged(S, 'api', JSON.stringify(api))) return;
    root.innerHTML = apiBarHTML();
  }

  // ------------------------------------------------------------------ Agent 一键配对

  const AGENT_DEFS = [
    { key: 'deepseek-harness', name: 'DeepSeek Harness', ico: 'terminal', where: '~/.dsh/profiles/*/cordis.patch.yml' },
    { key: 'workbuddy', name: 'WorkBuddy', ico: 'layers', where: '~/.workbuddy/models.json' },
  ];

  function agentsSigOf() {
    const st = S.state || {};
    return JSON.stringify([st.agents || {}, (st.api && [st.api.url, st.api.model, st.api.context]) || null]);
  }

  function toggleAgentMenu(force) {
    const next = force === undefined ? !S.agentsOpen : !!force;
    S.agentsOpen = next;
    const menu = $('#agent-menu');
    const btn = $('#nav-agent');
    if (menu) menu.hidden = !next;
    if (btn) { btn.classList.toggle('on', next); btn.setAttribute('aria-expanded', next ? 'true' : 'false'); }
    if (next) { S.agentsSig = agentsSigOf(); renderAgentMenu(); }
  }

  function closeAgentMenu() { if (S.agentsOpen) toggleAgentMenu(false); }

  function renderAgentMenu() {
    const menu = $('#agent-menu');
    if (!menu) return;
    const st = S.state || {};
    const ag = st.agents || {};
    const apiInfo = st.api || {};
    const url = apiInfo.url || '';
    const rows = AGENT_DEFS.map((d) => {
      const a = ag[d.key] || {};
      const installed = !!a.installed;
      const paired = installed && !!a.paired;
      const stCls = !installed ? 'muted' : paired ? 'ok' : 'warn';
      const stTxt = !installed ? '未检测到' : paired ? '已配对' : '未配对';
      let detail;
      if (!installed) detail = `未在本机找到 <code>${esc(d.where)}</code>`;
      else if (a.url) detail = `当前指向 <code>${esc(a.url)}</code>${a.model ? ` · <code>${esc(a.model)}</code>` : ''}`;
      else detail = `配置位置 <code>${esc(d.where)}</code>`;
      const can = installed && !!apiInfo.model;
      const btnTitle = !installed ? '未检测到该 Agent 的配置目录' : (!apiInfo.model ? '请先选择模型或启动引擎以确定模型 ID' : `把当前地址与模型 ID 写入 ${d.name}（自动备份原配置）`);
      return `<div class="agent-item${paired ? ' is-paired' : ''}">
        <div class="agent-ico">${icon(d.ico)}</div>
        <div class="agent-body">
          <div class="agent-line1"><b>${esc(d.name)}</b><span class="agent-state ${stCls}"><i></i>${stTxt}</span></div>
          <div class="agent-detail">${detail}</div>
        </div>
        <button class="btn ${paired ? 'ghost' : 'primary'} sm" data-action="agent-pair" data-agent="${d.key}"${can ? '' : ' disabled'} title="${esc(btnTitle)}">${pairBtnLabel(paired)}</button>
      </div>`;
    }).join('');
    menu.innerHTML = `
      <div class="agent-menu-head">
        <span class="am-title">AGENT 自动配对</span>
        <span class="am-api" title="${esc(url)}">${esc(url || '—')}</span>
      </div>
      ${rows}
      <div class="agent-menu-foot">${icon('info')}<span>点一下即把当前 API 地址、模型 ID${apiInfo.context ? ' 与上下文长度' : ''}，以及 API Key <code>123456</code> 写入对应 Agent（先自动备份原配置，不改动其它设置）。配对后重启该客户端生效。</span></div>`;
  }

  function pairBtnLabel(paired) { return paired ? '重新配对' : '一键配对'; }

  async function pairAgent(agent, btn) {
    const def = AGENT_DEFS.find((d) => d.key === agent);
    if (!def) return;
    if (btn) { btn.classList.add('is-loading'); btn.disabled = true; }
    try {
      const r = await api('/api/agents/pair', { agent });
      if (S.state) {
        if (r.agents) S.state.agents = r.agents;
        if (r.api) S.state.api = r.api;
      }
      S.agentsSig = agentsSigOf();
      renderHeader();
      renderApiBar();
      if (S.agentsOpen) renderAgentMenu();
      const res = r.result || {};
      const apiInfo = r.api || {};
      const profiles = (res.targets || []).map((t) => t.profile).filter(Boolean);
      const where = agent === 'workbuddy' ? 'WorkBuddy 自定义模型' : `DeepSeek Harness${profiles.length ? '（' + profiles.join(' / ') + '）' : ''}`;
      const extra = [];
      if (res.provider) extra.push('provider ' + res.provider);
      if (res.backup || (res.targets || []).some((t) => t.backup)) extra.push('已备份原配置');
      toast(`${esc(def.name)} 配对成功：已写入 <b>${esc(apiInfo.url || '')}</b> · 模型 <code>${esc(apiInfo.model || '')}</code> · API Key <code>${esc(res.apiKey || '123456')}</code><br><span class="t-sub">写入 ${esc(where)}${extra.length ? ' · ' + esc(extra.join(' · ')) : ''}；请重启 ${esc(def.name)} 后生效</span>`, 'success', { duration: 8500 });
    } catch (e) {
      toast(`${esc(def.name)} 配对失败：${esc(e.message)}`, 'error', { duration: 7000 });
      if (S.agentsOpen) renderAgentMenu();
    }
  }

  // ------------------------------------------------------------------ 模型库（官方 / 社区）

  const LIB_TABS = [
    { key: 'official', label: '官方 Basalt 模型' },
    { key: 'community', label: '社区非官方模型' },
  ];

  function libEntries() {
    const d = S.lib.data;
    if (!d) return [];
    const list = (S.lib.tab === 'community' ? d.community : d.official) || [];
    const q = S.lib.query.trim().toLowerCase();
    if (!q) return list;
    const terms = q.split(/\s+/);
    return list.filter((e) => {
      const hay = `${e.title || ''} ${e.repo || ''} ${e.stem || ''} ${e.quant || ''} ${(e.tags || []).join(' ')} ${e.author || ''}`.toLowerCase();
      return terms.every((t) => hay.includes(t));
    });
  }

  function activeJobInfo() {
    const aj = S.state && S.state.active_job;
    const busy = !!(aj && (aj.state === 'running' || aj.state === 'pending'));
    return { job: busy ? aj : null, busy };
  }

  function libRowHtml(e, jobBusy, base) {
    const loc = e.local || { state: 'none', have: 0, total: 0 };
    const st = loc.state || 'none';
    let badge = '';
    if (st === 'installed') badge = `<span class="lib-badge ok">${icon('check')}已安装</span>`;
    else if (st === 'outdated') badge = `<span class="lib-badge warn">${icon('alert')}有更新</span>`;
    else if (st === 'partial') badge = `<span class="lib-badge warn">${icon('download')}已下载 ${loc.have}/${loc.total}</span>`;
    let action;
    if (st === 'installed') {
      action = `<button class="btn ghost sm" disabled title="已完整安装到模型目录">${icon('check')}已安装</button>`;
    } else {
      const label = st === 'outdated' ? '更新' : st === 'partial' ? '继续下载' : '下载';
      action = `<button class="btn primary sm" data-action="lib-download" data-id="${esc(e.id)}"${jobBusy ? ' disabled title="有任务正在进行，请等待完成"' : ''}>${icon('download')}${label}</button>`;
    }
    const files = e.files || [];
    const fileHint = files.length > 1 ? `${files.length} 个分卷文件` : basename((files[0] && files[0].path) || (e.stem + '.basalt'));
    const pageUrl = `${base}/${e.repo}`;
    const meta = [];
    if (e.license) meta.push(`<span class="lib-tag" title="许可证">${icon('tag')}${esc(e.license)}</span>`);
    if (e.downloads) meta.push(`<span class="lib-tag" title="下载量">${icon('download')}${esc(libFmtNum(e.downloads))}</span>`);
    meta.push(`<span class="lib-tag" title="更新时间">${icon('refresh')}${esc(fmtDate(e.updated))}</span>`);
    return `<div class="lib-row ${e.official ? 'official' : 'community'}">
      <div class="lib-icon">${icon(e.official ? 'hex' : 'cube')}</div>
      <div class="lib-main">
        <div class="lib-title">
          <span class="lib-name" title="${esc(e.title)}">${esc(e.title)}</span>
          <span class="lib-badge ${e.official ? 'official' : 'community'}">${e.official ? '官方' : '社区'}</span>${badge}
        </div>
        <div class="lib-specs">${esc(e.specs || '')}<span class="lib-sep">·</span><span class="lib-repo-inline" title="${esc(e.repo)}">${esc(e.repo)}</span></div>
        <div class="lib-subline"><span class="lib-file" title="${esc(fileHint)}">${esc(fileHint)}</span>${meta.join('')}</div>
      </div>
      <div class="lib-side">
        <div class="lib-size-wrap">
          <div class="lib-size">${fmtSize(e.size)}</div>
          <div class="lib-rank">${e.official ? 'Basalt 官方' : ('社区热度 #' + (e.rank || '—'))}</div>
        </div>
        <div class="lib-actions">
          <button class="btn ghost sm" data-action="lib-open-page" data-url="${esc(pageUrl)}" title="在浏览器打开模型页面">${icon('external')}页面</button>
          ${action}
        </div>
      </div>
    </div>`;
  }

  function libListHtml(data, jobBusy) {
    const entries = libEntries();
    if (!entries.length) {
      const q = S.lib.query.trim();
      return `<div class="lib-empty">${icon(q ? 'search' : 'cube')}<b>${q ? '没有匹配的模型' : '暂无模型'}</b>
        <span>${q ? '换个关键词试试，或清空搜索框查看全部模型' : '可以点击刷新重新获取模型目录'}</span>
        ${q ? '<button class="btn ghost sm" data-action="lib-clear-search">清空搜索</button>' : ''}</div>`;
    }
    return entries.map((e) => libRowHtml(e, jobBusy, data.base || 'https://huggingface.co')).join('');
  }

  function libSkeletonHtml() {
    let rows = '';
    for (let i = 0; i < 6; i += 1) {
      rows += `<div class="lib-skel"><i class="sk-ico"></i><div class="sk-lines"><i class="sk-l1"></i><i class="sk-l2"></i></div><i class="sk-btn"></i></div>`;
    }
    return `<div class="lib-loading-note">${icon('refresh', 'spin')}<div><b>正在获取模型目录…</b><span>首次打开会从 Hugging Face（或国内镜像）拉取官方与社区仓库信息，约 10–20 秒；之后 10 分钟内直接使用缓存。</span></div></div>${rows}`;
  }

  function libBodyHtml() {
    const lib = S.lib;
    const data = lib.data;
    if (!data) {
      if (lib.loading) return libSkeletonHtml();
      if (lib.error) {
        return `<div class="lib-empty err">${icon('alert')}<b>模型目录加载失败</b><span>${esc(lib.error)}</span>
          <button class="btn primary sm" data-action="lib-refresh">${icon('refresh')}重试</button></div>`;
      }
      return '';
    }
    const { job, busy } = activeJobInfo();
    const banners = [];
    if (lib.loading) banners.push(`<div class="lib-banner info">${icon('refresh', 'spin')}<div class="lb-text"><b>正在刷新模型目录…</b></div></div>`);
    else if (data.error) banners.push(`<div class="lib-banner warn">${icon('alert')}<div class="lb-text"><b>联网刷新失败，当前展示的是缓存目录</b><span>${esc(data.error)}</span></div></div>`);
    if (busy && job.kind === 'model_download') {
      const pct = typeof job.percent === 'number' ? Math.round(job.percent) : 0;
      banners.push(`<div class="lib-banner job">${icon('download')}<div class="lb-text"><b>正在下载：${esc(job.title || '')}</b><span>${esc(job.message || job.step || '')}</span></div><span class="lb-pct">${pct}%</span><button class="btn ghost sm" data-action="job-open-active">查看进度</button></div>`);
    } else if (busy) {
      banners.push(`<div class="lib-banner warn">${icon('info')}<div class="lb-text"><b>当前有其它任务正在进行：${esc(job.title || '')}</b><span>任务完成前无法开始新的下载</span></div></div>`);
    }
    return `${banners.join('')}<div class="lib-list" id="lib-list">${libListHtml(data, busy)}</div>`;
  }

  function renderLibraryModal() {
    if (S.modalKind !== 'library' && !S.lib.open) return;
    const lib = S.lib;
    const data = lib.data;
    const counts = (data && data.counts) || {};
    const tabs = LIB_TABS.map((t) => {
      const n = data ? (counts[t.key] != null ? counts[t.key] : ((data[t.key] || []).length)) : null;
      return `<button class="lib-tab${lib.tab === t.key ? ' active' : ''}" data-action="lib-tab" data-tab="${t.key}" role="tab" aria-selected="${lib.tab === t.key}">${esc(t.label)}<b>${n == null ? '…' : n}</b></button>`;
    }).join('');
    const mirror = data ? (data.mirror ? 'hf-mirror.com 镜像' : 'huggingface.co') : 'Hugging Face';
    const installed = counts.installed || 0;
    const updates = counts.updates || 0;
    const st = S.state || {};
    const modelDir = (st.settings && st.settings.models_dir_resolved) || (st.models && st.models.dir) || 'models';
    const sub = data ? `官方与社区 Basalt 模型 · 已安装 ${installed} 个${updates ? ` · ${updates} 个可更新` : ''}` : '官方与社区 Basalt 模型 · 一键下载到模型目录';
    $('#modal-root').innerHTML = `
      <div class="modal-layer" data-layer="library">
        <div class="modal xl library-modal" role="dialog" aria-modal="true" aria-label="模型库">
          <div class="lib-head">
            <div class="modal-icon"><svg><use href="#i-library"/></svg></div>
            <div class="modal-head-text">
              <h3>模型库</h3>
              <p>${esc(sub)}</p>
            </div>
            <button class="modal-close" data-action="modal-close" title="关闭">${icon('x')}</button>
          </div>
          <div class="lib-tabs">
            <div class="lib-tab-group" role="tablist">${tabs}</div>
            <div class="lib-tools">
              <span class="lib-source" title="模型目录与权重下载源（可在设置中切换）">${icon('globe')}${esc(mirror)}</span>
              <div class="lib-search">${icon('search')}<input id="lib-search" type="text" placeholder="搜索模型 / 仓库 / 量化" value="${esc(lib.query)}" spellcheck="false" autocomplete="off"></div>
              <button class="icon-btn" data-action="lib-refresh" title="刷新目录（重新联网获取）"${lib.loading ? ' disabled' : ''}>${icon('refresh', lib.loading ? 'spin' : '')}</button>
              <button class="icon-btn" data-action="lib-open-models" title="打开模型目录">${icon('folder')}</button>
            </div>
          </div>
          <div class="lib-body" id="lib-body">${libBodyHtml()}</div>
          <div class="lib-foot">
            <span>${icon('info')}模型直接下载到 <code>${esc(modelDir)}</code>，支持整包（分卷）下载与取消；下载完成后在首页「启动配置」中选择并启动引擎即可。</span>
            <span class="lib-foot-note">目录来源：Hugging Face</span>
          </div>
        </div>
      </div>`;
    bindLayerDismiss();
  }

  function renderLibList() {
    const box = $('#lib-list');
    const data = S.lib.data;
    if (!box || !data) return;
    box.innerHTML = libListHtml(data, activeJobInfo().busy);
  }

  async function loadLibrary(refresh) {
    const token = ++S.lib.token;
    S.lib.loading = true;
    S.lib.error = '';
    if (S.modalKind === 'library') renderLibraryModal();
    try {
      const r = await api('/api/models/library' + (refresh ? '?refresh=1' : ''));
      if (token !== S.lib.token) return;
      S.lib.data = r.library || null;
      S.lib.loadedAt = Date.now();
      if (refresh && S.lib.data) {
        if (S.lib.data.error) toast('模型库刷新失败，已展示缓存目录：' + esc(S.lib.data.error), 'warn', { duration: 6000 });
        else toast('模型目录已刷新', 'success');
      }
    } catch (e) {
      if (token !== S.lib.token) return;
      if (S.lib.data) toast('刷新模型库失败：' + esc(e.message), 'error', { duration: 6000 });
      else S.lib.error = e.message || '加载失败';
    } finally {
      if (token === S.lib.token) {
        S.lib.loading = false;
        if (S.modalKind === 'library') renderLibraryModal();
      }
    }
  }

  async function openLibraryModal() {
    closeAgentMenu();
    if (S.modalKind === 'library') return;
    S.modalKind = 'library';
    S.lib.open = true;
    S.lib.reopen = false;
    renderLibraryModal();
    if (!S.lib.loading) await loadLibrary(false);
  }

  function closeLibraryModal() {
    if (S.modalKind !== 'library') return;
    S.modalKind = null;
    S.lib.open = false;
    S.lib.reopen = false;
    $('#modal-root').innerHTML = '';
  }

  function libSetTab(tab) {
    if (!LIB_TABS.some((t) => t.key === tab) || S.lib.tab === tab) return;
    S.lib.tab = tab;
    if (S.modalKind === 'library') renderLibraryModal();
  }

  async function libRefresh() {
    if (S.lib.loading) return;
    await loadLibrary(true);
  }

  async function startModelDownload(entryId, btn) {
    if (!entryId) return;
    if (btn) { btn.classList.add('is-loading'); btn.disabled = true; }
    try {
      const r = await api('/api/models/download', { entry: entryId });
      S.lib.reopen = true;
      openJobModal(r.job);
    } catch (e) {
      toast('无法开始下载：' + esc(e.message), 'error', { duration: 6000 });
      if (btn) { btn.classList.remove('is-loading'); btn.disabled = false; }
    }
  }

  async function openActiveJob() {
    const { job } = activeJobInfo();
    if (!job) return;
    try {
      const r = await api('/api/job?id=' + encodeURIComponent(job.id));
      if (r.job) {
        S.lib.reopen = true;
        openJobModal(r.job);
      }
    } catch (e) { toast(esc(e.message), 'error'); }
  }

  // ------------------------------------------------------------------ 配置

  async function initConfig(overwrite) {
    try {
      const r = await api('/api/config/init', { overwrite: !!overwrite });
      const res = r.result || {};
      if (res.created) {
        if ((res.models || 0) > 0) toast(`已生成配置，模型：<b>${esc(basename(res.model || ''))}</b>`, 'success');
        else toast('已生成配置模板，但模型目录中没有 .basalt 模型文件。把模型放入 models/ 后，在选择框中点选并启动引擎即可', 'warn', { duration: 7000 });
      } else {
        toast('配置文件已存在', 'info');
      }
    } catch (e) {
      toast('创建配置失败：' + esc(e.message), 'error');
    }
  }

  async function openConfig() {
    try { await api('/api/config/open', {}); }
    catch (e) { toast(esc(e.message), 'error'); }
  }

  function openMissingConfigModal() {
    openConfirm({
      title: '尚未创建配置文件',
      sub: 'basalt_config.json',
      iconName: 'info',
      html: `<p>启动引擎需要一个配置文件 <code>basalt_config.json</code>，用来声明要加载的模型（<code>.basalt</code> 文件）与端口。</p>
        <p>正常情况下无需手动新建：在首页的模型选择框中点选一个模型后点击「启动引擎」，启动器会自动写入配置。也可以现在生成一份模板。</p>
        <ul class="modal-bullets">
          <li>模型文件放在 <b>models/</b> 目录（可在设置中修改），启动器会自动扫描</li>
          <li>生成后可随时点击「编辑配置」调整端口、KV 精度、上下文长度等</li>
        </ul>`,
      confirmText: '新建配置',
      confirmIcon: 'check',
      onConfirm: async () => { await initConfig(false); },
    });
  }

  function openMissingVenvModal() {
    openConfirm({
      title: '初始化 Python 运行环境',
      sub: '.venv 尚未建立',
      iconName: 'terminal',
      iconTone: 'warn',
      html: `<p>Basalt 的 <code>serve/</code> 服务端运行在独立的 Python 虚拟环境（<code>.venv</code>）中，当前还没有初始化。</p>
        <p>启动器会调用 <code>uv sync</code>，按照 <code>uv.lock</code> 锁定的版本安装依赖。首次执行需要联网，视网速约 <b>10 秒 ~ 1 分钟</b>；以后更新内核时如果依赖有变化也会自动同步。</p>`,
      confirmText: '立即初始化（uv sync）',
      confirmIcon: 'download',
      onConfirm: async () => { await startDepsSync(); },
    });
  }

  async function startDepsSync() {
    try {
      const r = await api('/api/deps/sync', {});
      openJobModal(r.job);
    } catch (e) {
      toast(esc(e.message), 'error');
    }
  }

  // ------------------------------------------------------------------ 更新流程

  async function stopEngineForJob() {
    const eng = S.state.engine;
    if (eng.running && !eng.external) {
      setBusy('engine', true);
      renderHero();
      try {
        const r = await api('/api/engine/stop', {});
        if (S.state && r.engine) S.state.engine = r.engine;
      } finally {
        setBusy('engine', false);
        renderHero();
      }
      return true;
    }
    if (eng.external) {
      toast('检测到外部进程启动的引擎正占用端口，请先手动停止它', 'error', { duration: 6000 });
      return false;
    }
    return true;
  }

  function startKernelUpdateFlow() {
    const st = S.state;
    if (!st) return;
    const u = st.updates.kernel;
    const k = st.kernel;
    if (!u || u.error) {
      if (u && u.error) { toast('无法更新：' + esc(u.error), 'error', { duration: 6000 }); return; }
      checkKernel(false).then(() => {
        const nu = S.state && S.state.updates.kernel;
        if (nu && !nu.error && (nu.has_update || !S.state.kernel.installed)) startKernelUpdateFlow();
      });
      return;
    }
    if (!u.has_update && k.installed) {
      toast('内核已是最新版本，无需更新', 'info');
      return;
    }
    const fromV = k.installed ? 'v' + k.version : '未安装';
    const shaLine = u.asset && u.asset.sha256 ? '，并校验 <b>SHA-256</b>' : '（官方 Release 未提供校验值）';
    const html = `
      <div class="ver-flow">
        <div class="ver-box"><span>当前</span><b>${esc(fromV)}</b></div>
        ${icon('arrow', 'ver-arrow')}
        <div class="ver-box next"><span>更新至</span><b>v${esc(u.latest)}</b></div>
      </div>
      <ul class="modal-bullets">
        <li>从 GitHub 上游下载 <b>${esc(u.asset ? u.asset.name : '')}</b>（${fmtSize(u.asset && u.asset.size)}）${u.asset && u.asset.sha256 ? shaLine : ''}</li>
        <li>替换 <code>bin/</code>、<code>serve/</code>、<code>data/</code>、<code>docs/</code> 等内核文件${st.engine.running ? '，<b>当前引擎会先停止</b>' : ''}</li>
        <li>自动保留 <b>models/</b>、<b>.venv/</b>、<code>basalt_config.json</code> 等用户数据，无损迁移</li>
        <li>旧版本自动备份到 <code>data/backups/</code>，更新后可一键回滚</li>
        <li>若依赖清单有变化，自动执行 <code>uv sync</code> 同步 Python 依赖</li>
      </ul>
      <p class="muted">更新包下载完成后会校验完整性，校验失败不会替换任何文件。</p>`;
    openConfirm({
      title: k.installed ? '更新 Basalt 内核' : '安装 Basalt 内核',
      sub: `${st.settings.kernel_repo} · 上游开源发布`,
      iconName: 'chip',
      html,
      confirmText: k.installed ? '开始更新' : '开始安装',
      confirmIcon: 'download',
      onConfirm: async () => {
        const ready = await stopEngineForJob();
        if (!ready) return;
        try {
          const r = await api('/api/kernel/update', {});
          openJobModal(r.job);
        } catch (e) {
          toast('无法开始更新：' + esc(e.message), 'error', { duration: 6000 });
        }
      },
    });
  }

  function startUiUpdateFlow() {
    const st = S.state;
    if (!st) return;
    const u = st.updates.ui;
    if (!u || u.error) {
      if (u && u.error) {
        toast('无法更新界面：' + esc(u.error), 'error', { duration: 6000 });
        if (u.error_code === 'NO_REPO' || /仓库|不存在/.test(u.error || '')) openDrawer();
      } else {
        checkUi(false).then(() => {
          const nu = S.state && S.state.updates.ui;
          if (nu && !nu.error && nu.has_update) startUiUpdateFlow();
        });
      }
      return;
    }
    if (!u.has_update) {
      toast('启动器界面已是最新版本', 'info');
      return;
    }
    const fromV = 'v' + st.ui.version;
    const kindLine = u.kind === 'branch'
      ? `<li>从 <b>${esc(u.repo)}</b> 下载 ${esc(u.branch || 'main')} 分支源码包（提交 <code>${esc((u.commit_sha || '').slice(0, 7))}</code>）</li>`
      : `<li>下载 <b>${esc(u.name)}</b>（${fmtSize(u.size)}），发布于 ${fmtDate(u.published_at)}</li>`;
    const html = `
      <div class="ver-flow">
        <div class="ver-box"><span>当前</span><b>${esc(fromV)}</b></div>
        ${icon('arrow', 'ver-arrow')}
        <div class="ver-box next"><span>更新至</span><b>v${esc(u.latest)}</b></div>
      </div>
      <ul class="modal-bullets">
        ${kindLine}
        <li>替换启动器程序文件 <code>ui/</code>、<code>app/</code>、<code>launcher.py</code> 等</li>
        <li><b>保留</b> <code>data/</code>（设置、日志、备份）与 <code>kernel/</code>（引擎、模型、配置）</li>
        <li>只更新界面文件时自动刷新页面；若后端代码有变化，会提示重启启动器使其生效</li>
        <li>界面更新不影响正在运行的引擎</li>
      </ul>`;
    openConfirm({
      title: '更新启动器界面',
      sub: `${u.repo} · 启动器自更新`,
      iconName: 'layout',
      html,
      confirmText: '开始更新',
      confirmIcon: 'download',
      onConfirm: async () => {
        S.suppressVersionReload = true;
        try {
          const r = await api('/api/ui/update', {});
          openJobModal(r.job);
        } catch (e) {
          S.suppressVersionReload = false;
          toast('无法开始更新：' + esc(e.message), 'error', { duration: 6000 });
        }
      },
    });
  }

  function rollbackKernelFlow() {
    const st = S.state;
    if (!st || !st.kernel.backup) return;
    const bk = st.kernel.backup;
    const html = `
      <div class="ver-flow">
        <div class="ver-box"><span>当前</span><b>v${esc(st.kernel.version)}</b></div>
        ${icon('arrow', 'ver-arrow')}
        <div class="ver-box next"><span>回滚至</span><b>${bk.version ? 'v' + esc(bk.version) : '上一版本'}</b></div>
      </div>
      <ul class="modal-bullets">
        <li>将内核恢复到更新前的备份 <code>data/backups/${esc(bk.name)}</code></li>
        <li>当前版本的内核文件会被移除，再更新一次即可重新获得</li>
        <li><b>models/</b>、<b>.venv/</b>、配置文件等用户数据保持不变</li>
        ${st.engine.running ? '<li>回滚前会先停止正在运行的引擎</li>' : ''}
      </ul>`;
    openConfirm({
      title: '回滚内核',
      sub: '恢复到更新前的版本',
      iconName: 'restart',
      iconTone: 'warn',
      html,
      confirmText: '确认回滚',
      confirmIcon: 'restart',
      onConfirm: async () => {
        try {
          setBusy('kernel', true);
          renderUpdates();
          if (S.state.engine.running && !S.state.engine.external) await api('/api/engine/stop', {});
          const r = await api('/api/kernel/rollback', {});
          toast(`已回滚到 <b>v${esc(r.result ? r.result.version : '')}</b>`, 'success');
        } catch (e) {
          toast('回滚失败：' + esc(e.message), 'error', { duration: 6500 });
        } finally {
          setBusy('kernel', false);
          renderUpdates();
        }
      },
    });
  }

  // ------------------------------------------------------------------ 模态框：确认

  function openConfirm(opts) {
    S.modalKind = 'confirm';
    S.confirm = { onConfirm: opts.onConfirm || null };
    $('#modal-root').innerHTML = `
      <div class="modal-layer" data-layer="confirm">
        <div class="modal" role="dialog" aria-modal="true">
          <div class="modal-head">
            <div class="modal-icon ${opts.iconTone || ''}">${icon(opts.iconName || 'info')}</div>
            <div class="modal-head-text">
              <h3>${esc(opts.title || '')}</h3>
              ${opts.sub ? `<p>${esc(opts.sub)}</p>` : ''}
            </div>
            <button class="modal-close" data-action="confirm-cancel" title="关闭">${icon('x')}</button>
          </div>
          <div class="modal-body">${opts.html || ''}</div>
          <div class="modal-foot">
            <button class="btn ghost" data-action="confirm-cancel">${esc(opts.cancelText || '取消')}</button>
            <button class="btn primary" data-action="confirm-ok" id="btn-confirm-ok">${opts.confirmIcon ? icon(opts.confirmIcon) : ''}${esc(opts.confirmText || '确认')}</button>
          </div>
        </div>
      </div>`;
    bindLayerDismiss();
  }

  function closeConfirm() {
    if (S.modalKind !== 'confirm') return;
    S.modalKind = null;
    S.confirm = null;
    $('#modal-root').innerHTML = '';
  }

  async function onConfirmOk() {
    const c = S.confirm;
    if (!c) return;
    const btn = $('#btn-confirm-ok');
    if (btn) btn.classList.add('is-loading');
    S.confirm = null;
    try {
      if (c.onConfirm) await c.onConfirm();
    } catch (e) {
      toast(esc(e.message), 'error');
    } finally {
      if (btn) btn.classList.remove('is-loading');
    }
  }

  // ------------------------------------------------------------------ 模态框：任务进度

  const JOB_META = {
    kernel_update: { icon: 'chip', heading: '更新 Basalt 内核', running: '正在更新内核', tone: '' },
    ui_update: { icon: 'layout', heading: '更新启动器界面', running: '正在更新界面', tone: '' },
    deps_sync: { icon: 'terminal', heading: '初始化 Python 环境', running: '正在同步 Python 依赖', tone: 'warn' },
    model_download: { icon: 'cube', heading: '下载模型', running: '正在下载模型权重', tone: '' },
  };

  function openJobModal(job) {
    S.modalKind = 'job';
    S.lib.open = false;
    S.job = job;
    S.jobPrevState = job.state;
    S.jobLogCount = 0;
    renderJobModal();
  }

  function closeJobModal() {
    if (S.modalKind !== 'job') return;
    if (S.job && (S.job.state === 'running' || S.job.state === 'pending')) return;
    const kind = S.job && S.job.kind;
    S.modalKind = null;
    S.job = null;
    S.jobPrevState = null;
    S.jobUi = null;
    $('#modal-root').innerHTML = '';
    if (S.lib.reopen && kind === 'model_download') {
      S.lib.reopen = false;
      openLibraryModal();
    }
  }

  async function cancelJob() {
    if (!S.job) return;
    try { await api('/api/job/cancel', { id: S.job.id }); }
    catch (e) { toast(esc(e.message), 'error'); }
  }

  function renderJobModal() {
    const j = S.job;
    if (!j) return;
    const meta = JOB_META[j.kind] || { icon: 'download', heading: j.title, running: '处理中', tone: '' };
    const finished = j.state === 'success' || j.state === 'error' || j.state === 'cancelled';
    const success = j.state === 'success';
    const failed = j.state === 'error';
    const cancelled = j.state === 'cancelled';
    const indeterminate = (j.percent === null || j.percent === undefined) && !finished;
    const pct = finished && success ? 100 : (typeof j.percent === 'number' ? Math.round(j.percent) : 0);

    let iconTone = meta.tone || '';
    if (success) iconTone = 'ok';
    if (failed) iconTone = 'danger';
    if (cancelled) iconTone = 'warn';
    const iconName = success ? 'check' : failed ? 'alert' : cancelled ? 'x' : meta.icon;

    let heading = meta.heading;
    if (success) heading = heading + '完成';
    if (failed) heading = heading + '失败';
    if (cancelled) heading = heading + '已取消';

    const stepLine = !finished
      ? `${esc(meta.running)}${j.step ? `：<b>${esc(j.step)}</b>` : '…'}`
      : success ? '全部步骤已完成' : failed ? '任务未完成' : '任务已取消';

    const barCls = success ? 'done' : failed ? 'err' : '';
    const logsText = (j.logs || []).slice(-120).map((l) => l.line).join('\n');

    let resultHtml = '';
    let footHtml = '';
    if (success) {
      if (j.kind === 'kernel_update') {
        const r = j.result || {};
        resultHtml = `<div class="job-result ok">
          <b>内核已更新至 v${esc(r.version || '')}</b>${r.synced ? '，Python 依赖已自动同步' : ''}。
          ${r.backup ? `旧版本已备份（<code>data/backups/${esc(r.backup)}</code>），可随时回滚。` : ''}
          ${r.preserved && r.preserved.length ? `已保留：${r.preserved.map(esc).join('、')}。` : ''}
          现在可以启动引擎了。</div>`;
        footHtml = `<button class="btn primary" data-action="job-close">完成</button>`;
      } else if (j.kind === 'ui_update') {
        const r = j.result || {};
        if (r.restart_required) {
          resultHtml = `<div class="job-result warn">
            <b>界面已更新至 v${esc(r.version || '')}</b>，后端代码也有变化。请重启启动器使全部新功能生效（正在运行的引擎会被接管，不会中断）。</div>`;
          footHtml = `<button class="btn ghost" data-action="job-close">稍后重启</button>
            <button class="btn primary" data-action="app-restart">${icon('restart')}立即重启启动器</button>`;
        } else {
          resultHtml = `<div class="job-result ok"><b>界面已更新至 v${esc(r.version || '')}</b>，正在刷新界面…</div>`;
          footHtml = `<button class="btn primary" data-action="job-close">完成</button>`;
        }
      } else if (j.kind === 'model_download') {
        const r = j.result || {};
        const names = (r.files || []).filter((f) => !f.skipped).length;
        resultHtml = `<div class="job-result ok"><b>${esc(r.title || '模型')}</b> 已就绪${names ? `（本次下载 ${names} 个文件）` : '（文件已存在，无需重复下载）'}，保存在 <code>${esc(r.dir || 'models')}</code>。返回首页在「启动配置」中选择该模型，启动引擎即可使用。</div>`;
        footHtml = `<button class="btn primary" data-action="job-close">完成</button>`;
      } else {
        resultHtml = `<div class="job-result ok">Python 依赖同步完成，环境已就绪。</div>`;
        footHtml = `<button class="btn primary" data-action="job-close">完成</button>`;
      }
    } else if (failed) {
      resultHtml = `<div class="job-result err"><b>${esc(j.error || '任务失败')}</b>${j.error_code ? `<br><span class="muted">错误代码：${esc(j.error_code)}</span>` : ''}</div>`;
      footHtml = `<button class="btn primary" data-action="job-close">关闭</button>`;
    } else if (cancelled) {
      resultHtml = `<div class="job-result warn">任务已取消，未对现有文件做出更改。</div>`;
      footHtml = `<button class="btn primary" data-action="job-close">关闭</button>`;
    } else {
      footHtml = j.cancelable ? `<button class="btn ghost" data-action="job-cancel">取消任务</button>` : '';
    }

    // 关键：任务进度事件约每 0.12 秒到达一次。弹窗骨架只为该任务创建一次，
    // 后续只在原 DOM 上更新百分比/进度条/日志，绝不重建遮罩层，避免整屏闪烁。
    let layer = $('#modal-root .modal-layer[data-layer="job"]');
    if (!layer || layer.dataset.jobId !== String(j.id) || layer.dataset.jobKind !== String(j.kind)) {
      $('#modal-root').innerHTML = `
        <div class="modal-layer" data-layer="job" data-job-id="${esc(j.id)}" data-job-kind="${esc(j.kind)}">
          <div class="modal wide" role="dialog" aria-modal="true">
            <div class="modal-head">
              <div class="modal-icon" id="job-icon"></div>
              <div class="modal-head-text">
                <h3 id="job-heading"></h3>
                <p id="job-title"></p>
              </div>
              <button class="modal-close" id="job-close-x" data-action="job-close" title="关闭" hidden>${icon('x')}</button>
            </div>
            <div class="modal-body">
              <div class="job-top">
                <div class="job-percent" id="job-percent"></div>
                <div class="job-step" id="job-step"></div>
              </div>
              <div class="progress" id="job-bar"><i id="job-bar-fill"></i></div>
              <div class="job-msg" id="job-msg"></div>
              <div class="job-log" id="job-log"></div>
              <div id="job-result"></div>
            </div>
            <div class="modal-foot" id="job-foot"></div>
          </div>
        </div>`;
      S.jobUi = { iconKey: '', heading: null, title: null, finished: null, pct: null, step: null, bar: null, msg: null, logs: null, result: null, foot: null };
      bindLayerDismiss();
    }
    const ui = S.jobUi || (S.jobUi = { iconKey: '', heading: null, title: null, finished: null, pct: null, step: null, bar: null, msg: null, logs: null, result: null, foot: null });
    const setText = (id, key, val) => {
      if (ui[key] === val) return;
      ui[key] = val;
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };

    const iconKey = iconName + '|' + iconTone;
    if (ui.iconKey !== iconKey) {
      ui.iconKey = iconKey;
      const ic = document.getElementById('job-icon');
      if (ic) { ic.className = 'modal-icon ' + iconTone; ic.innerHTML = icon(iconName); }
    }
    setText('job-heading', 'heading', heading);
    setText('job-title', 'title', j.title || '');
    if (ui.finished !== finished) {
      ui.finished = finished;
      const closeX = document.getElementById('job-close-x');
      if (closeX) closeX.hidden = !finished;
    }
    const pctHtml = indeterminate ? '···' : `<b>${pct}</b><span>%</span>`;
    if (ui.pct !== pctHtml) {
      ui.pct = pctHtml;
      const el = document.getElementById('job-percent');
      if (el) el.innerHTML = pctHtml;
    }
    if (ui.step !== stepLine) {
      ui.step = stepLine;
      const el = document.getElementById('job-step');
      if (el) el.innerHTML = stepLine;
    }
    const barKey = `${barCls}|${indeterminate ? 'ind' : 'det'}|${pct}`;
    if (ui.bar !== barKey) {
      ui.bar = barKey;
      const bar = document.getElementById('job-bar');
      if (bar) {
        const cls = `progress ${barCls}${indeterminate ? ' indeterminate' : ''}`;
        if (bar.className !== cls) bar.className = cls;
        const fill = document.getElementById('job-bar-fill');
        if (fill) fill.style.width = pct + '%';
      }
    }
    setText('job-msg', 'msg', j.message || '');
    if (ui.logs !== logsText) {
      const lg = document.getElementById('job-log');
      if (lg) {
        const stick = ui.logs === null || (lg.scrollTop + lg.clientHeight >= lg.scrollHeight - 28);
        lg.textContent = logsText;
        if (stick) lg.scrollTop = lg.scrollHeight;
      }
      ui.logs = logsText;
    }
    if (ui.result !== resultHtml) {
      ui.result = resultHtml;
      const el = document.getElementById('job-result');
      if (el) el.innerHTML = resultHtml;
    }
    if (ui.foot !== footHtml) {
      ui.foot = footHtml;
      const el = document.getElementById('job-foot');
      if (el) el.innerHTML = footHtml;
    }
  }

  function handleJob(job) {
    if (!job) return;
    if (S.job && job.id === S.job.id) {
      const prev = S.jobPrevState;
      S.job = job;
      S.jobPrevState = job.state;
      if (S.modalKind === 'job') renderJobModal();
      if (prev !== job.state) {
        if (job.state === 'success') onJobSuccess(job);
        else if (job.state === 'error') {
          if (job.kind === 'ui_update') S.suppressVersionReload = false;
          toast('任务失败：' + esc(job.error || ''), 'error', { duration: 6500 });
        } else if (job.state === 'cancelled') {
          if (job.kind === 'ui_update') S.suppressVersionReload = false;
          toast('任务已取消', 'info');
        }
      }
    }
  }

  function onJobSuccess(job) {
    if (job.kind === 'kernel_update') {
      const r = job.result || {};
      toast(`Basalt 内核已更新至 <b>v${esc(r.version || '')}</b>${r.synced ? '，依赖已同步' : ''}`, 'success', { duration: 6500 });
    } else if (job.kind === 'deps_sync') {
      toast('Python 运行环境已就绪', 'success');
      runDoctor(true);
    } else if (job.kind === 'model_download') {
      const r = job.result || {};
      toast(`模型下载完成：<b>${esc(r.title || '')}</b>，可在「启动配置」中选择并启动`, 'success', { duration: 6500 });
    } else if (job.kind === 'ui_update') {
      const r = job.result || {};
      if (!r.restart_required) {
        toast('界面已更新，正在刷新…', 'success');
        setTimeout(() => location.reload(), 1300);
      } else {
        toast(`界面已更新至 <b>v${esc(r.version || '')}</b>，重启启动器后生效`, 'success', { duration: 6500 });
      }
    }
  }

  // ------------------------------------------------------------------ 重启启动器

  function showRestartOverlay(title, sub) {
    let el = $('#restart-overlay');
    if (!el) {
      el = document.createElement('div');
      el.id = 'restart-overlay';
      el.innerHTML = `
        <div class="restart-box">
          <svg class="restart-hex" viewBox="0 0 48 48"><use href="#i-logo"/></svg>
          <h3 id="restart-title"></h3>
          <p id="restart-sub"></p>
        </div>`;
      document.body.appendChild(el);
    }
    $('#restart-title').textContent = title;
    $('#restart-sub').textContent = sub || '';
  }

  async function restartApp() {
    S.suppressVersionReload = true;
    S.modalKind = null;
    S.job = null;
    $('#modal-root').innerHTML = '';
    showRestartOverlay('正在重启启动器…', '正在重新加载最新版本，请稍候');
    const oldPid = S.state && S.state.app ? S.state.app.pid : null;
    try { await api('/api/app/restart', {}); } catch (e) { /* 服务会先关闭，属正常 */ }
    let tries = 0;
    const timer = setInterval(async () => {
      tries += 1;
      try {
        const res = await fetch('/api/ping', { cache: 'no-store' });
        if (res.ok) {
          const d = await res.json();
          if (d && d.pid && d.pid !== oldPid) {
            clearInterval(timer);
            location.reload();
            return;
          }
        }
      } catch (e) { /* 还没起来 */ }
      if (tries > 90) {
        clearInterval(timer);
        showRestartOverlay('重启超时', '请关闭本窗口后重新打开 AICG3D-Basalt');
      }
    }, 500);
  }

  // ------------------------------------------------------------------ 日志

  function logClass(line, source) {
    const low = String(line).toLowerCase();
    if (/(^|\s)(error|fatal|critical)\b|traceback|exception|failed|失败|异常/.test(low)) return 'err';
    if (/(^|\s)(warn|warning)\b|警告/.test(low)) return 'warn';
    return source === 'launcher' ? 'launcher' : '';
  }

  function logLineHTML(e) {
    const cls = logClass(e.line, e.source);
    return `<div class="log-line ${cls}"><span class="lt">${fmtLogTime(e.t)}</span><span class="lc">${esc(e.line)}</span></div>`;
  }

  function renderLogsShell() {
    const root = $('#logs');
    if (!root) return;
    root.innerHTML = `
      <div class="card-head">
        <span class="eyebrow"><b>05</b>LOGS · 运行日志</span>
        <div class="head-right log-tools">
          <label class="switch-line"><input type="checkbox" id="autoscroll" checked>自动滚动</label>
          <button class="btn ghost sm" data-action="copy-logs">${icon('terminal')}复制</button>
          <button class="btn ghost sm" data-action="clear-logs">清空</button>
        </div>
      </div>
      <div class="log-view" id="log-view"><div class="log-empty">启动引擎或执行更新任务后，运行日志会实时显示在这里</div></div>`;
    $('#autoscroll').addEventListener('change', (e) => {
      S.autoScroll = e.target.checked;
      if (S.autoScroll) {
        const v = $('#log-view');
        if (v) v.scrollTop = v.scrollHeight;
      }
    });
  }

  function loadLogs(resp) {
    const view = $('#log-view');
    if (!view) return;
    const lines = (resp && Array.isArray(resp.lines)) ? resp.lines : [];
    S.logSeq = Math.max(S.logSeq, (resp && resp.last) || 0);
    S.logRenderedSeq = S.logSeq;
    if (!lines.length) {
      view.innerHTML = '<div class="log-empty">启动引擎或执行更新任务后，运行日志会实时显示在这里</div>';
      return;
    }
    view.innerHTML = lines.map(logLineHTML).join('');
    view.scrollTop = view.scrollHeight;
  }

  function appendLog(entry) {
    if (!entry || typeof entry.seq !== 'number') return;
    S.logSeq = Math.max(S.logSeq, entry.seq);
    if (entry.seq <= S.logRenderedSeq) return;
    S.logRenderedSeq = entry.seq;
    const view = $('#log-view');
    if (!view) return;
    const empty = view.querySelector('.log-empty');
    if (empty) empty.remove();
    view.insertAdjacentHTML('beforeend', logLineHTML(entry));
    while (view.children.length > 900) view.firstElementChild.remove();
    if (S.autoScroll) view.scrollTop = view.scrollHeight;
  }

  async function copyLogs() {
    const lines = Array.from(document.querySelectorAll('#log-view .log-line')).map((el) => `${el.querySelector('.lt').textContent}  ${el.querySelector('.lc').textContent}`);
    if (!lines.length) { toast('暂无日志可复制', 'info'); return; }
    const ok = await copyText(lines.join('\n'));
    toast(ok ? `已复制 ${lines.length} 行日志` : '复制失败，请手动选择日志文本', ok ? 'success' : 'error');
  }

  function clearLogs() {
    const view = $('#log-view');
    if (view) view.innerHTML = '<div class="log-empty">日志已清空</div>';
    S.logRenderedSeq = S.logSeq;
  }

  // ------------------------------------------------------------------ 设置抽屉

  function openDrawer() {
    const st = S.state;
    if (!st) return;
    const f = $('#settings-form').elements;
    f.ui_repo.value = st.settings.ui_repo || '';
    f.kernel_repo.value = st.settings.kernel_repo || '';
    f.github_proxy.value = st.settings.github_proxy || '';
    f.github_token.value = '';
    f.github_token.placeholder = st.settings.has_token ? '已保存（留空保持不变）' : 'ghp_… / github_pat_…';
    f.auto_check_updates.checked = !!st.settings.auto_check_updates;
    if (f.hf_mirror) f.hf_mirror.checked = st.settings.hf_mirror !== false;
    if (f.idle_unload_minutes) f.idle_unload_minutes.value = String(st.settings.idle_unload_minutes ?? 0);
    f.kernel_dir.value = st.settings.kernel_dir || 'kernel';
    if (f.models_dir) f.models_dir.value = st.settings.models_dir || 'models';
    f.config_path.value = st.settings.config_path || 'kernel/basalt_config.json';
    f.uv_path.value = st.settings.uv_path || '';
    f.uv_path.placeholder = st.settings.uv_resolved ? st.settings.uv_resolved : '留空自动探测（未找到 uv）';
    const hint = $('#uv-hint');
    if (hint) {
      const uvNow = st.settings.uv_resolved || '';
      const b = uvNow.replace(/\\/g, '/').toLowerCase();
      const tag = b.endsWith('/bin/uv.exe') && (b.includes('aicg3d-basalt/bin/uv.exe') || /_mei\d+\/bin\/uv\.exe$/.test(b))
        ? '（软件自带）' : (uvNow ? '（系统已安装）' : '');
      hint.innerHTML = uvNow
        ? `当前探测到：<code>${esc(uvNow)}</code>${tag}`
        : '未找到 uv。可将 uv.exe 放到软件目录 <code>bin\\uv.exe</code>，或安装 uv 后在下方填写路径。';
    }
    const about = $('#about-version');
    if (about) about.textContent = 'v' + st.ui.version;
    $('#drawer').classList.add('open');
    $('#drawer').setAttribute('aria-hidden', 'false');
    $('#backdrop').classList.add('show');
    S.drawerOpen = true;
  }

  function closeDrawer() {
    $('#drawer').classList.remove('open');
    $('#drawer').setAttribute('aria-hidden', 'true');
    $('#backdrop').classList.remove('show');
    S.drawerOpen = false;
  }

  async function saveSettings(e) {
    e.preventDefault();
    const f = e.target.elements;
    const btn = $('#btn-save-settings');
    if (btn) btn.disabled = true;
    const prevMirror = S.state && S.state.settings ? S.state.settings.hf_mirror !== false : true;
    const payload = {
      ui_repo: f.ui_repo.value.trim(),
      kernel_repo: f.kernel_repo.value.trim(),
      github_proxy: f.github_proxy.value.trim(),
      auto_check_updates: !!f.auto_check_updates.checked,
      hf_mirror: f.hf_mirror ? !!f.hf_mirror.checked : prevMirror,
      idle_unload_minutes: Math.max(0, Math.min(10080, parseInt(f.idle_unload_minutes ? f.idle_unload_minutes.value : 0, 10) || 0)),
      kernel_dir: f.kernel_dir.value.trim() || 'kernel',
      models_dir: (f.models_dir.value || '').trim() || 'models',
      config_path: f.config_path.value.trim() || 'kernel/basalt_config.json',
      uv_path: f.uv_path.value.trim(),
    };
    const tok = f.github_token.value.trim();
    if (tok) payload.github_token = tok;
    try {
      const r = await api('/api/settings', payload);
      if (S.state && r.settings) S.state.settings = r.settings;
      if (r.settings && (r.settings.hf_mirror !== false) !== prevMirror) S.lib.data = null;  // 下载源变了，模型库重新拉取
      toast('设置已保存', 'success');
      closeDrawer();
      renderHeader();
      renderApiBar();
      renderHero();
      renderUpdates();
      renderCheck();
    } catch (err) {
      toast('保存失败：' + esc(err.message), 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ------------------------------------------------------------------ 事件绑定

  function bindLayerDismiss() {
    const layers = document.querySelectorAll('.modal-layer');
    const top = layers[layers.length - 1];
    if (!top || top.dataset.bound) return;
    top.dataset.bound = '1';
    top.addEventListener('mousedown', (e) => {
      if (e.target !== top) return;
      const layer = top.dataset.layer;
      if (layer === 'confirm') closeConfirm();
      else if (layer === 'job') closeJobModal();
      else if (layer === 'doctor') closeDoctorModal();
      else if (layer === 'library') closeLibraryModal();
      else if (layer === 'perf') closePerfModal();
    });
  }

  const ACTIONS = {
    'open-settings': () => openDrawer(),
    'close-settings': () => closeDrawer(),
    'check-all': async () => { await Promise.all([checkKernel(false), checkUi(false)]); },
    'check-kernel': () => { checkKernel(false); },
    'check-ui': () => { checkUi(false); },
    'update-kernel': () => startKernelUpdateFlow(),
    'update-ui': () => startUiUpdateFlow(),
    'rollback-kernel': () => rollbackKernelFlow(),
    'engine-start': () => { startEngine(); },
    'engine-stop': () => { stopEngine(); },
    'engine-restart': () => { restartEngine(); },
    'refresh-models': () => { refreshModels(false); },
    'choose-models-dir': () => { chooseModelsDir(); },
    'toggle-gpu': (el) => { toggleGpu(el.dataset.gpu); },
    'perf-profile': (el) => { onPerfProfile(el.dataset.profile); },
    'open-perf': () => { openPerfModal(); },
    'perf-apply': () => { applyPerfModal(); },
    'perf-reset-smart': () => { resetPerfSmartFromModal(); },
    'open-browser': () => { openBrowser(); },
    'copy-api-url': () => { copyApiUrl(); },
    'copy-api-key': () => { copyApiKey(); },
    'copy-model-id': () => { copyModelId(); },
    'agent-menu': () => { toggleAgentMenu(); },
    'agent-pair': (el) => { pairAgent(el.dataset.agent, el); },
    'open-library': () => { openLibraryModal(); },
    'lib-tab': (el) => { libSetTab(el.dataset.tab); },
    'lib-refresh': () => { libRefresh(); },
    'lib-download': (el) => { startModelDownload(el.dataset.id, el); },
    'lib-open-page': (el) => { api('/api/open-url', { url: el.dataset.url }).catch((err) => toast(esc(err.message), 'error')); },
    'lib-open-models': () => { api('/api/open-folder', { target: 'models' }).catch((err) => toast(esc(err.message), 'error')); },
    'lib-clear-search': () => { S.lib.query = ''; const inp = $('#lib-search'); if (inp) inp.value = ''; renderLibList(); },
    'job-open-active': () => { openActiveJob(); },
    'run-doctor': () => { runDoctor(true); },
    'doctor-detail': () => openDoctorModal(),
    'config-init': () => { initConfig(false); },
    'config-regenerate': () => { initConfig(true); },
    'config-open': () => { openConfig(); },
    'deps-sync': () => { startDepsSync(); },
    'open-folder': (el) => { api('/api/open-folder', { target: el.dataset.target || 'root' }).catch((err) => toast(esc(err.message), 'error')); },
    'open-url': (el) => { api('/api/open-url', { url: el.dataset.url }).catch((err) => toast(esc(err.message), 'error')); },
    'copy-logs': () => { copyLogs(); },
    'clear-logs': () => { clearLogs(); },
    'confirm-ok': () => { onConfirmOk(); },
    'confirm-cancel': () => closeConfirm(),
    'modal-close': () => {
      if (S.modalKind === 'doctor') closeDoctorModal();
      else if (S.modalKind === 'confirm') closeConfirm();
      else if (S.modalKind === 'job') closeJobModal();
      else if (S.modalKind === 'library') closeLibraryModal();
      else if (S.modalKind === 'perf') closePerfModal();
    },
    'job-cancel': () => { cancelJob(); },
    'job-close': () => closeJobModal(),
    'app-restart': () => { restartApp(); },
  };

  function bindStatic() {
    document.addEventListener('click', (e) => {
      if (S.agentsOpen && e.target && !e.target.closest('.agent-wrap')) closeAgentMenu();
      const el = e.target.closest('[data-action]');
      if (!el) return;
      const fn = ACTIONS[el.dataset.action];
      if (!fn) return;
      e.preventDefault();
      fn(el, e);
    });

    $('#backdrop').addEventListener('click', closeDrawer);
    $('#settings-form').addEventListener('submit', saveSettings);

    // 模型库搜索：只重绘列表，保持输入框焦点
    document.addEventListener('input', (e) => {
      const t = e.target;
      if (t && t.id === 'lib-search') {
        S.lib.query = t.value || '';
        renderLibList();
      }
    });

    // 模型选择 / 上下文长度：任何一次重新渲染后仍然生效（事件委托）
    document.addEventListener('change', (e) => {
      const t = e.target;
      if (!t) return;
      if (t.id === 'model-select') onModelSelect(t.value);
      else if (t.id === 'ctx-select') onContextSelect(currentModelName(), t.value);
      else if (t.id === 'gpu-mode-select') onGpuModeChange(t.value);
      else if (t.id === 'gpu-share-input') onGpuShareChange(t.value);
      else if (t.id === 'idle-select') onIdleSelect(t.value);
    });

    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (S.agentsOpen) { closeAgentMenu(); return; }
      if (S.modalKind === 'confirm') closeConfirm();
      else if (S.modalKind === 'job') closeJobModal();
      else if (S.modalKind === 'doctor') closeDoctorModal();
      else if (S.modalKind === 'library') closeLibraryModal();
      else if (S.modalKind === 'perf') closePerfModal();
      else if (S.drawerOpen) closeDrawer();
    });
  }

  function initDesktop() {
    document.body.classList.add('desktop');
    const call = (name, ...args) => {
      try {
        if (window.pywebview && window.pywebview.api && typeof window.pywebview.api[name] === 'function') {
          return window.pywebview.api[name](...args);
        }
      } catch (e) { /* ignore */ }
    };
    document.querySelectorAll('.tb-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const act = btn.dataset.win;
        if (act === 'min') call('win_minimize');
        else if (act === 'max') call('win_maximize');
        else if (act === 'close') call('win_close');
      });
    });
    // 仅允许标题栏空白区触发 pywebview 的 easy_drag 拖窗：
    // 在文档捕获阶段拦截其它区域的 mousedown 冒泡，避免选择下拉/输入/弹窗时误拖整个窗口。
    document.addEventListener('mousedown', (e) => {
      const t = e.target;
      if (!(t instanceof Element)) return;
      if (t.classList.contains('modal-layer')) return;      // 保留点击遮罩关闭弹窗
      if (t.closest('.wrz')) return;                         // 保留窗口边缘缩放
      if (t.closest('#titlebar') && !t.closest('.tb-btn')) return; // 仅标题栏空白区可拖动
      e.stopPropagation();
    }, true);
    const tb = $('#titlebar');
    if (tb) tb.addEventListener('dblclick', (e) => { if (!e.target.closest('.tb-btn, button, a, input, select')) call('win_maximize'); });
    document.querySelectorAll('.wrz').forEach((el) => {
      el.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.stopPropagation();
        call('win_resize', el.dataset.edge || 's');
      });
    });
  }

  // ------------------------------------------------------------------ 启动

  let loopsStarted = false;
  function startLoops() {
    if (loopsStarted) return;
    loopsStarted = true;
    startModelPoll();
    startTelemetry();
  }

  async function boot() {
    bindStatic();
    renderLogsShell();
    connectSSE();
    if (window.pywebview) initDesktop();
    else window.addEventListener('pywebviewready', initDesktop);

    try {
      const st = await api('/api/state');
      applyState(st);
      const lg = await api('/api/logs?after=0');
      loadLogs(lg);
    } catch (e) {
      setConn(false);
      setTimeout(bootRetry, 1200);
      return;
    }
    if (S.state && S.state.settings && S.state.settings.auto_check_updates) {
      setTimeout(() => {
        checkKernel(true);
        checkUi(true);
      }, 700);
    }
    startLoops();
  }

  let bootRetryCount = 0;
  async function bootRetry() {
    bootRetryCount += 1;
    if (bootRetryCount > 20) {
      toast('无法连接启动器本地服务，请重新打开 AICG3D-Basalt', 'error', { duration: 8000 });
      return;
    }
    try {
      const st = await api('/api/state');
      applyState(st);
      const lg = await api('/api/logs?after=0');
      loadLogs(lg);
      if (S.state && S.state.settings && S.state.settings.auto_check_updates) {
        setTimeout(() => { checkKernel(true); checkUi(true); }, 700);
      }
      startLoops();
    } catch (e) {
      setTimeout(bootRetry, 1200);
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
