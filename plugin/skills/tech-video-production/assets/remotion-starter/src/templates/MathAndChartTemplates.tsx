import React, {useMemo} from 'react';
import {interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {FONTS} from '../theme';
import {computeChartScale} from '../utils/chartScale';
import {snapUnitProgress} from '../utils/continuity';
import {getActiveBeatIndex} from '../utils/geometry';
import {latexToMathML} from '../utils/latexMathML';
import {matchesFocus, resolveItemSyncState} from '../utils/sync';
import {beatReveal, buildSmoothSvgPath, stableTranslate, stageStyleFor, TemplateComponentProps, useResolvedPalette} from './shared';

export {computeChartScale} from '../utils/chartScale';

function clampedSpring(frame: number, fps: number, config: {damping?: number; stiffness?: number; mass?: number}): number {
  return Math.max(0, Math.min(1, snapUnitProgress(spring({frame: Math.max(0, frame), fps, config}), 0.004)));
}

// 8. formula-derivation (native Chromium MathML step-by-step derivation + variable legend)
export const FormulaDerivationTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    title?: string;
    steps?: Array<{latex: string; label?: string; note?: string}>;
    variables?: Array<{symbol: string; meaning: string; color?: string}>;
  };
  const steps = useMemo(() => p.steps ?? [], [p.steps]);
  const variables = useMemo(() => p.variables ?? [], [p.variables]);
  const hasVars = variables.length > 0;
  const stepHtmlList = useMemo(() => steps.map((st) => latexToMathML(st?.latex ?? '', 'block')), [steps]);
  const varHtmlList = useMemo(() => variables.map((v) => latexToMathML(v?.symbol ?? '', 'inline')), [variables]);

  return (
    <div style={stageStyleFor(palette)}>
      {p.title ? (
        <div style={{display: 'flex', alignItems: 'baseline', gap: 16}}>
          <span style={{fontSize: 32, fontWeight: 800, fontFamily: palette.displayFont, color: palette.textPrimary}}>
            {p.title}
          </span>
        </div>
      ) : null}

      <div style={{display: 'flex', gap: 40, flex: 1, alignItems: 'center', minHeight: 0}}>
        <div style={{flex: 1, display: 'flex', flexDirection: 'column', gap: 22, justifyContent: 'center'}}>
          {steps.map((st, i) => {
            const sync = resolveItemSyncState(shot.segments, shot.beatFrames, beat, i);
            const pop = sync.isRevealed ? beatReveal(frame, fps, shot.beatFrames, sync.revealBeat, palette) : 0;
            const isCurrent = sync.isCurrent;
            const isPast = sync.isPast;
            const stepOpacity =
              isCurrent || sync.isOverview
                ? Math.max(0.3, pop)
                : isPast
                  ? 0.65
                  : 0.14;
            const html = stepHtmlList[i] ?? '';
            return (
              <div
                key={i}
                style={{
                  padding: '16px 24px 18px 26px',
                  borderRadius: palette.decarded ? 0 : Math.min(12, palette.cardRadius),
                  backgroundColor: isCurrent && !palette.decarded ? `${accent}14` : 'transparent',
                  borderLeft: `${isCurrent ? 4 : 2}px solid ${isCurrent ? accent : palette.hairline}`,
                  opacity: stepOpacity,
                  transform: stableTranslate('Y', interpolate(sync.isRevealed ? pop : 0, [0, 1], [12, 0])),
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 16}}>
                  <span
                    style={{
                      fontFamily: FONTS.mono,
                      fontSize: 13,
                      fontWeight: 700,
                      letterSpacing: 1,
                      color: isCurrent ? accent : palette.textMuted,
                    }}
                  >
                    {String(i + 1).padStart(2, '0')}
                    {st.label ? ` · ${st.label}` : ''}
                  </span>
                  {st.note ? (
                    <span style={{fontSize: 16, color: palette.textSecondary, fontWeight: 500}}>{st.note}</span>
                  ) : null}
                </div>
                <div
                  style={{
                    fontSize: steps.length <= 3 ? 38 : 30,
                    color: palette.textPrimary,
                    fontFamily: FONTS.math,
                    lineHeight: 1.45,
                    display: 'flex',
                    justifyContent: 'center',
                    padding: '4px 0',
                  }}
                  dangerouslySetInnerHTML={{__html: html}}
                />
              </div>
            );
          })}
        </div>

        {hasVars ? (
          <div
            style={{
              width: 390,
              flexShrink: 0,
              paddingLeft: 28,
              borderLeft: `1px solid ${palette.hairline}`,
              display: 'flex',
              flexDirection: 'column',
              gap: 18,
              alignSelf: 'center',
            }}
          >
            <div style={{fontSize: 13, fontFamily: FONTS.mono, fontWeight: 700, color: palette.textMuted, letterSpacing: 1.4}}>
              SYMBOLS &amp; VARIABLES
            </div>
            {variables.map((v, idx) => {
              const vColor = v.color ?? accent;
              const symHtml = varHtmlList[idx] ?? '';
              return (
                <div
                  key={idx}
                  style={{
                    display: 'flex',
                    alignItems: 'baseline',
                    gap: 16,
                    paddingBottom: 14,
                    borderBottom: idx < variables.length - 1 ? `1px solid ${palette.hairline}` : 'none',
                  }}
                >
                  <div
                    style={{
                      minWidth: 72,
                      fontSize: 24,
                      fontWeight: 700,
                      color: vColor,
                      fontFamily: FONTS.math,
                      flexShrink: 0,
                    }}
                    dangerouslySetInnerHTML={{__html: symHtml}}
                  />
                  <div
                    style={{
                      fontSize: 17,
                      color: palette.textSecondary,
                      lineHeight: 1.45,
                      textWrap: 'balance',
                    }}
                  >
                    {v.meaning}
                  </div>
                </div>
              );
            })}
          </div>
        ) : null}
      </div>
    </div>
  );
};

