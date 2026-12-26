import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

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

function resolveTscPath() {
  const candidates = [];
  if (process.env.REMOTION_NODE_REF) {
    candidates.push(path.join(process.env.REMOTION_NODE_REF, 'node_modules', 'typescript', 'bin', 'tsc'));
  }
  candidates.push(path.join(STARTER_DIR, 'node_modules', 'typescript', 'bin', 'tsc'));
  candidates.push(path.join(PLUGIN_ROOT, 'node_modules', 'typescript', 'bin', 'tsc'));
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  return 'tsc';
}
const TSC_JS = resolveTscPath();

let tmpDir = '';
let latexMathML;
let geometry;
let theme;
let chartScale;
let continuity;
let sync;

before(async () => {
  tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'remotion-core-ut-'));
  const filesToCompile = [
    path.join(STARTER_SRC, 'types.ts'),
    path.join(STARTER_SRC, 'theme.ts'),
    path.join(STARTER_SRC, 'utils', 'geometry.ts'),
    path.join(STARTER_SRC, 'utils', 'latexMathML.ts'),
  ];
  const chartScaleSrc = path.join(STARTER_SRC, 'utils', 'chartScale.ts');
  const hasChartScale = fs.existsSync(chartScaleSrc);
  if (hasChartScale) {
    filesToCompile.push(chartScaleSrc);
  }
  const continuitySrc = path.join(STARTER_SRC, 'utils', 'continuity.ts');
  const hasContinuity = fs.existsSync(continuitySrc);
  if (hasContinuity) {
    filesToCompile.push(continuitySrc);
  }
  const syncSrc = path.join(STARTER_SRC, 'utils', 'sync.ts');
  const hasSync = fs.existsSync(syncSrc);
  if (hasSync) {
    filesToCompile.push(syncSrc);
  }

  // Write package.json with type: commonjs so compiled CJS modules load cleanly from ESM test
  fs.writeFileSync(path.join(tmpDir, 'package.json'), JSON.stringify({ type: 'commonjs' }));

  const tscArgs = [
    '--target', 'ES2022',
    '--module', 'CommonJS',
    '--moduleResolution', 'node',
    '--esModuleInterop',
    '--strict',
    '--skipLibCheck',
    '--rootDir', STARTER_SRC,
    '--outDir', tmpDir,
    ...filesToCompile,
  ];
  if (TSC_JS === 'tsc') {
    execFileSync('tsc', tscArgs, { stdio: 'pipe' });
  } else {
    execFileSync(process.execPath, [TSC_JS, ...tscArgs], { stdio: 'pipe' });
  }

  const loadCompiled = async (relJsPath) => {
    const mod = await import(pathToFileURL(path.join(tmpDir, relJsPath)).href);
    return mod.default ?? mod;
  };

  latexMathML = await loadCompiled('utils/latexMathML.js');
  geometry = await loadCompiled('utils/geometry.js');
  theme = await loadCompiled('theme.js');
  if (hasChartScale) {
    chartScale = await loadCompiled('utils/chartScale.js');
  }
  if (hasContinuity) {
    continuity = await loadCompiled('utils/continuity.js');
  }
  if (hasSync) {
    sync = await loadCompiled('utils/sync.js');
  }
});

