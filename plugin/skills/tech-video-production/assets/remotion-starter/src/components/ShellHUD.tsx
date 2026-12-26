import React, {useMemo} from 'react';
import {AbsoluteFill, interpolate} from 'remotion';
import {FONTS, getTheme} from '../theme';
import {ChapterMeta, HudMode, ShotStreamContext, ShotTimeline} from '../types';

function formatClock(frames: number, fps: number): string {
  const safeFps = Number.isFinite(fps) && fps > 0 ? fps : 30;
  const safeFrames = Number.isFinite(frames) && frames > 0 ? frames : 0;
  const totalSec = Math.floor(safeFrames / safeFps);
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export const ShellHUD: React.FC<{
  streamContext: ShotStreamContext;
  shot: ShotTimeline;
  chapter: ChapterMeta;
  localFrame: number;
  children: React.ReactNode;
}> = ({streamContext, shot, chapter, localFrame, children}) => {
  const {fps, totalShots, chaptersMeta, shotPosInChapter, theme, style, styleDimensions} = streamContext;
  const palette = useMemo(
    () => getTheme(theme, style, styleDimensions),
    [theme, style, styleDimensions],
  );

  // Smart breathing default: title-hero opens clean unless explicitly overridden; otherwise follows style.hud
  const hudMode: HudMode =
    shot.hudMode ??
    streamContext.hudMode ??
    styleDimensions?.hud ??
    style?.hud ??
    (shot.template === 'title-hero' ? 'clean' : palette.style.hud);
  const subStyle = palette.style.subtitle;
  const accentColor = palette.accentPrimaryOverride ?? chapter.color;
  const transStyle = palette.style.transition;

  const segments = Array.isArray(shot.segments) ? shot.segments : [];
  const safeChaptersMeta = Array.isArray(chaptersMeta) ? chaptersMeta : [];

  let activeSeg = segments[0];
  for (const seg of segments) {
    if (localFrame >= seg.startFrame - 2) {
      activeSeg = seg;
    }
  }

  const segLocal = Math.max(0, localFrame - (activeSeg?.startFrame ?? 0));
  const subOpacity = interpolate(segLocal, [0, 5], [0.25, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const rawSubY = interpolate(segLocal, [0, 6], [4, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const subY = Math.abs(rawSubY) < 0.25 ? 0 : Math.round(rawSubY);
  const subTransform = subY !== 0 ? `translateY(${subY}px)` : undefined;

  // Transition style: 'cut' (instant), 'fade' (4f dissolve), 'slide' (6f horizontal micro-slide + fade)
  // When the shot explicitly specifies transitionIn/transitionOut, Root.tsx handles transitions directly so we skip fallback stacking.
  const hasExplicitShotTransition = shot.transitionIn !== undefined || shot.transitionOut !== undefined;
  const shotOpacity =
    hasExplicitShotTransition || transStyle === 'cut'
      ? 1
      : interpolate(
          localFrame,
          [0, 4, Math.max(5, shot.durationInFrames - 4), Math.max(6, shot.durationInFrames)],
          [0, 1, 1, 0],
          {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}
        );
  const rawShotTx =
    !hasExplicitShotTransition && transStyle === 'slide'
      ? interpolate(localFrame, [0, 7], [16, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'})
      : 0;
  const shotTx = Math.abs(rawShotTx) < 0.25 ? 0 : Math.round(rawShotTx);

  const subText = activeSeg?.text ?? '';
  const subFontSize = subText.length <= 36 ? 32 : subText.length <= 50 ? 27 : 24;

  // Overall video progress fraction for ultra-clean hairline bar
  const {totalMetaShots, priorShots} = useMemo(() => {
    const total = Math.max(1, safeChaptersMeta.reduce((acc, c) => acc + Math.max(1, c.shotCount), 0));
    const prior = safeChaptersMeta
      .filter((c) => c.index < chapter.index)
      .reduce((acc, c) => acc + Math.max(1, c.shotCount), 0);
    return {totalMetaShots: total, priorShots: prior};
  }, [safeChaptersMeta, chapter.index]);
  const shotFrac = Math.min(1, Math.max(0, localFrame / Math.max(1, shot.durationInFrames)));
  const overallProgressPct = Math.min(100, ((priorShots + shotPosInChapter + shotFrac) / totalMetaShots) * 100);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: palette.bgDeep,
        fontFamily: FONTS.sans,
        color: palette.textPrimary,
        overflow: 'hidden',
        WebkitFontSmoothing: 'antialiased',
        textRendering: 'geometricPrecision',
      }}
    >
      {palette.showAmbientGlow ? (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            background: `radial-gradient(circle at 18% 18%, ${accentColor}16 0%, transparent 46%), radial-gradient(circle at 84% 78%, ${accentColor}0D 0%, transparent 50%)`,
          }}
        />
      ) : null}
      {palette.showGrid ? (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            backgroundImage: `radial-gradient(${palette.gridDot} 1px, transparent 1px)`,
            backgroundSize: '36px 36px',
            opacity: 0.65,
          }}
        />
      ) : null}
      {palette.showCoordGrid ? (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            backgroundImage: `linear-gradient(to right, ${palette.gridDot} 1px, transparent 1px), linear-gradient(to bottom, ${palette.gridDot} 1px, transparent 1px)`,
            backgroundSize: '48px 48px',
            opacity: 0.8,
          }}
        />
      ) : null}

      {/* TOP HUD: 'clean' omits header entirely; 'minimal' renders borderless editorial breadcrumb; 'full' renders classic bar */}
      {hudMode === 'minimal' ? (
        <div
          style={{
            position: 'absolute',
            top: 24,
            left: 72,
            right: 72,
            height: 44,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            borderBottom: `1px solid ${palette.hairline}`,
            paddingBottom: 10,
            boxSizing: 'border-box',
            zIndex: 20,
          }}
        >
          <div style={{display: 'flex', alignItems: 'center', gap: 12, minWidth: 0}}>
            <span
              style={{
                width: 8,
                height: 8,
                borderRadius: 99,
                backgroundColor: accentColor,
                flexShrink: 0,
              }}
            />
            <span
              style={{
                fontSize: 14,
                fontWeight: 800,
                letterSpacing: 0.6,
                textTransform: 'uppercase',
                color: accentColor,
                flexShrink: 0,
              }}
            >
              CH.{chapter.index} · {chapter.title}
            </span>
            <span style={{color: palette.textMuted, opacity: 0.45}}>/</span>
            <span
              style={{
                fontSize: 17,
                fontWeight: 600,
                color: palette.textSecondary,
                whiteSpace: 'nowrap',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
              }}
            >
              {shot.title}
            </span>
          </div>
          <div style={{display: 'flex', alignItems: 'center', gap: 16, flexShrink: 0}}>
            {shot.sourceBadge ? (
              <span style={{fontFamily: FONTS.mono, fontSize: 13, color: palette.textMuted}}>
                {shot.sourceBadge}
              </span>
            ) : null}
            <span style={{fontFamily: FONTS.mono, fontSize: 13, color: palette.textMuted, opacity: 0.75}}>
              {String(shot.index).padStart(2, '0')}/{totalShots}
            </span>
          </div>
        </div>
      ) : hudMode === 'full' ? (
        <div
          style={{
            position: 'absolute',
            top: 20,
            left: 72,
            right: 72,
            height: 56,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: palette.decarded ? '0 4px' : '0 20px',
            backgroundColor: palette.decarded ? 'transparent' : palette.bgPanel,
            border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${palette.borderSubtle}`,
            borderBottom: palette.decarded ? `1px solid ${palette.hairline}` : undefined,
            borderRadius: palette.cardRadius,
            boxSizing: 'border-box',
            zIndex: 20,
          }}
        >
          <div style={{display: 'flex', alignItems: 'center', gap: 14, minWidth: 0}}>
            <span
              style={{
                padding: '4px 12px',
                borderRadius: palette.decarded ? 0 : Math.min(8, palette.cardRadius),
                backgroundColor: palette.decarded ? 'transparent' : `${accentColor}28`,
                border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${accentColor}88`,
                borderBottom: palette.decarded ? `2px solid ${accentColor}` : undefined,
                color: accentColor,
                fontSize: 14,
                fontWeight: 800,
                flexShrink: 0,
              }}
            >
              CH.{chapter.index} · {chapter.title}
            </span>
            <span style={{color: palette.textMuted, fontSize: 16}}>|</span>
            <span
              style={{
                fontSize: 18,
                fontWeight: 700,
                color: palette.textPrimary,
                whiteSpace: 'nowrap',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
              }}
            >
              <span style={{color: palette.textMuted, fontFamily: FONTS.mono, marginRight: 8}}>
                {String(shot.index).padStart(2, '0')}/{totalShots}
              </span>
              {shot.title}
            </span>
          </div>
          <div style={{display: 'flex', alignItems: 'center', gap: 14, flexShrink: 0}}>
            {shot.sourceBadge ? (
              <span
                style={{
                  fontFamily: FONTS.mono,
                  fontSize: 13,
                  color: palette.accentBlue,
                  backgroundColor: palette.decarded ? 'transparent' : `${palette.accentBlue}1A`,
                  border: palette.decarded ? 'none' : `1px solid ${palette.accentBlue}44`,
                  padding: '4px 11px',
                  borderRadius: palette.decarded ? 0 : Math.min(8, palette.cardRadius),
                }}
              >
                {shot.sourceBadge}
              </span>
            ) : null}
            <span style={{fontFamily: FONTS.mono, fontSize: 14, color: palette.textMuted, fontWeight: 600}}>
              {formatClock(localFrame, fps)} / {formatClock(shot.durationInFrames, fps)}
            </span>
          </div>
        </div>
      ) : null}

      {/* SAFE MAIN STAGE (y: 96..904, x: 72..1848) */}
      <div style={{position: 'absolute', inset: 0, opacity: shotOpacity, transform: shotTx !== 0 ? `translateX(${shotTx}px)` : undefined}}>{children}</div>

      {/* SUBTITLE BAND: 3 composable styles ('cinema' | 'pill' | 'broadcast'), omitted when subtitle === 'none' */}
      {activeSeg && !palette.hideSubtitle ? (
        subStyle === 'broadcast' ? (
          <div
            style={{
              position: 'absolute',
              left: 0,
              right: 0,
              bottom: hudMode === 'full' ? 48 : 4,
              minHeight: 74,
              backgroundColor: palette.bgSubtitle,
              borderTop: `2px solid ${accentColor}`,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '12px 120px',
              boxSizing: 'border-box',
              zIndex: 25,
              pointerEvents: 'none',
            }}
          >
            <div
              style={{
                fontSize: subFontSize,
                fontWeight: 700,
                lineHeight: 1.3,
                color: palette.name === 'swiss-editorial' ? '#FFFFFF' : palette.textSubtitle,
                letterSpacing: 0.4,
                textAlign: 'center',
                opacity: subOpacity,
                transform: subTransform,
                maxWidth: 1620,
                textWrap: 'balance',
              }}
            >
              {subText}
            </div>
          </div>
        ) : subStyle === 'pill' ? (
          <div
            style={{
              position: 'absolute',
              left: 96,
              right: 96,
              bottom: hudMode === 'full' ? 56 : 26,
              minHeight: 72,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              zIndex: 25,
              pointerEvents: 'none',
            }}
          >
            <div
              style={{
                padding: '12px 32px',
                borderRadius: palette.cardRadius,
                backgroundColor: palette.bgSubtitle,
                border: `${palette.cardBorderWidth}px solid ${accentColor}77`,
                boxShadow: palette.isLight ? '0 8px 24px rgba(15, 23, 42, 0.12)' : '0 10px 30px rgba(0, 0, 0, 0.55)',
                fontSize: subFontSize,
                fontWeight: 700,
                lineHeight: 1.28,
                color: palette.name === 'swiss-editorial' ? '#FFFFFF' : palette.textSubtitle,
                letterSpacing: 0.4,
                textAlign: 'center',
                opacity: subOpacity,
                transform: subTransform,
                maxWidth: 1640,
                whiteSpace: 'normal',
                textWrap: 'balance',
                wordBreak: 'keep-all',
                overflowWrap: 'anywhere',
              }}
            >
              {subText}
            </div>
          </div>
        ) : (
          <div
            style={{
              position: 'absolute',
              left: 0,
              right: 0,
              bottom: 0,
              height: 152,
              background: palette.subtitleScrim,
              display: 'flex',
              alignItems: 'flex-end',
              justifyContent: 'center',
              padding: hudMode === 'full' ? '0 120px 58px 120px' : '0 120px 36px 120px',
              boxSizing: 'border-box',
              zIndex: 25,
              pointerEvents: 'none',
            }}
          >
            <div
              style={{
                fontSize: subFontSize,
                fontWeight: 700,
                lineHeight: 1.32,
                color: palette.textSubtitle,
                textShadow: palette.subtitleShadow,
                letterSpacing: 0.4,
                textAlign: 'center',
                opacity: subOpacity,
                transform: subTransform,
                maxWidth: 1620,
                whiteSpace: 'normal',
                textWrap: 'balance',
                wordBreak: 'keep-all',
                overflowWrap: 'anywhere',
              }}
            >
              {subText}
            </div>
          </div>
        )
      ) : null}

      {/* BOTTOM PROGRESS: ultra-sleek 3px hairline in 'clean'/'minimal', full labeled bar in 'full' */}
      {hudMode === 'full' ? (
        <div
          style={{
            position: 'absolute',
            left: 72,
            right: 72,
            bottom: 16,
            height: 28,
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            zIndex: 26,
          }}
        >
          {safeChaptersMeta.map((ch) => {
            let fill = 0;
            if (ch.index < chapter.index) fill = 100;
            else if (ch.index === chapter.index) {
              fill = ((shotPosInChapter + shotFrac) / Math.max(1, ch.shotCount)) * 100;
            }
            const isCurrent = ch.id === chapter.id;
            const segAccent = palette.accentPrimaryOverride ?? ch.color;
            return (
              <div key={ch.id} style={{flex: Math.max(1, ch.shotCount), display: 'flex', flexDirection: 'column', gap: 4}}>
                <div
                  style={{
                    fontSize: 11,
                    fontWeight: isCurrent ? 800 : 600,
                    color: isCurrent ? segAccent : palette.textMuted,
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                  }}
                >
                  {ch.index}. {ch.title}
                </div>
                <div style={{height: 5, borderRadius: 99, backgroundColor: palette.borderSubtle, overflow: 'hidden'}}>
                  <div style={{width: `${fill}%`, height: '100%', backgroundColor: segAccent, borderRadius: 99}} />
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div
          style={{
            position: 'absolute',
            left: 0,
            right: 0,
            bottom: 0,
            height: 4,
            backgroundColor: palette.hairline,
            zIndex: 26,
          }}
        >
          <div style={{width: `${overallProgressPct}%`, height: '100%', backgroundColor: accentColor}} />
        </div>
      )}
    </AbsoluteFill>
  );
};
