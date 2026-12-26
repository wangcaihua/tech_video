import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const PLUGIN_ROOT = path.resolve(__dirname, '..');
const STARTER_DIR = path.join(
  PLUGIN_ROOT,
  'skills',
  'tech-video-production',
  'assets',
  'remotion-starter',
);
const STARTER_SRC = path.join(STARTER_DIR, 'src');

function findNodeModulesDir() {
  const candidates = [];
  if (process.env.REMOTION_NODE_REF) {
    candidates.push(path.join(process.env.REMOTION_NODE_REF, 'node_modules'));
  }
  candidates.push(path.join(STARTER_DIR, 'node_modules'));
  candidates.push(path.join(PLUGIN_ROOT, 'node_modules'));
  for (const p of (process.env.PATH ?? '').split(path.delimiter)) {
    if (p.endsWith(path.join('node_modules', '.bin'))) {
      candidates.push(path.dirname(p));
    }
  }
  for (const dir of candidates) {
    if (
      fs.existsSync(path.join(dir, 'react')) &&
      fs.existsSync(path.join(dir, 'react-dom')) &&
      fs.existsSync(path.join(dir, 'typescript', 'bin', 'tsc'))
    ) {
      return dir;
    }
  }
  throw new Error(`Could not locate node_modules containing react, react-dom, and typescript. Checked: ${candidates.join(', ')}`);
}

let tmpDir = '';
let React;
let renderToStaticMarkup;
let remotionMock;
let shared;
let themeMod;
let ShellHUD;
let ShotRenderer;
let resolveCompositionMetadata;
let TEMPLATE_REGISTRY;
let renderTemplate;

function makeBaseChapter(overrides = {}) {
  return {
    id: 'ch1',
    index: 1,
    title: 'Architecture Deep Dive',
    color: '#3B82F6',
    shotCount: 3,
    ...overrides,
  };
}

function makeBaseShot(overrides = {}) {
  return {
    id: 'shot-01',
    index: 1,
    chapterId: 'ch1',
    title: 'Sample Shot',
    sourceBadge: 'src/core.ts',
    template: 'title-hero',
    templateProps: {},
    audioFile: 'audio/shots/shot-01.wav',
    startFrame: 0,
    durationInFrames: 120,
    durationSec: 4,
    beatFrames: [0, 30, 60, 90],
    segments: [
      { index: 0, startSec: 0, endSec: 1, durationSec: 1, startFrame: 0, endFrame: 30, text: 'First beat narration' },
      { index: 1, startSec: 1, endSec: 2, durationSec: 1, startFrame: 30, endFrame: 60, text: 'Second beat narration' },
      { index: 2, startSec: 2, endSec: 3, durationSec: 1, startFrame: 60, endFrame: 90, text: 'Third beat narration' },
      { index: 3, startSec: 3, endSec: 4, durationSec: 1, startFrame: 90, endFrame: 120, text: 'Fourth beat narration' },
    ],
    ...overrides,
  };
}

function makeBaseStreamContext(overrides = {}) {
  const ch = makeBaseChapter();
  return {
    fps: 30,
    totalShots: 3,
    theme: 'dark-tech',
    chaptersMeta: [ch, { id: 'ch2', index: 2, title: 'Summary', color: '#10B981', shotCount: 2 }],
    shotPosInChapter: 0,
    ...overrides,
  };
}

