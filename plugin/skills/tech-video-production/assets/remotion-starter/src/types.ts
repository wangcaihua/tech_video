export type ThemeName =
  | 'dark-tech'
  | 'chalkboard'
  | 'light-paper'
  | 'apple-keynote'
  | 'swiss-editorial'
  | 'cyber-terminal';

export type HudMode = 'clean' | 'minimal' | 'full';
export type SubtitleStyle = 'cinema' | 'pill' | 'broadcast';
export type SurfaceStyle = 'borderless' | 'glass' | 'brutalist';
export type TypographyStyle = 'geometric' | 'editorial' | 'mono-tech';
export type MotionStyle = 'snappy' | 'smooth' | 'minimal';
export type BackgroundStyle = 'solid' | 'dots' | 'spotlight';
export type AccentStyle = 'theme' | 'cool' | 'warm';
export type DensityStyle = 'airy' | 'balanced' | 'compact';
export type TransitionStyle = 'cut' | 'fade' | 'slide';
export type ChartVisualStyle = 'sharp' | 'curved' | 'minimal';

export type CanvasDimension =
  | 'obsidian'
  | 'slate-dark'
  | 'warm-paper'
  | 'pure-white'
  | 'terminal-dark'
  | 'blueprint-navy';
export type AccentDimension =
  | 'electric-blue'
  | 'chalk-cyan'
  | 'editorial-red'
  | 'warm-amber'
  | 'terminal-green'
  | 'monochrome';
export type BackdropDimension = 'solid' | 'dots' | 'grid' | 'spotlight';
export type SubtitleDimension = 'cinema' | 'pill' | 'broadcast' | 'none';
export type DiagramLineDimension = 'bezier-glow' | 'ortho-solid' | 'minimal-thin';
export type ChartStyleDimension = 'curved-area' | 'sharp-bar' | 'tufte-minimal';
export type ChartPaletteDimension = 'categorical' | 'sequential' | 'diverging';
export type MotionDimension = 'snappy' | 'cinematic' | 'restrained';
export type AudioMoodDimension = 'pure-voice' | 'bgm-duck' | 'bgm-duck-sfx';

export interface StyleDimensions {
  canvas?: CanvasDimension;
  accent?: AccentDimension;
  backdrop?: BackdropDimension;
  typography?: TypographyStyle;
  surface?: SurfaceStyle;
  hud?: HudMode;
  subtitle?: SubtitleDimension;
  density?: DensityStyle;
  diagramLine?: DiagramLineDimension;
  chartStyle?: ChartStyleDimension;
  chartPalette?: ChartPaletteDimension;
  motion?: MotionDimension;
  audioMood?: AudioMoodDimension;
}

export interface StyleConfig {
  hud?: HudMode;
  subtitle?: SubtitleStyle;
  surface?: SurfaceStyle;
  typography?: TypographyStyle;
  motion?: MotionStyle;
  background?: BackgroundStyle;
  accent?: AccentStyle;
  density?: DensityStyle;
  transition?: TransitionStyle;
  chartStyle?: ChartVisualStyle;
}

export type SegmentFocus = 'all' | 'none' | number | string | Array<number | string>;

export interface SegmentTiming {
  index: number;
  startSec: number;
  endSec: number;
  durationSec: number;
  startFrame: number;
  endFrame: number;
  text: string;
  ttsText?: string;
  visualBeat?: string;
  focus?: SegmentFocus;
}

export interface ChapterMeta {
  id: string;
  index: number;
  title: string;
  color: string;
  shotCount: number;
}

export interface ShotStreamContext {
  fps: number;
  totalShots: number;
  theme?: ThemeName;
  style?: StyleConfig;
  styleDimensions?: StyleDimensions;
  hudMode?: HudMode;
  chaptersMeta: ChapterMeta[];
  shotPosInChapter: number;
}

export type TemplateId =
  | 'title-hero'
  | 'architecture-flow'
  | 'code-walkthrough'
  | 'comparison-split'
  | 'timeline-sequence'
  | 'metric-dashboard'
  | 'summary-takeaways'
  | 'formula-derivation'
  | 'data-chart'
  | 'custom';

export type ShotTransitionIn = 'cut' | 'fade' | 'zoom-in' | 'slide-left';
export type ShotTransitionOut = 'cut' | 'fade' | 'zoom-out' | 'slide-left';
export type CameraEasing = 'smooth' | 'linear';

export interface CameraMotion {
  fromScale?: number;
  toScale?: number;
  fromX?: number;
  toX?: number;
  fromY?: number;
  toY?: number;
  easing?: CameraEasing;
  settleFrames?: number;
}

export interface ShotTimeline {
  id: string;
  index: number;
  chapterId: string;
  title: string;
  sourceBadge?: string;
  hudMode?: HudMode;
  template?: TemplateId;
  templateProps?: Record<string, unknown>;
  transitionIn?: ShotTransitionIn;
  transitionOut?: ShotTransitionOut;
  continuityGroup?: string;
  camera?: CameraMotion;
  audioFile: string;
  startFrame: number;
  durationInFrames: number;
  durationSec: number;
  beatFrames: number[];
  segments: SegmentTiming[];
}

export interface SingleShotRenderProps extends Record<string, unknown> {
  shot: ShotTimeline;
  chapter: ChapterMeta;
  streamContext: ShotStreamContext;
  width: number;
  height: number;
}
