import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const HTML_PATH = new URL('../mcp/style_studio_app.html', import.meta.url);
const SCHEMA_PATH = new URL('../schema/style_dimensions.json', import.meta.url);
const rawHtml = fs.readFileSync(HTML_PATH, 'utf8');
const authoritativeSchema = JSON.parse(fs.readFileSync(SCHEMA_PATH, 'utf8'));
const plain = (v) => JSON.parse(JSON.stringify(v));

function extractAppScript(html) {
  const bodyIdx = html.indexOf('<body');
  assert.ok(bodyIdx !== -1, 'HTML must contain <body>');
  const scriptStart = html.indexOf('<script>', bodyIdx);
  const scriptEnd = html.lastIndexOf('</script>');
  assert.ok(scriptStart !== -1 && scriptEnd > scriptStart, 'HTML must contain inline app <script>');
  return html.slice(scriptStart + '<script>'.length, scriptEnd);
}

function createFakeElement(id = '', tagName = 'DIV') {
  const classes = new Set();
  const listeners = new Map();
  const attrs = new Map();
  let _className = '';
  const syncClassesFromString = (str) => {
    classes.clear();
    for (const token of String(str || '').trim().split(/\s+/).filter(Boolean)) {
      classes.add(token);
    }
    _className = Array.from(classes).join(' ');
  };
  const syncStringFromClasses = () => {
    _className = Array.from(classes).join(' ');
  };
  const el = {
    id,
    tagName: tagName.toUpperCase(),
    parentNode: null,
    children: [],
    innerHTML: '',
    textContent: '',
    value: '',
    href: '',
    download: '',
    disabled: false,
    dataset: {},
    style: {},
    _clicked: 0,
    _selected: 0,
    _focused: 0,
    _removed: 0,
    get className() {
      return _className;
    },
    set className(val) {
      syncClassesFromString(val);
    },
    getAttribute(name) {
      if (attrs.has(name)) return attrs.get(name);
      if (name === 'id') return el.id || null;
      if (name === 'class') return _className || null;
      if (name.startsWith('data-')) {
        const camel = name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return camel in el.dataset ? String(el.dataset[camel]) : null;
      }
      return null;
    },
    setAttribute(name, val) {
      const str = String(val);
      attrs.set(name, str);
      if (name === 'id') el.id = str;
      if (name === 'class') syncClassesFromString(str);
      if (name.startsWith('data-')) {
        const camel = name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        el.dataset[camel] = str;
      }
    },
    matches(selector) {
      if (!selector || typeof selector !== 'string') return false;
      const parts = selector.split(',').map((s) => s.trim()).filter(Boolean);
      return parts.some((part) => {
        let rest = part;
        const tagMatch = rest.match(/^([a-zA-Z][a-zA-Z0-9_-]*)/);
        if (tagMatch) {
          if (el.tagName !== tagMatch[1].toUpperCase()) return false;
          rest = rest.slice(tagMatch[0].length);
        }
        while (rest.length > 0) {
          if (rest.startsWith('#')) {
            const m = rest.match(/^#([a-zA-Z0-9_-]+)/);
            if (!m || el.id !== m[1]) return false;
            rest = rest.slice(m[0].length);
          } else if (rest.startsWith('.')) {
            const m = rest.match(/^\.([a-zA-Z0-9_-]+)/);
            if (!m || !classes.has(m[1])) return false;
            rest = rest.slice(m[0].length);
          } else if (rest.startsWith('[')) {
            const m = rest.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]/);
            if (!m) return false;
            const [, attr, expected] = m;
            const val = el.getAttribute(attr);
            if (val === null || val === undefined) return false;
            if (expected !== undefined && val !== expected) return false;
            rest = rest.slice(m[0].length);
          } else {
            return false;
          }
        }
        return true;
      });
    },
    closest(selector) {
      let cur = el;
      while (cur) {
        if (typeof cur.matches === 'function' && cur.matches(selector)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    classList: {
      add: (...cs) => { cs.forEach((c) => classes.add(c)); syncStringFromClasses(); },
      remove: (...cs) => { cs.forEach((c) => classes.delete(c)); syncStringFromClasses(); },
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) classes.delete(c);
          else classes.add(c);
        } else if (force) {
          classes.add(c);
        } else {
          classes.delete(c);
        }
        syncStringFromClasses();
      },
      contains: (c) => classes.has(c),
    },
    addEventListener(evt, fn) {
      if (!listeners.has(evt)) listeners.set(evt, []);
      listeners.get(evt).push(fn);
    },
    async dispatchEvent(evt, payload = {}) {
      const fns = listeners.get(evt) || [];
      for (const fn of fns) {
        await fn(payload);
      }
    },
    focus() { el._focused++; },
    select() { el._selected++; },
    click() { el._clicked++; },
    remove() {
      el._removed++;
      if (el.parentNode && Array.isArray(el.parentNode.children)) {
        const idx = el.parentNode.children.indexOf(el);
        if (idx >= 0) el.parentNode.children.splice(idx, 1);
      }
      el.parentNode = null;
    },
    appendChild(child) {
      if (child && typeof child === 'object') {
        child.parentNode = el;
        el.children.push(child);
      }
      return child;
    },
  };
  return el;
}