before(() => {
  const nmDir = findNodeModulesDir();
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'remotion-components-ut-'));
  fs.writeFileSync(path.join(tmpDir, 'package.json'), JSON.stringify({ type: 'commonjs' }));

  const tmpNm = path.join(tmpDir, 'node_modules');
  fs.mkdirSync(tmpNm, { recursive: true });
  fs.symlinkSync(path.join(nmDir, 'react'), path.join(tmpNm, 'react'));
  fs.symlinkSync(path.join(nmDir, 'react-dom'), path.join(tmpNm, 'react-dom'));
  if (fs.existsSync(path.join(nmDir, '@types'))) {
    fs.symlinkSync(path.join(nmDir, '@types'), path.join(tmpNm, '@types'));
  }

  // Lightweight deterministic Remotion mock for SSR testing
  const remotionDir = path.join(tmpNm, 'remotion');
  fs.mkdirSync(remotionDir, { recursive: true });
  fs.writeFileSync(path.join(remotionDir, 'package.json'), JSON.stringify({ name: 'remotion', main: 'index.js', types: 'index.d.ts' }));
  fs.writeFileSync(
    path.join(remotionDir, 'index.d.ts'),
    `import type React from 'react';
export declare function useCurrentFrame(): number;
export declare function useVideoConfig(): { fps: number; width: number; height: number; durationInFrames: number };
export declare function interpolate(input: number, inputRange: readonly number[], outputRange: readonly number[], options?: { extrapolateLeft?: string; extrapolateRight?: string }): number;
export declare function spring(args: { frame: number; fps: number; config?: { damping?: number; stiffness?: number; mass?: number; overshootClamping?: boolean } }): number;
export declare const AbsoluteFill: React.FC<React.HTMLAttributes<HTMLDivElement>>;
export declare const Composition: React.FC<any>;
`,
  );
  fs.writeFileSync(
    path.join(remotionDir, 'index.js'),
    `
const React = require('react');

const state = { frame: 45, fps: 30, width: 1920, height: 1080, durationInFrames: 120, springOverride: undefined };

function __setRemotionState(patch) {
  Object.assign(state, patch);
}

function useCurrentFrame() {
  return state.frame;
}

function useVideoConfig() {
  return { fps: state.fps, width: state.width, height: state.height, durationInFrames: state.durationInFrames };
}

function interpolate(input, inputRange, outputRange, options = {}) {
  if (inputRange.length !== outputRange.length || inputRange.length < 2) {
    throw new Error('Invalid interpolate ranges');
  }
  const left = options.extrapolateLeft ?? 'extend';
  const right = options.extrapolateRight ?? 'extend';
  if (input <= inputRange[0]) {
    if (left === 'clamp') return outputRange[0];
  }
  const last = inputRange.length - 1;
  if (input >= inputRange[last]) {
    if (right === 'clamp') return outputRange[last];
  }
  let idx = 0;
  for (let i = 0; i < last; i++) {
    idx = i;
    if (input <= inputRange[i + 1]) break;
  }
  const x0 = inputRange[idx];
  const x1 = inputRange[idx + 1];
  const y0 = outputRange[idx];
  const y1 = outputRange[idx + 1];
  if (x1 === x0) return y1;
  const t = (input - x0) / (x1 - x0);
  return y0 + t * (y1 - y0);
}

function spring(args) {
  if (typeof state.springOverride === 'function') return state.springOverride(args);
  const { frame, fps = 30 } = args;
  if (frame <= 0) return 0;
  const dur = Math.max(1, Math.round(fps * 0.5));
  if (frame >= dur) return 1;
  const t = frame / dur;
  return 1 - Math.pow(1 - t, 3);
}

function AbsoluteFill({ children, style, ...rest }) {
  return React.createElement('div', { 'data-remotion': 'AbsoluteFill', style, ...rest }, children);
}

function Composition({ id }) {
  return React.createElement('div', { 'data-remotion': 'Composition', 'data-id': id });
}

module.exports = {
  __setRemotionState,
  useCurrentFrame,
  useVideoConfig,
  interpolate,
  spring,
  AbsoluteFill,
  Composition,
};
`,
  );

  const copiedSrc = path.join(tmpDir, 'src');
  fs.cpSync(STARTER_SRC, copiedSrc, { recursive: true });

  const filesToCompile = [
    path.join(copiedSrc, 'types.ts'),
    path.join(copiedSrc, 'theme.ts'),
    path.join(copiedSrc, 'utils', 'geometry.ts'),
    path.join(copiedSrc, 'utils', 'latexMathML.ts'),
    path.join(copiedSrc, 'utils', 'chartScale.ts'),
    path.join(copiedSrc, 'utils', 'continuity.ts'),
    path.join(copiedSrc, 'utils', 'sync.ts'),
    path.join(copiedSrc, 'scenes', 'custom', 'index.ts'),
    path.join(copiedSrc, 'components', 'ShellHUD.tsx'),
    path.join(copiedSrc, 'templates', 'shared.tsx'),
    path.join(copiedSrc, 'templates', 'BasicTemplates.tsx'),
    path.join(copiedSrc, 'templates', 'FlowAndCodeTemplates.tsx'),
    path.join(copiedSrc, 'templates', 'MathAndChartTemplates.tsx'),
    path.join(copiedSrc, 'templates', 'TemplateRegistry.tsx'),
    path.join(copiedSrc, 'Root.tsx'),
  ];

  const tscJs = path.join(nmDir, 'typescript', 'bin', 'tsc');
  execFileSync(
    process.execPath,
    [
      tscJs,
      '--target', 'ES2022',
      '--module', 'CommonJS',
      '--moduleResolution', 'node',
      '--jsx', 'react-jsx',
      '--esModuleInterop',
      '--skipLibCheck',
      '--rootDir', copiedSrc,
      '--outDir', tmpDir,
      ...filesToCompile,
    ],
    { stdio: 'pipe', cwd: tmpDir },
  );

  const req = createRequire(path.join(tmpDir, 'package.json'));
  React = req('react');
  ({ renderToStaticMarkup } = req('react-dom/server'));
  remotionMock = req('remotion');
  shared = req('./templates/shared.js');
  themeMod = req('./theme.js');
  ({ ShellHUD } = req('./components/ShellHUD.js'));
  ({ ShotRenderer, resolveCompositionMetadata } = req('./Root.js'));
  ({ TEMPLATE_REGISTRY, renderTemplate } = req('./templates/TemplateRegistry.js'));
});

