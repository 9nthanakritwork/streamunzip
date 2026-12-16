/* streamunzip UI — vanilla JS, zero dependencies. Talks only to its own server on 127.0.0.1. */
(() => {
  'use strict';

  /* ---------------------------------------------------------------- utils */
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const PREF_KEY = 'streamunzip.ui.v1';
  const RESERVE_DEFAULT = 512 * 1024 * 1024;
  const TERMINAL = ['done', 'failed', 'cancelled'];
  const BASE_TITLE = document.title;

  const IC = {
    check: '<path d="M5 12.5l4.3 4.3L19 7"/>',
    x: '<path d="M6 6l12 12M18 6L6 18"/>',
    warn: '<path d="M12 4.5l8.5 15h-17z"/><path d="M12 10v4.6M12 17.3v.1"/>',
    folder: '<path d="M3.5 7.5a2 2 0 0 1 2-2h3.5l2.2 2.2h7.3a2 2 0 0 1 2 2v7.8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    file: '<path d="M7 3.5h6.5l4.5 4.5v11.5a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1v-15a1 1 0 0 1 1-1z"/><path d="M13.5 3.5V8H18"/>',
    arrow: '<path d="M12 4v11m0 0 4.5-4.5M12 15l-4.5-4.5M5 19.5h14"/>',
    refresh: '<path d="M20 12a8 8 0 1 1-2.6-5.9M20 4v4.5h-4.5"/>',
    stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2.5"/>',
    play: '<path d="M8 5.5l11 6.5-11 6.5z"/>',
    spark: '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>'
  };
  const ic = (name, cls = '') =>
    `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${IC[name] || ''}</svg>`;

  function fmtB(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
    n = Number(n);
    const neg = n < 0;
    n = Math.abs(n);
    const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    const s = i === 0 ? String(Math.round(n)) : n >= 100 ? n.toFixed(0) : n >= 10 ? n.toFixed(1) : n.toFixed(2);
    return (neg ? '-' : '') + s + ' ' + u[i];
  }
  function fmtDur(sec) {
    if (sec === null || sec === undefined || !Number.isFinite(sec) || sec < 0) return '—';
    sec = Math.round(sec);
    if (sec < 60) return `${sec} วิ`;
    if (sec < 3600) return `${Math.floor(sec / 60)} นาที ${String(sec % 60).padStart(2, '0')} วิ`;
    return `${Math.floor(sec / 3600)} ชม. ${Math.floor((sec % 3600) / 60)} นาที`;
  }
  function fmtSizeInput(n) {
    for (const [s, m] of [['T', 1099511627776], ['G', 1073741824], ['M', 1048576], ['K', 1024]]) {
      if (n >= m && n % m === 0) return n / m + s;
    }
    return String(n);
  }
  function parseSize(text) {
    const m = String(text || '').trim().toLowerCase().replace(/[\s_,]/g, '').match(/^(\d+(?:\.\d+)?)\s*(tib|tb|t|gib|gb|g|mib|mb|m|kib|kb|k|b)?$/);
    if (!m) return null;
    const u = { b: 1, k: 1024, kb: 1024, kib: 1024, m: 1048576, mb: 1048576, mib: 1048576, g: 1073741824, gb: 1073741824, gib: 1073741824, t: 1099511627776, tb: 1099511627776, tib: 1099511627776 };
    return Math.round(parseFloat(m[1]) * (u[m[2]] || 1));
  }
  function basename(p) {
    const parts = String(p || '').split(/[\\/]+/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : String(p || '');
  }
  function modeLabel(m) { return m === 'keep' ? 'Keep archive' : 'Reverse reclaim'; }
  function timeStr(d) {
    d = d || new Date();
    return [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, '0')).join(':');
  }
  function minN(a, b) { if (a === null || a === undefined) return b; if (b === null || b === undefined) return a; return Math.min(a, b); }
  function platformName(p) {
    if (p === 'win32') return 'Windows';
    if (p === 'darwin') return 'macOS';
    if (p === 'linux') return 'Linux';
    return p || '—';
  }

  async function api(path, body) {
    const opt = body === undefined
      ? { cache: 'no-store' }
      : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-StreamUnzip': '1' }, body: JSON.stringify(body) };
    const r = await fetch(path, opt);
    let j = null;
    try { j = await r.json(); } catch (_) { /* not json */ }
    if (!r.ok) {
      const err = new Error((j && (j.error || j.message)) || ('HTTP ' + r.status));
      err.status = r.status; err.payload = j;
      throw err;
    }
    return j;
  }

  /* ---------------------------------------------------------------- state */
  const S = {
    env: null, archive: '', dest: '', mode: 'reverse', reserve: RESERVE_DEFAULT,
    deleteSource: false, resumeFlag: true,
    inspect: null, inspectLoading: false, inspectError: '', inspectSeq: 0, inspectTimer: 0,
    job: null, jobId: null, es: null,
    log: [], logDirty: false, evSeq: 0,
    view: 'setup', cancelRequested: false, modal: null, dockSig: ''
  };

  const el = {
    archName: $('#arch-name'), archPath: $('#arch-path-input'), archBadge: $('#arch-badge'),
    archNotes: $('#arch-notes'), archMeta: $('#arch-meta'), resumeBanner: $('#resume-banner'),
    destInput: $('#dest-input'), reserveInput: $('#reserve-input'), reserveChips: $('#reserve-chips'),
    swDelete: $('#sw-delete'), swDeleteWrap: $('#sw-delete-wrap'), swResume: $('#sw-resume'),
    swResumeWrap: $('#sw-resume-wrap'), resumeNote: $('#resume-note'),
    spaceVol: $('#space-vol'), spaceFree: $('#space-free'), spaceSub: $('#space-sub'),
    spaceBar: $('#space-bar'), spaceLegend: $('#space-legend'), verdicts: $('#verdicts'),
    viewSetup: $('#view-setup'), viewRun: $('#view-run'), dock: $('#dock'),
    runStatus: $('#run-status'), runArchive: $('#run-archive'), runTags: $('#run-tags'),
    runElapsed: $('#run-elapsed'), runPct: $('#run-pct'), runFill: $('#run-fill'),
    runPhase: $('#run-phase'), runPhaseText: $('#run-phase-text'), runPhaseSub: $('#run-phase-sub'),
    runBytes: $('#run-bytes'), runSpeed: $('#run-speed'), runEta: $('#run-eta'),
    runCurrent: $('#run-current'), runError: $('#run-error'), runLog: $('#run-log'), logCount: $('#log-count'),
    stFree: $('#st-free'), stFreeSub: $('#st-free-sub'), stFreeBar: $('#st-free-bar'), stFreeTick: $('#st-free-tick'),
    stReclaimed: $('#st-reclaimed'), stReclaimedSub: $('#st-reclaimed-sub'),
    stFiles: $('#st-files'), stFilesSub: $('#st-files-sub'),
    stWritten: $('#st-written'), stWrittenSub: $('#st-written-sub'),
    browser: $('#browser'), brTitle: $('#br-title-text'), brRoots: $('#br-roots'), brUp: $('#br-up'),
    brInput: $('#br-input'), brList: $('#br-list'), brFree: $('#br-free'), brChoose: $('#br-choose'),
    toasts: $('#toasts'), verPill: $('#ver-pill'), footVer: $('#foot-ver'), osPill: $('#os-pill')
  };

  function savePrefs() {
    try {
      localStorage.setItem(PREF_KEY, JSON.stringify({
        archive: S.archive, dest: S.dest, mode: S.mode, reserve: S.reserve,
        deleteSource: S.deleteSource, resumeFlag: S.resumeFlag
      }));
    } catch (_) { /* storage disabled */ }
  }
  function loadPrefs() {
    try {
      const p = JSON.parse(localStorage.getItem(PREF_KEY) || '{}');
      if (p && typeof p === 'object') {
        S.archive = typeof p.archive === 'string' ? p.archive : '';
        S.dest = typeof p.dest === 'string' ? p.dest : '';
        S.mode = p.mode === 'keep' ? 'keep' : 'reverse';
        S.reserve = Number(p.reserve) > 0 ? Number(p.reserve) : RESERVE_DEFAULT;
        S.deleteSource = !!p.deleteSource;
        S.resumeFlag = p.resumeFlag !== false;
      }
    } catch (_) { /* ignore */ }
  }

  /* ---------------------------------------------------------------- render scheduling */
  let raf = 0;
  function scheduleRender() {
    if (raf) return;
    raf = requestAnimationFrame(() => { raf = 0; render(); });
  }
  function render() {
    const inRun = S.view === 'run';
    el.viewSetup.hidden = inRun;
    el.viewRun.hidden = !inRun;
    if (inRun) renderRun(); else renderSetup();
    renderDock();
  }

  function renderHeader() {
    if (!S.env) return;
    el.verPill.textContent = 'v' + S.env.version;
    el.footVer.textContent = 'v' + S.env.version;
    el.osPill.textContent = platformName(S.env.platform) + (S.env.frozen ? ' · exe' : ' · python');
  }

  /* ---------------------------------------------------------------- setup view */
  function renderSetup() {
    const name = S.archive ? basename(S.archive) : '';
    el.archName.textContent = name || 'ยังไม่ได้เลือกไฟล์ .zip';
    el.archName.classList.toggle('empty', !name);
    if (document.activeElement !== el.archPath) el.archPath.value = S.archive || '';

    if (S.inspectLoading) el.archBadge.innerHTML = '<span class="pill"><span class="spinner"></span>กำลังตรวจสอบ</span>';
    else if (S.inspect) el.archBadge.innerHTML = `<span class="pill ok-pill">${ic('check')}ตรวจแล้ว</span>`;
    else if (S.inspectError) el.archBadge.innerHTML = `<span class="pill bad-pill">${ic('warn')}ตรวจไม่ผ่าน</span>`;
    else el.archBadge.innerHTML = '';

    renderArchNotes();
    renderArchMeta();
    renderResumeBanner();
    renderDest();
    renderSpace();
  }

  function renderArchNotes() {
    const parts = [];
    const inf = S.inspect;
    if (S.inspectLoading && !inf) parts.push('<span class="note loading"><span class="spinner"></span>กำลังอ่าน central directory…</span>');
    if (S.inspectError) parts.push(`<span class="note bad">${ic('warn')}${esc(S.inspectError)}</span>`);
    if (inf && inf.info) {
      const i = inf.info;
      if (i.layout_ok) parts.push(`<span class="note ok">${ic('check')}พร้อมทำ reverse reclaim</span>`);
      else parts.push(`<span class="note bad">${ic('warn')}reverse ใช้ไม่ได้ — ${esc(i.layout_reason || 'layout ไม่ปลอดภัย')}</span>`);
      if (i.unsupported_count > 0) parts.push(`<span class="note warn">${ic('warn')}บีบอัดไม่รองรับ ${i.unsupported_count} ไฟล์</span>`);
      if (S.dest && i.same_volume === false) parts.push(`<span class="note warn">${ic('warn')}archive กับปลายทางคนละ volume</span>`);
    }
    el.archNotes.innerHTML = parts.join('');
  }

  function renderArchMeta() {
    const inf = S.inspect;
    if (!inf || !inf.info) {
      el.archMeta.innerHTML = ['ไฟล์ใน archive', 'ขนาดหลังแตก', 'การบีบอัด', 'ปลอดภัยกับ reverse']
        .map((k) => `<div class="tile skeleton"><div class="k">${k}</div><div class="v">—</div><div class="s">รอตรวจสอบ</div></div>`).join('');
      return;
    }
    const i = inf.info;
    const ratio = i.compressed ? i.uncompressed / i.compressed : 0;
    const methods = Object.entries(i.methods || {}).sort((a, b) => b[1] - a[1]);
    const mainMethod = methods.length ? methods[0][0] : '—';
    const otherMethods = methods.slice(1).map(([k, v]) => `${k} ×${v}`).join(' · ');
    const revOk = i.reverse_reason === null;
    const tiles = [
      { k: 'ไฟล์ใน archive', v: i.files.toLocaleString('en-US'), s: `${i.dirs.toLocaleString('en-US')} โฟลเดอร์` },
      { k: 'ขนาดหลังแตก', v: fmtB(i.uncompressed), s: `บีบอัด ${fmtB(i.compressed)} · ${ratio.toFixed(2)}×` },
      { k: 'การบีบอัด', v: mainMethod, s: otherMethods || `${methods.length} วิธี` },
      { k: 'ปลอดภัยกับ reverse', v: revOk ? 'พร้อม' : 'ไม่ผ่าน', s: revOk ? (i.largest ? `ใหญ่สุด ${basename(i.largest.name)} · ${fmtB(i.largest.size)}` : '—') : (i.reverse_reason || '') }
    ];
    el.archMeta.innerHTML = tiles.map((t) =>
      `<div class="tile"><div class="k">${esc(t.k)}</div><div class="v" title="${esc(t.v)}">${esc(t.v)}</div><div class="s" title="${esc(t.s)}">${esc(t.s)}</div></div>`
    ).join('');
  }

  function renderResumeBanner() {
    const st = S.inspect && S.inspect.state;
    if (!st || !st.available) { el.resumeBanner.innerHTML = ''; return; }
    if (st.corrupt) {
      el.resumeBanner.innerHTML = `<div class="banner err">${ic('warn')}<div>พบไฟล์สถานะงานเดิมที่อ่านไม่ได้ — ระบบจะเริ่มจากศูนย์</div></div>`;
      return;
    }
    el.resumeBanner.innerHTML = `<div class="banner">${ic('refresh')}<div>มีงานค้างอยู่ — ทำเสร็จแล้ว <b>${st.files_done}</b> ไฟล์ · โหมด <b>${esc(modeLabel(st.mode))}</b> → <span class="mono">${esc(st.dest)}</span>
      <span class="sub">สวิตช์ “ทำงานต่อจากงานเดิม” เปิด = ทำต่อจากไฟล์ที่ตรวจแล้ว · ปิด = เริ่มใหม่จากศูนย์</span></div></div>`;
  }

  function renderDest() {
    if (document.activeElement !== el.destInput) el.destInput.value = S.dest || '';
    $$('.mode').forEach((b) => {
      const m = b.dataset.mode;
      b.setAttribute('aria-checked', String(S.mode === m));
      const needEl = b.querySelector('.need');
      const inf = S.inspect;
      const plan = inf && inf.plans ? inf.plans[m] : null;
      if (!inf) { needEl.className = 'need'; needEl.textContent = ''; return; }
      if (!S.dest) { needEl.className = 'need'; needEl.textContent = 'เลือกโฟลเดอร์ปลายทางก่อนเพื่อคำนวณพื้นที่'; return; }
      if (!plan) { needEl.className = 'need'; needEl.textContent = ''; return; }
      if (plan.error) { needEl.className = 'need err'; needEl.textContent = plan.error; return; }
      const v = inf.verdicts ? inf.verdicts[m] : null;
      needEl.className = 'need' + (v && !v.ok ? ' warn' : '');
      let txt = `ใช้พื้นที่เพิ่ม ${fmtB(plan.needed_extra)}`;
      if (plan.resumed && plan.files_already_done > 0) txt += ` · ต่อจาก ${plan.files_already_done} ไฟล์ที่ทำไว้`;
      if (v && !v.ok) txt += ` · ขาดอีก ${fmtB(v.short_by)}`;
      needEl.textContent = txt;
    });

    const keep = S.mode === 'keep';
    el.swDelete.checked = keep && S.deleteSource;
    el.swDelete.disabled = !keep;
    el.swDeleteWrap.classList.toggle('is-off', !keep);

    const st = S.inspect && S.inspect.state;
    const hasState = !!(st && st.available);
    el.swResume.checked = hasState ? S.resumeFlag : true;
    el.swResume.disabled = !hasState;
    el.swResumeWrap.classList.toggle('is-off', !hasState);
    el.resumeNote.textContent = hasState
      ? `พบงานค้าง: ทำแล้ว ${st.files_done} ไฟล์ (โหมด ${modeLabel(st.mode || 'reverse')})`
      : 'ไม่มีงานค้าง';

    const chips = $$('.chip[data-reserve]', el.reserveChips);
    chips.forEach((c) => c.classList.toggle('on', Number(c.dataset.reserve) === S.reserve));
    if (document.activeElement !== el.reserveInput) {
      const isPreset = chips.some((c) => Number(c.dataset.reserve) === S.reserve);
      el.reserveInput.value = isPreset ? '' : fmtSizeInput(S.reserve);
    }
  }

  function renderSpace() {
    const inf = S.inspect;
    if (!inf || !inf.info) {
      el.spaceFree.textContent = '—';
      el.spaceSub.textContent = S.inspectError || (S.inspectLoading ? 'กำลังตรวจสอบ…' : 'เลือกไฟล์ .zip เพื่อตรวจสอบ');
      el.spaceVol.textContent = '';
      el.spaceBar.innerHTML = '';
      el.spaceLegend.innerHTML = '';
      el.verdicts.innerHTML = '';
      return;
    }
    const info = inf.info;
    const vol = inf.volume;
    const free = inf.free;
    el.spaceFree.textContent = fmtB(free);
    const src = S.dest
      ? (info.same_volume ? 'ปลายทาง · filesystem เดียวกับ archive' : 'ปลายทาง · คนละ filesystem กับ archive')
      : 'drive ของ archive';
    el.spaceSub.textContent = vol ? `จากทั้งหมด ${fmtB(vol.total)} · ใช้ไปแล้ว ${fmtB(vol.used)} · ${src}` : src;
    el.spaceVol.textContent = S.dest ? 'ปลายทาง: ' + S.dest : 'archive: ' + info.archive;

    const total = vol && vol.total > 0 ? vol.total : 0;
    const plan = S.dest && inf.plans ? inf.plans[S.mode] : null;
    const sameVol = !S.dest || info.same_volume;
    const archiveSeg = sameVol ? (plan && !plan.error ? plan.archive_bytes_on_disk : info.archive_size) : 0;
    const need = plan && !plan.error ? plan.needed_extra : 0;
    const pc = (x) => (total > 0 ? Math.max(0, Math.min(100, (x / total) * 100)) : 0);
    let segs = [];
    if (total > 0) {
      const other = Math.max(0, vol.used - archiveSeg);
      const needDraw = Math.min(need, free);
      const reserveDraw = Math.min(S.reserve, Math.max(0, free - needDraw));
      const rest = Math.max(0, free - needDraw - reserveDraw);
      const over = need > free;
      segs.push(`<div class="seg other" style="width:${pc(other)}%"></div>`);
      if (archiveSeg > 0) segs.push(`<div class="seg archive" style="width:${pc(archiveSeg)}%"></div>`);
      if (needDraw > 0) segs.push(`<div class="seg need ${S.mode === 'keep' ? 'keep' : ''} ${over ? 'over' : ''}" style="width:${pc(needDraw)}%"></div>`);
      if (reserveDraw > 0) segs.push(`<div class="seg reserve" style="width:${pc(reserveDraw)}%"></div>`);
      if (rest > 0) segs.push(`<div class="seg rest" style="width:${pc(rest)}%"></div>`);
    } else {
      segs.push('<div class="seg rest" style="width:100%"></div>');
    }
    el.spaceBar.innerHTML = segs.join('');

    const lg = [];
    if (vol) {
      lg.push(`<span class="lg"><i class="sw other"></i>ข้อมูลอื่น <b>${fmtB(Math.max(0, vol.used - archiveSeg))}</b></span>`);
      if (archiveSeg > 0) lg.push(`<span class="lg"><i class="sw archive"></i>archive บนดิสก์ <b>${fmtB(archiveSeg)}</b></span>`);
      if (plan && !plan.error) lg.push(`<span class="lg"><i class="sw need ${S.mode === 'keep' ? 'keep' : ''}"></i>${esc(modeLabel(S.mode))} ต้องใช้เพิ่ม <b>${fmtB(need)}</b></span>`);
      lg.push(`<span class="lg"><i class="sw reserve"></i>reserve <b>${fmtB(S.reserve)}</b></span>`);
      if (plan && !plan.error) lg.push(`<span class="lg"><i class="sw rest"></i>ว่างหลังเสร็จ <b>${fmtB(Math.max(0, free - need - S.reserve))}</b></span>`);
    }
    el.spaceLegend.innerHTML = lg.join('');

    if (!S.dest) {
      el.verdicts.innerHTML = `<span class="note">${ic('folder')}เลือกโฟลเดอร์ปลายทางเพื่อคำนวณว่าพื้นที่พอหรือไม่</span>`;
      return;
    }
    const chip = (m) => {
      const p = inf.plans ? inf.plans[m] : null;
      const vv = inf.verdicts ? inf.verdicts[m] : null;
      const lab = modeLabel(m);
      const on = S.mode === m ? ' on' : '';
      if (p && p.error) return `<button type="button" class="verdict off${on}" data-act="set-mode" data-mode="${m}"><i class="dot"></i><b>${lab}</b><span>ใช้ไม่ได้ — ${esc(p.error)}</span></button>`;
      if (vv && vv.ok) return `<button type="button" class="verdict ok${on}" data-act="set-mode" data-mode="${m}"><i class="dot"></i><b>${lab}</b><span>พอ · เหลือหลังเสร็จ ~${fmtB(p.free_after)} (ก่อนหัก reserve)</span></button>`;
      if (vv) return `<button type="button" class="verdict short${on}" data-act="set-mode" data-mode="${m}"><i class="dot"></i><b>${lab}</b><span>ไม่พอ · ขาดอีก ${fmtB(vv.short_by)}</span></button>`;
      return '';
    };
    el.verdicts.innerHTML = chip('reverse') + chip('keep');
  }

  /* ---------------------------------------------------------------- dock */
  function setDock(html) {
    // Re-writing the dock every tick would replace the buttons under the pointer
    // (and swallow clicks), so only touch the DOM when the content really changes.
    if (html === S.dockSig) return;
    S.dockSig = html;
    el.dock.innerHTML = html;
  }

  function renderDock() {
    if (S.view === 'run' && S.job) { renderDockRun(); return; }
    let l1 = 'เลือกไฟล์ .zip เพื่อเริ่มต้น';
    let l2 = 'ทุกอย่างทำงานในเครื่องนี้ ไม่มีการอัปโหลด';
    let can = false;
    const inf = S.inspect;
    if (S.inspectLoading) {
      l1 = 'กำลังตรวจสอบ archive…';
      l2 = 'อ่าน central directory และคำนวณพื้นที่ที่ต้องใช้';
    } else if (S.inspectError) {
      l1 = 'ยังเริ่มไม่ได้';
      l2 = 'archive ไม่ผ่านการตรวจสอบ — ดูรายละเอียดในการ์ด Archive';
    } else if (!S.archive) {
      l1 = 'เลือกไฟล์ .zip เพื่อเริ่มต้น';
      l2 = 'ทุกอย่างทำงานในเครื่องนี้ ไม่มีการอัปโหลด';
    } else if (inf) {
      if (!S.dest) {
        l1 = 'เลือกโฟลเดอร์ปลายทาง';
        l2 = 'ปลายทางต้องมีพื้นที่ว่างพอสำหรับไฟล์ที่จะแตก';
      } else {
        const plan = inf.plans ? inf.plans[S.mode] : null;
        const v = inf.verdicts ? inf.verdicts[S.mode] : null;
        if (!plan) { l1 = 'ยังเริ่มไม่ได้'; }
        else if (plan.error) { l1 = `โหมด ${modeLabel(S.mode)} ใช้ไม่ได้`; l2 = plan.error; }
        else if (v && !v.ok) {
          l1 = `พื้นที่ไม่พอสำหรับ ${modeLabel(S.mode)}`;
          l2 = `ขาดอีก ${fmtB(v.short_by)} — ลด reserve, เลือกโหมดอื่น หรือเปลี่ยนปลายทาง`;
        } else {
          can = true;
          const delNote = S.mode === 'reverse' ? 'คืนพื้นที่ archive ระหว่างทาง' : (S.deleteSource ? 'ลบ archive เมื่อจบ' : 'เก็บ archive ไว้');
          l1 = `ต้องใช้พื้นที่เพิ่ม ${fmtB(plan.needed_extra)} · เหลือหลังเสร็จ ~${fmtB(plan.free_after)}`;
          l2 = `${modeLabel(S.mode)} · ${plan.files_to_extract} ไฟล์ · ${fmtB(plan.bytes_to_extract)}${plan.resumed && plan.files_already_done ? ' · ต่อจาก ' + plan.files_already_done + ' ไฟล์' : ''} · reserve ${fmtB(S.reserve)} · ${delNote}`;
        }
      }
    }
    setDock(`<div class="summary"><div class="l1">${esc(l1)}</div>${l2 ? `<div class="l2">${esc(l2)}</div>` : ''}</div>
      <div class="acts"><button class="btn btn-primary btn-lg" type="button" data-act="start" ${can ? '' : 'disabled'}>${S.inspectLoading ? '<span class="spinner"></span>กำลังตรวจสอบ' : ic('arrow') + 'เริ่มแตกไฟล์เกม'}</button></div>`);
  }

  function renderDockRun() {
    const j = S.job;
    const acts = [];
    let l1 = '', l2 = '';
    if (j.status === 'running') {
      l1 = S.cancelRequested ? 'กำลังหยุด… (รอ chunk ปัจจุบันเขียนเสร็จ)' : 'กำลังแตกไฟล์เกม — หยุดได้ตลอด ไฟล์ที่ตรวจแล้วจะไม่หาย';
      l2 = (j.mode === 'keep' ? 'โหมด Keep ไม่แตะ archive จนจบงาน' : 'archive จะถูกตัดทิ้งทีละไฟล์หลังตรวจ CRC ผ่าน') + ' · กดหยุดแล้วกลับมากด “ทำงานต่อ” ได้';
      acts.push(`<button class="btn btn-danger btn-lg" type="button" data-act="cancel" ${S.cancelRequested ? 'disabled' : ''}>${ic('stop')}${S.cancelRequested ? 'กำลังหยุด…' : 'หยุดงาน'}</button>`);
    } else if (j.status === 'done') {
      const s = j.summary || {};
      l1 = `แตกไฟล์เกมเสร็จแล้ว · เขียน ${s.files_extracted ?? 0} ไฟล์${s.files_skipped ? ` · ข้ามไฟล์ที่ทำไว้แล้ว ${s.files_skipped}` : ''}`;
      l2 = `ใช้เวลา ${fmtDur(s.elapsed ?? 0)} · คืนพื้นที่ ${fmtB(j.reclaimed || 0)}${s.archive_removed ? ' · ลบ archive แล้ว' : ''} · ต่ำสุดที่ว่าง ${fmtB(j.minFree)}`;
      acts.push(`<button class="btn btn-ghost btn-lg" type="button" data-act="reveal">${ic('folder')}เปิดโฟลเดอร์</button>`);
      acts.push(`<button class="btn btn-primary btn-lg" type="button" data-act="again">${ic('spark')}เริ่มงานใหม่</button>`);
    } else if (j.status === 'cancelled') {
      l1 = 'หยุดไว้แล้ว — ทำต่อจากไฟล์ที่ตรวจเสร็จได้เลย';
      l2 = `ทำแล้ว ${j.filesDone || 0} ไฟล์ · กด “ทำงานต่อ” แล้วระบบจะข้ามไฟล์ที่ทำไว้`;
      acts.push(`<button class="btn btn-ghost btn-lg" type="button" data-act="back">กลับหน้าแรก</button>`);
      acts.push(`<button class="btn btn-primary btn-lg" type="button" data-act="again">${ic('play')}ทำงานต่อ</button>`);
    } else {
      const e = j.error || {};
      l1 = 'หยุดเพราะข้อผิดพลาด — ไฟล์ที่ทำไว้ยังอยู่';
      l2 = e.kind === 'disk'
        ? 'พื้นที่ว่างไม่พอ — เพิ่มพื้นที่หรือลด reserve แล้วกดลองอีกครั้ง'
        : e.kind === 'integrity'
          ? 'ไฟล์ที่เสียถูกทิ้ง และ archive ส่วนนั้นยังไม่ถูกลบ'
          : 'ลองอีกครั้งได้เลย ระบบจะทำงานต่อจากไฟล์ล่าสุด';
      acts.push(`<button class="btn btn-ghost btn-lg" type="button" data-act="back">กลับหน้าแรก</button>`);
      acts.push(`<button class="btn btn-primary btn-lg" type="button" data-act="again">${ic('refresh')}ลองอีกครั้ง</button>`);
    }
    setDock(`<div class="summary"><div class="l1">${esc(l1)}</div>${l2 ? `<div class="l2">${esc(l2)}</div>` : ''}</div><div class="acts">${acts.join('')}</div>`);
  }

  /* ---------------------------------------------------------------- run view */
  const KIND_TITLE = {
    disk: 'พื้นที่ว่างไม่พอ — หยุดอย่างปลอดภัย',
    integrity: 'ไฟล์ไม่ผ่านการตรวจสอบ',
    state: 'ปัญหาสถานะงานเดิม',
    archive: 'archive ไม่ผ่านการตรวจสอบ',
    extract: 'การแตกไฟล์หยุดกลางทาง',
    io: 'อุปกรณ์หรือระบบไฟล์มีปัญหา',
    unknown: 'เกิดข้อผิดพลาด'
  };
  const LOG_IC = { start: '▶', file: '▸', ok: '✓', err: '✕', warn: '!', final: '★' };

  function newJob(id) {
    return {
      id, status: 'running', mode: '', archive: '', dest: '', resumed: false, entries: 0,
      filesTotal: 0, filesDone: 0, written: 0, total: 0, current: '', currentSize: 0, free: null, freeStart: null,
      minFree: null, reclaimed: 0, archiveOnDisk: null, neededExtra: 0, reserve: RESERVE_DEFAULT,
      filesSkipped: 0, startedAt: Date.now(), finishedAt: null, summary: null, error: null, samples: [], elapsed: 0
    };
  }

  function pushLog(kind, text) {
    S.log.push({ t: timeStr(), kind, text });
    if (S.log.length > 400) S.log.shift();
    S.logDirty = true;
  }

  function pruneSamples(j, now) {
    while (j.samples.length > 2 && now - j.samples[0][0] > 5000) j.samples.shift();
  }
  function speedOf(j) {
    if (j.samples && j.samples.length >= 2) {
      const a = j.samples[0], b = j.samples[j.samples.length - 1];
      const dt = (b[0] - a[0]) / 1000, db = b[1] - a[1];
      if (dt >= 0.4 && db > 0) return db / dt;
      if (dt >= 1.5) return 0;
    }
    const el = (Date.now() - j.startedAt) / 1000;
    return el > 0.5 && j.written > 0 ? j.written / el : 0;
  }
  function freeLevel(j) {
    if (j.free === null || j.free === undefined) return '';
    if (j.free < j.reserve) return ' danger';
    if (j.free < j.reserve * 1.6) return ' warn';
    return '';
  }

  function onEvent(ev) {
    if (!S.job || !ev || typeof ev.seq !== 'number' || ev.seq <= S.evSeq) return;
    S.evSeq = ev.seq;
    const j = S.job;
    const now = Date.now();
    switch (ev.type) {
      case 'start':
        Object.assign(j, {
          status: 'running', mode: ev.mode, archive: ev.archive, dest: ev.dest, resumed: !!ev.resumed,
          entries: ev.entries || 0, filesTotal: (ev.files || 0) + (ev.files_already_done || 0),
          filesDone: ev.files_already_done || 0, filesSkipped: ev.files_already_done || 0,
          written: 0, total: ev.bytes || 0, free: ev.free, freeStart: ev.free, minFree: ev.free,
          reserve: ev.reserve ?? j.reserve, neededExtra: ev.needed_extra || 0,
          archiveOnDisk: ev.archive_bytes_on_disk, reclaimed: 0, startedAt: now, samples: [], current: '', error: null
        });
        if (ev.archive) S.archive = ev.archive;
        if (ev.dest) S.dest = ev.dest;
        if (ev.mode === 'reverse' || ev.mode === 'keep') S.mode = ev.mode;
        savePrefs();
        pushLog('start', `เริ่มงาน · โหมด ${modeLabel(ev.mode)} · ${j.filesTotal} ไฟล์ (${fmtB(ev.bytes)})${ev.resumed ? ` · ต่อจาก ${ev.files_already_done} ไฟล์ที่ทำไว้` : ''}`);
        break;
      case 'file_start':
        j.current = ev.name || '';
        j.currentSize = ev.size || 0;
        if (ev.free !== null && ev.free !== undefined) { j.free = ev.free; j.minFree = minN(j.minFree, ev.free); }
        pushLog('file', ev.name + (ev.size ? `  (${fmtB(ev.size)})` : ''));
        break;
      case 'progress':
        j.written = ev.done || 0;
        if (ev.total) j.total = ev.total;
        if (ev.free !== null && ev.free !== undefined) { j.free = ev.free; j.minFree = minN(j.minFree, ev.free); }
        j.samples.push([now, j.written]);
        pruneSamples(j, now);
        break;
      case 'file_done': {
        const delta = Math.max(0, (ev.reclaimed || 0) - (j.reclaimed || 0));
        if (ev.index !== undefined) j.filesDone = ev.index;
        if (ev.done !== undefined) j.written = ev.done;
        j.current = '';
        j.currentSize = 0;
        if (ev.free !== null && ev.free !== undefined) { j.free = ev.free; j.minFree = minN(j.minFree, ev.free); }
        if (ev.reclaimed !== undefined) j.reclaimed = ev.reclaimed;
        if (ev.archive_on_disk !== undefined) j.archiveOnDisk = ev.archive_on_disk;
        j.samples.push([now, j.written]);
        pruneSamples(j, now);
        pushLog('ok', `${ev.name}${delta > 0 ? `  · คืนพื้นที่ ${fmtB(delta)}` : ''}${ev.free !== null && ev.free !== undefined ? `  · ว่าง ${fmtB(ev.free)}` : ''}`);
        break;
      }
      case 'finish': {
        const s = ev.summary || {};
        j.status = 'done';
        j.summary = s;
        j.finishedAt = now;
        j.current = '';
        j.filesDone = (s.files_extracted || 0) + (s.files_skipped || 0);
        if (s.bytes_extracted !== undefined) j.written = s.bytes_extracted;
        if (s.reclaimed !== undefined) j.reclaimed = s.reclaimed;
        else if (ev.reclaimed !== undefined) j.reclaimed = ev.reclaimed;
        if (s.min_free !== null && s.min_free !== undefined) j.minFree = s.min_free;
        if (ev.archive_on_disk !== undefined) j.archiveOnDisk = ev.archive_on_disk;
        S.cancelRequested = false;
        pushLog('final', `เสร็จสิ้น · เขียน ${s.files_extracted || 0} ไฟล์ (${fmtB(s.bytes_extracted || 0)}) ใน ${fmtDur(s.elapsed || 0)} · คืนพื้นที่ ${fmtB(j.reclaimed || 0)}${s.archive_removed ? ' · ลบ archive แล้ว' : ''}`);
        if (s.archive_removed) { S.archive = ''; savePrefs(); }
        break;
      }
      case 'error': {
        const cancelled = ev.status === 'cancelled';
        j.status = cancelled ? 'cancelled' : 'failed';
        j.finishedAt = now;
        j.error = { kind: ev.kind, message: ev.message, hint: ev.hint, available: ev.available, required: ev.required, reserve: ev.reserve };
        S.cancelRequested = false;
        pushLog(cancelled ? 'warn' : 'err', cancelled ? 'หยุดงานตามคำสั่ง — ไฟล์ที่ตรวจแล้วถูกเก็บไว้' : `✕ ${ev.message}`);
        break;
      }
      default:
        break;
    }
    scheduleRender();
  }

  function renderRun() {
    const j = S.job || newJob('');
    const v = el.viewRun;
    for (const c of ['running', 'done', 'failed', 'cancelled']) v.classList.toggle(c, j.status === c);

    const stMap = { running: ['กำลังแตกไฟล์เกม'], done: ['เสร็จสิ้น'], failed: ['ข้อผิดพลาด'], cancelled: ['หยุดไว้'] };
    const stTxt = (stMap[j.status] || stMap.running)[0];
    el.runStatus.className = 'status-chip';
    el.runStatus.innerHTML = `<i class="pulse"></i><span>${stTxt}</span>`;
    el.runArchive.textContent = j.archive ? basename(j.archive) : '';
    el.runArchive.title = j.archive || '';

    const tags = [];
    if (j.mode) tags.push(`<span class="pill">${esc(modeLabel(j.mode))}</span>`);
    if (j.resumed) tags.push('<span class="pill">resumed</span>');
    if (j.filesSkipped) tags.push(`<span class="pill">ข้ามแล้ว ${j.filesSkipped} ไฟล์</span>`);
    el.runTags.innerHTML = tags.join('');

    /* phase headline: what the program is doing right now, in plain words */
    let phase = 'prepare', ptext = 'กำลังเตรียมแตกไฟล์เกม', psub = 'กำลังอ่านรายการไฟล์ใน archive…';
    if (j.status === 'running') {
      if (j.total > 0 && (j.written || 0) >= j.total) {
        phase = 'finish'; ptext = 'กำลังตรวจสอบและปิดงาน';
        psub = 'ตรวจ CRC ไฟล์สุดท้ายแล้วปิดไฟล์ให้เรียบร้อย…';
      } else if (j.filesTotal > 0) {
        phase = 'extract'; ptext = 'กำลังแตกไฟล์เกม';
        const n = Math.min(j.filesTotal, Math.max(1, (j.filesDone || 0) + 1));
        psub = `กำลังเขียนไฟล์เกมที่ ${n} จาก ${j.filesTotal} ลงดิสก์`;
      } else {
        phase = 'extract'; ptext = 'กำลังแตกไฟล์เกม'; psub = 'กำลังเปิดไฟล์เกมชิ้นแรก…';
      }
    } else if (j.status === 'done') {
      const sm = j.summary || {};
      phase = 'done'; ptext = 'แตกไฟล์เกมเสร็จแล้ว';
      psub = `ครบ ${sm.files_extracted ?? 0} ไฟล์${sm.files_skipped ? ` · ข้ามไฟล์ที่ทำไว้แล้ว ${sm.files_skipped}` : ''} · เปิดโฟลเดอร์แล้วกดรันเกม .exe ได้เลย`;
    } else if (j.status === 'cancelled') {
      phase = 'cancelled'; ptext = 'หยุดไว้กลางทาง';
      psub = `ทำไว้แล้ว ${j.filesDone || 0} ไฟล์ · ไฟล์ที่เขียนเสร็จไม่หาย กด “ทำงานต่อ” ได้เลย`;
    } else {
      phase = 'failed'; ptext = 'หยุดก่อนแตกครบ';
      psub = 'ไฟล์ที่ทำไว้ยังอยู่ · แก้ปัญหาแล้วกด “ลองอีกครั้ง” ได้เลย';
    }
    el.runPhase.dataset.phase = phase;
    el.runPhaseText.textContent = ptext;
    el.runPhaseSub.textContent = psub;

    const pct = j.status === 'done' ? 1 : (j.total > 0 ? Math.min(1, (j.written || 0) / j.total) : 0);
    const pn = pct * 100;
    const ptxt = j.status === 'done' || pn >= 99.95 ? '100' : pn >= 10 ? String(Math.floor(pn)) : pn.toFixed(1);
    el.runPct.innerHTML = `${ptxt}<span class="unit">%</span>`;
    el.runFill.style.width = (pct * 100).toFixed(2) + '%';
    document.title = j.status === 'running'
      ? `${ptxt}% · ${ptext} — streamunzip`
      : `${ptext} — streamunzip`;

    const s = j.summary;
    if (j.status === 'running' || j.status === 'cancelled') {
      el.runBytes.textContent = `${fmtB(j.written || 0)} / ${fmtB(j.total || 0)}`;
      const sp = speedOf(j);
      el.runSpeed.textContent = (j.status === 'running' && sp > 0) ? `${fmtB(sp)}/s` : '';
      el.runEta.textContent = (j.status === 'running' && sp > 0 && j.total > j.written) ? `เหลืออีก ~${fmtDur((j.total - j.written) / sp)}` : '';
      el.runCurrent.textContent = j.status === 'running'
        ? (j.current ? '▸ ' + j.current + (j.currentSize ? '  ·  ' + fmtB(j.currentSize) : '') : (j.total ? 'กำลังเตรียมไฟล์เกมถัดไป…' : 'กำลังอ่านรายการไฟล์เกม…'))
        : (j.dest || '');
    } else if (j.status === 'done' && s) {
      el.runBytes.textContent = `${s.files_extracted || 0} ไฟล์ใหม่ · ${fmtB(s.bytes_extracted || 0)}`;
      el.runSpeed.textContent = s.elapsed > 0 ? `${fmtB((s.bytes_extracted || 0) / s.elapsed)}/s เฉลี่ย` : '';
      el.runEta.textContent = `ใช้เวลา ${fmtDur(s.elapsed || 0)}`;
      el.runCurrent.textContent = '→ ' + (j.dest || '');
    } else {
      el.runBytes.textContent = `${fmtB(j.written || 0)} / ${fmtB(j.total || 0)}`;
      el.runSpeed.textContent = '';
      el.runEta.textContent = '';
      el.runCurrent.textContent = j.dest || '';
    }

    const elapsed = j.status === 'running'
      ? (Date.now() - j.startedAt) / 1000
      : (s && s.elapsed !== undefined ? s.elapsed : Math.max(0, ((j.finishedAt || Date.now()) - j.startedAt) / 1000));
    el.runElapsed.textContent = fmtDur(elapsed);

    /* stats */
    const lvl = freeLevel(j);
    el.stFree.textContent = fmtB(j.free);
    el.stFree.className = 'v' + lvl;
    el.stFreeSub.textContent = `ต่ำสุดระหว่างทาง ${fmtB(j.minFree)} · reserve ${fmtB(j.reserve)}`;
    const frac = (j.freeStart && j.freeStart > 0 && j.free !== null && j.free !== undefined) ? Math.max(0, Math.min(1, j.free / j.freeStart)) : 1;
    el.stFreeBar.style.width = (frac * 100).toFixed(1) + '%';
    el.stFreeBar.className = 'meter-fill' + lvl;
    const tick = (j.freeStart && j.freeStart > 0) ? Math.max(0, Math.min(1, j.reserve / j.freeStart)) : 0;
    el.stFreeTick.style.left = (tick * 100).toFixed(1) + '%';

    el.stReclaimed.textContent = fmtB(j.reclaimed || 0);
    el.stReclaimedSub.textContent = s && s.archive_removed
      ? 'archive ถูกลบแล้วทั้งไฟล์'
      : (j.archiveOnDisk !== null && j.archiveOnDisk !== undefined ? `archive เหลือบนดิสก์ ${fmtB(j.archiveOnDisk)}` : 'ยังไม่มีการคืนพื้นที่');

    el.stFiles.textContent = `${j.filesDone || 0} / ${j.filesTotal || 0}`;
    el.stFilesSub.textContent = j.filesSkipped
      ? `รวม ${j.filesSkipped} ไฟล์ที่ทำไว้ก่อนหน้า${j.entries ? ` · ${j.entries} entries ในงานนี้` : ''}`
      : `จากทั้งหมด ${j.filesTotal || 0} ไฟล์ในงานนี้${j.entries ? ` · ${j.entries} entries` : ''}`;

    el.stWritten.textContent = fmtB(j.written || 0);
    el.stWrittenSub.textContent = `จาก ${fmtB(j.total || 0)} ที่ต้องเขียน${j.neededExtra ? ` · ต้องใช้เพิ่ม ${fmtB(j.neededExtra)}` : ''}`;

    /* error card */
    if (j.error) {
      const e = j.error;
      const cancelled = j.status === 'cancelled';
      el.runError.hidden = false;
      el.runError.className = 'card error-card' + (cancelled ? ' cancelled' : '');
      const title = cancelled ? 'หยุดงานไว้แล้ว' : (KIND_TITLE[e.kind] || KIND_TITLE.unknown);
      let nums = '';
      if (e.kind === 'disk' && e.available !== null && e.available !== undefined) {
        nums = `<div class="error-nums"><span class="pill">ว่างตอนหยุด <b>${fmtB(e.available)}</b></span><span class="pill">ต้องมี <b>${fmtB(e.required)}</b></span><span class="pill">reserve <b>${fmtB(e.reserve)}</b></span></div>`;
      }
      const msg = cancelled
        ? `หยุด${j.current ? `ที่ไฟล์: ${j.current}` : 'ตามคำสั่ง'}\nไฟล์ที่ตรวจ CRC แล้วถูกเก็บไว้ครบ · ไฟล์ที่กำลังเขียน (.part) ถูกลบทิ้งอัตโนมัติ`
        : (e.message || '');
      el.runError.innerHTML = `<div class="error-head"><span class="warn-ic">${ic(cancelled ? 'stop' : 'warn')}</span><div><div class="error-title">${esc(title)}</div><div class="error-kind">${esc(cancelled ? 'cancelled' : (e.kind || 'error'))}</div></div></div>
        <pre class="error-msg">${esc(msg)}</pre>${nums}<div class="error-hint">${esc(e.hint || '')}</div>`;
    } else {
      el.runError.hidden = true;
      el.runError.innerHTML = '';
    }

    /* log */
    if (S.logDirty) {
      const box = el.runLog;
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
      box.innerHTML = S.log.length
        ? S.log.map((r) => `<div class="row ${r.kind}"><span class="t">${r.t}</span><span class="ic">${LOG_IC[r.kind] || '·'}</span><span class="tx">${esc(r.text)}</span></div>`).join('')
        : '<div class="log-empty">รอเหตุการณ์แรก…</div>';
      el.logCount.textContent = S.log.length ? `${S.log.length} รายการ` : '';
      if (nearBottom) box.scrollTop = box.scrollHeight;
      S.logDirty = false;
    }
  }

  /* ---------------------------------------------------------------- job control */
  function closeSSE() {
    if (S.es) { try { S.es.close(); } catch (_) { /* */ } S.es = null; }
  }

  function attachSSE(id) {
    closeSSE();
    S.evSeq = 0;
    let es;
    try { es = new EventSource(`/api/events?job=${encodeURIComponent(id)}&after=0`); } catch (_) { return; }
    S.es = es;
    es.onmessage = (e) => { let ev; try { ev = JSON.parse(e.data); } catch (_) { return; } onEvent(ev); };
    es.addEventListener('end', () => { closeSSE(); afterStreamEnd(); });
    es.onerror = () => { /* the polling watchdog takes over */ };
  }

  async function pollJob() {
    if (!S.jobId || !S.job) return;
    try {
      const r = await api(`/api/job?id=${encodeURIComponent(S.jobId)}&after=${S.evSeq}`);
      if (r && r.ok && Array.isArray(r.events)) r.events.forEach(onEvent);
      if (r && r.ok && r.job && TERMINAL.includes(r.job.status) && S.job && !TERMINAL.includes(S.job.status)) {
        await afterStreamEnd();
      }
    } catch (_) { /* server may be gone; ignore */ }
  }

  async function afterStreamEnd() {
    if (!S.jobId || !S.job) return;
    await pollJob();
    if (S.job && S.job.status === 'running') {
      // stream closed without a terminal event: confirm against the server once more
      try {
        const r = await api(`/api/job?id=${encodeURIComponent(S.jobId)}&after=${S.evSeq}`);
        if (r && r.job && TERMINAL.includes(r.job.status)) {
          if (!S.job.error && S.job.status === 'running') {
            S.job.status = r.job.status;
            if (r.job.status === 'failed') S.job.error = { kind: r.job.error_kind || 'unknown', message: r.job.error || 'unknown error', hint: r.job.hint || '' };
          }
        }
      } catch (_) { /* ignore */ }
    }
    S.cancelRequested = false;
    scheduleRender();
  }

  function enterRun(id) {
    S.view = 'run';
    S.jobId = id;
    S.job = newJob(id);
    if (S.archive) { S.job.archive = S.archive; S.job.dest = S.dest; S.job.mode = S.mode; }
    S.log = [];
    S.logDirty = true;
    S.cancelRequested = false;
    scheduleRender();
    attachSSE(id);
  }

  function backToSetup() {
    closeSSE();
    S.view = 'setup';
    S.jobId = null;
    S.job = null;
    S.log = [];
    S.logDirty = false;
    S.cancelRequested = false;
    document.title = BASE_TITLE;
    if (S.archive) inspect();
    else { S.inspect = null; S.inspectError = ''; scheduleRender(); }
  }

  async function startJob() {
    if (!S.archive || !S.dest) { toast('เลือกไฟล์ .zip และโฟลเดอร์ปลายทางก่อน', 'err'); return; }
    try {
      const r = await api('/api/start', {
        archive: S.archive, dest: S.dest, mode: S.mode, reserve: S.reserve,
        delete_source: S.mode === 'keep' && S.deleteSource, resume: S.resumeFlag
      });
      enterRun(r.id);
    } catch (e) {
      if (e.status === 409 && e.payload && e.payload.active) {
        toast('มีงานกำลังทำงานอยู่ — แสดงงานนั้นให้แล้ว');
        enterRun(e.payload.active);
      } else {
        toast(e.message || 'เริ่มงานไม่สำเร็จ', 'err');
      }
    }
  }

  async function cancelJob() {
    if (!S.job || S.job.status !== 'running') return;
    S.cancelRequested = true;
    scheduleRender();
    try { await api('/api/cancel', { id: S.jobId }); }
    catch (e) { S.cancelRequested = false; scheduleRender(); toast(e.message || 'หยุดงานไม่สำเร็จ', 'err'); }
  }

  async function reveal() {
    const path = (S.job && S.job.dest) || S.dest;
    if (!path) { toast('ยังไม่มีโฟลเดอร์ให้เปิด', 'err'); return; }
    try {
      const r = await api('/api/reveal', { path });
      if (!r.ok) toast(r.error || 'เปิดโฟลเดอร์ไม่ได้', 'err');
    } catch (e) { toast(e.message || 'เปิดโฟลเดอร์ไม่ได้', 'err'); }
  }

  async function shutdown() {
    const running = S.job && S.job.status === 'running';
    const msg = running
      ? 'มีงานกำลังทำงานอยู่ — ปิดโปรแกรมตอนนี้จะหยุดงานทันที (ทำต่อได้ภายหลังเมื่อเปิดใหม่) ยืนยันหรือไม่?'
      : 'ปิด streamunzip UI?';
    if (!confirm(msg)) return;
    try { await api('/api/shutdown', {}); } catch (_) { /* server may close first */ }
    closeSSE();
    document.body.innerHTML = '<div style="min-height:100vh;display:grid;place-items:center;font-family:system-ui,sans-serif;color:#cfd5e2;background:#06070a;text-align:center;padding:24px">ปิดโปรแกรมแล้ว — ปิดแท็บนี้ได้เลย</div>';
  }

  /* ---------------------------------------------------------------- inspect */
  function queueInspect(delay = 260) {
    clearTimeout(S.inspectTimer);
    S.inspectTimer = setTimeout(inspect, delay);
  }

  async function inspect() {
    if (!S.archive) {
      S.inspect = null; S.inspectError = ''; S.inspectLoading = false;
      S.inspectSeq++;
      scheduleRender();
      return;
    }
    const seq = ++S.inspectSeq;
    S.inspectLoading = true;
    S.inspectError = '';
    scheduleRender();
    try {
      const r = await api('/api/inspect', { archive: S.archive, dest: S.dest, reserve: S.reserve });
      if (seq !== S.inspectSeq) return;
      if (!r.ok) {
        S.inspect = null;
        S.inspectError = (r.error || 'ตรวจสอบไม่ผ่าน') + (r.hint ? ' — ' + r.hint : '');
      } else {
        S.inspect = r;
        S.inspectError = '';
        if (r.plans) {
          const cur = r.plans[S.mode];
          const other = S.mode === 'reverse' ? 'keep' : 'reverse';
          const o = r.plans[other];
          if (cur && cur.error && o && !o.error) {
            const bad = S.mode;
            S.mode = other;
            if (other !== 'keep') S.deleteSource = false;
            savePrefs();
            toast(`สลับเป็นโหมด ${modeLabel(other)} ให้อัตโนมัติ เพราะโหมด ${modeLabel(bad)} ใช้ไม่ได้กับงานนี้`);
          }
        }
      }
    } catch (e) {
      if (seq !== S.inspectSeq) return;
      S.inspect = null;
      S.inspectError = (e && e.message) || 'เชื่อมต่อเซิร์ฟเวอร์ไม่ได้';
    }
    if (seq !== S.inspectSeq) return;
    S.inspectLoading = false;
    scheduleRender();
  }

  function applyArchive(p) {
    p = String(p || '').trim();
    if (p === S.archive) return;
    S.archive = p;
    S.inspect = null;
    S.inspectError = '';
    savePrefs();
    if (p) inspect(); else scheduleRender();
  }
  function setMode(m) {
    if (m !== 'reverse' && m !== 'keep') return;
    if (S.mode === m) return;
    S.mode = m;
    if (m !== 'keep') S.deleteSource = false;
    savePrefs();
    scheduleRender();
  }
  function setReserve(n) {
    if (!Number.isFinite(n) || n < 0) return;
    if (n === S.reserve) return;
    S.reserve = n;
    savePrefs();
    scheduleRender();
    queueInspect(200);
  }

  /* ---------------------------------------------------------------- modal browser */
  async function openModal(kind) {
    S.modal = { kind, data: null };
    el.brTitle.textContent = kind === 'archive' ? 'เลือกไฟล์ .zip' : 'เลือกโฟลเดอร์ปลายทาง';
    el.brChoose.hidden = kind !== 'folder';
    el.browser.hidden = false;
    const start = kind === 'archive' ? (S.archive || S.dest || '') : (S.dest || '');
    await brLoad(start);
    el.brInput.focus();
  }
  function closeModal() {
    S.modal = null;
    el.browser.hidden = true;
  }
  async function brLoad(path) {
    if (!S.modal) return;
    let r;
    try { r = await api('/api/fs?path=' + encodeURIComponent(path || '')); }
    catch (e) { toast(e.message || 'เปิดโฟลเดอร์ไม่ได้', 'err'); return; }
    if (!r.ok) {
      toast(r.error || 'เปิดโฟลเดอร์ไม่ได้', 'err');
      if (!S.modal.data) closeModal();
      return;
    }
    if (!S.modal) return;
    S.modal.data = r;
    el.brInput.value = r.path;
    renderModal();
  }
  function renderModal() {
    const m = S.modal;
    if (!m || !m.data) return;
    const d = m.data;
    el.brRoots.innerHTML = (d.roots || []).map((r) =>
      `<button type="button" class="chip ${r.path === d.path ? 'on' : ''}" data-act="br-open" data-kind="dir" data-path="${esc(r.path)}">${esc(r.name)}</button>`
    ).join('');
    el.brUp.disabled = !d.parent;
    const rows = [];
    (d.dirs || []).forEach((x) => rows.push(
      `<button type="button" class="br-row dir" data-act="br-open" data-kind="dir" data-path="${esc(x.path)}">${ic('folder')}<span class="nm">${esc(x.name)}</span><span class="sz">›</span></button>`
    ));
    if (m.kind === 'archive') (d.files || []).forEach((x) => rows.push(
      `<button type="button" class="br-row zip" data-act="br-open" data-kind="file" data-path="${esc(x.path)}">${ic('file')}<span class="nm">${esc(x.name)}</span><span class="sz">${fmtB(x.size)}</span></button>`
    ));
    el.brList.innerHTML = rows.length
      ? rows.join('')
      : `<div class="br-empty">${m.kind === 'archive' ? 'ไม่มีโฟลเดอร์หรือไฟล์ .zip ในโฟลเดอร์นี้' : 'ไม่มีโฟลเดอร์ย่อยในโฟลเดอร์นี้ — กด “เลือกโฟลเดอร์นี้” ได้เลย'}</div>`;
    el.brList.scrollTop = 0;
    el.brFree.textContent = d.free !== null && d.free !== undefined ? `ว่าง ${fmtB(d.free)}` : '';
    el.brChoose.disabled = m.kind !== 'folder';
  }
  function chooseArchive(path) {
    closeModal();
    S.archive = path;
    S.inspect = null;
    S.inspectError = '';
    savePrefs();
    inspect();
  }
  function chooseFolder() {
    if (!S.modal || !S.modal.data) return;
    S.dest = S.modal.data.path;
    closeModal();
    savePrefs();
    inspect();
  }

  /* ---------------------------------------------------------------- toasts */
  function toast(msg, kind) {
    const d = document.createElement('div');
    d.className = 'toast' + (kind === 'err' ? ' err' : '');
    d.textContent = msg;
    el.toasts.appendChild(d);
    setTimeout(() => { d.classList.add('out'); setTimeout(() => d.remove(), 260); }, 4600);
  }

  /* ---------------------------------------------------------------- events */
  document.addEventListener('click', (e) => {
    const t = e.target.closest('[data-act]');
    if (!t) return;
    const act = t.dataset.act;
    switch (act) {
      case 'pick-archive': openModal('archive'); break;
      case 'pick-dest': openModal('folder'); break;
      case 'set-mode': setMode(t.dataset.mode); break;
      case 'set-reserve': setReserve(Number(t.dataset.reserve)); break;
      case 'start': startJob(); break;
      case 'cancel': cancelJob(); break;
      case 'reveal': reveal(); break;
      case 'again':
        if (S.job && S.job.status === 'done') backToSetup(); else startJob();
        break;
      case 'back': backToSetup(); break;
      case 'shutdown': shutdown(); break;
      case 'modal-close': closeModal(); break;
      case 'br-up': brLoad((S.modal && S.modal.data && S.modal.data.parent) || ''); break;
      case 'br-go': brLoad(el.brInput.value); break;
      case 'br-choose': chooseFolder(); break;
      case 'br-open':
        if (t.dataset.kind === 'dir') brLoad(t.dataset.path);
        else if (S.modal && S.modal.kind === 'archive') chooseArchive(t.dataset.path);
        break;
      default: break;
    }
  });

  el.archPath.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); el.archPath.blur(); } });
  el.archPath.addEventListener('change', () => applyArchive(el.archPath.value));
  el.destInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); el.destInput.blur(); } });
  el.destInput.addEventListener('change', () => {
    const v = el.destInput.value.trim();
    if (v === S.dest) return;
    S.dest = v;
    savePrefs();
    inspect();
  });
  el.reserveInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); el.reserveInput.blur(); } });
  el.reserveInput.addEventListener('change', () => {
    const v = parseSize(el.reserveInput.value);
    if (v === null || v <= 0) {
      toast('ขนาดไม่ถูกต้อง — ตัวอย่าง: 512M, 1G, 768M', 'err');
      el.reserveInput.value = '';
      renderDest();
      return;
    }
    el.reserveInput.value = '';
    setReserve(v);
  });
  el.swDelete.addEventListener('change', () => { S.deleteSource = el.swDelete.checked; savePrefs(); scheduleRender(); });
  el.swResume.addEventListener('change', () => { S.resumeFlag = el.swResume.checked; savePrefs(); scheduleRender(); });
  el.brInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); brLoad(el.brInput.value); } });
  el.browser.addEventListener('mousedown', (e) => { if (e.target === el.browser) closeModal(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && S.modal) closeModal();
    if (e.key === 'Enter' && S.modal && document.activeElement === el.brInput) { e.preventDefault(); brLoad(el.brInput.value); }
  });

  /* ---------------------------------------------------------------- boot */
  function initTimers() {
    setInterval(() => {
      if (S.view === 'run' && S.job && S.job.status === 'running') scheduleRender();
    }, 400);
    setInterval(() => {
      if (S.view === 'run' && S.jobId && (!S.es || S.es.readyState !== 1)) pollJob();
    }, 1300);
  }

  async function init() {
    loadPrefs();
    el.destInput.value = S.dest || '';
    el.archPath.value = S.archive || '';
    render();
    initTimers();
    try {
      S.env = await api('/api/state');
    } catch (e) {
      toast('เชื่อมต่อเซิร์ฟเวอร์ไม่ได้: ' + (e.message || ''), 'err');
      return;
    }
    renderHeader();
    if (S.env.active) {
      enterRun(S.env.active);
      return;
    }
    if (S.archive) inspect(); else scheduleRender();
  }

  init();
})();