function loadAppContext({
  mcpAppMock = null,
  fetchMock = null,
  studioToken = undefined,
  metaToken = undefined,
  hostCapsMock = null,
  clipboardWriteMock = null,
  execCommandMock = null,
  initialLocalStorage = null,
} = {}) {
  const script = extractAppScript(rawHtml);
  const elements = new Map();
  const allNodes = [];
  const registerNode = (el) => {
    allNodes.push(el);
    return el;
  };
  const getEl = (id) => {
    if (!elements.has(id)) {
      const el = registerNode(createFakeElement(id));
      elements.set(id, el);
    }
    return elements.get(id);
  };

  // Pre-register static interactive elements present in style_studio_app.html
  for (const tab of ['library', 'export']) {
    const b = registerNode(createFakeElement('', 'BUTTON'));
    b.className = 'main-tab';
    b.setAttribute('data-tab', tab);
  }
  for (const exp of ['profile', 'cli']) {
    const b = registerNode(createFakeElement('', 'BUTTON'));
    b.className = 'exp-tab';
    b.setAttribute('data-exp', exp);
  }
  for (const mode of ['chart', 'math', 'arch']) {
    const b = registerNode(createFakeElement('', 'BUTTON'));
    b.className = 'sc-mode-btn';
    b.setAttribute('data-scmode', mode);
  }
  if (metaToken !== undefined) {
    const m = registerNode(createFakeElement('', 'META'));
    m.setAttribute('name', 'studio-token');
    m.setAttribute('content', metaToken);
  }

  const lsStore = new Map();
  if (initialLocalStorage && typeof initialLocalStorage === 'object') {
    for (const [k, v] of Object.entries(initialLocalStorage)) {
      lsStore.set(k, String(v));
    }
  }
  const localStorage = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => { lsStore.set(k, String(v)); },
    removeItem: (k) => { lsStore.delete(k); },
    _store: lsStore,
  };

  const docListeners = new Map();
  const createdElements = [];
  const execCommandCalls = [];
  const body = createFakeElement('body', 'BODY');
  const document = {
    getElementById: getEl,
    querySelector: (sel) => allNodes.find((n) => n.matches(sel)) || null,
    querySelectorAll: (sel) => allNodes.filter((n) => n.matches(sel)),
    createElement: (tag) => {
      const el = createFakeElement('', tag);
      createdElements.push(el);
      return el;
    },
    body,
    execCommand: (cmd) => {
      execCommandCalls.push(cmd);
      return execCommandMock ? execCommandMock(cmd) : true;
    },
    addEventListener(evt, fn) {
      if (!docListeners.has(evt)) docListeners.set(evt, []);
      docListeners.get(evt).push(fn);
    },
    async dispatchEvent(evt, payload = {}) {
      const fns = docListeners.get(evt) || [];
      for (const fn of fns) {
        await fn(payload);
      }
    },
  };

  const windowObj = {
    parent: null,
  };
  windowObj.parent = windowObj; // default: standalone mode
  if (studioToken !== undefined) {
    windowObj.__STUDIO_TOKEN__ = studioToken;
  }

  const clipboardCalls = [];
  const blobCalls = [];
  const revokedUrls = [];
  const warnCalls = [];
  const scheduledTimers = [];
  const wrappedSetTimeout = (fn, ms, ...args) => {
    const entry = { fn, ms, args, cleared: false };
    scheduledTimers.push(entry);
    const id = setTimeout(() => {
      if (!entry.cleared) fn(...args);
    }, ms);
    if (ms >= 500 && typeof id.unref === 'function') id.unref();
    entry.id = id;
    return id;
  };
  const wrappedClearTimeout = (id) => {
    const entry = scheduledTimers.find((t) => t.id === id);
    if (entry) entry.cleared = true;
    clearTimeout(id);
  };
  const sandboxConsole = {
    log: (...a) => console.log(...a),
    error: (...a) => console.error(...a),
    warn: (...a) => { warnCalls.push(a); },
  };

  const sandbox = {
    window: windowObj,
    document,
    localStorage,
    navigator: {
      clipboard: {
        writeText: async (txt) => {
          clipboardCalls.push(txt);
          if (clipboardWriteMock) return clipboardWriteMock(txt);
        },
      },
    },
    Blob,
    URL: {
      createObjectURL: (blob) => {
        const url = `blob:fake-url-${blobCalls.length}`;
        blobCalls.push({ blob, url });
        return url;
      },
      revokeObjectURL: (url) => {
        revokedUrls.push(url);
      },
    },
    AbortSignal,
    setTimeout: wrappedSetTimeout,
    clearTimeout: wrappedClearTimeout,
    console: sandboxConsole,
    fetch: fetchMock || (async () => ({ ok: false, status: 404, json: async () => ({}) })),
  };

  // Expose internal declarations cleanly onto sandbox.__api for testing
  const instrumented = `${script}
;globalThis.__api = {
  CATEGORIES,
  CANVASES,
  ACCENTS,
  ALL_DIMS,
  PRESETS,
  DIVERGING_PALETTE: typeof DIVERGING_PALETTE !== 'undefined' ? DIVERGING_PALETTE : undefined,
  initStoragePromise: typeof initStoragePromise !== 'undefined' ? initStoragePromise : undefined,
  get state() { return state; },
  set state(v) { state = v; },
  get customStyles() { return customStyles; },
  set customStyles(v) { customStyles = v; },
  get mcpApp() { return mcpApp; },
  set mcpApp(v) { mcpApp = v; },
  get hostCaps() { return hostCaps; },
  set hostCaps(v) { hostCaps = v; },
  get hasLocalApi() { return hasLocalApi; },
  set hasLocalApi(v) { hasLocalApi = v; },
  get compareHold() { return compareHold; },
  set compareHold(v) { compareHold = v; },
  get mutationSeq() { return typeof mutationSeq !== 'undefined' ? mutationSeq : undefined; },
  escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : undefined,
  normalizeDimensions: typeof normalizeDimensions === 'function' ? normalizeDimensions : undefined,
  withTimeout: typeof withTimeout === 'function' ? withTimeout : undefined,
  validateStyleNameClient: typeof validateStyleNameClient === 'function' ? validateStyleNameClient : undefined,
  shellQuote: typeof shellQuote === 'function' ? shellQuote : undefined,
  localApiHeaders: typeof localApiHeaders === 'function' ? localApiHeaders : undefined,
  SCENE_RENDERERS: typeof SCENE_RENDERERS !== 'undefined' ? SCENE_RENDERERS : undefined,
  MAX_HISTORY: typeof MAX_HISTORY !== 'undefined' ? MAX_HISTORY : undefined,
  resolveTokens,
  heatColor,
  smoothPath,
  applyHydration,
  initStorage,
  selectPreset,
  selectCustom,
  pushDims,
  hasUnsavedChanges,
  renderSceneBody,
  renderStage,
  renderHeader: typeof renderHeader === 'function' ? renderHeader : undefined,
  renderNavTabs: typeof renderNavTabs === 'function' ? renderNavTabs : undefined,
  renderPresetGrid: typeof renderPresetGrid === 'function' ? renderPresetGrid : undefined,
  renderCustomList: typeof renderCustomList === 'function' ? renderCustomList : undefined,
  renderInspector: typeof renderInspector === 'function' ? renderInspector : undefined,
  renderExportPanel: typeof renderExportPanel === 'function' ? renderExportPanel : undefined,
  renderUI,
  renderAll,
  persistCustomStyle,
  deleteCustomStyle,
  saveCurrentCustom,
  createCustomFromCurrent,
  applyCurrentStyle,
  setCmp,
};
`;

  const ctx = vm.createContext(sandbox);
  vm.runInContext(instrumented, ctx, { filename: 'style_studio_app.html' });

  if (mcpAppMock) {
    sandbox.__api.mcpApp = mcpAppMock;
  }
  if (hostCapsMock) {
    sandbox.__api.hostCaps = hostCapsMock;
  }
  return {
    api: sandbox.__api,
    elements,
    localStorage,
    getEl,
    document,
    windowObj,
    createdElements,
    clipboardCalls,
    execCommandCalls,
    blobCalls,
    revokedUrls,
    warnCalls,
    scheduledTimers,
  };
}

test('CR-02: escapeHtml neutralizes XSS payloads and handles non-strings', () => {
  const { api } = loadAppContext();
  assert.equal(typeof api.escapeHtml, 'function', 'escapeHtml helper must exist');
  assert.equal(
    api.escapeHtml('<img src=x onerror="alert(\'xss\')">&'),
    '&lt;img src=x onerror=&quot;alert(&#39;xss&#39;)&quot;&gt;&amp;'
  );
  assert.equal(api.escapeHtml(null), '');
  assert.equal(api.escapeHtml(undefined), '');
  assert.equal(api.escapeHtml(42), '42');
});

test('CR-08: normalizeDimensions merges partial 12-dim data and rejects invalid/XSS values', () => {
  const { api } = loadAppContext();
  assert.equal(typeof api.normalizeDimensions, 'function', 'normalizeDimensions helper must exist');

  const defaults = api.PRESETS[0].dimensions;
  // Old 12-dim payload missing audioMood
  const old12 = { ...api.PRESETS[2].dimensions };
  delete old12.audioMood;
  const norm12 = api.normalizeDimensions(old12);
  assert.equal(norm12.canvas, 'warm-paper');
  assert.equal(norm12.audioMood, defaults.audioMood);
  assert.equal(Object.keys(norm12).length, Object.keys(api.ALL_DIMS).length);

  // Malformed / XSS payload
  const poisoned = {
    canvas: '<script>alert(1)</script>',
    accent: 12345,
    typography: null,
    chartPalette: ['evil'],
    backdrop: 'nonexistent-backdrop',
    density: 'compact', // valid
  };
  const normPoison = api.normalizeDimensions(poisoned);
  assert.equal(normPoison.canvas, defaults.canvas);
  assert.equal(normPoison.accent, defaults.accent);
  assert.equal(normPoison.typography, defaults.typography);
  assert.equal(normPoison.chartPalette, defaults.chartPalette);
  assert.equal(normPoison.backdrop, defaults.backdrop);
  assert.equal(normPoison.density, 'compact');

  // Null / non-object input
  assert.deepEqual(api.normalizeDimensions(null), defaults);
  assert.deepEqual(api.normalizeDimensions('bad'), defaults);
  assert.deepEqual(api.normalizeDimensions([]), defaults);
});