after(() => {
  if (tmpDir && fs.existsSync(tmpDir)) {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

describe('shared.tsx helpers', () => {
  it('buildSmoothSvgPath handles 0, 1, 2, and 3+ points', () => {
    assert.equal(shared.buildSmoothSvgPath([]), '');
    assert.equal(shared.buildSmoothSvgPath([{ x: 10, y: 20 }]), 'M 10 20');
    assert.equal(shared.buildSmoothSvgPath([{ x: 0, y: 0 }, { x: 10, y: 20 }]), 'M 0 0 L 10 20');
    const multi = shared.buildSmoothSvgPath([
      { x: 0, y: 0 },
      { x: 50, y: 100 },
      { x: 100, y: 20 },
      { x: 150, y: 80 },
    ]);
    assert.ok(multi.startsWith('M 0 0 C '));
    assert.equal((multi.match(/ C /g) ?? []).length, 3);
  });

  it('stableTranslate suppresses sub-threshold jitter and formats non-zero axis transforms', () => {
    assert.equal(shared.stableTranslate('X', 0), undefined);
    assert.equal(shared.stableTranslate('Y', 0.2), undefined);
    assert.equal(shared.stableTranslate('Y', -0.2), undefined);
    assert.equal(shared.stableTranslate('X', 12.4), 'translateX(12.5px)');
    assert.equal(shared.stableTranslate('Y', -8), 'translateY(-8px)');
  });

  it('beatReveal progresses from 0 before trigger to 1 after trigger and handles empty beatFrames', () => {
    const palette = themeMod.getTheme('dark-tech');
    assert.equal(shared.beatReveal(0, 30, [30, 60], 1, palette), 0);
    assert.equal(shared.beatReveal(100, 30, [30, 60], 1, palette), 1);
    assert.equal(shared.beatReveal(50, 30, [], 2), 1);
  });

  it('stageStyleFor applies palette padding and gap', () => {
    const compact = themeMod.getTheme('dark-tech', undefined, { density: 'compact' });
    const airy = themeMod.getTheme('dark-tech', undefined, { density: 'airy' });
    assert.equal(shared.stageStyleFor(compact).left, 52);
    assert.equal(shared.stageStyleFor(compact).gap, 12);
    assert.equal(shared.stageStyleFor(airy).left, 104);
    assert.equal(shared.stageStyleFor(airy).gap, 24);
  });
});

describe('ShellHUD component', () => {
  it('renders full, minimal, and clean HUD modes with clock, badges, and progress bar', () => {
    const chapter = makeBaseChapter();
    const shot = makeBaseShot({ title: 'HUD Test Shot', sourceBadge: 'engine/main.go' });

    const fullHtml = renderToStaticMarkup(
      React.createElement(
        ShellHUD,
        {
          streamContext: makeBaseStreamContext({ styleDimensions: { hud: 'full', backdrop: 'grid' } }),
          shot,
          chapter,
          localFrame: 45,
        },
        React.createElement('div', null, 'StageBody'),
      ),
    );
    assert.ok(fullHtml.includes('CH.1 · Architecture Deep Dive'));
    assert.ok(fullHtml.includes('HUD Test Shot'));
    assert.ok(fullHtml.includes('engine/main.go'));
    assert.ok(fullHtml.includes('00:01 / 00:04'));
    assert.ok(fullHtml.includes('StageBody'));

    const minimalHtml = renderToStaticMarkup(
      React.createElement(
        ShellHUD,
        {
          streamContext: makeBaseStreamContext({ styleDimensions: { hud: 'minimal', backdrop: 'dots' } }),
          shot,
          chapter,
          localFrame: 45,
        },
        React.createElement('div', null, 'MinimalBody'),
      ),
    );
    assert.ok(minimalHtml.includes('CH.1 · Architecture Deep Dive'));
    assert.ok(minimalHtml.includes('01/3'));
    assert.ok(!minimalHtml.includes('00:01 / 00:04'));

    const cleanHtml = renderToStaticMarkup(
      React.createElement(
        ShellHUD,
        {
          streamContext: makeBaseStreamContext({ styleDimensions: { hud: 'clean', backdrop: 'spotlight' } }),
          shot,
          chapter,
          localFrame: 45,
        },
        React.createElement('div', null, 'CleanBody'),
      ),
    );
    assert.ok(!cleanHtml.includes('CH.1 · Architecture Deep Dive'));
    assert.ok(cleanHtml.includes('CleanBody'));
  });

  it('handles subtitle styles (cinema, pill, broadcast, none) and very short shots safely', () => {
    const chapter = makeBaseChapter();
    const shortShot = makeBaseShot({
      durationInFrames: 2,
      durationSec: 0.067,
      segments: [{ index: 0, startSec: 0, endSec: 0.067, durationSec: 0.067, startFrame: 0, endFrame: 2, text: 'Quick subtitle line' }],
    });

    for (const subStyle of ['cinema', 'pill', 'broadcast']) {
      const html = renderToStaticMarkup(
        React.createElement(
          ShellHUD,
          {
            streamContext: makeBaseStreamContext({ styleDimensions: { subtitle: subStyle, motion: 'snappy' } }),
            shot: shortShot,
            chapter,
            localFrame: 1,
          },
          React.createElement('span', null, 'ShortChild'),
        ),
      );
      assert.ok(html.includes('Quick subtitle line'), `Subtitle missing for style ${subStyle}`);
      assert.ok(!html.includes('NaN'), `NaN leaked in ShellHUD for style ${subStyle}`);
    }

    const hiddenSubHtml = renderToStaticMarkup(
      React.createElement(
        ShellHUD,
        {
          streamContext: makeBaseStreamContext({ styleDimensions: { subtitle: 'none' } }),
          shot: shortShot,
          chapter,
          localFrame: 1,
        },
        React.createElement('span', null, 'NoSub'),
      ),
    );
    assert.ok(!hiddenSubHtml.includes('Quick subtitle line'));
  });

  it('[R-15] skips ShellHUD fallback transition when shot specifies explicit transitionIn/transitionOut', () => {
    const chapter = makeBaseChapter();
    // Explicit transitionIn: 'cut' under slide theme must have opacity:1 and no translateX at frame 0
    const cutHtml = renderToStaticMarkup(
      React.createElement(
        ShellHUD,
        {
          streamContext: makeBaseStreamContext({ styleDimensions: { motion: 'snappy', hud: 'clean' } }),
          shot: makeBaseShot({ transitionIn: 'cut' }),
          chapter,
          localFrame: 0,
        },
        React.createElement('div', null, 'CutStage'),
      ),
    );
    assert.ok(!cutHtml.includes('translateX('), `Explicit cut must not get ShellHUD slide translateX: ${cutHtml}`);
    assert.ok(
      cutHtml.includes('opacity:1"><div>CutStage</div>'),
      `Explicit cut stage wrapper must have opacity:1 at frame 0: ${cutHtml}`,
    );
  });

  it('[R-16] guards fps <= 0, missing segments, and missing chaptersMeta in ShellHUD', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        ShellHUD,
        {
          streamContext: makeBaseStreamContext({ fps: 0, chaptersMeta: undefined, styleDimensions: { hud: 'full' } }),
          shot: makeBaseShot({ segments: undefined }),
          chapter: makeBaseChapter(),
          localFrame: 30,
        },
        React.createElement('div', null, 'GuardedHUD'),
      ),
    );
    assert.ok(html.includes('GuardedHUD'));
    assert.ok(!html.includes('NaN'));
    assert.ok(!html.includes('Infinity'));
  });
});

