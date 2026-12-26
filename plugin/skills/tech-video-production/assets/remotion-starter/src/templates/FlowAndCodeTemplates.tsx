import React, {useMemo} from 'react';
import {interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {FONTS} from '../theme';
import {settleTranslatePx, snapUnitProgress} from '../utils/continuity';
import {getActiveBeatIndex, getCubicBezierPoint} from '../utils/geometry';
import {resolveEdgeSyncState, resolveItemSyncState} from '../utils/sync';
import {beatReveal, stableTranslate, stageStyleFor, TemplateComponentProps, useResolvedPalette} from './shared';

// Lightweight zero-dependency syntax tokenizer for CodeWalkthroughTemplate
const CODE_KEYWORDS = new Set([
  'func', 'return', 'if', 'else', 'for', 'range', 'switch', 'case', 'type', 'struct', 'interface',
  'import', 'export', 'from', 'const', 'let', 'var', 'async', 'await', 'function', 'class', 'new',
  'def', 'try', 'except', 'finally', 'with', 'as', 'in', 'not', 'and', 'or', 'True', 'False', 'None',
  'true', 'false', 'null', 'undefined', 'pub', 'fn', 'match', 'impl', 'SELECT', 'FROM', 'WHERE',
]);

const CODE_TOKEN_RE =
  /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\/\/.*$|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g;

function renderHighlightedCode(line: string): React.ReactNode {
  const trimmed = line.trimStart();
  if (trimmed.startsWith('//') || trimmed.startsWith('#') || trimmed.startsWith('--')) {
    return <span style={{color: '#64748B', fontStyle: 'italic'}}>{line}</span>;
  }
  CODE_TOKEN_RE.lastIndex = 0;
  const parts: React.ReactNode[] = [];
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let k = 0;
  while ((match = CODE_TOKEN_RE.exec(line)) !== null) {
    if (match.index > lastIdx) {
      parts.push(<span key={k++}>{line.slice(lastIdx, match.index)}</span>);
    }
    const tok = match[0];
    let color = '#E2E8F0';
    if (tok.startsWith('//')) color = '#64748B';
    else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) color = '#86EFAC';
    else if (/^\d/.test(tok)) color = '#FBBF24';
    else if (CODE_KEYWORDS.has(tok)) color = '#C084FC';
    else if (/^[A-Z]/.test(tok)) color = '#38BDF8';
    parts.push(<span key={k++} style={{color}}>{tok}</span>);
    lastIdx = match.index + tok.length;
  }
  if (lastIdx < line.length) {
    parts.push(<span key={k++}>{line.slice(lastIdx)}</span>);
  }
  return parts;
}

