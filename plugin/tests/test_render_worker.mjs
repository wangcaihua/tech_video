import { afterEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const PLUGIN_ROOT = path.resolve(__dirname, '..');
const WORKER_SCRIPT = path.join(
  PLUGIN_ROOT,
  'skills',
  'tech-video-production',
  'scripts',
  'render_worker.mjs',
);

const tmpDirs = [];
const activeChildren = [];

function createStubProject(stubBehavior = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'render-worker-ut-'));
  tmpDirs.push(dir);
  const logFile = path.join(dir, 'events.ndjson');
  fs.writeFileSync(path.join(dir, 'package.json'), JSON.stringify({ name: 'stub-remotion-proj', private: true }));
  const rendererDir = path.join(dir, 'node_modules', '@remotion', 'renderer');
  fs.mkdirSync(rendererDir, { recursive: true });
  fs.writeFileSync(path.join(rendererDir, 'package.json'), JSON.stringify({ name: '@remotion/renderer', main: 'index.js' }));

  const stubCode = `
const fs = require('node:fs');
const LOG_FILE = ${JSON.stringify(logFile)};
const CFG = ${JSON.stringify(stubBehavior)};

let browserSeq = 0;
let renderMediaCalls = 0;

function record(ev) {
  fs.appendFileSync(LOG_FILE, JSON.stringify(ev) + '\\n');
}

module.exports = {
  async openBrowser(type, opts) {
    browserSeq += 1;
    const id = browserSeq;
    record({ op: 'openBrowser', id, type, gl: opts?.chromiumOptions?.gl ?? null });
    return {
      __id: id,
      async close(closeOpts) {
        record({ op: 'browserClose', id, silent: Boolean(closeOpts?.silent) });
        if (CFG.hangOnClose) {
          return new Promise(() => {
            setTimeout(() => {}, 60000);
          });
        }
      },
    };
  },
  async selectComposition(opts) {
    record({ op: 'selectComposition', id: opts.id, serveUrl: opts.serveUrl, browserId: opts.puppeteerInstance?.__id, inputProps: opts.inputProps });
    if (opts.id === 'FAIL_SELECT') {
      throw new Error('SELECT_COMP_FAILED: composition not found');
    }
    return { id: opts.id, width: 1920, height: 1080, fps: 30, durationInFrames: 90 };
  },
  async renderStill(opts) {
    record({ op: 'renderStill', output: opts.output, frame: opts.frame, imageFormat: opts.imageFormat, browserId: opts.puppeteerInstance?.__id });
    if (opts.output && opts.output.includes('FAIL_STILL')) {
      throw new Error('STILL_RENDER_FAILED');
    }
  },
  async renderMedia(opts) {
    renderMediaCalls += 1;
    record({
      op: 'renderMedia',
      callIndex: renderMediaCalls,
      outputLocation: opts.outputLocation,
      hardwareAcceleration: opts.hardwareAcceleration,
      codec: opts.codec,
      concurrency: opts.concurrency,
      videoBitrate: opts.videoBitrate,
      frameRange: opts.frameRange,
      browserId: opts.puppeteerInstance?.__id,
    });
    if (CFG.failHardwareOnce && opts.hardwareAcceleration === 'required') {
      throw new Error('VideoToolbox VTCompressionSessionCreate failed: encoder session limit reached');
    }
    if (opts.outputLocation && opts.outputLocation.includes('FAIL_DETERMINISTIC')) {
      const err = new Error('ROOT_CAUSE_HEADER: ReferenceError: missingSymbol is not defined');
      const longTail = Array.from({ length: 40 }, (_, i) => '    at internalFrame' + i + ' (/fake/path/file_' + i + '.js:100:12)').join('\\n');
      err.stack = 'Error: ROOT_CAUSE_HEADER: ReferenceError: missingSymbol is not defined\\n' + longTail;
      throw err;
    }
  },
};
`;
  fs.writeFileSync(path.join(rendererDir, 'index.js'), stubCode);
  return { dir, logFile };
}

