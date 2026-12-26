import {CameraMotion, ShotTransitionIn, ShotTransitionOut} from '../types';

export interface CameraTransformResult {
  scale: number;
  translateX: number;
  translateY: number;
  transform: string;
}

export interface TransitionStyleResult {
  opacity: number;
  transform: string;
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function smoothstep(t: number): number {
  const c = clamp01(t);
  return c * c * (3 - 2 * c);
}

/**
 * Snaps spring/progress values near 0 or 1 to exact rest bounds so animated layers
 * stop sub-pixel oscillation after settling.
 */
export function snapUnitProgress(value: number, eps: number = 0.004): number {
  if (!Number.isFinite(value)) return 0;
  if (Math.abs(1 - value) < eps) return 1;
  if (Math.abs(value) < eps) return 0;
  return value;
}

/**
 * Snaps tiny translation residuals to 0 and quantizes active offsets to half-pixel increments
 * to prevent sub-pixel text shimmer during motion.
 */
export function settleTranslatePx(px: number, eps: number = 0.25): number {
  if (!Number.isFinite(px) || Math.abs(px) < eps) return 0;
  return Math.round(px * 2) / 2;
}

/**
 * Computes deterministic frame-accurate 2D camera pan/zoom transform for persistent-canvas continuity.
 * Returns identity (`transform: 'none'`) when `camera` is omitted or effectively at rest.
 * Supports optional `camera.settleFrames` to reach the target framing quickly and hold completely static.
 */
export function computeCameraTransform(
  localFrame: number,
  durationInFrames: number,
  camera?: CameraMotion,
): CameraTransformResult {
  if (!camera) {
    return {scale: 1, translateX: 0, translateY: 0, transform: 'none'};
  }

  const maxSpan = Math.max(1, durationInFrames - 1);
  const settleSpan =
    typeof camera.settleFrames === 'number' && Number.isFinite(camera.settleFrames) && camera.settleFrames > 0
      ? Math.max(1, Math.min(maxSpan, camera.settleFrames))
      : maxSpan;
  const rawT = durationInFrames <= 1 ? 1 : clamp01(localFrame / settleSpan);
  const eased = camera.easing === 'linear' ? rawT : smoothstep(rawT);

  const fromScale = camera.fromScale ?? 1;
  const toScale = camera.toScale ?? fromScale;
  const fromX = camera.fromX ?? 0;
  const toX = camera.toX ?? fromX;
  const fromY = camera.fromY ?? 0;
  const toY = camera.toY ?? fromY;

  const scale = fromScale + (toScale - fromScale) * eased;
  const translateX = fromX + (toX - fromX) * eased;
  const translateY = fromY + (toY - fromY) * eased;

  if (Math.abs(scale - 1) < 1e-4 && Math.abs(translateX) < 0.25 && Math.abs(translateY) < 0.25) {
    return {scale: 1, translateX: 0, translateY: 0, transform: 'none'};
  }

  return {
    scale,
    translateX,
    translateY,
    transform: `translate3d(${translateX.toFixed(2)}px, ${translateY.toFixed(2)}px, 0) scale(${scale.toFixed(4)})`,
  };
}

/**
 * Computes smooth entry/exit shot transitions within `min(12 frames, durationInFrames / 4)`.
 * 100% backward-compatible: returns `{ opacity: 1, transform: 'none' }` when omitted or `'cut'`.
 */
export function computeTransitionStyle(
  localFrame: number,
  durationInFrames: number,
  transitionIn?: ShotTransitionIn,
  transitionOut?: ShotTransitionOut,
  _fps: number = 30,
): TransitionStyleResult {
  const hasIn = Boolean(transitionIn && transitionIn !== 'cut');
  const hasOut = Boolean(transitionOut && transitionOut !== 'cut');
  if (!hasIn && !hasOut) {
    return {opacity: 1, transform: 'none'};
  }

  const safeDuration = Math.max(1, durationInFrames);
  const win = Math.max(1, Math.min(12, Math.floor(safeDuration / 4)));

  let opacity = 1;
  let scale = 1;
  let tx = 0;

  if (hasIn && localFrame < win) {
    const e = smoothstep(localFrame / win);
    opacity *= e;
    if (transitionIn === 'zoom-in') {
      scale *= 0.94 + 0.06 * e;
    } else if (transitionIn === 'slide-left') {
      tx += (1 - e) * 64;
    }
  }

  if (hasOut && localFrame >= safeDuration - win) {
    const rem = Math.max(0, safeDuration - 1 - localFrame);
    const e = smoothstep(rem / win);
    opacity *= e;
    if (transitionOut === 'zoom-out') {
      scale *= 0.94 + 0.06 * e;
    } else if (transitionOut === 'slide-left') {
      tx -= (1 - e) * 64;
    }
  }

  opacity = snapUnitProgress(opacity, 1e-3);
  const isIdentityTransform = Math.abs(scale - 1) < 1e-4 && Math.abs(tx) < 0.25;
  const transform =
    isIdentityTransform
      ? 'none'
      : `translate3d(${tx.toFixed(2)}px, 0px, 0) scale(${scale.toFixed(4)})`;

  return {opacity, transform};
}