// 9. data-chart (deterministic animated SVG line / bar / area chart + reference line + annotations)
export const DataChartTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    chartType?: 'line' | 'bar' | 'area';
    title?: string;
    xLabel?: string;
    yLabel?: string;
    unit?: string;
    categories?: string[];
    series?: Array<{name: string; values: number[]; color?: string}>;
    referenceLine?: {value: number; label: string; color?: string};
    annotations?: Array<{index: number; seriesIndex?: number; text: string}>;
  };

  const chartType = p.chartType ?? 'bar';
  const categories = useMemo(() => p.categories ?? [], [p.categories]);
  const series = useMemo(() => p.series ?? [], [p.series]);
  const unit = p.unit ?? '';
  const refLine = p.referenceLine;
  const annotations = useMemo(() => p.annotations ?? [], [p.annotations]);

  const svgW = 1776, svgH = 660, padL = 110, padR = 88, padT = 44, padB = 78;
  const plotW = svgW - padL - padR;
  const plotH = svgH - padT - padB;
  const catCount = Math.max(1, categories.length, ...series.map((s) => (Array.isArray(s?.values) ? s.values.length : 0)));
  const chartVisual = palette.style.chartStyle;
  const seriesColors = palette.seriesColors;

  const {yMin, yMax, yTicks, zeroY, xCenters, seriesPaths} = useMemo(() => {
    const allVals = [...series.flatMap((s) => (Array.isArray(s?.values) ? s.values : [])), ...(refLine ? [refLine.value] : [])];
    const scale = computeChartScale(allVals);
    const span = Math.max(1e-9, scale.yMax - scale.yMin);
    const mapY = (val: number) => padT + plotH - ((val - scale.yMin) / span) * plotH;
    const baseZeroY = mapY(Math.max(scale.yMin, Math.min(scale.yMax, 0)));

    const centers = Array.from({length: catCount}, (_, idx) =>
      chartType === 'bar'
        ? padL + ((idx + 0.5) / catCount) * plotW
        : catCount === 1 ? padL + plotW / 2 : padL + (idx / (catCount - 1)) * plotW,
    );

    const paths = series.map((s) => {
      const vals = Array.isArray(s?.values) ? s.values : [];
      const pts = vals.map((v, ci) => {
        const safeV = Number.isFinite(v) ? v : 0;
        return {x: centers[ci] ?? padL, y: mapY(safeV), v: safeV};
      });
      if (pts.length === 0) return {pts, lineD: '', areaD: ''};
      const lineD = chartVisual === 'curved' ? buildSmoothSvgPath(pts) : pts.map((pt, i) => `${i === 0 ? 'M' : 'L'} ${pt.x} ${pt.y}`).join(' ');
      const areaD = `${lineD} L ${pts[pts.length - 1].x} ${baseZeroY} L ${pts[0].x} ${baseZeroY} Z`;
      return {pts, lineD, areaD};
    });

    return {yMin: scale.yMin, yMax: scale.yMax, yTicks: scale.ticks, zeroY: baseZeroY, xCenters: centers, seriesPaths: paths};
  }, [series, refLine, catCount, chartType, chartVisual, plotW, plotH]);

  const yToPx = (val: number) => padT + plotH - (((Number.isFinite(val) ? val : 0) - yMin) / Math.max(1e-9, yMax - yMin)) * plotH;
  const xCenter = (idx: number) => xCenters[idx] ?? padL;

  const drawProg = clampedSpring(frame - 4, fps, palette.springConfig);
  const clipId = `chart-clip-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const curChartFocus = shot.segments?.[beat]?.focus;
  const hasSelectiveChartFocus =
    curChartFocus !== undefined && curChartFocus !== 'all' && curChartFocus !== 'none';

  return (
    <div style={{...stageStyleFor(palette), gap: 12}}>
      <div style={{display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', padding: '0 8px'}}>
        <div style={{display: 'flex', alignItems: 'baseline', gap: 14}}>
          {p.title ? (
            <span style={{fontSize: 30, fontWeight: 800, fontFamily: palette.displayFont, color: palette.textPrimary}}>
              {p.title}
            </span>
          ) : null}
          {p.yLabel ? (
            <span style={{fontSize: 15, fontFamily: FONTS.mono, color: palette.textMuted}}>({p.yLabel})</span>
          ) : null}
        </div>
        <div style={{display: 'flex', alignItems: 'center', gap: 20}}>
          {series.map((s, si) => {
            const c = s.color ?? seriesColors[si % seriesColors.length];
            return (
              <div key={si} style={{display: 'flex', alignItems: 'center', gap: 8, fontSize: 16, fontWeight: 700, color: palette.textSecondary}}>
                <span style={{width: 12, height: 12, borderRadius: chartVisual === 'sharp' ? 1 : 3, backgroundColor: c, display: 'inline-block'}} />
                <span>{s.name}</span>
              </div>
            );
          })}
        </div>
      </div>

      <div style={{padding: '4px 0'}}>
        <svg width={svgW} height={svgH} viewBox={`0 0 ${svgW} ${svgH}`} style={{width: '100%', height: 'auto', display: 'block'}}>
          <defs>
            <clipPath id={clipId}>
              <rect x={padL - 48} y={0} width={(plotW + 120) * Math.min(1, drawProg)} height={svgH} />
            </clipPath>
            {series.map((s, si) => {
              const c = s.color ?? seriesColors[si % seriesColors.length];
              return (
                <linearGradient key={si} id={`${clipId}-grad-${si}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={c} stopOpacity={0.34} />
                  <stop offset="100%" stopColor={c} stopOpacity={0.02} />
                </linearGradient>
              );
            })}
          </defs>

          {yTicks.map((tv, ti) => {
            if (chartVisual === 'minimal' && ti > 0 && ti < yTicks.length - 1 && ti % 2 === 1) return null;
            const y = yToPx(tv);
            const isZero = tv === 0;
            return (
              <g key={ti}>
                <line
                  x1={padL}
                  y1={y}
                  x2={padL + plotW}
                  y2={y}
                  stroke={palette.borderSubtle}
                  strokeWidth={isZero || ti === 0 ? 2 : 1}
                  strokeDasharray={isZero || ti === 0 ? undefined : '6 6'}
                />
                <text x={padL - 16} y={y + 6} textAnchor="end" fill={palette.textMuted} fontSize={16} fontFamily={FONTS.mono}>
                  {tv}{unit}
                </text>
              </g>
            );
          })}

          {categories.map((cat, ci) => {
            const x = xCenter(ci);
            const isFocus = hasSelectiveChartFocus
              ? matchesFocus(curChartFocus, ci, cat)
              : curChartFocus === 'all'
                ? true
                : ci === Math.min(beat, catCount - 1);
            return (
              <text
                key={ci}
                x={x}
                y={padT + plotH + 38}
                textAnchor="middle"
                fill={isFocus ? palette.textPrimary : palette.textMuted}
                fontSize={18}
                fontWeight={isFocus ? 800 : 600}
                fontFamily={FONTS.sans}
              >
                {cat}
              </text>
            );
          })}
          {p.xLabel ? (
            <text x={padL + plotW / 2} y={svgH - 8} textAnchor="middle" fill={palette.textMuted} fontSize={15} fontFamily={FONTS.mono}>
              {p.xLabel}
            </text>
          ) : null}

          {refLine ? (
            <g>
              <line
                x1={padL}
                y1={yToPx(refLine.value)}
                x2={padL + plotW}
                y2={yToPx(refLine.value)}
                stroke={refLine.color ?? palette.accentAmber}
                strokeWidth={2.5}
                strokeDasharray="10 6"
              />
              <rect
                x={padL + 12}
                y={yToPx(refLine.value) - 32}
                width={236}
                height={26}
                rx={7}
                fill={palette.bgPanel}
                stroke={refLine.color ?? palette.accentAmber}
                strokeWidth={1.5}
              />
              <text
                x={padL + 130}
                y={yToPx(refLine.value) - 14}
                textAnchor="middle"
                fill={refLine.color ?? palette.accentAmber}
                fontSize={14}
                fontWeight={800}
                fontFamily={FONTS.mono}
              >
                {refLine.label} ({refLine.value}{unit})
              </text>
            </g>
          ) : null}

          {chartType === 'bar'
            ? categories.map((cat, ci) => {
                const groupW = (plotW / catCount) * 0.68;
                const barW = Math.max(18, Math.min(92, groupW / Math.max(1, series.length) - 8));
                const totalGroupW = barW * series.length + 8 * Math.max(0, series.length - 1);
                const startX = xCenter(ci) - totalGroupW / 2;
                const isBarFocused = !hasSelectiveChartFocus || matchesFocus(curChartFocus, ci, cat);
                const barOpacity = hasSelectiveChartFocus ? (isBarFocused ? 0.96 : 0.34) : 0.92;
                return (
                  <g key={ci} opacity={isBarFocused ? 1 : 0.45}>
                    {series.map((s, si) => {
                      const vals = Array.isArray(s?.values) ? s.values : [];
                      const rawVal = vals[ci] ?? 0;
                      const val = Number.isFinite(rawVal) ? rawVal : 0;
                      const c = s.color ?? seriesColors[si % seriesColors.length];
                      const barProg = clampedSpring(frame - 4 - ci * 4 - si * 2, fps, palette.springConfig);
                      const valY = yToPx(val);
                      const fullH = Math.abs(zeroY - valY);
                      const curH = Math.max(0, fullH * barProg);
                      const bx = startX + si * (barW + 8);
                      const isNeg = val < 0;
                      const by = isNeg ? zeroY : zeroY - curH;
                      const labelY = isNeg ? by + curH + 20 : by - 10;
                      const barRx = chartVisual === 'sharp' ? 1 : chartVisual === 'minimal' ? 3 : 8;
                      return (
                        <g key={si}>
                          <rect x={bx} y={by} width={barW} height={curH} rx={barRx} fill={c} opacity={barOpacity} />
                          <text
                            x={bx + barW / 2}
                            y={labelY}
                            textAnchor="middle"
                            fill={palette.textPrimary}
                            fontSize={16}
                            fontWeight={700}
                            fontFamily={FONTS.mono}
                            opacity={barProg}
                          >
                            {val}{unit}
                          </text>
                        </g>
                      );
                    })}
                  </g>
                );
              })
            : null}

          {chartType === 'line' || chartType === 'area' ? (
            <g clipPath={`url(#${clipId})`}>
              {series.map((s, si) => {
                const c = s.color ?? seriesColors[si % seriesColors.length];
                const {pts, lineD, areaD} = seriesPaths[si] ?? {pts: [], lineD: '', areaD: ''};
                if (pts.length === 0) return null;
                return (
                  <g key={si}>
                    {chartType === 'area' && chartVisual !== 'minimal' ? <path d={areaD} fill={`url(#${clipId}-grad-${si})`} /> : null}
                    <path d={lineD} fill="none" stroke={c} strokeWidth={chartVisual === 'minimal' ? 3 : 4} strokeLinecap="round" strokeLinejoin="round" />
                    {pts.map((pt, ci) => (
                      <g key={ci}>
                        {chartVisual !== 'minimal' ? <circle cx={pt.x} cy={pt.y} r={9} fill={`${c}44`} /> : null}
                        <circle cx={pt.x} cy={pt.y} r={chartVisual === 'minimal' ? 4 : 5} fill="#FFFFFF" stroke={c} strokeWidth={2.5} />
                        <text
                          x={pt.x}
                          y={pt.y - 16}
                          textAnchor="middle"
                          fill={palette.textPrimary}
                          fontSize={15}
                          fontWeight={700}
                          fontFamily={FONTS.mono}
                        >
                          {pt.v}{unit}
                        </text>
                      </g>
                    ))}
                  </g>
                );
              })}
            </g>
          ) : null}

          {annotations.map((ann, ai) => {
            const s = series[ann?.seriesIndex ?? 0];
            const vals = Array.isArray(s?.values) ? s.values : [];
            const annText = typeof ann?.text === 'string' ? ann.text : '';
            if (!s || !annText || typeof ann.index !== 'number' || ann.index < 0 || ann.index >= vals.length) return null;
            const ax = xCenter(ann.index);
            const anchorVal =
              chartType === 'bar'
                ? Math.max(...series.map((sr) => (Array.isArray(sr.values) && Number.isFinite(sr.values[ann.index]) ? sr.values[ann.index] : -Infinity)))
                : vals[ann.index];
            const ay = yToPx(Number.isFinite(anchorVal) ? anchorVal : vals[ann.index]);
            const pop = clampedSpring(frame - 14 - ai * 6, fps, palette.springConfig);
            const boxW = Math.max(150, Math.min(340, annText.length * 14 + 34));
            const bx = Math.max(padL + 8, Math.min(padL + plotW - boxW - 8, ax - boxW / 2));
            const by = Math.max(6, ay - 76);
            const leaderY2 = Math.max(by + 30, ay - 30);
            return (
              <g key={ai} opacity={pop}>
                {leaderY2 > by + 32 ? (
                  <line x1={ax} y1={by + 30} x2={ax} y2={leaderY2} stroke={accent} strokeWidth={1.8} strokeDasharray="4 4" />
                ) : null}
                <rect x={bx} y={by} width={boxW} height={30} rx={palette.decarded ? 0 : Math.min(8, palette.cardRadius)} fill={palette.bgSubtitle} stroke={accent} strokeWidth={palette.cardBorderWidth} />
                <text x={bx + boxW / 2} y={by + 20} textAnchor="middle" fill={palette.textSubtitle} fontSize={14} fontWeight={700} fontFamily={FONTS.sans}>
                  {annText}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
};