function readEvents(logFile) {
  if (!fs.existsSync(logFile)) return [];
  return fs
    .readFileSync(logFile, 'utf-8')
    .trim()
    .split('\n')
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

function spawnWorker(projectDir, extraArgs = [], extraEnv = {}) {
  const child = spawn(
    process.execPath,
    [WORKER_SCRIPT, '--project-dir', projectDir, '--serve-url', path.join(projectDir, 'bundle'), ...extraArgs],
    {
      stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, ...extraEnv },
    },
  );
  activeChildren.push(child);
  const rl = readline.createInterface({ input: child.stdout });
  const queue = [];
  const waiters = [];
  rl.on('line', (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    const msg = JSON.parse(trimmed);
    if (waiters.length > 0) {
      const resolve = waiters.shift();
      resolve(msg);
    } else {
      queue.push(msg);
    }
  });

  let stderr = '';
  child.stderr.on('data', (chunk) => {
    stderr += chunk.toString('utf-8');
  });

  const nextMessage = (timeoutMs = 5000) => {
    if (queue.length > 0) return Promise.resolve(queue.shift());
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        const idx = waiters.indexOf(onMsg);
        if (idx >= 0) waiters.splice(idx, 1);
        reject(new Error(`Timed out waiting for worker message after ${timeoutMs}ms. stderr=${stderr}`));
      }, timeoutMs);
      function onMsg(msg) {
        clearTimeout(timer);
        resolve(msg);
      }
      waiters.push(onMsg);
    });
  };

  const send = (obj) => {
    const raw = typeof obj === 'string' ? obj : JSON.stringify(obj);
    child.stdin.write(`${raw}\n`);
  };

  const waitForExit = (timeoutMs = 5000) =>
    new Promise((resolve, reject) => {
      if (child.exitCode !== null) return resolve({ code: child.exitCode, signal: child.signalCode });
      const timer = setTimeout(() => {
        child.kill('SIGKILL');
        reject(new Error(`Worker did not exit within ${timeoutMs}ms. stderr=${stderr}`));
      }, timeoutMs);
      child.once('exit', (code, signal) => {
        clearTimeout(timer);
        resolve({ code, signal });
      });
    });

  return { child, nextMessage, send, waitForExit, getStderr: () => stderr };
}

afterEach(() => {
  while (activeChildren.length > 0) {
    const ch = activeChildren.pop();
    if (ch && ch.exitCode === null) {
      try {
        ch.kill('SIGKILL');
      } catch {
        // ignore
      }
    }
  }
  while (tmpDirs.length > 0) {
    const d = tmpDirs.pop();
    if (d && fs.existsSync(d)) fs.rmSync(d, { recursive: true, force: true });
  }
});

