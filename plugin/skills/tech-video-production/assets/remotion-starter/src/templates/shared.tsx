import React, {useMemo} from 'react';
import {spring} from 'remotion';
import {getTheme, ResolvedTheme} from '../theme';
import {ChapterMeta, ShotTimeline, StyleConfig, StyleDimensions, ThemeName} from '../types';
import {settleTranslatePx, snapUnitProgress} from '../utils/continuity';

export interface TemplateComponentProps {
  shot: ShotTimeline;
  chapter: ChapterMeta;
  theme?: ThemeName;
  style?: StyleConfig;
  styleDimensions?: StyleDimensions;
}

export const STAGE_STYLE: React.CSSProperties = {
  position: 'absolute',
  top: 96,
  left: 72,
  right: 72,
  bottom: 164,
  display: 'flex',
  flexDirection: 'column',
  justifyContent: 'center',
  boxSizing: 'border-box',
};

export function useResolvedPalette(
  theme?: ThemeName,
  style?: StyleConfig,
  styleDimensions?: StyleDimensions,
): ResolvedTheme {
  return useMemo(() => getTheme(theme, style, styleDimensions), [theme, style, styleDimensions]);
}

export function stageStyleFor(palette: ResolvedTheme): React.CSSProperties {
  return {
    ...STAGE_STYLE,
    left: palette.stagePadX,
    right: palette.stagePadX,
    gap: palette.densityGap,
  };
}

export function buildSmoothSvgPath(pts: Array<{x: number; y: number}>): string {
  if (pts.length === 0) return '';
  if (pts.length === 1) return `M ${pts[0].x} ${pts[0].y}`;
  if (pts.length === 2) return `M ${pts[0].x} ${pts[0].y} L ${pts[1].x} ${pts[1].y}`;
  let d = `M ${pts[0].x} ${pts[0].y}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(0, i - 1)];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[Math.min(pts.length - 1, i + 2)];
    const cp1x = p1.x + (p2.x - p0.x) / 6;
    const cp1y = p1.y + (p2.y - p0.y) / 6;
    const cp2x = p2.x - (p3.x - p1.x) / 6;
    const cp2y = p2.y - (p3.y - p1.y) / 6;
    d += ` C ${cp1x.toFixed(1)} ${cp1y.toFixed(1)}, ${cp2x.toFixed(1)} ${cp2y.toFixed(1)}, ${p2.x} ${p2.y}`;
  }
  return d;
}

export function stableTranslate(axis: 'X' | 'Y', px: number): string | undefined {
  const settled = settleTranslatePx(px, 0.25);
  return settled === 0 ? undefined : `translate${axis}(${settled}px)`;
}

export function beatReveal(
  frame: number,
  fps: number,
  beatFrames: number[],
  itemIdx: number,
  palette?: ResolvedTheme,
): number {
  const trigger = beatFrames[Math.min(itemIdx, Math.max(0, beatFrames.length - 1))] ?? itemIdx * 8;
  const raw = spring({
    frame: Math.max(0, frame - Math.max(0, trigger - 6)),
    fps,
    config: palette?.springConfig ?? {damping: 16, stiffness: 140, mass: 0.7},
  });
  return snapUnitProgress(raw, 0.004);
}