// 2. architecture-flow (multi-row auto-layout + exact Cubic Bezier forward & feedback arcs + arrowheads)
export const ArchitectureFlowTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    nodes?: Array<{id: string; label: string; sub?: string; color?: string; row?: number}>;
    edges?: Array<{from: string; to: string; label?: string}>;
  };
  const nodes = useMemo(() => p.nodes ?? [], [p.nodes]);
  const edges = useMemo(() => p.edges ?? [], [p.edges]);
  const stageW = 1776;
  const stageH = 760;

  const {nodeW, nodeH, posMap, nodeIdxMap, edgeGeometries} = useMemo(() => {
    const cols = nodes.length <= 4 ? Math.max(1, nodes.length) : Math.ceil(nodes.length / 2);
    const rows = nodes.length <= 4 ? 1 : 2;
    const nW = Math.max(80, Math.min(290, Math.floor((stageW - 140) / cols) - 52));
    const nH = rows === 1 ? 132 : 118;
    const spacingX = cols > 1 ? (stageW - nW - 140) / (cols - 1) : 0;

    const map = new Map<string, {x: number; y: number; row: number}>();
    const idxMap = new Map<string, number>();
    nodes.forEach((n, idx) => {
      const r = typeof n.row === 'number' ? n.row : Math.floor(idx / cols);
      const c = idx % cols;
      const x = cols === 1 ? (stageW - nW) / 2 : 70 + c * spacingX;
      const y =
        rows === 1
          ? stageH / 2 - nH / 2 + (c % 2 === 0 ? -36 : 36)
          : r === 0
            ? 140
            : stageH - 140 - nH;
      map.set(n.id, {x, y, row: r});
      idxMap.set(n.id, idx);
    });

    const geoms = edges.map((e) => {
      const a = map.get(e.from);
      const b = map.get(e.to);
      if (!a || !b) return null;

      let p0: {x: number; y: number};
      let p1: {x: number; y: number};
      let p2: {x: number; y: number};
      let p3: {x: number; y: number};

      if (b.x > a.x + 20) {
        p0 = {x: a.x + nW, y: a.y + nH / 2};
        p3 = {x: b.x - 6, y: b.y + nH / 2};
        const dx = Math.max(60, (p3.x - p0.x) * 0.45);
        p1 = {x: p0.x + dx, y: p0.y};
        p2 = {x: p3.x - dx, y: p3.y};
      } else if (a.row !== b.row) {
        const down = b.y > a.y;
        p0 = {x: a.x + nW / 2, y: down ? a.y + nH : a.y};
        p3 = {x: b.x + nW / 2, y: down ? b.y - 6 : b.y + nH + 6};
        const dy = Math.max(70, Math.abs(p3.y - p0.y) * 0.5);
        p1 = {x: p0.x, y: p0.y + (down ? dy : -dy)};
        p2 = {x: p3.x, y: p3.y + (down ? -dy : dy)};
      } else {
        const arcSign = a.row === 0 ? -1 : 1;
        const arcOffset = 115;
        p0 = {x: a.x + nW / 2, y: arcSign < 0 ? a.y : a.y + nH};
        p3 = {x: b.x + nW / 2, y: arcSign < 0 ? b.y - 6 : b.y + nH + 6};
        p1 = {x: p0.x, y: p0.y + arcSign * arcOffset};
        p2 = {x: p3.x, y: p3.y + arcSign * arcOffset};
      }

      const d = `M ${p0.x} ${p0.y} C ${p1.x} ${p1.y}, ${p2.x} ${p2.y}, ${p3.x} ${p3.y}`;
      const orthoD = `M ${p0.x} ${p0.y} L ${(p0.x + p3.x) / 2} ${p0.y} L ${(p0.x + p3.x) / 2} ${p3.y} L ${p3.x} ${p3.y}`;
      const mid = getCubicBezierPoint(p0, p1, p2, p3, 0.5);
      return {from: e.from, to: e.to, p0, p1, p2, p3, d, orthoD, mid, label: e.label};
    });

    return {nodeW: nW, nodeH: nH, posMap: map, nodeIdxMap: idxMap, edgeGeometries: geoms};
  }, [nodes, edges]);

  const markerId = `arrow-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const isMinimalLine = palette.diagramLine === 'minimal-thin';
  const isOrthoLine = palette.diagramLine === 'ortho-solid';

  return (
    <div style={stageStyleFor(palette)}>
      <svg width={stageW} height={stageH} viewBox={`0 0 ${stageW} ${stageH}`}>
        <defs>
          <marker id={markerId} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill={accent} />
          </marker>
        </defs>
        {edgeGeometries.map((g, idx) => {
          if (!g) return null;
          const edgeSync = resolveEdgeSyncState(
            shot.segments, shot.beatFrames, beat, g.from, g.to,
            nodeIdxMap.get(g.from) ?? -1, nodeIdxMap.get(g.to) ?? -1,
          );
          const edgeOpacity = edgeSync.isHighlighted || edgeSync.isOverview ? 1 : edgeSync.isRevealed ? 0.65 : 0.12;
          const edgeWidth = isMinimalLine ? (edgeSync.isHighlighted ? 2.8 : 2) : edgeSync.isHighlighted ? 4 : 3;
          const showPulse = (edgeSync.isHighlighted || edgeSync.isOverview) && !isOrthoLine;
          const t = ((frame * 0.018 + idx * 0.27) % 1 + 1) % 1;
          const pt = getCubicBezierPoint(g.p0, g.p1, g.p2, g.p3, t);
          return (
            <g key={idx} opacity={edgeOpacity}>
              <path
                d={isOrthoLine ? g.orthoD : g.d}
                fill="none"
                stroke={edgeSync.isHighlighted ? accent : `${accent}99`}
                strokeWidth={edgeWidth}
                strokeDasharray={isOrthoLine || isMinimalLine ? undefined : '8 6'}
                markerEnd={`url(#${markerId})`}
              />
              {showPulse ? <circle cx={pt.x} cy={pt.y} r={isMinimalLine ? 4 : 5.5} fill="#FFFFFF" /> : null}
              {showPulse && !isMinimalLine ? <circle cx={pt.x} cy={pt.y} r={11} fill={`${accent}55`} /> : null}
              {g.label ? (
                <text x={g.mid.x} y={g.mid.y - 12} textAnchor="middle" fill={palette.textMuted} stroke={palette.bgDeep} strokeWidth={7} strokeLinejoin="round" paintOrder="stroke" fontSize={14} fontFamily={FONTS.mono}>
                  {g.label}
                </text>
              ) : null}
            </g>
          );
        })}
        {nodes.map((n, idx) => {
          const pos = posMap.get(n.id)!;
          const sync = resolveItemSyncState(shot.segments, shot.beatFrames, beat, idx, n.id);
          const pop = sync.isRevealed ? beatReveal(frame, fps, shot.beatFrames, sync.revealBeat, palette) : 0;
          const nodeAccent = n.color ?? accent;
          const nodeOpacity = sync.isCurrent || sync.isOverview ? Math.max(0.25, pop) : sync.isPast ? 0.72 : 0.14;
          const dy = settleTranslatePx(interpolate(sync.isRevealed ? pop : 0, [0, 1], [10, 0]), 0.25);
          const cx = pos.x + nodeW / 2;
          return (
            <g
              key={n.id}
              opacity={nodeOpacity}
              transform={dy !== 0 ? `translate(0 ${dy})` : undefined}
            >
              <rect
                x={pos.x}
                y={pos.y}
                width={nodeW}
                height={nodeH}
                rx={palette.cardRadius}
                fill={palette.decarded ? 'transparent' : palette.bgCard}
                stroke={sync.isCurrent ? nodeAccent : sync.isOverview ? `${nodeAccent}99` : palette.borderSubtle}
                strokeWidth={sync.isCurrent ? Math.max(2.5, palette.cardBorderWidth + 1) : palette.cardBorderWidth}
              />
              <text
                x={cx}
                y={pos.y + (n.sub ? 50 : nodeH / 2 + 8)}
                textAnchor="middle"
                fill={palette.textPrimary}
                fontSize={21}
                fontWeight={700}
                fontFamily={FONTS.sans}
              >
                {n.label}
              </text>
              {n.sub ? (
                <text
                  x={cx}
                  y={pos.y + 86}
                  textAnchor="middle"
                  fill={palette.textMuted}
                  fontSize={14}
                  fontFamily={FONTS.mono}
                >
                  {n.sub}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    </div>
  );
};

// 3. code-walkthrough (with memoized syntax highlighting + automatic viewport scrolling for >14 lines)
export const CodeWalkthroughTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    filename?: string;
    codeLines?: string[];
    highlightRanges?: Array<[number, number]>;
    callout?: string;
  };
  const lines = useMemo(() => p.codeLines ?? [], [p.codeLines]);
  const highlightedLines = useMemo(() => lines.map(renderHighlightedCode), [lines]);
  const ranges = p.highlightRanges ?? [];
  const curFocus = shot.segments?.[beat]?.focus;
  let activeRange: [number, number] | undefined;
  if (curFocus === 'none' || curFocus === 'all') {
    activeRange = undefined;
  } else if (typeof curFocus === 'number' && curFocus >= 0) {
    activeRange = ranges[Math.min(curFocus, Math.max(0, ranges.length - 1))];
  } else {
    activeRange = ranges[Math.min(beat, Math.max(0, ranges.length - 1))];
  }

  const range = activeRange;
  const validRange: [number, number] | undefined =
    Array.isArray(range) && range.length >= 2 && Number.isFinite(range[0]) && Number.isFinite(range[1])
      ? [Math.min(range[0], range[1]), Math.max(range[0], range[1])]
      : undefined;

  const maxVisibleLines = 14;
  let windowStart = 0;
  if (lines.length > maxVisibleLines && validRange) {
    const center = Math.floor((validRange[0] + validRange[1]) / 2) - 1;
    windowStart = Math.max(0, Math.min(lines.length - maxVisibleLines, center - Math.floor(maxVisibleLines / 2)));
  }
  const visibleCount = Math.min(maxVisibleLines, Math.max(0, lines.length - windowStart));
  const enter = snapUnitProgress(spring({frame, fps, config: palette.springConfig}), 0.004);

  return (
    <div style={{...stageStyleFor(palette), transform: stableTranslate('Y', interpolate(enter, [0, 1], [palette.motionDistance, 0])), opacity: enter}}>
      <div
        style={{
          backgroundColor: palette.decarded && !palette.isLight ? 'transparent' : palette.bgCode,
          border: palette.decarded ? 'none' : `${palette.cardBorderWidth}px solid ${palette.borderSubtle}`,
          borderLeft: palette.decarded ? `3px solid ${accent}` : undefined,
          borderRadius: palette.cardRadius,
          overflow: 'hidden',
          boxShadow: palette.decarded ? 'none' : '0 20px 50px rgba(0,0,0,0.4)',
        }}
      >
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '14px 24px',
            backgroundColor: palette.decarded && !palette.isLight ? 'transparent' : palette.bgCodeHeader,
            borderBottom: `1px solid ${palette.decarded ? palette.hairline : palette.borderSubtle}`,
            fontFamily: FONTS.mono,
            fontSize: 16,
            color: '#93C5FD',
          }}
        >
          <span>
            {p.filename ?? 'source.ts'}
            {lines.length > maxVisibleLines ? `  (L${windowStart + 1}-L${windowStart + visibleCount}/${lines.length})` : ''}
          </span>
          {p.callout ? <span style={{color: accent}}>{p.callout}</span> : null}
        </div>
        <div style={{padding: '18px 26px', fontFamily: FONTS.mono, fontSize: 19, lineHeight: 1.62}}>
          {highlightedLines.slice(windowStart, windowStart + maxVisibleLines).map((highlighted, i) => {
            const lineNo = windowStart + i + 1;
            const hi = !validRange || (lineNo >= validRange[0] && lineNo <= validRange[1]);
            return (
              <div
                key={lineNo}
                style={{
                  display: 'flex',
                  gap: 20,
                  padding: '2px 12px',
                  borderRadius: palette.decarded ? 0 : Math.min(8, palette.cardRadius),
                  backgroundColor: hi && validRange ? `${accent}28` : 'transparent',
                  borderLeft: hi && validRange ? `3px solid ${accent}` : '3px solid transparent',
                  opacity: hi ? 1 : 0.62,
                  color: '#E2E8F0',
                  whiteSpace: 'pre',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                }}
              >
                <span style={{color: '#94A3B8', minWidth: 34, textAlign: 'right', userSelect: 'none'}}>
                  {String(lineNo).padStart(2, '0')}
                </span>
                <span style={{color: '#E2E8F0'}}>{highlighted}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};

// 5. timeline-sequence (true vertical swimlane lifelines + animated directional arrows)
export const TimelineSequenceTemplate: React.FC<TemplateComponentProps> = ({shot, chapter, theme, style, styleDimensions}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const palette = useResolvedPalette(theme, style, styleDimensions);
  const accent = palette.accentPrimaryOverride ?? chapter.color;
  const beat = getActiveBeatIndex(frame, shot.beatFrames);
  const p = (shot.templateProps ?? {}) as {
    actors?: string[];
    steps?: Array<{from: string; to: string; label: string; badge?: string}>;
  };
  const actors = useMemo(() => (p.actors && p.actors.length > 0 ? p.actors : ['Client', 'Server']), [p.actors]);
  const steps = p.steps ?? [];
  const stageW = 1776;
  const stageH = 740;
  const actorIdx = useMemo(() => {
    const map = new Map<string, number>();
    actors.forEach((a, i) => map.set(a, i));
    return map;
  }, [actors]);

  const padX = 150;
  const colSpan = actors.length > 1 ? (stageW - 2 * padX) / (actors.length - 1) : 0;
  const colX = (name: string, fallbackIdx: number) => {
    const idx = actorIdx.get(name) ?? fallbackIdx;
    return actors.length === 1 ? stageW / 2 : padX + idx * colSpan;
  };
  const headerY = 26;
  const headerH = 54;
  const topLineY = headerY + headerH + 28;
  const stepGap = Math.min(108, Math.max(68, (stageH - topLineY - 40) / Math.max(1, steps.length)));
  const markerId = `seq-arrow-${shot.id.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const isMinimalLine = palette.diagramLine === 'minimal-thin';
  const isOrthoLine = palette.diagramLine === 'ortho-solid';

  return (
    <div style={stageStyleFor(palette)}>
      <svg width={stageW} height={stageH} viewBox={`0 0 ${stageW} ${stageH}`}>
        <defs>
          <marker id={markerId} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 1.5 L 10 5 L 0 8.5 z" fill={accent} />
          </marker>
        </defs>
        {actors.map((a, i) => {
          const x = actors.length === 1 ? stageW / 2 : padX + i * colSpan;
          const boxW = Math.min(260, Math.max(150, colSpan - 36));
          return (
            <g key={a}>
              <line
                x1={x}
                y1={headerY + headerH}
                x2={x}
                y2={stageH - 16}
                stroke={palette.textMuted}
                strokeOpacity={0.58}
                strokeWidth={isMinimalLine ? 1.5 : 2.2}
                strokeDasharray={isOrthoLine ? undefined : '8 6'}
              />
              {palette.decarded ? (
                <line
                  x1={x - boxW / 2}
                  y1={headerY + headerH}
                  x2={x + boxW / 2}
                  y2={headerY + headerH}
                  stroke={`${accent}88`}
                  strokeWidth={palette.cardBorderWidth}
                />
              ) : (
                <rect
                  x={x - boxW / 2}
                  y={headerY}
                  width={boxW}
                  height={headerH}
                  rx={palette.cardRadius}
                  fill={palette.bgCard}
                  stroke={`${accent}88`}
                  strokeWidth={palette.cardBorderWidth}
                />
              )}
              <text x={x} y={headerY + 34} textAnchor="middle" fill={palette.textPrimary} fontSize={20} fontWeight={700} fontFamily={FONTS.sans}>
                {a}
              </text>
            </g>
          );
        })}
        {steps.map((st, i) => {
          const sync = resolveItemSyncState(shot.segments, shot.beatFrames, beat, i);
          const pop = sync.isRevealed ? beatReveal(frame, fps, shot.beatFrames, sync.revealBeat, palette) : 0;
          const isCurrent = sync.isCurrent;
          const y = topLineY + i * stepGap + 24;
          const x1 = colX(st.from, 0);
          const x2 = colX(st.to, Math.min(1, actors.length - 1));
          const sameCol = Math.abs(x2 - x1) < 10;
          const drawX2 = x1 + (x2 - x1) * Math.max(0.05, pop);
          const midX = sameCol ? x1 + 90 : (x1 + x2) / 2;
          const lineStroke = isCurrent ? accent : palette.accentBlue;
          const lineWidth = isMinimalLine ? (isCurrent ? 2.2 : 1.5) : isCurrent ? 3.5 : 2.2;
          const lineDash = !isOrthoLine && !isMinimalLine ? '8 5' : undefined;
          const pulseT = ((frame * 0.025 + i * 0.2) % 1 + 1) % 1;
          const pulseX = x1 + (drawX2 - x1) * pulseT;
          const stepOpacity = !sync.isRevealed ? 0.08 : isCurrent || sync.isOverview ? Math.max(0.25, pop) : 0.72;
          return (
            <g key={i} opacity={stepOpacity}>
              {sync.isRevealed ? (
                sameCol ? (
                  <path
                    d={`M ${x1} ${y - 12} C ${x1 + 90} ${y - 12}, ${x1 + 90} ${y + 18}, ${x1 + 6} ${y + 18}`}
                    fill="none"
                    stroke={lineStroke}
                    strokeWidth={lineWidth}
                    strokeDasharray={lineDash}
                    markerEnd={`url(#${markerId})`}
                  />
                ) : (
                  <line
                    x1={x1}
                    y1={y}
                    x2={drawX2}
                    y2={y}
                    stroke={lineStroke}
                    strokeWidth={lineWidth}
                    strokeDasharray={lineDash}
                    markerEnd={`url(#${markerId})`}
                  />
                )
              ) : null}
              {sync.isRevealed && !sameCol && !isOrthoLine && !isMinimalLine && isCurrent ? (
                <>
                  <circle cx={pulseX} cy={y} r={9} fill={`${accent}44`} />
                  <circle cx={pulseX} cy={y} r={4.5} fill="#FFFFFF" />
                </>
              ) : null}
              <rect
                x={midX - 180}
                y={y - 34}
                width={360}
                height={28}
                rx={palette.decarded ? 0 : Math.min(8, palette.cardRadius)}
                fill={palette.decarded ? palette.bgDeep : isCurrent ? `${accent}28` : palette.bgCard}
                stroke={palette.decarded ? 'none' : isCurrent ? accent : palette.borderSubtle}
                strokeWidth={palette.decarded ? 0 : palette.cardBorderWidth}
              />
              <text x={midX} y={y - 15} textAnchor="middle" fill={palette.textPrimary} fontSize={16} fontWeight={700} fontFamily={FONTS.sans}>
                {String(i + 1).padStart(2, '0')} · {st.label}
                {st.badge ? `  [${st.badge}]` : ''}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
};