describe('render_worker.mjs NDJSON protocol and lifecycle', () => {
  it('completes ready handshake, renders still (with propsFile) and video, and exits cleanly on quit', async () => {
    const { dir, logFile } = createStubProject();
    const propsFile = path.join(dir, 'shot-props.json');
    fs.writeFileSync(propsFile, JSON.stringify({ title: 'FromFile' }));

    const w = spawnWorker(dir);
    const ready = await w.nextMessage();
    assert.equal(ready.ready, true);
    assert.equal(ready.platform, process.platform);
    assert.equal(ready.arch, process.arch);
    assert.ok(ready.cpus >= 1);

    // Still branch
    w.send({
      id: 'still-1',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'frame.png'),
      frame: 15,
      propsFile,
    });
    const stillRes = await w.nextMessage();
    assert.deepEqual(stillRes, { ok: true, id: 'still-1', output: path.join(dir, 'frame.png') });

    // Render video branch
    w.send({
      id: 'vid-1',
      type: 'render',
      composition: 'ShotRenderer',
      output: path.join(dir, 'shot.mp4'),
      inputProps: { foo: 'bar' },
      concurrency: 4,
      videoBitrate: '10M',
      frameRange: [0, 89],
    });
    const vidRes = await w.nextMessage();
    assert.deepEqual(vidRes, { ok: true, id: 'vid-1', output: path.join(dir, 'shot.mp4') });

    // Graceful quit
    w.send({ type: 'quit' });
    const exit = await w.waitForExit();
    assert.equal(exit.code, 0);

    const events = readEvents(logFile);
    assert.equal(events.filter((e) => e.op === 'openBrowser').length, 1);
    const stillEv = events.find((e) => e.op === 'renderStill');
    assert.equal(stillEv.frame, 15);
    assert.equal(stillEv.imageFormat, 'png');
    const selectStill = events.find((e) => e.op === 'selectComposition');
    assert.deepEqual(selectStill.inputProps, { title: 'FromFile' });

    const mediaEv = events.find((e) => e.op === 'renderMedia');
    assert.equal(mediaEv.codec, 'h264');
    assert.equal(mediaEv.concurrency, 4);
    assert.equal(mediaEv.videoBitrate, '10M');
    assert.deepEqual(mediaEv.frameRange, [0, 89]);
    assert.equal(events.filter((e) => e.op === 'browserClose').length, 1);
  });

  it('[R-23] falls back from hardwareAcceleration required to if-possible only on VideoToolbox/hardware errors', async () => {
    const isAppleSilicon = process.platform === 'darwin' && process.arch === 'arm64';
    const { dir, logFile } = createStubProject({ failHardwareOnce: true });
    const w = spawnWorker(dir);
    await w.nextMessage(); // ready

    w.send({
      id: 'hw-fallback',
      type: 'render',
      composition: 'ShotRenderer',
      output: path.join(dir, 'hw.mp4'),
    });
    const res = await w.nextMessage();
    assert.equal(res.ok, true);
    assert.equal(res.id, 'hw-fallback');

    w.send({ type: 'quit' });
    await w.waitForExit();

    const mediaCalls = readEvents(logFile).filter((e) => e.op === 'renderMedia');
    if (isAppleSilicon) {
      assert.equal(mediaCalls.length, 2, 'Should retry once with if-possible on Apple Silicon');
      assert.equal(mediaCalls[0].hardwareAcceleration, 'required');
      assert.equal(mediaCalls[1].hardwareAcceleration, 'if-possible');
    } else {
      assert.equal(mediaCalls.length, 1);
      assert.equal(mediaCalls[0].hardwareAcceleration, 'if-possible');
    }
  });

  it('[R-23 & R-35] does NOT retry non-hardware deterministic errors, preserves head of error stack, and resets browser', async () => {
    const { dir, logFile } = createStubProject();
    const w = spawnWorker(dir);
    await w.nextMessage(); // ready

    // Deterministic render error (must NOT trigger hardware fallback retry)
    w.send({
      id: 'det-fail',
      type: 'render',
      composition: 'ShotRenderer',
      output: path.join(dir, 'FAIL_DETERMINISTIC.mp4'),
    });
    const failRes = await w.nextMessage();
    assert.equal(failRes.ok, false);
    assert.equal(failRes.id, 'det-fail');
    assert.ok(
      failRes.error.includes('ROOT_CAUSE_HEADER: ReferenceError: missingSymbol is not defined'),
      `Expected head of error message to be preserved, got: ${failRes.error}`,
    );
    assert.ok(failRes.error.length <= 800, `Error should be capped at 800 chars, got ${failRes.error.length}`);

    // Subsequent job should succeed with a fresh browser instance
    w.send({
      id: 'after-fail',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'ok.png'),
      frame: 0,
    });
    const okRes = await w.nextMessage();
    assert.equal(okRes.ok, true);

    w.send({ type: 'quit' });
    await w.waitForExit();

    const events = readEvents(logFile);
    const mediaCalls = events.filter((e) => e.op === 'renderMedia');
    assert.equal(mediaCalls.length, 1, 'Deterministic non-hardware error must NOT be retried');
    const opens = events.filter((e) => e.op === 'openBrowser');
    assert.equal(opens.length, 2, 'Browser must be reset and reopened after job error');
    const closes = events.filter((e) => e.op === 'browserClose');
    assert.equal(closes.length, 2, 'Browser must be closed on error and again on quit');
  });

  it('recycles browser every N jobs according to --recycle-every', async () => {
    const { dir, logFile } = createStubProject();
    const w = spawnWorker(dir, ['--recycle-every', '2']);
    await w.nextMessage(); // ready

    for (let i = 1; i <= 3; i++) {
      w.send({
        id: `still-${i}`,
        type: 'still',
        composition: 'ShotRenderer',
        output: path.join(dir, `f${i}.png`),
        frame: i,
      });
      const res = await w.nextMessage();
      assert.equal(res.ok, true);
    }

    w.send({ type: 'quit' });
    await w.waitForExit();

    const events = readEvents(logFile);
    const opens = events.filter((e) => e.op === 'openBrowser');
    assert.equal(opens.length, 2, 'Should open a second browser on the 3rd job when recycleEvery=2');
    const stills = events.filter((e) => e.op === 'renderStill');
    assert.deepEqual(
      stills.map((s) => s.browserId),
      [1, 1, 2],
    );
  });

  it('tolerates invalid JSON lines without crashing and continues serving jobs', async () => {
    const { dir } = createStubProject();
    const w = spawnWorker(dir);
    await w.nextMessage(); // ready

    w.send('{invalid-json');
    const errRes = await w.nextMessage();
    assert.equal(errRes.ok, false);
    assert.match(errRes.error, /Invalid JSON/);

    w.send({
      id: 'still-after-bad-json',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'ok.png'),
      frame: 0,
    });
    const okRes = await w.nextMessage();
    assert.equal(okRes.ok, true);

    w.send({ type: 'quit' });
    const exit = await w.waitForExit();
    assert.equal(exit.code, 0);
  });

  it('shuts down gracefully on SIGTERM with exit code 143 and closes active browser', async () => {
    const { dir, logFile } = createStubProject();
    const w = spawnWorker(dir);
    await w.nextMessage(); // ready

    w.send({
      id: 'still-before-sigterm',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'ok.png'),
      frame: 0,
    });
    const res = await w.nextMessage();
    assert.equal(res.ok, true);

    w.child.kill('SIGTERM');
    const exit = await w.waitForExit();
    assert.equal(exit.code, 143);

    const closes = readEvents(logFile).filter((e) => e.op === 'browserClose');
    assert.equal(closes.length, 1);
  });

  it('[R-25] forces exit when browser.close() hangs beyond RENDER_WORKER_CLOSE_TIMEOUT_MS', async () => {
    const { dir, logFile } = createStubProject({ hangOnClose: true });
    const w = spawnWorker(dir, [], { RENDER_WORKER_CLOSE_TIMEOUT_MS: '150' });
    await w.nextMessage(); // ready

    w.send({
      id: 'still-hang',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'ok.png'),
      frame: 0,
    });
    const res = await w.nextMessage();
    assert.equal(res.ok, true);

    const t0 = Date.now();
    w.send({ type: 'quit' });
    const exit = await w.waitForExit(1500);
    const elapsed = Date.now() - t0;

    assert.equal(exit.code, 0);
    assert.ok(elapsed < 1200, `Expected shutdown timeout exit well under 1200ms, took ${elapsed}ms`);
    const closes = readEvents(logFile).filter((e) => e.op === 'browserClose');
    assert.equal(closes.length, 1);
  });

  it('[R-08] bounds browser.close() with timeout on recycle when close hangs', async () => {
    const { dir, logFile } = createStubProject({ hangOnClose: true });
    const w = spawnWorker(dir, ['--recycle-every', '1'], { RENDER_WORKER_CLOSE_TIMEOUT_MS: '120' });
    await w.nextMessage(); // ready

    w.send({
      id: 'still-1',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'f1.png'),
      frame: 0,
    });
    assert.equal((await w.nextMessage()).ok, true);

    const t0 = Date.now();
    w.send({
      id: 'still-2',
      type: 'still',
      composition: 'ShotRenderer',
      output: path.join(dir, 'f2.png'),
      frame: 1,
    });
    const res2 = await w.nextMessage(2000);
    const elapsed = Date.now() - t0;
    assert.equal(res2.ok, true);
    assert.ok(elapsed < 1200, `Expected recycle close timeout well under 1200ms, took ${elapsed}ms`);

    w.send({ type: 'quit' });
    await w.waitForExit(1500);
    const opens = readEvents(logFile).filter((e) => e.op === 'openBrowser');
    assert.equal(opens.length, 2);
  });

  it('[R-08] bounds browser.close() with timeout on job-error reset when close hangs', async () => {
    const { dir, logFile } = createStubProject({ hangOnClose: true });
    const w = spawnWorker(dir, [], { RENDER_WORKER_CLOSE_TIMEOUT_MS: '120' });
    await w.nextMessage(); // ready

    const t0 = Date.now();
    w.send({
      id: 'err-hang',
      type: 'render',
      composition: 'ShotRenderer',
      output: path.join(dir, 'FAIL_DETERMINISTIC.mp4'),
    });
    const failRes = await w.nextMessage(2000);
    const elapsed = Date.now() - t0;
    assert.equal(failRes.ok, false);
    assert.ok(elapsed < 1200, `Expected error-reset close timeout well under 1200ms, took ${elapsed}ms`);

    w.send({ type: 'quit' });
    await w.waitForExit(1500);
    const closes = readEvents(logFile).filter((e) => e.op === 'browserClose');
    assert.equal(closes.length, 1);
  });
});