test('CR-08: resolveTokens never throws on missing or malformed dimensions', () => {
  const { api } = loadAppContext();
  const r1 = api.resolveTokens({ typography: null, canvas: 999, chartPalette: {} });
  assert.ok(r1.c && r1.d && r1.accent && r1.displayFont);
  assert.equal(typeof r1.d.typography, 'string');
  assert.equal(r1.d.typography.toUpperCase(), api.PRESETS[0].dimensions.typography.toUpperCase());

  const r2 = api.resolveTokens(api.PRESETS[2].dimensions); // warm-paper (light)
  assert.equal(r2.c.isLight, true);
  assert.equal(r2.accent, api.ACCENTS['editorial-red'].light);
});

test('heatColor and smoothPath produce valid outputs', () => {
  const { api } = loadAppContext();
  const rSeq = api.resolveTokens({ ...api.PRESETS[0].dimensions, chartPalette: 'sequential' });
  assert.match(api.heatColor(0.8, rSeq), /^rgba\(\d+,\d+,\d+,0\.\d+\)$/);

  const rDiv = api.resolveTokens({ ...api.PRESETS[0].dimensions, chartPalette: 'diverging' });
  assert.match(api.heatColor(0.9, rDiv), /^rgba\(244,63,94,/);
  assert.match(api.heatColor(0.1, rDiv), /^rgba\(56,189,248,/);

  const rCat = api.resolveTokens({ ...api.PRESETS[0].dimensions, chartPalette: 'categorical' });
  assert.equal(api.heatColor(0.9, rCat), rCat.series[0]);

  const path = api.smoothPath([[0, 0], [50, 40], [100, 10]]);
  assert.ok(path.startsWith('M 0 0 C '), `Unexpected smoothPath: ${path}`);
  assert.ok(path.endsWith('100 10'));
});

test('CR-02: XSS payloads in profileName, customStyles, and dimensions are neutralized in rendered HTML', () => {
  const { api, getEl } = loadAppContext();
  const xssName = '<img src=x onerror=alert(1)>';
  const xssAttr = '" onclick="alert(2)';

  api.applyHydration({
    customStyles: [
      { name: xssName, dimensions: { typography: '<script>evil()</script>', canvas: 'obsidian' } },
      { name: xssAttr, dimensions: { accent: '"><svg onload=alert(3)>' } },
    ],
    activeStyle: {
      name: xssName,
      dimensions: {
        typography: '<svg onload=alert(4)>',
        chartPalette: '"><script>alert(5)</script>',
        accent: 'electric-blue',
        backdrop: '"><img src=x>',
        density: '"><img src=y>',
      },
    },
  });

  const customHtml = getEl('customList').innerHTML;
  const bannerHtml = getEl('inspectorBanner').innerHTML;
  const dimsHtml = getEl('inspectorDims').innerHTML;

  assert.ok(!customHtml.includes('<img src=x'), 'customList must escape HTML tags');
  assert.ok(!customHtml.includes('" onclick="alert(2)'), 'customList must escape attribute quotes');
  assert.ok(customHtml.includes('&lt;img src=x onerror=alert(1)&gt;'), 'customList should contain escaped name');
  assert.ok(!bannerHtml.includes('<img src=x'), 'inspectorBanner must escape profileName');
  assert.ok(!dimsHtml.includes('<script>'), 'inspectorDims must not contain raw script tags');

  // Render scenes that interpolate dimension values
  for (const scId of ['palette', 'typeface', 'heatmap', 'hudview', 'motionview', 'audioview']) {
    api.state.sceneId = scId;
    api.renderStage();
    const stageHtml = getEl('stageFrame').innerHTML;
    assert.ok(!stageHtml.includes('<script>'), `stageFrame (${scId}) must not contain raw script`);
    assert.ok(!stageHtml.includes('<svg onload='), `stageFrame (${scId}) must not contain raw svg onload`);
  }
});

test('CR-08: partial 12-dim hydration works without TypeError on all scenes', () => {
  const { api, getEl } = loadAppContext();
  const old12 = { ...api.PRESETS[1].dimensions };
  delete old12.audioMood;

  api.applyHydration({
    activeStyle: { name: 'legacy-12dim', dimensions: old12 },
  });

  assert.equal(api.state.dims.audioMood, api.PRESETS[0].dimensions.audioMood);
  api.state.sceneId = 'audioview';
  assert.doesNotThrow(() => api.renderStage());
  assert.ok(getEl('stageFrame').innerHTML.length > 0);
});

test('CR-13: SCENE_RENDERERS covers all 24 scenes and renders each cleanly', () => {
  const { api } = loadAppContext();
  assert.equal(typeof api.SCENE_RENDERERS, 'object', 'SCENE_RENDERERS registry map must exist');

  const allSceneIds = api.CATEGORIES.flatMap((c) => c.scenes.map((s) => s.id));
  assert.equal(allSceneIds.length, 24, 'Expected 24 total scenes across CATEGORIES');

  const tokens = api.resolveTokens(api.PRESETS[0].dimensions);
  for (const id of allSceneIds) {
    assert.equal(typeof api.SCENE_RENDERERS[id], 'function', `SCENE_RENDERERS missing scene: ${id}`);
    api.state.sceneId = id;
    const html = api.renderSceneBody(tokens);
    assert.equal(typeof html, 'string');
    assert.ok(html.trim().length > 20, `Scene ${id} rendered empty HTML`);
  }
});

test('CR-08: hasUnsavedChanges iterates Object.keys(ALL_DIMS) symmetrically', () => {
  const { api } = loadAppContext();
  api.selectCustom({ name: 'my-style', dimensions: api.PRESETS[0].dimensions });
  assert.equal(api.hasUnsavedChanges(), false);

  // Even if dims is missing a key that exists in savedDims
  delete api.state.dims.audioMood;
  assert.equal(api.hasUnsavedChanges(), true);
});

test('P2: pushDims deduplicates unchanged dims and caps history at MAX_HISTORY (100)', () => {
  const { api } = loadAppContext();
  assert.equal(api.MAX_HISTORY, 100);
  api.selectCustom({ name: 'hist-test', dimensions: api.PRESETS[0].dimensions });
  assert.equal(api.state.history.length, 1);

  // Pushing identical dims should not append history
  api.pushDims({ ...api.state.dims });
  assert.equal(api.state.history.length, 1);

  // Pushing 120 alternating changes should cap at 100
  for (let i = 0; i < 120; i++) {
    api.pushDims({ ...api.state.dims, density: i % 2 === 0 ? 'compact' : 'airy' });
  }
  assert.equal(api.state.history.length, 100);
  assert.equal(api.state.histIdx, 99);
});

test('CR-06: withTimeout resolves fast promises and rejects slow promises', async () => {
  const { api } = loadAppContext();
  assert.equal(typeof api.withTimeout, 'function', 'withTimeout must exist');
  const ok = await api.withTimeout(Promise.resolve('done'), 200, 'fast');
  assert.equal(ok, 'done');

  await assert.rejects(
    () => api.withTimeout(new Promise(() => {}), 30, 'slow-op'),
    /slow-op/
  );
});

test('CR-06: persistCustomStyle & deleteCustomStyle throw on MCP/HTTP failure without localStorage fallback', async () => {
  const failingMcp = {
    callServerTool: async () => ({ isError: true, structuredContent: { ok: false, error: 'disk full' } }),
  };
  const { api, localStorage } = loadAppContext({ mcpAppMock: failingMcp });

  await assert.rejects(
    () => api.persistCustomStyle({ name: 'test-save', dimensions: api.PRESETS[0].dimensions }),
    /disk full|保存失败|MCP/i
  );
  assert.equal(localStorage.getItem('evs_custom_styles_v3'), null, 'Must NOT silently fall back to localStorage on MCP error');

  await assert.rejects(
    () => api.deleteCustomStyle('test-save'),
    /disk full|删除失败|MCP/i
  );

  // HTTP failure test
  const { api: apiHttp, localStorage: lsHttp } = loadAppContext({
    fetchMock: async () => ({ ok: false, status: 500 }),
  });
  await apiHttp.initStoragePromise;
  apiHttp.hasLocalApi = true;
  await assert.rejects(
    () => apiHttp.persistCustomStyle({ name: 'http-fail', dimensions: apiHttp.PRESETS[0].dimensions }),
    /500/
  );
  assert.equal(lsHttp.getItem('evs_custom_styles_v3'), null, 'Must NOT fall back to localStorage on HTTP error');
});

test('P2 & CR-13: HTML hygiene, header apply button, and setCmp performance', () => {
  assert.ok(rawHtml.includes('id="btnHeaderApply"'), 'Top header must include compact ✓ 应用 button');
  assert.ok(!rawHtml.includes('key="${state.animTick}"'), 'Dead React key attribute must be removed');
  assert.ok(!rawHtml.includes('3-Tab'), 'Stale 3-Tab comment must be fixed');
  assert.ok(!rawHtml.includes('TAB 3:'), 'Stale TAB 3 comment must be fixed');
  assert.ok(rawHtml.includes('URL.revokeObjectURL'), 'Blob URL must be revoked');
  assert.ok(rawHtml.includes('clearTimeout(copyTimer)'), 'copyTimer must be cleared before setting new timeout');

  // setCmp should toggle compareIndicator and renderStage without rebuilding presetGrid
  const { api, getEl } = loadAppContext();
  api.renderAll();
  getEl('presetGrid').innerHTML = 'SENTINEL_PRESET_GRID';
  api.setCmp(true);
  assert.equal(getEl('presetGrid').innerHTML, 'SENTINEL_PRESET_GRID', 'setCmp must NOT rebuild presetGrid');
  assert.equal(getEl('compareIndicator').classList.contains('hidden'), false);
  api.setCmp(false);
  assert.equal(getEl('compareIndicator').classList.contains('hidden'), true);
});

test('CR-06: applyCurrentStyle enforces inFlight guard and surfaces errors without hanging', async () => {
  let calls = 0;
  let releaseCall;
  const slowMcp = {
    callServerTool: () => {
      calls++;
      return new Promise((resolve) => {
        releaseCall = () => resolve({ isError: true, structuredContent: { ok: false, error: 'write denied' } });
      });
    },
  };
  const { api, getEl } = loadAppContext({ mcpAppMock: slowMcp });
  await api.initStoragePromise;
  api.mcpApp = slowMcp;

  const p1 = api.applyCurrentStyle(false);
  const p2 = api.applyCurrentStyle(false); // should be ignored while inFlight
  assert.equal(calls, 1, 'inFlight guard must prevent concurrent apply calls');
  assert.equal(getEl('applyStatus').textContent, '正在应用...');

  releaseCall();
  await Promise.all([p1, p2]);

  assert.match(getEl('applyStatus').textContent, /write denied/);
  assert.match(getEl('storageHint').textContent, /write denied/);
});

test('CR-08: fileImport guards non-string obj.name and reports clear errors for invalid JSON or missing dimensions', async () => {
  const { api, getEl } = loadAppContext();
  await api.initStoragePromise;
  const fileInput = getEl('fileImport');

  // Missing dimensions
  const evMissing = {
    target: {
      value: 'bad.json',
      files: [{ name: 'bad.json', text: async () => JSON.stringify({ name: 'no-dims' }) }],
    },
  };
  await fileInput.dispatchEvent('change', evMissing);
  assert.match(getEl('storageHint').textContent, /缺少有效的 dimensions/);

  // Invalid JSON
  const evBroken = {
    target: {
      value: 'broken.json',
      files: [{ name: 'broken.json', text: async () => '{not valid json' }],
    },
  };
  await fileInput.dispatchEvent('change', evBroken);
  assert.match(getEl('storageHint').textContent, /导入失败/);

  // Non-string obj.name falls back to sanitized filename
  const evNumName = {
    target: {
      value: 'my-fallback.style.json',
      files: [{
        name: 'my-fallback.style.json',
        text: async () => JSON.stringify({ name: 9999, dimensions: { canvas: 'slate-dark' } }),
      }],
    },
  };
  await fileInput.dispatchEvent('change', evNumName);
  assert.equal(api.state.profileName, 'my-fallback');
  assert.equal(api.state.dims.canvas, 'slate-dark');
  assert.equal(api.state.dims.audioMood, api.PRESETS[0].dimensions.audioMood);
});

test('P1: saveCurrentCustom snapshots reqName/reqDims/reqSeq and does NOT overwrite state if switched or edited during await', async () => {
  let releaseSave;
  const savedCalls = [];
  const slowMcp = {
    callServerTool: (req) => {
      savedCalls.push(req);
      return new Promise((resolve) => {
        releaseSave = () => resolve({
          isError: false,
          structuredContent: { ok: true, customStyles: [{ name: req.arguments.name, dimensions: req.arguments.dimensions }] },
        });
      });
    },
  };
  const { api, getEl } = loadAppContext({ mcpAppMock: slowMcp });
  await api.initStoragePromise;
  api.mcpApp = slowMcp;

  // Case 1: User switches to a preset while save is in-flight
  const d1 = { ...api.PRESETS[0].dimensions, density: 'compact' };
  api.selectCustom({ name: 'custom-race-1', dimensions: api.PRESETS[0].dimensions });
  api.pushDims(d1);
  assert.equal(api.hasUnsavedChanges(), true);

  const savePromise1 = api.saveCurrentCustom();
  // User switches to PRESETS[2] before save resolves
  api.selectPreset(api.PRESETS[2]);
  assert.equal(api.state.isCustom, false);
  assert.equal(api.state.profileName, api.PRESETS[2].name);

  releaseSave();
  await savePromise1;

  assert.equal(api.state.isCustom, false, 'Must stay on switched preset');
  assert.equal(api.state.profileName, api.PRESETS[2].name, 'Must not revert profileName');
  assert.equal(api.state.dims.canvas, api.PRESETS[2].dimensions.canvas, 'Must NOT overwrite switched preset dims with stale reqDims');
  assert.equal(api.state.savedDims.canvas, api.PRESETS[2].dimensions.canvas, 'Must NOT overwrite switched preset savedDims with stale reqDims');
  assert.match(getEl('storageHint').textContent, /custom-race-1/, 'Success hint must reference reqName');

  // Case 2: User edits dims on same custom style while save is in-flight
  api.selectCustom({ name: 'custom-race-2', dimensions: api.PRESETS[0].dimensions }); // original density: 'airy'
  api.pushDims({ ...api.PRESETS[0].dimensions, density: 'compact' });
  const savePromise2 = api.saveCurrentCustom();
  // User edits density to 'balanced' (distinct from both original 'airy' and in-flight 'compact')
  api.pushDims({ ...api.state.dims, density: 'balanced' });
  assert.equal(api.state.dims.density, 'balanced');

  releaseSave();
  await savePromise2;

  assert.equal(api.state.dims.density, 'balanced', 'Must NOT revert live dims to stale reqDims');
  assert.equal(api.state.savedDims.density, 'airy', 'Must NOT overwrite savedDims when mutationSeq changed');
  assert.equal(api.hasUnsavedChanges(), true, 'Edited dims after save started must remain unsaved');
});

test('P1: applyCurrentStyle uses snapshotted reqName/reqDims for tool call, updateModelContext, sendMessage, and okMsg', async () => {
  let releaseApply;
  const toolCalls = [];
  const ctxCalls = [];
  const msgCalls = [];
  const slowMcp = {
    callServerTool: (req) => {
      toolCalls.push(req);
      return new Promise((resolve) => {
        releaseApply = () => resolve({ isError: false, structuredContent: { ok: true } });
      });
    },
    updateModelContext: async (arg) => { ctxCalls.push(arg); },
    sendMessage: async (arg) => { msgCalls.push(arg); },
  };
  const { api, getEl } = loadAppContext({
    mcpAppMock: slowMcp,
    hostCapsMock: { updateModelContext: {}, message: {} },
  });
  await api.initStoragePromise;
  api.mcpApp = slowMcp;
  api.hostCaps = { updateModelContext: {}, message: {} };

  const d1 = { ...api.PRESETS[0].dimensions, density: 'compact' };
  api.selectCustom({ name: 'snap-style', dimensions: d1 });

  const p = api.applyCurrentStyle(true);
  // Switch to another preset while apply is in-flight
  api.selectPreset(api.PRESETS[4]);
  assert.equal(api.state.profileName, api.PRESETS[4].name);

  releaseApply();
  await p;

  assert.equal(toolCalls.length, 1);
  assert.equal(toolCalls[0].arguments.name, 'snap-style');
  assert.equal(toolCalls[0].arguments.dimensions.density, 'compact');

  assert.equal(ctxCalls.length, 1);
  assert.match(ctxCalls[0].content[0].text, /snap-style/);
  assert.match(ctxCalls[0].content[0].text, /"density":"compact"/);
  assert.match(ctxCalls[0].content[0]._meta['com.google.antigravity/ui'].label, /snap-style/);

  assert.equal(msgCalls.length, 1);
  assert.match(msgCalls[0].content[0].text, /snap-style/);
  assert.doesNotMatch(msgCalls[0].content[0].text, new RegExp(api.PRESETS[4].name));

  assert.match(getEl('applyStatus').textContent, /snap-style/);
  assert.doesNotMatch(getEl('applyStatus').textContent, new RegExp(api.PRESETS[4].name));
});

test('P2: applyCurrentStyle surfaces warning when sendMessage fails instead of silent green success', async () => {
  const mcp = {
    callServerTool: async () => ({ isError: false, structuredContent: { ok: true } }),
    sendMessage: async () => { throw new Error('host disconnected'); },
  };
  const { api, getEl } = loadAppContext({
    mcpAppMock: mcp,
    hostCapsMock: { message: {} },
  });
  await api.initStoragePromise;
  api.mcpApp = mcp;
  api.hostCaps = { message: {} };

  await api.applyCurrentStyle(true);

  assert.match(getEl('applyStatus').textContent, /通知 Agent 失败/);
  assert.match(getEl('storageHint').textContent, /通知 Agent 失败/);
  assert.notEqual(getEl('applyStatus').style.color, 'var(--success)');
});

test('P2: hasLocalApi applyCurrentStyle calls POST /api/apply with X-Studio-Token, and styles API sends token', async () => {
  const requests = [];
  const fetchMock = async (url, opts = {}) => {
    requests.push({ url, opts });
    if (url === '/api/styles' && (!opts.method || opts.method === 'GET')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          styles: [{ name: 'local-one', dimensions: { canvas: 'obsidian' } }],
          activeStyle: { name: 'local-one', dimensions: { canvas: 'obsidian', density: 'compact' } },
        }),
      };
    }
    if (url === '/api/apply' && opts.method === 'POST') {
      return { ok: true, status: 200, json: async () => ({ ok: true, patchedProjectFile: '/tmp/proj/storyboard.json' }) };
    }
    if (url.startsWith('/api/styles')) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return { ok: false, status: 404, json: async () => ({}) };
  };

  const { api, getEl } = loadAppContext({ fetchMock, studioToken: 'secret-tok-123' });
  await api.initStoragePromise;

  assert.equal(api.hasLocalApi, true);
  // Tier 2 activeStyle hydration check
  assert.equal(api.state.profileName, 'local-one');
  assert.equal(api.state.dims.density, 'compact');

  getEl('projectDirInput').value = '/tmp/proj';
  await api.applyCurrentStyle(false);

  const applyReq = requests.find((r) => r.url === '/api/apply');
  assert.ok(applyReq, 'Expected POST /api/apply request');
  assert.equal(applyReq.opts.method, 'POST');
  assert.equal(applyReq.opts.headers['X-Studio-Token'], 'secret-tok-123');
  assert.equal(applyReq.opts.headers['Content-Type'], 'application/json');
  const body = JSON.parse(applyReq.opts.body);
  assert.equal(body.name, 'local-one');
  assert.equal(body.project_dir, '/tmp/proj');
  assert.equal(body.dimensions.density, 'compact');
  assert.match(getEl('applyStatus').textContent, /storyboard\.json/);

  // Verify POST /api/styles and DELETE /api/styles/:name include X-Studio-Token
  await api.persistCustomStyle({ name: 'saved-local', dimensions: api.PRESETS[0].dimensions });
  const postStyleReq = requests.find((r) => r.url === '/api/styles' && r.opts.method === 'POST');
  assert.equal(postStyleReq.opts.headers['X-Studio-Token'], 'secret-tok-123');

  await api.deleteCustomStyle('saved-local');
  const delStyleReq = requests.find((r) => r.url === '/api/styles/saved-local' && r.opts.method === 'DELETE');
  assert.equal(delStyleReq.opts.headers['X-Studio-Token'], 'secret-tok-123');

  // Verify meta[name="studio-token"] fallback
  const { api: apiMeta } = loadAppContext({ metaToken: 'meta-tok-999' });
  assert.equal(apiMeta.localApiHeaders(true)['X-Studio-Token'], 'meta-tok-999');
  assert.equal(apiMeta.localApiHeaders(true)['Content-Type'], 'application/json');
});

