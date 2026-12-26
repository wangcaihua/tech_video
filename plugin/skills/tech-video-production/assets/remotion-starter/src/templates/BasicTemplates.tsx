import React from 'react';
import {interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {FONTS} from '../theme';
import {snapUnitProgress} from '../utils/continuity';
import {getActiveBeatIndex} from '../utils/geometry';
import {resolveItemSyncState} from '../utils/sync';
import {beatReveal, stableTranslate, stageStyleFor, TemplateComponentProps, useResolvedPalette} from './shared';

// 1. title-hero
export const TitleHeroTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const p = (shot.templateProps ?? {}) as {headline?: string; subtitle?: string; tags?: string[]};
  const enter = snapUnitProgress(spring({frame, fps, config: palette.springConfig}), 0.004);
  const ty = interpolate(enter, [0, 1], [palette.motionDistance, 0]);
  const heroTransform = stableTranslate('Y', ty);

  return (
    <div style={{...stageStyleFor(palette), alignItems: 'center', textAlign: 'center', transform: heroTransform}}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 14,
          color: accent,
          fontSize: 16,
          fontFamily: FONTS.mono,
          fontWeight: 700,
          letterSpacing: 2.2,
          textTransform: 'uppercase',
          marginBottom: 24,
        }}
      >
        <span style={{width: 28, height: 1.5, backgroundColor: accent, opacity: 0.7}} />
        <span>CHAPTER {chapter.index} · {chapter.title}</span>
        <span style={{width: 28, height: 1.5, backgroundColor: accent, opacity: 0.7}} />
      </div>
      <div
        style={{
          fontSize: 72,
          fontWeight: 800,
          fontFamily: palette.displayFont,
          lineHeight: 1.16,
          letterSpacing: -0.8,
          maxWidth: 1480,
          color: palette.textPrimary,
          textWrap: 'balance',
        }}
      >
        {p.headline ?? shot.title}
      </div>
      {p.subtitle ? (
        <div
          style={{
            fontSize: 27,
            color: palette.textSecondary,
            marginTop: 24,
            maxWidth: 1220,
            lineHeight: 1.5,
            textWrap: 'balance',
          }}
        >
          {p.subtitle}
        </div>
      ) : null}
      {Array.isArray(p.tags) && p.tags.length > 0 ? (
        <div style={{display: 'flex', gap: 18, marginTop: 40, flexWrap: 'wrap', justifyContent: 'center'}}>
          {p.tags.map((t, i) => {
            const tagPop = snapUnitProgress(
              spring({frame: Math.max(0, frame - 8 - i * 4), fps, config: palette.springConfig}),
              0.004,
            );
            return (
              <span
                key={i}
                style={{
                  padding: '6px 14px',
                  borderBottom: `1.5px solid ${accent}66`,
                  fontFamily: FONTS.mono,
                  fontSize: 15,
                  color: palette.textMuted,
                  opacity: tagPop,
                  transform: stableTranslate('Y', interpolate(tagPop, [0, 1], [10, 0])),
                }}
              >
                {t}
              </span>
            );
          })}
        </div>
      ) : null}
    </div>
  );
};

// 4. comparison-split
export const ComparisonSplitTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    leftTitle?: string;
    rightTitle?: string;
    rows?: Array<{label: string; left: string; right: string}>;
  };
  const rows = p.rows ?? [];
  const cellRadius = palette.decarded ? 0 : Math.min(12, palette.cardRadius);
  const headerRadius = palette.decarded ? 0 : Math.min(14, palette.cardRadius);
  return (
    <div style={stageStyleFor(palette)}>
      <div style={{display: 'grid', gridTemplateColumns: '240px 1fr 1fr', gap: palette.densityGap}}>
        <div />
        <div
          style={{
            padding: '15px 24px',
            borderRadius: headerRadius,
            backgroundColor: palette.decarded ? 'transparent' : 'rgba(244, 63, 94, 0.14)',
            border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid rgba(244, 63, 94, 0.45)`,
            borderBottom: palette.decarded ? `2px solid ${palette.accentRose}` : undefined,
            fontSize: 23,
            fontWeight: 800,
            color: palette.accentRose,
          }}
        >
          {p.leftTitle ?? 'Before'}
        </div>
        <div
          style={{
            padding: '15px 24px',
            borderRadius: headerRadius,
            backgroundColor: palette.decarded ? 'transparent' : `${accent}22`,
            border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${accent}88`,
            borderBottom: palette.decarded ? `2px solid ${accent}` : undefined,
            fontSize: 23,
            fontWeight: 800,
            color: accent,
          }}
        >
          {p.rightTitle ?? 'After'}
        </div>
      </div>
      {rows.map((r, i) => {
        const sync = resolveItemSyncState(shot.segments, shot.beatFrames, beat, i);
        const pop = sync.isRevealed ? beatReveal(frame, fps, shot.beatFrames, sync.revealBeat, palette) : 0;
        const isCurrent = sync.isCurrent;
        const rowOpacity =
          isCurrent || sync.isOverview
            ? Math.max(0.25, pop)
            : sync.isPast
              ? 0.78
              : 0.14;
        return (
          <div
            key={i}
            style={{
              display: 'grid',
              gridTemplateColumns: '240px 1fr 1fr',
              gap: palette.densityGap,
              opacity: rowOpacity,
              transform: stableTranslate('X', interpolate(sync.isRevealed ? pop : 0, [0, 1], [-14, 0])),
            }}
          >
            <div
              style={{
                padding: '16px 20px',
                borderRadius: cellRadius,
                backgroundColor: palette.decarded ? 'transparent' : palette.bgCard,
                border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${palette.borderSubtle}`,
                borderBottom: palette.decarded ? `1px solid ${palette.hairline}` : undefined,
                fontSize: 19,
                fontWeight: 700,
                color: palette.textSecondary,
              }}
            >
              {r.label}
            </div>
            <div
              style={{
                padding: '16px 24px',
                borderRadius: cellRadius,
                backgroundColor: palette.decarded ? 'transparent' : palette.bgCard,
                border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${palette.borderSubtle}`,
                borderBottom: palette.decarded ? `1px solid ${palette.hairline}` : undefined,
                fontSize: 20,
                color: palette.textSecondary,
              }}
            >
              {r.left}
            </div>
            <div
              style={{
                padding: '16px 24px',
                borderRadius: cellRadius,
                backgroundColor: palette.decarded ? 'transparent' : palette.bgCard,
                border: palette.decarded
                  ? 'none'
                  : `${palette.cardBorderWidth}px solid ${isCurrent ? accent : `${accent}55`}`,
                borderBottom: palette.decarded
                  ? `${isCurrent ? 2 : 1}px solid ${isCurrent ? accent : palette.hairline}`
                  : undefined,
                fontSize: 20,
                fontWeight: 600,
                color: palette.textPrimary,
              }}
            >
              {r.right}
            </div>
          </div>
        );
      })}
    </div>
  );
};

