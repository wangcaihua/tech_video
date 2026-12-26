#!/usr/bin/env node
/**
 * Persistent Remotion Browser Worker (NDJSON stdin/stdout protocol).
 *
 * Reuses a single Headless Chromium `browserInstance` across multiple shots/stills
 * (eliminating 85x cold-start overhead on 45-minute courses), recycles the browser
 * every N jobs to prevent memory leaks, and auto-falls back from VideoToolbox
 * `hardwareAcceleration: 'required'` to `'if-possible'` on session-limit errors.
 *
 * Usage:
 *   node render_worker.mjs --project-dir <dir> --serve-url <bundleDir> [--recycle-every 12]
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import {createRequire} from 'node:module';

function parseArgs(argv) {
  const out = {projectDir: process.cwd(), serveUrl: '', recycleEvery: 12};
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--project-dir' && argv[i + 1]) out.projectDir = path.resolve(argv[++i]);
    else if (a === '--serve-url' && argv[i + 1]) out.serveUrl = path.resolve(argv[++i]);
    else if (a === '--recycle-every' && argv[i + 1]) out.recycleEvery = Math.max(1, Number(argv[++i]) || 12);
  }
  return out;
}

const args = parseArgs(process.argv);
// Redirect any third-party console output to stderr so stdout stays 100% pure NDJSON
console.log = (...a) => process.stderr.write(`${a.join(' ')}\n`);
console.info = (...a) => process.stderr.write(`${a.join(' ')}\n`);
console.warn = (...a) => process.stderr.write(`${a.join(' ')}\n`);
const req = createRequire(path.join(args.projectDir, 'package.json'));
const renderer = req('@remotion/renderer');

const isDarwin = process.platform === 'darwin';
const isAppleSilicon = isDarwin && process.arch === 'arm64';
const glRenderer = isDarwin ? 'angle' : undefined;
const HW_FALLBACK_RE = /videotoolbox|hardware|vtcompression|encoder|session/i;
const DEFAULT_CLOSE_TIMEOUT_MS = Math.max(50, Number(process.env.RENDER_WORKER_CLOSE_TIMEOUT_MS) || 3000);

let browser = null;
let jobsSinceOpen = 0;

async function closeBrowserWithTimeout(target_browser, timeoutMs = DEFAULT_CLOSE_TIMEOUT_MS) {
  if (!target_browser) return;
  let timer;
  try {
    await Promise.race([
      target_browser.close({silent: true}),
      new Promise((resolve) => {
        timer = setTimeout(resolve, timeoutMs);
      }),
    ]);
  } catch {
    // ignore close errors
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function ensureBrowser() {
  if (browser && jobsSinceOpen >= args.recycleEvery) {
    const oldBrowser = browser;
    browser = null;
    jobsSinceOpen = 0;
    await closeBrowserWithTimeout(oldBrowser);
  }
  if (!browser) {
    browser = await renderer.openBrowser('chrome', {
      chromiumOptions: glRenderer ? {gl: glRenderer} : {},
      onBrowserDownload: () => ({
        version: null,
        onProgress: () => {},
      }),
    });
    jobsSinceOpen = 0;
  }
  return browser;
}

function send(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

async function handleJob(job) {
  const inputProps = job.propsFile
    ? JSON.parse(fs.readFileSync(job.propsFile, 'utf-8'))
    : job.inputProps || {};
  const b = await ensureBrowser();
  const comp = await renderer.selectComposition({
    serveUrl: job.serveUrl || args.serveUrl,
    id: job.composition,
    inputProps,
    puppeteerInstance: b,
    chromiumOptions: glRenderer ? {gl: glRenderer} : {},
  });

  if (job.type === 'still') {
    await renderer.renderStill({
      composition: comp,
      serveUrl: job.serveUrl || args.serveUrl,
      output: job.output,
      frame: Number(job.frame ?? 0),
      inputProps,
      imageFormat: 'png',
      puppeteerInstance: b,
      chromiumOptions: glRenderer ? {gl: glRenderer} : {},
    });
    jobsSinceOpen += 1;
    return {ok: true, id: job.id, output: job.output};
  }

  const baseOpts = {
    composition: comp,
    serveUrl: job.serveUrl || args.serveUrl,
    codec: 'h264',
    outputLocation: job.output,
    inputProps,
    muted: true,
    concurrency: Number(job.concurrency || 2),
    videoBitrate: job.videoBitrate || '8M',
    imageFormat: 'png',
    frameRange: Array.isArray(job.frameRange) ? job.frameRange : null,
    puppeteerInstance: b,
    chromiumOptions: glRenderer ? {gl: glRenderer} : {},
    hardwareAcceleration: isAppleSilicon ? 'required' : 'if-possible',
  };

  try {
    await renderer.renderMedia(baseOpts);
  } catch (err) {
    const errText = String(err?.message || err);
    if (baseOpts.hardwareAcceleration === 'required' && HW_FALLBACK_RE.test(errText)) {
      // Auto-fallback when VideoToolbox session pool is saturated
      await renderer.renderMedia({...baseOpts, hardwareAcceleration: 'if-possible'});
    } else {
      throw err;
    }
  }
  jobsSinceOpen += 1;
  return {ok: true, id: job.id, output: job.output};
}

const rl = readline.createInterface({input: process.stdin, crlfDelay: Infinity});

let shuttingDown = false;
async function shutdown(exitCode = 0) {
  if (shuttingDown) return;
  shuttingDown = true;
  rl.close();
  if (browser) {
    const activeBrowser = browser;
    browser = null;
    await closeBrowserWithTimeout(activeBrowser);
  }
  process.exit(exitCode);
}

process.on('SIGINT', () => {
  void shutdown(130);
});
process.on('SIGTERM', () => {
  void shutdown(143);
});
process.on('unhandledRejection', (err) => {
  console.error(err);
  void shutdown(1);
});
process.on('uncaughtException', (err) => {
  console.error(err);
  void shutdown(1);
});

(async () => {
  send({ready: true, platform: process.platform, arch: process.arch, cpus: os.cpus().length});
  for await (const line of rl) {
    if (shuttingDown) break;
    const trimmed = line.trim();
    if (!trimmed) continue;
    let job;
    try {
      job = JSON.parse(trimmed);
    } catch (e) {
      send({ok: false, error: `Invalid JSON: ${String(e)}`});
      continue;
    }
    if (job.type === 'quit') break;
    try {
      const res = await handleJob(job);
      send(res);
    } catch (err) {
      // Reset browser on error to avoid poisoning subsequent shots
      if (browser) {
        const failedBrowser = browser;
        browser = null;
        jobsSinceOpen = 0;
        await closeBrowserWithTimeout(failedBrowser);
      }
      send({ok: false, id: job.id, error: String(err?.stack || err?.message || err).slice(0, 800)});
    }
  }
  await shutdown(0);
})().catch((err) => {
  console.error(err);
  void shutdown(1);
});