after(() => {
  if (tmpDir && fs.existsSync(tmpDir)) {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

describe('latexMathML', () => {
  it('converts fractions, subscripts, superscripts, roots, Greek letters, and big ops', () => {
    const frac = latexMathML.latexToMathML('\\frac{a}{b}');
    assert.match(frac, /<mfrac><mrow><mi>a<\/mi><\/mrow><mrow><mi>b<\/mi><\/mrow><\/mfrac>/);

    const subSup = latexMathML.latexToMathML('x_i^2');
    assert.match(subSup, /<msubsup><mi>x<\/mi><mi>i<\/mi><mn>2<\/mn><\/msubsup>/);

    const sqrt = latexMathML.latexToMathML('\\sqrt{x}');
    assert.match(sqrt, /<msqrt><mrow><mi>x<\/mi><\/mrow><\/msqrt>/);

    const nroot = latexMathML.latexToMathML('\\sqrt[3]{x}');
    assert.match(nroot, /<mroot><mrow><mi>x<\/mi><\/mrow><mrow><mn>3<\/mn><\/mrow><\/mroot>/);

    const greek = latexMathML.latexToMathML('\\alpha + \\beta = \\Gamma');
    assert.ok(greek.includes('<mi>α</mi>'));
    assert.ok(greek.includes('<mi>β</mi>'));
    assert.ok(greek.includes('<mi>Γ</mi>'));

    const sum = latexMathML.latexToMathML('\\sum_{i=1}^{n} x_i');
    assert.ok(sum.includes('<munderover>'));
    assert.ok(sum.includes('∑'));
  });

  it('parses simple matrices', () => {
    const mat = latexMathML.latexToMathML('\\begin{bmatrix} 1 & 2 \\\\ 3 & 4 \\end{bmatrix}');
    assert.ok(mat.includes('<mtable>'));
    assert.ok(mat.includes('<mo stretchy="true">[</mo>'));
    assert.ok(mat.includes('<mo stretchy="true">]</mo>'));
    assert.ok(mat.includes('<mn>1</mn>'));
    assert.ok(mat.includes('<mn>4</mn>'));
  });

  it('parses nested matrices of the same environment name without truncating', () => {
    const nested = latexMathML.latexToMathML(
      '\\begin{bmatrix} \\begin{bmatrix} 1 & 0 \\\\ 0 & 1 \\end{bmatrix} & 2 \\\\ 3 & 4 \\end{bmatrix}',
    );
    const tableMatches = nested.match(/<mtable>/g) ?? [];
    assert.equal(tableMatches.length, 2, `Expected 2 <mtable> tags, got: ${nested}`);
    assert.ok(!nested.includes('<mi>end</mi>'), `Nested matrix truncated leaving stray \\end: ${nested}`);
    assert.ok(!nested.includes('<mo>&amp;</mo>'), `Nested matrix leaked column separator outside <mtable>: ${nested}`);
    // Outer matrix has 2 rows and inner matrix has 2 rows -> 4 <mtr> total
    const rowMatches = nested.match(/<mtr>/g) ?? [];
    assert.equal(rowMatches.length, 4, `Expected 4 <mtr> tags (2 outer + 2 inner), got ${rowMatches.length} in: ${nested}`);
    for (const num of ['1', '0', '2', '3', '4']) {
      assert.ok(nested.includes(`<mn>${num}</mn>`), `Missing <mn>${num}</mn> in ${nested}`);
    }
  });

  it('does not truncate the last character on unclosed braces', () => {
    const textUnclosed = latexMathML.latexToMathML('\\text{abc');
    assert.ok(textUnclosed.includes('<mtext>abc</mtext>'), `Got: ${textUnclosed}`);

    const groupUnclosed = latexMathML.latexToMathML('{xyz');
    assert.ok(
      groupUnclosed.includes('<mi>x</mi><mi>y</mi><mi>z</mi>'),
      `Expected full xyz without truncation, got: ${groupUnclosed}`,
    );
  });

  it('prevents stack overflow on deeply nested input (> MAX_DEPTH) and falls back to <mtext>', () => {
    const deepBraces = '{'.repeat(80) + 'x' + '}'.repeat(80);
    const out = latexMathML.latexToMathML(deepBraces);
    assert.ok(out.startsWith('<math '), 'Should still produce valid <math> wrapper');
    assert.ok(out.includes('<mtext>'), `Expected <mtext> fallback when exceeding MAX_DEPTH, got: ${out}`);
    assert.ok(out.includes('x'), 'Original leaf content should be preserved in fallback');
  });

  it('escapes XML special characters including double and single quotes', () => {
    const out = latexMathML.latexToMathML('\\text{a"b\'c<d>&e}');
    assert.ok(
      out.includes('<mtext>a&quot;b&apos;c&lt;d&gt;&amp;e</mtext>'),
      `Expected full XML escaping including &quot; and &apos;, got: ${out}`,
    );
  });

  it('whitelists display attribute to block or inline only', () => {
    const inlineOut = latexMathML.latexToMathML('x', 'inline');
    assert.ok(inlineOut.includes('display="inline"'));

    const malicious = latexMathML.latexToMathML('x', 'block" onclick="alert(1)');
    assert.ok(malicious.includes('display="block"'), `Expected fallback to block, got: ${malicious}`);
    assert.ok(!malicious.includes('onclick'), `XSS attribute leaked into output: ${malicious}`);
  });

  it('uses <msup> rather than <mover> when a grouped expression containing a big operator has an exponent', () => {
    const out = latexMathML.latexToMathML('{\\sum_{i=1}^n x_i}^2');
    assert.ok(out.includes('<munderover>'), `Inner sum should still use <munderover>, got: ${out}`);
    assert.ok(out.includes('<msup>'), `Outer grouped exponent should use <msup>, got: ${out}`);
    assert.ok(!out.includes('<mover>'), `Outer grouped exponent must not be rendered as <mover>, got: ${out}`);
  });

  it('supports nested square brackets inside optional root index like \\sqrt[a[0]]{x}', () => {
    const out = latexMathML.latexToMathML('\\sqrt[a[0]]{x}');
    assert.match(
      out,
      /<mroot><mrow><mi>x<\/mi><\/mrow><mrow><mi>a<\/mi><mo>\[<\/mo><mn>0<\/mn><mo>\]<\/mo><\/mrow><\/mroot>/,
      `Expected full nested bracket index inside <mroot>, got: ${out}`,
    );
  });

  it('[R-14] guards null/undefined/non-string input and prevents MAX_DEPTH bypass without braces', () => {
    const nullOut = latexMathML.latexToMathML(null);
    assert.ok(nullOut.startsWith('<math ') && nullOut.endsWith('</math>'));
    const undefOut = latexMathML.latexToMathML(undefined);
    assert.ok(undefOut.startsWith('<math ') && undefOut.endsWith('</math>'));

    const deepSqrt = '\\sqrt'.repeat(80) + 'x';
    const outSqrt = latexMathML.latexToMathML(deepSqrt);
    assert.ok(outSqrt.startsWith('<math '));
    assert.ok(outSqrt.includes('<mtext>'), `Expected <mtext> fallback for brace-less deep \\sqrt, got: ${outSqrt}`);
    assert.ok(outSqrt.includes('x'));

    const deepFrac = '\\frac'.repeat(60) + 'a'.repeat(61);
    const outFrac = latexMathML.latexToMathML(deepFrac);
    assert.ok(outFrac.startsWith('<math '));
    assert.ok(outFrac.includes('<mtext>'), `Expected <mtext> fallback for brace-less deep \\frac, got: ${outFrac}`);
  });
});

describe('geometry', () => {
  it('evaluates cubic Bezier endpoints and midpoint accurately', () => {
    const p0 = { x: 0, y: 0 };
    const p1 = { x: 0, y: 100 };
    const p2 = { x: 100, y: 100 };
    const p3 = { x: 100, y: 0 };

    assert.deepEqual(geometry.getCubicBezierPoint(p0, p1, p2, p3, 0), p0);
    assert.deepEqual(geometry.getCubicBezierPoint(p0, p1, p2, p3, 1), p3);

    const mid = geometry.getCubicBezierPoint(p0, p1, p2, p3, 0.5);
    assert.equal(mid.x, 50);
    assert.equal(mid.y, 75);
  });

  it('evaluates quadratic Bezier endpoints and midpoint accurately', () => {
    const p0 = { x: 0, y: 0 };
    const p1 = { x: 50, y: 100 };
    const p2 = { x: 100, y: 0 };

    assert.deepEqual(geometry.getQuadBezierPoint(p0, p1, p2, 0), p0);
    assert.deepEqual(geometry.getQuadBezierPoint(p0, p1, p2, 1), p2);

    const mid = geometry.getQuadBezierPoint(p0, p1, p2, 0.5);
    assert.equal(mid.x, 50);
    assert.equal(mid.y, 50);
  });

  it('computes active beat index with 2-frame lookahead and boundary clamping', () => {
    assert.equal(geometry.getActiveBeatIndex(0, []), 0);
    assert.equal(geometry.getActiveBeatIndex(0, [10, 40, 80]), 0);
    assert.equal(geometry.getActiveBeatIndex(37, [10, 40, 80]), 0);
    assert.equal(geometry.getActiveBeatIndex(38, [10, 40, 80]), 1);
    assert.equal(geometry.getActiveBeatIndex(78, [10, 40, 80]), 2);
    assert.equal(geometry.getActiveBeatIndex(999, [10, 40, 80]), 2);
  });

  it('[R-16] guards non-array beatFrames in getActiveBeatIndex', () => {
    assert.equal(geometry.getActiveBeatIndex(15, undefined), 0);
    assert.equal(geometry.getActiveBeatIndex(15, null), 0);
  });
});

describe('computeChartScale', () => {
  it('is exported from utils/chartScale.ts', () => {
    assert.ok(chartScale && typeof chartScale.computeChartScale === 'function', 'computeChartScale must be exported');
  });

  it('produces fine decimal scale for (0, 1] values instead of squashing to yMax=2', () => {
    const res = chartScale.computeChartScale([0.85, 0.92]);
    assert.equal(res.yMin, 0);
    assert.ok(res.yMax >= 0.92 && res.yMax <= 1.2, `Expected yMax in [0.92, 1.2], got ${res.yMax}`);
    assert.ok(res.ticks.length >= 3, 'Should produce multiple readable ticks');
    assert.equal(res.ticks[0], 0);
    assert.ok(res.ticks[res.ticks.length - 1] === res.yMax);
    // Verify fine step (< 0.5)
    const step = res.ticks[1] - res.ticks[0];
    assert.ok(step > 0 && step <= 0.3, `Expected fine decimal step <= 0.3, got ${step}`);
  });

  it('handles very small positive decimals without clamping exponent to 0', () => {
    const res = chartScale.computeChartScale([0.003, 0.007]);
    assert.equal(res.yMin, 0);
    assert.ok(res.yMax >= 0.007 && res.yMax <= 0.012, `Expected yMax near 0.008-0.01, got ${res.yMax}`);
  });

  it('supports all-negative datasets without truncating to zero', () => {
    const res = chartScale.computeChartScale([-12, -5, -2]);
    assert.ok(res.yMin <= -12, `Expected yMin <= -12, got ${res.yMin}`);
    assert.ok(res.yMax >= 0, `Expected yMax >= 0 baseline, got ${res.yMax}`);
    assert.ok(res.ticks.some((t) => t < 0), 'Ticks must include negative values');
  });

  it('supports mixed negative and positive datasets', () => {
    const res = chartScale.computeChartScale([-40, 15, 65]);
    assert.ok(res.yMin <= -40, `Expected yMin <= -40, got ${res.yMin}`);
    assert.ok(res.yMax >= 65, `Expected yMax >= 65, got ${res.yMax}`);
    assert.ok(res.ticks[0] === res.yMin);
    assert.ok(res.ticks[res.ticks.length - 1] === res.yMax);
  });

  it('filters NaN/Infinity and safely falls back to [0, 1] when empty or all non-finite', () => {
    const mixed = chartScale.computeChartScale([NaN, Infinity, -Infinity, 10, 20]);
    assert.equal(mixed.yMin, 0);
    assert.ok(mixed.yMax >= 20 && Number.isFinite(mixed.yMax));

    const empty = chartScale.computeChartScale([]);
    assert.equal(empty.yMin, 0);
    assert.equal(empty.yMax, 1);
    assert.ok(empty.ticks.length >= 2);

    const allBad = chartScale.computeChartScale([NaN, Infinity, -Infinity]);
    assert.equal(allBad.yMin, 0);
    assert.equal(allBad.yMax, 1);
  });

  it('handles all-zero and very large values cleanly', () => {
    const zeros = chartScale.computeChartScale([0, 0, 0]);
    assert.equal(zeros.yMin, 0);
    assert.equal(zeros.yMax, 1);

    const huge = chartScale.computeChartScale([1e7, 2.5e7]);
    assert.equal(huge.yMin, 0);
    assert.ok(huge.yMax >= 2.5e7 && Number.isFinite(huge.yMax));
  });

  it('[R-24] handles tiny magnitudes (< 1e-8) without rounding yMax to 0 and handles Infinity overflow', () => {
    const tiny = chartScale.computeChartScale([1e-12, 5e-12]);
    assert.equal(tiny.yMin, 0);
    assert.ok(Number.isFinite(tiny.yMax) && tiny.yMax >= 5e-12, `Expected finite yMax >= 5e-12, got ${tiny.yMax}`);
    assert.ok(tiny.ticks.every((t) => Number.isFinite(t)));

    const ultra = chartScale.computeChartScale([1e308, 1.7e308]);
    assert.equal(ultra.yMin, 0);
    assert.ok(Number.isFinite(ultra.yMax) && ultra.yMax >= 1.7e308, `Expected finite yMax >= 1.7e308, got ${ultra.yMax}`);
    assert.ok(ultra.ticks.every((t) => Number.isFinite(t)));

    const bipolarExtreme = chartScale.computeChartScale([-1e308, 1e308]);
    assert.ok(Number.isFinite(bipolarExtreme.yMin) && bipolarExtreme.yMin <= -1e308);
    assert.ok(Number.isFinite(bipolarExtreme.yMax) && bipolarExtreme.yMax >= 1e308);
    assert.ok(bipolarExtreme.ticks.every((t) => Number.isFinite(t)));
  });
});

describe('theme 13-dimension resolution', () => {
  it('resolves all 13 style dimensions accurately', () => {
    const dims = {
      canvas: 'blueprint-navy',
      accent: 'chalk-cyan',
      backdrop: 'grid',
      typography: 'mono-tech',
      surface: 'brutalist',
      hud: 'full',
      subtitle: 'none',
      density: 'compact',
      diagramLine: 'ortho-solid',
      chartStyle: 'tufte-minimal',
      chartPalette: 'diverging',
      motion: 'cinematic',
      audioMood: 'bgm-duck-sfx',
    };
    const resolved = theme.getTheme('dark-tech', undefined, dims);
    assert.equal(resolved.bgDeep, '#0A192F');
    assert.equal(resolved.accentPrimaryOverride, '#58C4DD');
    assert.equal(resolved.showCoordGrid, true);
    assert.equal(resolved.showGrid, false);
    assert.equal(resolved.displayFont, theme.FONTS.mono);
    assert.equal(resolved.cardRadius, 2);
    assert.equal(resolved.cardBorderWidth, 2);
    assert.equal(resolved.style.hud, 'full');
    assert.equal(resolved.hideSubtitle, true);
    assert.equal(resolved.stagePadX, 52);
    assert.equal(resolved.diagramLine, 'ortho-solid');
    assert.equal(resolved.style.chartStyle, 'minimal');
    assert.deepEqual(resolved.seriesColors, ['#2563EB', '#38BDF8', '#94A3B8', '#FBBF24', '#F97316', '#E11D48']);
    assert.equal(resolved.motionDistance, 22);
  });

  it('safely falls back on unknown theme name and unknown dimension values', () => {
    const fallback = theme.getTheme('non-existent-theme', undefined, {
      canvas: 'unknown-canvas',
      accent: 'unknown-accent',
      backdrop: 'unknown-backdrop',
      surface: 'unknown-surface',
    });
    assert.equal(fallback.name, 'dark-tech');
    assert.equal(fallback.bgDeep, '#090D16');
    assert.ok(Array.isArray(fallback.seriesColors) && fallback.seriesColors.length === 6);
  });

  it('prioritizes direct styleDimensions over legacy overrides while preserving explicit transition override', () => {
    // Direct 13D fields (motion, hud, surface, chartStyle) take precedence over legacy style overrides
    const snappyOverMinimal = theme.getTheme(
      'dark-tech',
      { motion: 'minimal', hud: 'full', surface: 'glass' },
      { motion: 'snappy', hud: 'minimal', surface: 'brutalist' },
    );
    assert.equal(snappyOverMinimal.style.motion, 'snappy');
    assert.equal(snappyOverMinimal.style.hud, 'minimal');
    assert.equal(snappyOverMinimal.style.surface, 'brutalist');
    // When overrides.transition is omitted, motion derives default transition (snappy -> slide, cinematic -> fade, restrained -> cut)
    assert.equal(snappyOverMinimal.style.transition, 'slide');
    assert.equal(theme.getTheme('dark-tech', undefined, { motion: 'cinematic' }).style.transition, 'fade');
    assert.equal(theme.getTheme('dark-tech', undefined, { motion: 'restrained' }).style.transition, 'cut');

    // Explicit styleOverrides.transition takes precedence over motion-derived default transition
    const explicitCut = theme.getTheme('dark-tech', { transition: 'cut' }, { motion: 'cinematic' });
    assert.equal(explicitCut.style.transition, 'cut');
    const explicitFade = theme.getTheme('dark-tech', { transition: 'fade' }, { motion: 'restrained' });
    assert.equal(explicitFade.style.transition, 'fade');
  });

  it('keeps remotion-starter package.json free of unused @remotion packages', () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(STARTER_DIR, 'package.json'), 'utf-8'));
    const deps = pkg.dependencies ?? {};
    for (const unused of ['@remotion/media-utils', '@remotion/paths', '@remotion/shapes', '@remotion/transitions']) {
      assert.equal(deps[unused], undefined, `Unused dependency ${unused} should be removed from package.json`);
    }
    assert.ok(deps.remotion, 'remotion dependency must remain');
    assert.ok(deps['@remotion/renderer'], '@remotion/renderer dependency must remain');
  });
});