// 6. metric-dashboard
export const MetricDashboardTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    metrics?: Array<{label: string; value: string; delta?: string; detail?: string}>;
  };
  const metrics = p.metrics ?? [];
  return (
    <div style={{...stageStyleFor(palette), display: 'grid', gridTemplateColumns: `repeat(${Math.min(3, Math.max(1, metrics.length))}, 1fr)`, gap: palette.densityGap + 6, alignContent: 'center'}}>
      {metrics.map((m, i) => {
        const sync = resolveItemSyncState(shot.segments, shot.beatFrames, beat, i);
        const pop = sync.isRevealed ? beatReveal(frame, fps, shot.beatFrames, sync.revealBeat, palette) : 0;
        const isCurrent = sync.isCurrent;
        const cardOpacity =
          isCurrent || sync.isOverview
            ? Math.max(0.25, pop)
            : sync.isPast
              ? 0.78
              : 0.14;
        return (
          <div
            key={i}
            style={{
              padding: '32px 28px',
              borderRadius: palette.cardRadius,
              backgroundColor: palette.decarded ? 'transparent' : palette.bgCard,
              border: palette.decarded
                ? 'none'
                : `${Math.max(1.5, palette.cardBorderWidth)}px solid ${isCurrent ? accent : sync.isPast || sync.isOverview ? `${accent}77` : palette.borderSubtle}`,
              borderTop: palette.decarded
                ? `${isCurrent ? 3 : 1.5}px solid ${isCurrent ? accent : palette.hairline}`
                : undefined,
              opacity: cardOpacity,
              transform: stableTranslate('Y', interpolate(sync.isRevealed ? pop : 0, [0, 1], [18, 0])),
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
            }}
          >
            <div style={{fontSize: 20, color: palette.textMuted, fontWeight: 600}}>{m.label}</div>
            <div style={{fontSize: 54, fontWeight: 800, fontFamily: FONTS.mono, color: palette.textPrimary}}>{m.value}</div>
            {m.delta ? <div style={{fontSize: 22, fontWeight: 700, color: palette.accentGreen}}>{m.delta}</div> : null}
            {m.detail ? <div style={{fontSize: 17, color: palette.textSecondary, lineHeight: 1.45}}>{m.detail}</div> : null}
          </div>
        );
      })}
    </div>
  );
};

// 7. summary-takeaways
export const SummaryTakeawaysTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {points?: Array<string | {title: string; detail?: string}>};
  const points = (p.points ?? []).map((pt) => (typeof pt === 'string' ? {title: pt} : pt));
  return (
    <div style={stageStyleFor(palette)}>
      {points.map((pt, i) => {
        const sync = resolveItemSyncState(shot.segments, shot.beatFrames, beat, i);
        const pop = sync.isRevealed ? beatReveal(frame, fps, shot.beatFrames, sync.revealBeat, palette) : 0;
        const isCurrent = sync.isCurrent;
        const itemOpacity =
          isCurrent || sync.isOverview
            ? Math.max(0.25, pop)
            : sync.isPast
              ? 0.78
              : 0.14;
        return (
          <div
            key={i}
            style={{
              display: 'flex',
              alignItems: 'flex-start',
              gap: 20,
              padding: '22px 28px',
              borderRadius: palette.cardRadius,
              backgroundColor: palette.decarded ? 'transparent' : isCurrent ? `${accent}1C` : palette.bgCard,
              border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${isCurrent ? accent : palette.borderSubtle}`,
              borderLeft: palette.decarded ? `${isCurrent ? 4 : 2}px solid ${isCurrent ? accent : palette.hairline}` : undefined,
              opacity: itemOpacity,
              transform: stableTranslate('X', interpolate(sync.isRevealed ? pop : 0, [0, 1], [-18, 0])),
            }}
          >
            <span
              style={{
                width: 38,
                height: 38,
                borderRadius: palette.decarded ? 0 : Math.min(10, palette.cardRadius),
                backgroundColor: palette.decarded ? 'transparent' : `${accent}28`,
                color: accent,
                fontFamily: FONTS.mono,
                fontWeight: 800,
                fontSize: 20,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}
            >
              {i + 1}
            </span>
            <div>
              <div style={{fontSize: 26, fontWeight: 700, color: palette.textPrimary}}>{pt.title}</div>
              {pt.detail ? <div style={{fontSize: 19, color: palette.textSecondary, marginTop: 6}}>{pt.detail}</div> : null}
            </div>
          </div>
        );
      })}
    </div>
  );
};