test('P2: Tier 3 localStorage QuotaExceededError throws instead of reporting fake success', async () => {
  const { api, localStorage } = loadAppContext();
  await api.initStoragePromise;
  api.mcpApp = null;
  api.hasLocalApi = false;
  localStorage.setItem = () => {
    const err = new Error('QuotaExceededError');
    err.name = 'QuotaExceededError';
    throw err;
  };
  await assert.rejects(
    () => api.persistCustomStyle({ name: 'quota-test', dimensions: api.PRESETS[0].dimensions }),
    /QuotaExceededError|存储空间|localStorage/i
  );
});

test('P2: validateStyleNameClient enforces backend rules & createCustomFromCurrent keeps modal open on failure', async () => {
  const { api, getEl } = loadAppContext();
  await api.initStoragePromise;
  assert.equal(typeof api.validateStyleNameClient, 'function');

  // Reject empty, pure symbols, reserved, builtin preset, >64 chars
  assert.equal(api.validateStyleNameClient('').ok, false);
  assert.equal(api.validateStyleNameClient('   ').ok, false);
  assert.equal(api.validateStyleNameClient('---___').ok, false);
  assert.equal(api.validateStyleNameClient('!!!').ok, false);
  assert.equal(api.validateStyleNameClient('active_style').ok, false);
  assert.equal(api.validateStyleNameClient('3b1b-theater').ok, false);
  assert.equal(api.validateStyleNameClient('economist-paper').ok, false);
  assert.equal(api.validateStyleNameClient('a'.repeat(65)).ok, false);

  // Accept valid and sanitize non-alnum to '-'
  const ok1 = api.validateStyleNameClient('my_custom-01');
  assert.equal(ok1.ok, true);
  assert.equal(ok1.name, 'my_custom-01');

  const ok2 = api.validateStyleNameClient('my style!');
  assert.equal(ok2.ok, true);
  assert.equal(ok2.name, 'my-style-');

  // Modal stays open when createCustomFromCurrent fails
  const modal = getEl('createModal');
  modal.classList.remove('hidden');
  getEl('modalNameInput').value = '3b1b-theater';
  await getEl('modalConfirm').dispatchEvent('click');
  assert.equal(modal.classList.contains('hidden'), false, 'Modal must stay open on validation error');

  // Modal closes when valid
  getEl('modalNameInput').value = 'valid-custom-name';
  await getEl('modalConfirm').dispatchEvent('click');
  assert.equal(modal.classList.contains('hidden'), true, 'Modal should close on valid creation');
  assert.equal(api.state.profileName, 'valid-custom-name');
});