describe('continuity (camera motion & shot transitions)', () => {
  it('exports computeCameraTransform and computeTransitionStyle from utils/continuity.ts', () => {
    assert.ok(continuity && typeof continuity.computeCameraTransform === 'function');
    assert.ok(continuity && typeof continuity.computeTransitionStyle === 'function');
  });

  it('returns identity transform when camera is omitted', () => {
    const res = continuity.computeCameraTransform(30, 120, undefined);
    assert.deepEqual(res, { scale: 1, translateX: 0, translateY: 0, transform: 'none' });
  });

  it('interpolates camera motion with smoothstep and linear easing', () => {
    const camSmooth = { fromScale: 1.0, toScale: 1.2, fromX: 0, toX: -100, fromY: 10, toY: -10, easing: 'smooth' };
    const start = continuity.computeCameraTransform(0, 101, camSmooth);
    const quarter = continuity.computeCameraTransform(25, 101, camSmooth);
    const mid = continuity.computeCameraTransform(50, 101, camSmooth);
    const end = continuity.computeCameraTransform(100, 101, camSmooth);

    assert.equal(start.scale, 1.0);
    assert.equal(start.translateX, 0);
    // smoothstep(0.25) = 3*(0.0625) - 2*(0.015625) = 0.15625
    assert.ok(Math.abs(quarter.scale - (1.0 + 0.2 * 0.15625)) < 1e-4);
    assert.ok(Math.abs(mid.scale - 1.1) < 1e-4);
    assert.ok(Math.abs(end.scale - 1.2) < 1e-4);
    assert.ok(Math.abs(end.translateX - -100) < 1e-4);
    assert.ok(Math.abs(end.translateY - -10) < 1e-4);
    assert.match(end.transform, /translate3d\(-100\.00px, -10\.00px, 0\) scale\(1\.2000\)/);

    const camLinear = { fromScale: 1.0, toScale: 1.4, easing: 'linear' };
    const linQuarter = continuity.computeCameraTransform(25, 101, camLinear);
    assert.ok(Math.abs(linQuarter.scale - 1.1) < 1e-4);
  });

  it('returns identity style for cut or omitted transitions', () => {
    assert.deepEqual(continuity.computeTransitionStyle(0, 120, undefined, undefined, 30), {
      opacity: 1,
      transform: 'none',
    });
    assert.deepEqual(continuity.computeTransitionStyle(5, 120, 'cut', 'cut', 30), {
      opacity: 1,
      transform: 'none',
    });
  });

  it('computes fade, zoom-in, zoom-out, and slide-left transitions within min(12, duration/4)', () => {
    // fade in at frame 0 -> opacity 0; at frame 12 -> opacity 1
    const fade0 = continuity.computeTransitionStyle(0, 120, 'fade', 'fade', 30);
    assert.equal(fade0.opacity, 0);
    const fadeMid = continuity.computeTransitionStyle(60, 120, 'fade', 'fade', 30);
    assert.equal(fadeMid.opacity, 1);
    assert.equal(fadeMid.transform, 'none');
    const fadeEnd = continuity.computeTransitionStyle(119, 120, 'fade', 'fade', 30);
    assert.equal(fadeEnd.opacity, 0);

    // zoom-in starts slightly zoomed out and scales to 1
    const zoomIn0 = continuity.computeTransitionStyle(0, 120, 'zoom-in', 'cut', 30);
    assert.equal(zoomIn0.opacity, 0);
    assert.match(zoomIn0.transform, /scale\(0\.9400\)/);

    // slide-left enters from +X and exits to -X
    const slideIn0 = continuity.computeTransitionStyle(0, 120, 'slide-left', 'slide-left', 30);
    assert.match(slideIn0.transform, /translate3d\(64\.00px/);
    const slideOutEnd = continuity.computeTransitionStyle(119, 120, 'slide-left', 'slide-left', 30);
    assert.match(slideOutEnd.transform, /translate3d\(-64\.00px/);

    // Short duration (24 frames): window = min(12, 24/4) = 6 frames
    const shortMid = continuity.computeTransitionStyle(6, 24, 'fade', 'cut', 30);
    assert.equal(shortMid.opacity, 1);
  });

  it('exports snapUnitProgress and settles near-0 / near-1 spring tails to exact rest', () => {
    assert.equal(typeof continuity.snapUnitProgress, 'function', 'snapUnitProgress must be exported');
    assert.equal(continuity.snapUnitProgress(0.997), 1);
    assert.equal(continuity.snapUnitProgress(1.003), 1);
    assert.equal(continuity.snapUnitProgress(0.003), 0);
    assert.equal(continuity.snapUnitProgress(-0.002), 0);
    assert.equal(continuity.snapUnitProgress(0.5), 0.5);
    assert.equal(continuity.snapUnitProgress(0.99), 0.99);
    assert.equal(continuity.snapUnitProgress(0.985, 0.02), 1);
    assert.equal(continuity.snapUnitProgress(0.015, 0.02), 0);
  });

  it('exports settleTranslatePx and quantizes non-zero offsets while snapping tiny jitter to 0', () => {
    assert.equal(typeof continuity.settleTranslatePx, 'function', 'settleTranslatePx must be exported');
    assert.equal(continuity.settleTranslatePx(0), 0);
    assert.equal(continuity.settleTranslatePx(0.24), 0);
    assert.equal(continuity.settleTranslatePx(-0.24), 0);
    assert.equal(continuity.settleTranslatePx(3.6), 3.5);
    assert.equal(continuity.settleTranslatePx(3.8), 4);
    assert.equal(continuity.settleTranslatePx(-1.3), -1.5);
    assert.equal(continuity.settleTranslatePx(0.4, 0.5), 0);
  });

  it('snaps near-identity camera transforms to exact transform: none', () => {
    const nearIdentity = continuity.computeCameraTransform(100, 101, {
      fromScale: 1,
      toScale: 1.00005,
      fromX: 0,
      toX: 0.2,
      fromY: 0,
      toY: -0.2,
    });
    assert.deepEqual(nearIdentity, {
      scale: 1,
      translateX: 0,
      translateY: 0,
      transform: 'none',
    });
  });

  it('supports camera settleFrames so push-in settles quickly and holds completely static', () => {
    const cam = {
      fromScale: 1.0,
      toScale: 1.15,
      fromX: 0,
      toX: -80,
      fromY: 0,
      toY: 20,
      settleFrames: 18,
      easing: 'smooth',
    };
    const f0 = continuity.computeCameraTransform(0, 180, cam);
    assert.deepEqual(f0, {scale: 1, translateX: 0, translateY: 0, transform: 'none'});

    const fMid = continuity.computeCameraTransform(9, 180, cam);
    assert.ok(Math.abs(fMid.scale - 1.075) < 1e-4, `Expected halfway scale ~1.075 at frame 9, got ${fMid.scale}`);

    const f18 = continuity.computeCameraTransform(18, 180, cam);
    const f60 = continuity.computeCameraTransform(60, 180, cam);
    const fEnd = continuity.computeCameraTransform(179, 180, cam);
    assert.ok(Math.abs(f18.scale - 1.15) < 1e-4);
    assert.ok(Math.abs(f18.translateX - -80) < 1e-4);
    assert.ok(Math.abs(f18.translateY - 20) < 1e-4);
    assert.deepEqual(f60, f18);
    assert.deepEqual(fEnd, f18);
  });

  it('[R-24] guards NaN/Infinity camera parameters in computeCameraTransform', () => {
    const res = continuity.computeCameraTransform(NaN, 120, {
      fromScale: NaN,
      toScale: Infinity,
      fromX: NaN,
      toX: -Infinity,
      fromY: NaN,
      toY: NaN,
    });
    assert.equal(res.scale, 1);
    assert.equal(res.translateX, 0);
    assert.equal(res.translateY, 0);
    assert.equal(res.transform, 'none');
    assert.ok(!res.transform.includes('NaN'));
  });
});

describe('sync (explicit focus & edge sync state)', () => {
  it('exports resolveItemSyncState and resolveEdgeSyncState from utils/sync.ts', () => {
    assert.ok(sync && typeof sync.resolveItemSyncState === 'function');
    assert.ok(sync && typeof sync.resolveEdgeSyncState === 'function');
  });

  it('handles explicit focus mode with intro none, single id/index, multi-item array, and overview all', () => {
    const segments = [
      { focus: 'none' },
      { focus: 'ingest' },
      { focus: ['queue', 2] },
      { focus: 'all' },
    ];
    const beats = [0, 60, 120, 180];

    // Beat 0 ('none'): nothing revealed yet, no beat+1 spoiler
    const b0n0 = sync.resolveItemSyncState(segments, beats, 0, 0, 'ingest');
    assert.deepEqual(b0n0, {
      isCurrent: false,
      isRevealed: false,
      isPast: false,
      isOverview: false,
      revealBeat: 1,
    });

    // Beat 1 ('ingest'): node 0 is current, node 1 not revealed
    const b1n0 = sync.resolveItemSyncState(segments, beats, 1, 0, 'ingest');
    assert.deepEqual(b1n0, {
      isCurrent: true,
      isRevealed: true,
      isPast: false,
      isOverview: false,
      revealBeat: 1,
    });
    const b1n1 = sync.resolveItemSyncState(segments, beats, 1, 1, 'queue');
    assert.equal(b1n1.isRevealed, false);
    assert.equal(b1n1.revealBeat, 2);

    // Beat 2 (['queue', 2]): node 0 is past, nodes 1 & 2 are both current
    const b2n0 = sync.resolveItemSyncState(segments, beats, 2, 0, 'ingest');
    assert.equal(b2n0.isPast, true);
    assert.equal(b2n0.isCurrent, false);
    assert.equal(b2n0.isRevealed, true);

    const b2n1 = sync.resolveItemSyncState(segments, beats, 2, 1, 'queue');
    assert.equal(b2n1.isCurrent, true);
    assert.equal(b2n1.isRevealed, true);

    const b2n2 = sync.resolveItemSyncState(segments, beats, 2, 2, 'worker');
    assert.equal(b2n2.isCurrent, true);
    assert.equal(b2n2.isRevealed, true);
    assert.equal(b2n2.revealBeat, 2);

    // Beat 3 ('all'): overview mode, all items revealed equally without single-item bias
    const b3n0 = sync.resolveItemSyncState(segments, beats, 3, 0, 'ingest');
    assert.deepEqual(b3n0, {
      isCurrent: false,
      isRevealed: true,
      isPast: false,
      isOverview: true,
      revealBeat: 1,
    });
  });

  it('returns revealBeat === segments.length and stays unrevealed for unreferenced items in explicit mode', () => {
    const segments = [{ focus: 0 }, { focus: 1 }];
    const beats = [0, 60];
    const orphan = sync.resolveItemSyncState(segments, beats, 1, 2, 'orphan');
    assert.deepEqual(orphan, {
      isCurrent: false,
      isRevealed: false,
      isPast: false,
      isOverview: false,
      revealBeat: 2,
    });
  });

  it('preserves legacy implicit mode without beat+1 spoiler', () => {
    const segments = [{ text: 'a' }, { text: 'b' }, { text: 'c' }];
    const beats = [0, 60, 120];

    const cur = sync.resolveItemSyncState(segments, beats, 0, 0);
    assert.deepEqual(cur, {
      isCurrent: true,
      isRevealed: true,
      isPast: false,
      isOverview: false,
      revealBeat: 0,
    });

    // Item 1 at beat 0 must NOT be revealed early (fixes idx <= beat + 1 spoiler)
    const next = sync.resolveItemSyncState(segments, beats, 0, 1);
    assert.deepEqual(next, {
      isCurrent: false,
      isRevealed: false,
      isPast: false,
      isOverview: false,
      revealBeat: 1,
    });

    const past = sync.resolveItemSyncState(segments, beats, 2, 0);
    assert.equal(past.isPast, true);
    assert.equal(past.isRevealed, true);
    assert.equal(past.isCurrent, false);
  });

  it('resolves architecture edge sync states progressively without lighting all edges at frame 0', () => {
    const segments = [
      { focus: 'none' },
      { focus: 'a' },
      { focus: 'b' },
      { focus: 'c' },
      { focus: 'all' },
    ];
    const beats = [0, 50, 100, 150, 200];

    // Beat 0 ('none'): edge a->b not revealed
    assert.deepEqual(sync.resolveEdgeSyncState(segments, beats, 0, 'a', 'b', 0, 1), {
      isHighlighted: false,
      isRevealed: false,
      isOverview: false,
    });

    // Beat 1 ('a'): target 'b' not revealed yet -> edge a->b still unrevealed
    assert.deepEqual(sync.resolveEdgeSyncState(segments, beats, 1, 'a', 'b', 0, 1), {
      isHighlighted: false,
      isRevealed: false,
      isOverview: false,
    });

    // Beat 2 ('b'): target 'b' is current -> edge a->b highlighted & revealed
    assert.deepEqual(sync.resolveEdgeSyncState(segments, beats, 2, 'a', 'b', 0, 1), {
      isHighlighted: true,
      isRevealed: true,
      isOverview: false,
    });

    // Beat 3 ('c'): both 'a' and 'b' already revealed, current is 'c' -> a->b revealed (not highlighted), b->c highlighted
    assert.deepEqual(sync.resolveEdgeSyncState(segments, beats, 3, 'a', 'b', 0, 1), {
      isHighlighted: false,
      isRevealed: true,
      isOverview: false,
    });
    assert.deepEqual(sync.resolveEdgeSyncState(segments, beats, 3, 'b', 'c', 1, 2), {
      isHighlighted: true,
      isRevealed: true,
      isOverview: false,
    });

    // Beat 4 ('all'): overview mode -> all edges revealed, not individually highlighted
    assert.deepEqual(sync.resolveEdgeSyncState(segments, beats, 4, 'a', 'b', 0, 1), {
      isHighlighted: false,
      isRevealed: true,
      isOverview: true,
    });
  });
});