describe('ShotRenderer component', () => {
  it('composes ShellHUD, camera transform, transition, and template rendering', () => {
    remotionMock.__setRemotionState({ frame: 30, fps: 30 });
    const shot = makeBaseShot({
      template: 'title-hero',
      templateProps: { headline: 'Main Hero Title', subtitle: 'Subheading', tags: ['GPU', 'MathML'] },
      transitionIn: 'zoom-in',
      transitionOut: 'fade',
      camera: { fromScale: 1.0, toScale: 1.1, toX: -40, easing: 'smooth' },
    });
    const html = renderToStaticMarkup(
      React.createElement(ShotRenderer, {
        shot,
        chapter: makeBaseChapter(),
        streamContext: makeBaseStreamContext(),
        width: 1920,
        height: 1080,
      }),
    );
    assert.ok(html.includes('Main Hero Title'));
    assert.ok(html.includes('MathML'));
    assert.ok(html.includes('scale('));
  });

  it('handles omitted template fallback and unregistered custom shot safely', () => {
    remotionMock.__setRemotionState({ frame: 10, fps: 30 });
    const fallbackHtml = renderToStaticMarkup(
      React.createElement(ShotRenderer, {
        shot: makeBaseShot({ template: undefined, title: 'Fallback Title' }),
        chapter: makeBaseChapter(),
        streamContext: makeBaseStreamContext(),
        width: 1920,
        height: 1080,
      }),
    );
    assert.ok(fallbackHtml.includes('Fallback Title'));

    const customHtml = renderToStaticMarkup(
      React.createElement(ShotRenderer, {
        shot: makeBaseShot({ id: 'unregistered-custom-shot', template: 'custom' }),
        chapter: makeBaseChapter(),
        streamContext: makeBaseStreamContext(),
        width: 1920,
        height: 1080,
      }),
    );
    assert.ok(customHtml.includes('AbsoluteFill'));
    assert.ok(customHtml.includes('Missing Custom Shot Component'));
    assert.ok(customHtml.includes('unregistered-custom-shot'));
  });

  it('[R-16] validates and clamps malformed metadata in resolveCompositionMetadata', () => {
    const meta = resolveCompositionMetadata({
      shot: makeBaseShot({ durationInFrames: 0 }),
      chapter: makeBaseChapter(),
      streamContext: makeBaseStreamContext({ fps: -5 }),
      width: NaN,
      height: 0,
    });
    assert.ok(meta.durationInFrames >= 1);
    assert.ok(meta.fps > 0);
    assert.ok(meta.width > 0);
    assert.ok(meta.height > 0);
  });
});