test('P2: fileImport rejects > 1 MiB before reading text and auto-suffixes preset names with -custom', async () => {
  const { api, getEl } = loadAppContext();
  await api.initStoragePromise;
  const fileInput = getEl('fileImport');

  let textCalled = false;
  await fileInput.dispatchEvent('change', {
    target: {
      value: 'huge.json',
      files: [{
        name: 'huge.json',
        size: 1024 * 1024 + 1,
        text: async () => { textCalled = true; return '{}'; },
      }],
    },
  });
  assert.equal(textCalled, false, 'Must reject > 1 MiB file BEFORE calling f.text()');
  assert.match(getEl('storageHint').textContent, /1\s*MB|1\s*MiB|过大/i);

  // Preset name collision auto-appends -custom
  await fileInput.dispatchEvent('change', {
    target: {
      value: '3b1b-theater.style.json',
      files: [{
        name: '3b1b-theater.style.json',
        size: 512,
        text: async () => JSON.stringify({ name: '3b1b-theater', dimensions: api.PRESETS[0].dimensions }),
      }],
    },
  });
  assert.equal(api.state.isCustom, true);
  assert.equal(api.state.profileName, '3b1b-theater-custom');
});

test('P2: applyHydration marks deleted active custom style as unsaved draft', () => {
  const { api } = loadAppContext();
  api.applyHydration({
    customStyles: [{ name: 'other-custom', dimensions: api.PRESETS[0].dimensions }],
    activeStyle: { name: 'deleted-custom', dimensions: api.PRESETS[1].dimensions },
  });
  assert.equal(api.state.isCustom, true);
  assert.equal(api.state.profileName, 'deleted-custom');
  assert.equal(api.state.dims.canvas, api.PRESETS[1].dimensions.canvas);
  assert.equal(api.hasUnsavedChanges(), true, 'Deleted active custom style must show as unsaved');
});

