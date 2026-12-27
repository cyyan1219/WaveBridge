// WaveBridge viewer — same-origin HTTP API client (docs/CONTRACT.md §4).
// No dependencies, no build step. All endpoints are relative to the origin
// that served index.html (the `wavebridge view` server or web/mock/server.py).

export class ApiError extends Error {
  /**
   * @param {string} message human readable (Chinese where user-facing)
   * @param {{status?: number, code?: string, detail?: string, url?: string}} info
   */
  constructor(message, info = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = info.status ?? 0;
    this.code = info.code || '';
    this.detail = info.detail || '';
    this.url = info.url || '';
    this.isNetwork = this.status === 0;
  }
}

export class Api {
  constructor(base = '') {
    this.base = base.replace(/\/$/, '');
    this.isMock = false;
  }

  _url(path, params) {
    const qs = new URLSearchParams();
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v == null) continue;
        qs.set(k, Array.isArray(v) ? v.join(',') : String(v));
      }
    }
    const q = qs.toString();
    return `${this.base}${path}${q ? `?${q}` : ''}`;
  }

  async _request(path, { params, method = 'GET', body, signal } = {}) {
    const url = this._url(path, params);
    let res;
    try {
      res = await fetch(url, {
        method,
        cache: 'no-store',
        headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        signal,
      });
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      throw new ApiError('无法连接到 WaveBridge 后端服务', {
        status: 0, code: 'network_error', detail: String((err && err.message) || err), url,
      });
    }
    if (res.headers && res.headers.get && res.headers.get('X-WaveBridge-Mock')) this.isMock = true;

    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = null;
      }
    }
    const serverError = data && typeof data === 'object' ? data.error : null;
    if (!res.ok || (data && data.ok === false)) {
      let message;
      if (res.status === 413 || (data && data.code === 'too_many_changes')) {
        message = '窗口内变化过多（too_many_changes），无法加载该信号；请缩小时间范围后重试';
      } else if (res.status === 404) {
        message = `接口不存在或资源缺失（404）：${path}`;
      } else if (res.status >= 500) {
        message = `后端服务内部错误（${res.status}）${serverError ? `：${serverError}` : ''}`;
      } else {
        message = serverError || `请求失败（HTTP ${res.status}）`;
      }
      throw new ApiError(message, {
        status: res.status, code: (data && data.code) || '', detail: serverError || text.slice(0, 300), url,
      });
    }
    if (data == null) {
      throw new ApiError('后端返回了无法解析的响应（非 JSON）', { status: res.status, url, detail: text.slice(0, 200) });
    }
    return data;
  }

  getSession(signal) {
    return this._request('/api/session', { signal });
  }

  /** v0.29.0: non-blocking load-progress snapshot for the startup overlay. */
  getBoot(signal) {
    return this._request('/api/boot', { signal });
  }

  /** v0.29.0: every instantiation site of a module (double-click module name). */
  moduleSites(name, signal) {
    return this._request('/api/module/sites', { params: { name }, signal });
  }

  getSignals(q, signal) {
    return this._request('/api/signals', { params: q ? { q } : null, signal });
  }

  /** Design hierarchy: elaborated instances + module definition locations.
   *  Older backends / the mock server answer 404 → callers fall back to a
   *  scope tree derived from /api/signals. */
  getHierarchy(signal) {
    return this._request('/api/hierarchy', { signal });
  }

  getSourceIndex(file, signal) {
    return this._request('/api/source-index', { params: { file }, signal });
  }

  getCode(file, signal) {
    return this._request('/api/code', { params: { file }, signal });
  }

  /**
   * v0.7: code tracing — every occurrence of an identifier across the run's
   * sources (declaration first) plus the waveform signals it maps to.
   * @returns {Promise<{ok:boolean,text:string,file:string,occurrences:Array,signals:Array}>}
   */
  traceToken(text, file = '', line = 0, col = 0, signal) {
    return this._request('/api/trace', {
      params: { text, file: file || null, line: line || 0, col: col || 0 },
      signal,
    });
  }

  /**
   * v0.7: overwrite one source file of the current run (atomic write on the
   * server; the source index is rebuilt before the response returns).
   * @returns {Promise<{ok:boolean,file:string,bytes:number,lines:number,mtime:number,index_engine:string,tokens:number}>}
   */
  saveCode(file, text, signal) {
    return this._request('/api/code/save', { method: 'POST', body: { file, text }, signal });
  }

  /**
   * Changes for a set of ids in [start, end], with the value effective at
   * `start` as the first item of every series. Throws ApiError (status 413,
   * code "too_many_changes") when the server-side limit is exceeded.
   */
  getChanges(ids, start, end, max = 500000, signal) {
    return this._request('/api/wave/changes', {
      params: { ids: (ids || []).join(','), start, end, max },
      signal,
    });
  }

  /**
   * v0.12: windowed fetch for large (disk-backed) waveforms.  Asks the server
   * for the changes of `ids` in [start, end] and allows it to return a
   * bucket-wise overview (`budget` points per signal) instead of a 413.
   * Resolves to {series, counts, decimated, budget, storage}.
   */
  getWindow(ids, start, end, budget = 3000, signal) {
    return this._request('/api/wave/changes', {
      params: { ids: (ids || []).join(','), start, end, decimate: 1, budget, max: 10000000 },
      signal,
    });
  }

  /** v0.12: server-side numeric search over the full disk-backed series. */
  waveSearch(id, value, radix = 'hex', offset = 0, max = 200000, signal) {
    return this._request('/api/wave/search', { params: { id, value, radix, offset, max }, signal });
  }

  getStoreStats(signal) {
    return this._request('/api/wave/store', { signal });
  }

  getValues(ids, t, signal, opts = {}) {
    const params = { ids: (ids || []).join(','), t };
    if (opts && opts.cachedOnly) params.cached = 1;
    return this._request('/api/wave/value', { params, signal });
  }

  sample(ids, times, signal) {
    return this._request('/api/wave/sample', { method: 'POST', body: { ids, times }, signal });
  }

  getStats(ids, start, end, signal) {
    return this._request('/api/wave/stats', { params: { ids: (ids || []).join(','), start, end }, signal });
  }

  getLog({ tail = 500, grep = '', errorsOnly = false, all = false } = {}, signal) {
    // v0.11: `all: true` → /api/log?all=1 (every line, no tail cap).
    const params = all ? { all: 1 } : { tail };
    if (grep) params.grep = grep;
    if (errorsOnly) params.errors_only = 1;
    return this._request('/api/log', { params, signal });
  }

  openGtkwave(ids, launch = true, signal) {
    return this._request('/api/gtkwave', { method: 'POST', body: { ids, launch }, signal });
  }

  /* ---------------------------- v0.9 additions --------------------------- */

  /** Compile / build log of the current run (compile.log etc.). */
  getCompile(signal) {
    return this._request('/api/compile', { signal });
  }

  /**
   * v0.9 data-aware code trace: where did the value at `tick` come from?
   * Returns per-signal transition info + ranked assignment origins.
   */
  traceData(text, file = '', line = 0, col = 0, tick = null, signalPath = '', signal, opts = {}) {
    const params = { text, file: file || null, line: line || 0, col: col || 0 };
    if (tick != null) params.tick = tick;
    if (signalPath) params.signal = signalPath;
    if (opts && opts.instance) params.instance = opts.instance;
    if (opts && opts.legacy) params.legacy = 1;
    // v0.32.0: mode=static → source-only driver trace (never reads waveform values);
    // the two-phase flow jumps on it immediately, then refines with the dynamic one.
    if (opts && opts.mode) params.mode = opts.mode;
    // v0.34.0: opts.signal (AbortController) cancels a superseded trace fetch
    return this._request('/api/trace-data', { params, signal: signal || (opts && opts.signal) });
  }

  /* -------- v0.9 sidebar terminal (PowerShell on the host machine) ------- */
  termStart(cwd, signal, mode, size) {
    // v0.13: mode 'pty' → ConPTY interactive terminal (opencode / vim / top …)
    // v0.14.8: size = {cols, rows} — the xterm grid, so the PTY is born with
    // the right size (used to be a hard-coded 100x28 → wrapping / 错行)
    const body = {};
    if (cwd) body.cwd = cwd;
    if (mode) body.mode = mode;
    if (size && Number.isFinite(Number(size.cols)) && Number.isFinite(Number(size.rows))) {
      body.cols = Math.round(Number(size.cols));
      body.rows = Math.round(Number(size.rows));
    }
    return this._request('/api/term/start', { method: 'POST', body, signal });
  }

  termResize(id, cols, rows, signal) {
    return this._request('/api/term/resize', { method: 'POST', body: { id, cols, rows }, signal });
  }
  termInput(id, data, signal, raw = false) {
    // v0.13: raw=true → bytes are written to the ConPTY as-is (xterm.js keystrokes)
    return this._request('/api/term/input', { method: 'POST', body: raw ? { id, data, raw: true } : { id, data }, signal });
  }
  termOutput(id, since = 0, signal) {
    return this._request('/api/term/output', { params: { id, since }, signal });
  }
  termStop(id, signal) {
    return this._request('/api/term/stop', { method: 'POST', body: { id }, signal });
  }
  termWindow(cwd, signal) {
    return this._request('/api/term/window', { method: 'POST', body: cwd ? { cwd } : {}, signal });
  }

  /* --------------- v0.16 language / i18n --------------------------------- */
  languages(signal) {
    return this._request('/api/languages', { signal });
  }
  language(code, signal) {
    return this._request('/api/language', { params: { code }, signal });
  }
  languageSelect(code, signal) {
    return this._request('/api/language/select', { method: 'POST', body: { code }, signal });
  }

  /* --------------- v0.24 first-run onboarding (language + simulator) ----- */
  onboarding(signal) {
    return this._request('/api/onboarding', { signal });
  }
  onboardingComplete(body, signal) {
    return this._request('/api/onboarding/complete', { method: 'POST', body: body || {}, signal });
  }
  onboardingReset(signal) {
    return this._request('/api/onboarding/reset', { method: 'POST', body: {}, signal });
  }

  /* --------------- v0.15 simulator (compiler) settings ------------------- */
  simulators(signal) {
    return this._request('/api/simulators', { signal });
  }
  simulatorsSave(body, signal) {
    return this._request('/api/simulators/save', { method: 'POST', body, signal });
  }
  simulatorsScan(signal) {
    return this._request('/api/simulators/scan', { method: 'POST', signal });
  }

  /* --------------- v0.14 manual projects / convert / modcheck ------------ */
  projectUpdate(body, signal) {
    return this._request('/api/project/update', { method: 'POST', body: body || {}, signal });
  }

  projectOpen(path, extra = {}, signal) {
    return this._request('/api/project/open', { method: 'POST', body: Object.assign({ path }, extra || {}), signal });
  }

  /** v0.31.0: detach the loaded waveform (in-memory only) — then open another. */
  waveClose(signal) {
    return this._request('/api/wave/close', { method: 'POST', body: {}, signal });
  }

  getProjects(signal) {
    return this._request('/api/projects', { signal });
  }

  convertEngines(signal) {
    return this._request('/api/convert/engines', { signal });
  }

  convert(body, signal) {
    return this._request('/api/convert', { method: 'POST', body: body || {}, signal });
  }

  modcheck(signal) {
    return this._request('/api/modcheck', { signal });
  }
}