describe('TEMPLATE_REGISTRY all 9 templates', () => {
  const EXPECTED_TEMPLATES = [
    'title-hero',
    'architecture-flow',
    'code-walkthrough',
    'comparison-split',
    'timeline-sequence',
    'metric-dashboard',
    'summary-takeaways',
    'formula-derivation',
    'data-chart',
  ];

  const NORMAL_PROPS = {
    'title-hero': { headline: 'Hero Title', subtitle: 'Subtitle text', tags: ['TagA', 'TagB'] },
    'architecture-flow': {
      nodes: [
        { id: 'a', label: 'Client', sub: 'HTTP/2', row: 0 },
        { id: 'b', label: 'Gateway', sub: 'Router', row: 0 },
        { id: 'c', label: 'Worker', sub: 'GPU', row: 0 },
        { id: 'd', label: 'Queue', sub: 'Kafka', row: 1 },
        { id: 'e', label: 'Storage', sub: 'S3', row: 1 },
      ],
      edges: [
        { from: 'a', to: 'b', label: 'req' },
        { from: 'b', to: 'd', label: 'enqueue' },
        { from: 'c', to: 'a', label: 'callback' },
      ],
    },
    'code-walkthrough': {
      filename: 'pipeline.ts',
      callout: 'Zero-drift mux',
      codeLines: [
        '// Comment line',
        'export async function renderShot(id: string) {',
        '  const count = 42;',
        '  const msg = "hello";',
        ...Array.from({ length: 16 }, (_, i) => `  const step${i} = compute(${i});`),
        '  return count;',
        '}',
      ],
      highlightRanges: [
        [1, 4],
        [12, 18],
      ],
    },
    'comparison-split': {
      leftTitle: 'Legacy',
      rightTitle: 'New',
      rows: [
        { label: 'Speed', left: '1x', right: '12x' },
        { label: 'Drift', left: '40ms', right: '0.0ms' },
      ],
    },
    'timeline-sequence': {
      actors: ['Producer', 'Broker', 'Consumer'],
      steps: [
        { from: 'Producer', to: 'Broker', label: 'Publish', badge: 'async' },
        { from: 'Broker', to: 'Broker', label: 'Persist WAL' },
        { from: 'Broker', to: 'Consumer', label: 'Deliver' },
      ],
    },
    'metric-dashboard': {
      metrics: [
        { label: 'Throughput', value: '12.4x', delta: '+1140%', detail: 'Metal GPU + VideoToolbox' },
        { label: 'A/V Drift', value: '0.0ms', detail: 'Exact mux' },
      ],
    },
    'summary-takeaways': {
      points: [
        'Simple string takeaway',
        { title: 'Structured takeaway', detail: 'With supporting detail text' },
      ],
    },
    'formula-derivation': {
      title: 'Attention Mechanism',
      steps: [
        { latex: '\\text{Attention}(Q,K,V) = \\operatorname{softmax}\\left(\\frac{QK^T}{\\sqrt{d_k}}\\right)V', label: 'Scaled Dot-Product', note: 'Core equation' },
        { latex: '\\sum_{i=1}^{n} \\alpha_i v_i', label: 'Weighted Sum' },
      ],
      variables: [
        { symbol: 'd_k', meaning: 'Key vector dimension' },
        { symbol: '\\alpha_i', meaning: 'Attention weight' },
      ],
    },
    'data-chart': {
      chartType: 'bar',
      title: 'Benchmark Comparison',
      xLabel: 'Pipeline',
      yLabel: 'Speedup',
      unit: 'x',
      categories: ['CPU', 'GPU', 'Cached'],
      series: [
        { name: 'v1', values: [-2, 4.5, 10] },
        { name: 'v2', values: [1, 8.2, 18] },
      ],
      referenceLine: { value: 5, label: 'Target' },
      annotations: [{ index: 2, seriesIndex: 1, text: 'Peak speedup' }],
    },
  };

  it('registers all 9 built-in templates', () => {
    assert.deepEqual(Object.keys(TEMPLATE_REGISTRY).sort(), [...EXPECTED_TEMPLATES].sort());
  });

  it('renders all 9 templates with normal props and empty/missing props without throwing', () => {
    remotionMock.__setRemotionState({ frame: 45, fps: 30 });
    const chapter = makeBaseChapter();

    for (const id of EXPECTED_TEMPLATES) {
      const normalHtml = renderToStaticMarkup(
        renderTemplate(id, {
          shot: makeBaseShot({ template: id, templateProps: NORMAL_PROPS[id] }),
          chapter,
          theme: 'dark-tech',
        }),
      );
      assert.ok(normalHtml.length > 40, `Template ${id} produced unexpectedly short markup`);
      assert.ok(!normalHtml.includes('NaN'), `Template ${id} rendered NaN with normal props`);

      const emptyHtml = renderToStaticMarkup(
        renderTemplate(id, {
          shot: makeBaseShot({ template: id, templateProps: undefined }),
          chapter,
          theme: 'dark-tech',
        }),
      );
      assert.ok(emptyHtml.length > 10, `Template ${id} failed to render with undefined templateProps`);
      assert.ok(!emptyHtml.includes('NaN'), `Template ${id} rendered NaN with empty props`);
    }
  });

  it('renders data-chart in line and area modes and across diverse styleDimensions', () => {
    remotionMock.__setRemotionState({ frame: 60, fps: 30 });
    const chapter = makeBaseChapter();
    const styleVariants = [
      { canvas: 'warm-paper', surface: 'borderless', diagramLine: 'minimal-thin', chartStyle: 'tufte-minimal', chartPalette: 'sequential' },
      { canvas: 'pure-white', surface: 'brutalist', diagramLine: 'ortho-solid', chartStyle: 'sharp-bar', chartPalette: 'diverging' },
      { canvas: 'blueprint-navy', surface: 'glass', diagramLine: 'bezier-glow', chartStyle: 'curved-area', chartPalette: 'categorical' },
    ];

    for (const chartType of ['line', 'area']) {
      for (const dims of styleVariants) {
        const html = renderToStaticMarkup(
          renderTemplate('data-chart', {
            shot: makeBaseShot({
              template: 'data-chart',
              templateProps: { ...NORMAL_PROPS['data-chart'], chartType },
            }),
            chapter,
            styleDimensions: dims,
          }),
        );
        assert.ok(html.includes('<svg'), `data-chart (${chartType}) should render <svg>`);
        assert.ok(!html.includes('NaN'), `data-chart (${chartType}) rendered NaN`);
      }
    }

    // Also verify architecture-flow & timeline-sequence under borderless + ortho-solid
    for (const id of ['architecture-flow', 'timeline-sequence', 'code-walkthrough', 'comparison-split', 'metric-dashboard', 'summary-takeaways', 'formula-derivation']) {
      const html = renderToStaticMarkup(
        renderTemplate(id, {
          shot: makeBaseShot({ template: id, templateProps: NORMAL_PROPS[id] }),
          chapter,
          styleDimensions: styleVariants[0],
        }),
      );
      assert.ok(html.length > 40);
      assert.ok(!html.includes('NaN'));
    }
  });

  it('[R-27] enforces minimum positive node width (>= 80) in architecture-flow even with extreme node counts', () => {
    remotionMock.__setRemotionState({ frame: 45, fps: 30 });
    const manyNodes = Array.from({ length: 70 }, (_, i) => ({
      id: `n${i}`,
      label: `Node ${i}`,
    }));
    const html = renderToStaticMarkup(
      renderTemplate('architecture-flow', {
        shot: makeBaseShot({
          template: 'architecture-flow',
          templateProps: { nodes: manyNodes, edges: [] },
        }),
        chapter: makeBaseChapter(),
        theme: 'dark-tech',
      }),
    );

    const rectWidths = [...html.matchAll(/<rect[^>]*\swidth="([^"]+)"/g)].map((m) => Number(m[1]));
    assert.equal(rectWidths.length, 70, `Expected 70 node <rect> elements, found ${rectWidths.length}`);
    for (const w of rectWidths) {
      assert.ok(Number.isFinite(w) && w >= 80, `Node <rect> width must be >= 80 (never negative), got ${w}`);
    }
  });

  it('[R-14][R-16][R-24][R-25] guards malformed formula/chart/code props and prevents bar overshoot', () => {
    remotionMock.__setRemotionState({ frame: 45, fps: 30 });
    const chapter = makeBaseChapter();

    // R-14: null latex / symbol in formula-derivation
    const formulaHtml = renderToStaticMarkup(
      renderTemplate('formula-derivation', {
        shot: makeBaseShot({
          template: 'formula-derivation',
          templateProps: {
            steps: [{ latex: undefined, label: 'Empty' }],
            variables: [{ symbol: null, meaning: 'Null symbol' }],
          },
        }),
        chapter,
        theme: 'dark-tech',
      }),
    );
    assert.ok(formulaHtml.includes('<math'));
    assert.ok(!formulaHtml.includes('NaN'));

    // R-16 & R-25: missing s.values / ann.text and series longer than categories in data-chart
    const chartHtml = renderToStaticMarkup(
      renderTemplate('data-chart', {
        shot: makeBaseShot({
          template: 'data-chart',
          templateProps: {
            chartType: 'bar',
            categories: ['A'],
            series: [
              { name: 'Broken', values: undefined },
              { name: 'Long', values: [10, 20, 30] },
            ],
            annotations: [{ index: 0, seriesIndex: 1, text: undefined }],
          },
        }),
        chapter,
        theme: 'dark-tech',
      }),
    );
    assert.ok(chartHtml.includes('<svg'));
    assert.ok(!chartHtml.includes('NaN'));

    // R-25: verify bar height and y-position clamp to settled value when spring() overshoots (> 1)
    const barProps = {
      chartType: 'bar',
      categories: ['A'],
      series: [{ name: 'Metric', values: [10] }],
    };
    const extractBarRect = (html) => {
      // Skip the first <rect> inside <clipPath> and grab the rendered bar <rect> (which has rx and fill)
      const m = html.match(/<rect[^>]*\sy="([^"]+)"[^>]*\sheight="([^"]+)"[^>]*\srx=/);
      assert.ok(m, `Expected rendered bar <rect> in SVG: ${html}`);
      return { y: Number(m[1]), height: Number(m[2]) };
    };
    try {
      remotionMock.__setRemotionState({ frame: 45, fps: 30, springOverride: () => 1.0 });
      const settledHtml = renderToStaticMarkup(
        renderTemplate('data-chart', {
          shot: makeBaseShot({ template: 'data-chart', templateProps: barProps }),
          chapter,
          theme: 'dark-tech',
        }),
      );
      const settled = extractBarRect(settledHtml);

      remotionMock.__setRemotionState({ frame: 45, fps: 30, springOverride: () => 1.25 });
      const overshootHtml = renderToStaticMarkup(
        renderTemplate('data-chart', {
          shot: makeBaseShot({ template: 'data-chart', templateProps: barProps }),
          chapter,
          theme: 'dark-tech',
        }),
      );
      const overshoot = extractBarRect(overshootHtml);

      assert.ok(settled.height > 0 && Number.isFinite(settled.height));
      assert.equal(overshoot.height, settled.height, `Bar height overshot: ${overshoot.height} > ${settled.height}`);
      assert.equal(overshoot.y, settled.y, `Bar y-coordinate overshot: ${overshoot.y} !== ${settled.y}`);
      assert.ok(overshoot.y >= 44, `Bar top y=${overshoot.y} exceeded plot top padding (44)`);
    } finally {
      remotionMock.__setRemotionState({ springOverride: undefined });
    }

    // R-24: NaN highlightRanges in code-walkthrough
    const codeHtml = renderToStaticMarkup(
      renderTemplate('code-walkthrough', {
        shot: makeBaseShot({
          template: 'code-walkthrough',
          templateProps: {
            codeLines: Array.from({ length: 20 }, (_, i) => `const x${i} = ${i};`),
            highlightRanges: [[NaN, Infinity]],
          },
        }),
        chapter,
        theme: 'dark-tech',
      }),
    );
    assert.ok(codeHtml.includes('const'));
    assert.ok(!codeHtml.includes('NaN'));
  });
});