test('P2: targeted rendering avoids rebuilding presetGrid and exportPre on dim edits via event delegation', async () => {
  const { api, getEl, document } = loadAppContext();
  assert.equal(typeof api.renderHeader, 'function');
  assert.equal(typeof api.renderNavTabs, 'function');
  assert.equal(typeof api.renderPresetGrid, 'function');
  assert.equal(typeof api.renderCustomList, 'function');
  assert.equal(typeof api.renderInspector, 'function');
  assert.equal(typeof api.renderExportPanel, 'function');

  api.selectCustom({ name: 'perf-style', dimensions: api.PRESETS[0].dimensions });
  api.state.activeTab = 'library';
  api.renderAll();

  getEl('presetGrid').innerHTML = 'PRESET_SENTINEL';
  getEl('exportPre').textContent = 'EXPORT_SENTINEL';

  // Simulate clicking a [data-dim] button via event delegation
  const dimBtn = document.createElement('button');
  dimBtn.dataset.dim = 'density';
  dimBtn.dataset.val = 'compact';
  await document.dispatchEvent('click', { target: dimBtn });

  assert.equal(api.state.dims.density, 'compact');
  assert.equal(getEl('presetGrid').innerHTML, 'PRESET_SENTINEL', 'Dim edit must NOT rebuild presetGrid');
  assert.equal(getEl('exportPre').textContent, 'EXPORT_SENTINEL', 'Dim edit while on library tab must NOT regenerate exportPre');
});

test('P2/P3: Hygiene — no stale 12 维 / 12D copy, no dead animTick, ext-apps provenance comment present', () => {
  assert.ok(!rawHtml.includes('12 维'), 'Stale "12 维" copy must be updated to "13 维"');
  assert.ok(!rawHtml.includes('12D'), 'Stale "12D" copy must be updated to "13D"');
  assert.ok(rawHtml.includes('13 维'), 'Expected updated "13 维" copy');
  assert.ok(rawHtml.includes('13D'), 'Expected updated "13D" copy');
  assert.ok(!rawHtml.includes('animTick'), 'Dead state.animTick must be removed');
  assert.match(rawHtml, /<!--[^\n]*@modelcontextprotocol\/ext-apps[^\n]*-->\s*<script>/, 'Expected provenance comment right before inlined ext-apps <script>');
});

test('R-09: ALL_DIMS, PRESETS, and 6-color diverging palette match authoritative schema/style_dimensions.json', () => {
  const { api } = loadAppContext();

  // 13 dimensions and exact enum values
  const uiDimKeys = Object.keys(api.ALL_DIMS);
  const schemaDimKeys = Object.keys(authoritativeSchema.validDimensions);
  assert.deepEqual(uiDimKeys, schemaDimKeys, 'ALL_DIMS keys must match schema/style_dimensions.json');
  assert.equal(uiDimKeys.length, 13, 'Must have exactly 13 dimensions');
  for (const key of schemaDimKeys) {
    const uiVals = Array.from(api.ALL_DIMS[key].options, (opt) => opt[0]);
    assert.deepEqual(uiVals, authoritativeSchema.validDimensions[key], `Dimension ${key} options must match schema`);
  }

  // 12 built-in presets
  const uiPresetNames = Array.from(api.PRESETS, (p) => p.name);
  assert.deepEqual(uiPresetNames, authoritativeSchema.builtinPresetNames, 'PRESETS names must match schema');
  assert.equal(uiPresetNames.length, 12, 'Must have exactly 12 built-in presets');

  // 6-color diverging palette on both dark and light canvas
  const expectedDiverging = authoritativeSchema.chartPalettes.diverging;
  assert.equal(expectedDiverging.length, 6);
  assert.deepEqual(api.DIVERGING_PALETTE ? Array.from(api.DIVERGING_PALETTE) : api.DIVERGING_PALETTE, expectedDiverging, 'DIVERGING_PALETTE must match 6-color schema');

  const darkDiv = api.resolveTokens({ ...api.PRESETS[0].dimensions, canvas: 'obsidian', chartPalette: 'diverging' });
  const lightDiv = api.resolveTokens({ ...api.PRESETS[2].dimensions, canvas: 'warm-paper', chartPalette: 'diverging' });
  assert.deepEqual(Array.from(darkDiv.series), expectedDiverging, 'Dark canvas diverging series must use authoritative 6-color palette');
  assert.deepEqual(Array.from(lightDiv.series), expectedDiverging, 'Light canvas diverging series must use authoritative 6-color palette');

  // All 24 scenes render cleanly with 6-color diverging palette
  for (const scId of Object.keys(api.SCENE_RENDERERS)) {
    api.state.sceneId = scId;
    const html = api.renderSceneBody(darkDiv);
    assert.ok(html.trim().length > 20, `Scene ${scId} failed to render with 6-color diverging palette`);
  }
});

test('R-21: initStoragePromise hook is exposed, no empty catch {} blocks, and corrupt localStorage warns cleanly', async () => {
  const appScript = extractAppScript(rawHtml);
  assert.doesNotMatch(appScript, /catch\s*\{\s*\}/, 'App script must not contain empty catch {} blocks');
  assert.doesNotMatch(appScript, /catch\s*\{\s*customStyles\s*=/, 'localStorage catch block must log a warning');

  const { api, warnCalls } = loadAppContext({
    initialLocalStorage: { evs_custom_styles_v3: '{corrupted json' },
  });
  assert.equal(typeof api.initStoragePromise?.then, 'function', 'initStoragePromise must be a Promise');
  await api.initStoragePromise;
  assert.deepEqual(plain(api.customStyles), []);
  assert.ok(warnCalls.length >= 1, 'Corrupted localStorage must emit console.warn');
});

test('R-41: Undo / Redo / Reset stack transitions and boundaries', async () => {
  const { api, getEl } = loadAppContext();
  await api.initStoragePromise;

  const baseDims = { ...api.PRESETS[0].dimensions };
  api.selectCustom({ name: 'undo-test', dimensions: baseDims });
  assert.equal(api.state.histIdx, 0);
  assert.equal(getEl('btnUndo').disabled, true);
  assert.equal(getEl('btnRedo').disabled, true);

  // Boundary: Undo at index 0 is a no-op
  await getEl('btnUndo').dispatchEvent('click');
  assert.equal(api.state.histIdx, 0);

  // Push two edits
  api.pushDims({ ...api.state.dims, density: 'compact' });
  api.pushDims({ ...api.state.dims, canvas: 'slate-dark' });
  assert.equal(api.state.history.length, 3);
  assert.equal(api.state.histIdx, 2);
  assert.equal(getEl('btnUndo').disabled, false);
  assert.equal(getEl('btnRedo').disabled, true);
  assert.equal(api.hasUnsavedChanges(), true);

  // Boundary: Redo at top of stack is a no-op
  await getEl('btnRedo').dispatchEvent('click');
  assert.equal(api.state.histIdx, 2);

  // Undo step 1 -> back to density: 'compact', original canvas
  await getEl('btnUndo').dispatchEvent('click');
  assert.equal(api.state.histIdx, 1);
  assert.equal(api.state.dims.density, 'compact');
  assert.equal(api.state.dims.canvas, baseDims.canvas);
  assert.equal(getEl('btnRedo').disabled, false);

  // Redo step 1 -> forward to slate-dark
  await getEl('btnRedo').dispatchEvent('click');
  assert.equal(api.state.histIdx, 2);
  assert.equal(api.state.dims.canvas, 'slate-dark');

  // Undo twice back to base, then push new edit -> truncates redo branch
  await getEl('btnUndo').dispatchEvent('click');
  await getEl('btnUndo').dispatchEvent('click');
  assert.equal(api.state.histIdx, 0);
  assert.equal(getEl('btnUndo').disabled, true);
  api.pushDims({ ...api.state.dims, motion: 'snappy' });
  assert.equal(api.state.history.length, 2);
  assert.equal(api.state.histIdx, 1);
  assert.equal(getEl('btnRedo').disabled, true);

  // Reset restores savedDims and clears unsaved state
  await getEl('btnReset').dispatchEvent('click');
  assert.deepEqual(plain(api.state.dims), plain(baseDims));
  assert.equal(api.hasUnsavedChanges(), false);
  assert.equal(getEl('btnReset').classList.contains('hidden'), true);
});

test('R-41: Copy JSON supports navigator.clipboard.writeText and falls back to execCommand("copy")', async () => {
  // Success path
  const ctxOk = loadAppContext();
  await ctxOk.api.initStoragePromise;
  ctxOk.api.state.activeTab = 'export';
  ctxOk.api.state.exportTab = 'profile';
  ctxOk.api.renderExportPanel();
  const expectedText = ctxOk.getEl('exportPre').textContent;
  assert.ok(expectedText.includes('"schemaVersion": "2.0"'));

  await ctxOk.getEl('btnCopyExport').dispatchEvent('click');
  assert.deepEqual(ctxOk.clipboardCalls, [expectedText]);
  assert.equal(ctxOk.execCommandCalls.length, 0);
  assert.equal(ctxOk.getEl('btnCopyExport').textContent, '已复制 ✓');

  // Fallback path when clipboard API rejects
  const ctxFallback = loadAppContext({
    clipboardWriteMock: async () => { throw new Error('clipboard denied'); },
  });
  await ctxFallback.api.initStoragePromise;
  ctxFallback.api.state.activeTab = 'export';
  ctxFallback.api.state.exportTab = 'profile';
  ctxFallback.api.renderExportPanel();
  const fallbackText = ctxFallback.getEl('exportPre').textContent;

  await ctxFallback.getEl('btnCopyExport').dispatchEvent('click');
  assert.deepEqual(ctxFallback.execCommandCalls, ['copy']);
  const ta = ctxFallback.createdElements.find((el) => el.tagName === 'TEXTAREA');
  assert.ok(ta, 'Fallback must create a temporary <textarea>');
  assert.equal(ta.value, fallbackText);
  assert.equal(ta._selected, 1);
  assert.equal(ta._removed, 1);
  assert.equal(ctxFallback.getEl('btnCopyExport').textContent, '已复制 ✓');
});

test('R-41: Download JSON creates Blob, triggers anchor download, and schedules URL revocation', async () => {
  const { api, getEl, createdElements, blobCalls, revokedUrls, scheduledTimers } = loadAppContext();
  await api.initStoragePromise;
  api.selectCustom({ name: 'dl-style', dimensions: api.PRESETS[1].dimensions });

  await getEl('btnDownloadJson').dispatchEvent('click');
  assert.equal(blobCalls.length, 1);
  const blobText = await blobCalls[0].blob.text();
  const parsed = JSON.parse(blobText);
  assert.equal(parsed.schemaVersion, '2.0');
  assert.equal(parsed.name, 'dl-style');
  assert.deepEqual(parsed.dimensions, plain(api.PRESETS[1].dimensions));

  const anchor = createdElements.find((el) => el.tagName === 'A');
  assert.ok(anchor, 'Download must create an <a> element');
  assert.equal(anchor.href, blobCalls[0].url);
  assert.equal(anchor.download, 'dl-style.style.json');
  assert.equal(anchor._clicked, 1);

  const revokeTimer = scheduledTimers.find((t) => t.ms === 1000 && !t.cleared);
  assert.ok(revokeTimer, 'Download must schedule URL.revokeObjectURL timer');
  revokeTimer.fn();
  assert.deepEqual(revokedUrls, [blobCalls[0].url]);
});

test('R-41: Modal keyboard events handle Enter (valid/invalid) and Escape', async () => {
  const { api, getEl } = loadAppContext();
  await api.initStoragePromise;

  const modal = getEl('createModal');
  const inp = getEl('modalNameInput');
  const errEl = getEl('modalError');

  // Enter with invalid builtin preset name keeps modal open and shows error
  modal.classList.remove('hidden');
  inp.value = '3b1b-theater';
  await inp.dispatchEvent('keydown', { key: 'Enter' });
  assert.equal(modal.classList.contains('hidden'), false, 'Invalid Enter must keep modal open');
  assert.equal(errEl.classList.contains('hidden'), false, 'Invalid Enter must display modalError');

  // Escape clears error and closes modal
  await inp.dispatchEvent('keydown', { key: 'Escape' });
  assert.equal(modal.classList.contains('hidden'), true, 'Escape must close modal');
  assert.equal(errEl.textContent, '', 'Escape must clear modalError');

  // Enter with valid name creates custom style and closes modal
  modal.classList.remove('hidden');
  inp.value = 'kbd-created-style';
  await inp.dispatchEvent('keydown', { key: 'Enter' });
  assert.equal(modal.classList.contains('hidden'), true, 'Valid Enter must close modal');
  assert.equal(api.state.isCustom, true);
  assert.equal(api.state.profileName, 'kbd-created-style');
});

test('R-40 & R-41: Fake DOM querySelectorAll and renderExportPanel (.main-tab & .exp-tab switching)', async () => {
  const { api, getEl, document } = loadAppContext();
  await api.initStoragePromise;

  // Verify real querySelectorAll works on .main-tab, .exp-tab, [data-...]
  const mainTabs = document.querySelectorAll('.main-tab');
  const expTabs = document.querySelectorAll('.exp-tab');
  assert.equal(mainTabs.length, 2, 'querySelectorAll(".main-tab") must find 2 tabs');
  assert.equal(expTabs.length, 2, 'querySelectorAll(".exp-tab") must find 2 export tabs');

  const exportTabBtn = document.querySelector('.main-tab[data-tab="export"]');
  const cliTabBtn = document.querySelector('.exp-tab[data-exp="cli"]');
  const profileTabBtn = document.querySelector('.exp-tab[data-exp="profile"]');
  assert.ok(exportTabBtn && cliTabBtn && profileTabBtn);

  // Switch to Export main tab via click delegation
  await document.dispatchEvent('click', { target: exportTabBtn });
  assert.equal(api.state.activeTab, 'export');
  assert.equal(getEl('panel-library').classList.contains('hidden'), true);
  assert.equal(getEl('panel-export').classList.contains('hidden'), false);
  assert.ok(exportTabBtn.className.includes('border-[var(--primary)]'), 'Active .main-tab must get active class');

  // Default exportTab is 'profile' -> valid JSON
  const profileJson = JSON.parse(getEl('exportPre').textContent);
  assert.equal(profileJson.schemaVersion, '2.0');
  assert.equal(profileJson.name, api.state.profileName);
  assert.deepEqual(profileJson.dimensions, plain(api.state.dims));
  assert.ok(profileTabBtn.className.includes('bg-[var(--primary)]'));
  assert.ok(!cliTabBtn.className.includes('bg-[var(--primary)]'));

  // Switch to CLI export tab via click delegation
  await document.dispatchEvent('click', { target: cliTabBtn });
  assert.equal(api.state.exportTab, 'cli');
  assert.ok(cliTabBtn.className.includes('bg-[var(--primary)]'));
  assert.ok(!profileTabBtn.className.includes('bg-[var(--primary)]'));
  assert.match(getEl('exportPre').textContent, new RegExp(`--style-profile ${api.state.profileName}`));
});

test('R-27: applyHydration validates activeStyle.name and renderExportPanel shell-quotes profileName', () => {
  const { api, getEl } = loadAppContext();
  assert.equal(typeof api.shellQuote, 'function', 'shellQuote helper must exist');

  // shellQuote leaves safe identifiers unquoted and POSIX single-quotes metacharacters
  assert.equal(api.shellQuote('economist-paper'), 'economist-paper');
  assert.equal(api.shellQuote(''), "''");
  assert.equal(api.shellQuote("bad; rm -rf /"), "'bad; rm -rf /'");
  assert.equal(api.shellQuote("a'b"), "'a'\\''b'");

  // applyHydration rejects invalid / reserved activeStyle.name and falls back safely
  api.applyHydration({
    activeStyle: { name: 'active_style', dimensions: api.PRESETS[0].dimensions },
  });
  assert.equal(api.state.profileName, 'active-style');

  api.applyHydration({
    activeStyle: { name: '!!!', dimensions: api.PRESETS[0].dimensions },
  });
  assert.equal(api.state.profileName, 'active-style');

  // applyHydration still allows built-in preset names
  api.applyHydration({
    activeStyle: { name: '3b1b-theater', dimensions: api.PRESETS[0].dimensions },
  });
  assert.equal(api.state.profileName, '3b1b-theater');
  assert.equal(api.state.isCustom, false);

  // CLI export command shell-quotes unsafe profileName
  api.state.activeTab = 'export';
  api.state.exportTab = 'cli';
  api.state.profileName = '$(whoami); id';
  api.renderExportPanel();
  assert.ok(
    getEl('exportPre').textContent.includes("--style-profile '$(whoami); id'"),
    `Expected shell-quoted profileName in CLI export, got: ${getEl('exportPre').textContent}`
  );
});

test('R-28: HTTP error JSON parsing, execCommand try/catch, and disabled buttons during inFlight', async () => {
  // 1. HTTP persistCustomStyle & deleteCustomStyle parse JSON error body
  const { api: apiHttp } = loadAppContext({
    fetchMock: async (url, opts = {}) => {
      if (url === '/api/styles' && opts.method === 'POST') {
        return { ok: false, status: 400, json: async () => ({ error: 'Invalid style name: reserved' }) };
      }
      if (url.startsWith('/api/styles/') && opts.method === 'DELETE') {
        return { ok: false, status: 403, json: async () => ({ error: 'CSRF token mismatch' }) };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    },
  });
  await apiHttp.initStoragePromise;
  apiHttp.hasLocalApi = true;

  await assert.rejects(
    () => apiHttp.persistCustomStyle({ name: 'bad', dimensions: apiHttp.PRESETS[0].dimensions }),
    /Invalid style name: reserved/
  );
  await assert.rejects(
    () => apiHttp.deleteCustomStyle('bad'),
    /CSRF token mismatch/
  );

  // 2. execCommand('copy') throwing is caught and textarea is removed
  const ctxCopy = loadAppContext({
    clipboardWriteMock: async () => { throw new Error('denied'); },
    execCommandMock: () => { throw new Error('execCommand unsupported'); },
  });
  await ctxCopy.api.initStoragePromise;
  ctxCopy.api.state.activeTab = 'export';
  ctxCopy.api.renderExportPanel();
  await ctxCopy.getEl('btnCopyExport').dispatchEvent('click');
  const ta = ctxCopy.createdElements.find((el) => el.tagName === 'TEXTAREA');
  assert.ok(ta && ta._removed === 1, 'Temporary textarea must be removed even if execCommand throws');
  assert.equal(ctxCopy.getEl('btnCopyExport').textContent, '复制失败');

  // 3. Primary action buttons are disabled while inFlight is true and re-enabled in finally
  let releaseApply;
  const slowMcp = {
    callServerTool: () => new Promise((resolve) => {
      releaseApply = () => resolve({ isError: false, structuredContent: { ok: true } });
    }),
  };
  const { api: apiBtn, getEl: getBtnEl } = loadAppContext({ mcpAppMock: slowMcp });
  await apiBtn.initStoragePromise;
  apiBtn.mcpApp = slowMcp;

  const p = apiBtn.applyCurrentStyle(false);
  assert.equal(getBtnEl('btnApplyNow').disabled, true, 'btnApplyNow must be disabled while inFlight');
  assert.equal(getBtnEl('btnHeaderApply').disabled, true, 'btnHeaderApply must be disabled while inFlight');
  assert.equal(getBtnEl('btnPrimaryAction').disabled, true, 'btnPrimaryAction must be disabled while inFlight');

  releaseApply();
  await p;
  assert.equal(getBtnEl('btnApplyNow').disabled, false, 'btnApplyNow must be re-enabled after completion');
  assert.equal(getBtnEl('btnHeaderApply').disabled, false, 'btnHeaderApply must be re-enabled after completion');
  assert.equal(getBtnEl('btnPrimaryAction').disabled, false, 'btnPrimaryAction must be re-enabled after completion');
});
