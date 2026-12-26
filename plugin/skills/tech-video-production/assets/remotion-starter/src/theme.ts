import {
  AccentDimension,
  AccentStyle,
  BackgroundStyle,
  CanvasDimension,
  ChartVisualStyle,
  DensityStyle,
  DiagramLineDimension,
  HudMode,
  MotionStyle,
  StyleConfig,
  StyleDimensions,
  SubtitleStyle,
  SurfaceStyle,
  ThemeName,
  TransitionStyle,
  TypographyStyle,
} from './types';

export interface ResolvedStyle {
  hud: HudMode;
  subtitle: SubtitleStyle;
  surface: SurfaceStyle;
  typography: TypographyStyle;
  motion: MotionStyle;
  background: BackgroundStyle;
  accent: AccentStyle;
  density: DensityStyle;
  transition: TransitionStyle;
  chartStyle: ChartVisualStyle;
}

export interface ThemePalette {
  name: ThemeName;
  isLight: boolean;
  bgDeep: string;
  bgPanel: string;
  bgCard: string;
  bgCode: string;
  bgCodeHeader: string;
  bgSubtitle: string;
  subtitleScrim: string;
  subtitleShadow: string;
  borderSubtle: string;
  hairline: string;
  gridDot: string;
  showGrid: boolean;
  showAmbientGlow: boolean;
  defaultStyle: ResolvedStyle;
  textPrimary: string;
  textSecondary: string;
  textMuted: string;
  textSubtitle: string;
  accentBlue: string;
  accentCyan: string;
  accentGreen: string;
  accentAmber: string;
  accentRose: string;
  accentPurple: string;
}

export interface ResolvedTheme extends ThemePalette {
  style: ResolvedStyle;
  displayFont: string;
  decarded: boolean;
  cardRadius: number;
  cardBorderWidth: number;
  stagePadX: number;
  densityGap: number;
  springConfig: {damping: number; stiffness: number; mass: number};
  motionDistance: number;
  accentPrimaryOverride: string | null;
  seriesColors: string[];
  showCoordGrid: boolean;
  hideSubtitle: boolean;
  diagramLine: DiagramLineDimension;
}

export const FONTS = {
  sans: '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, sans-serif',
  serif: '"Songti SC", "STSong", "Georgia", "Times New Roman", serif',
  math: '"STIX Two Math", "Cambria Math", "Times New Roman", serif',
  mono: '"JetBrains Mono", "SF Mono", Menlo, Monaco, Consolas, monospace',
} as const;

export const THEMES: Record<ThemeName, ThemePalette> = {
  'dark-tech': {
    name: 'dark-tech',
    isLight: false,
    bgDeep: '#090D16',
    bgPanel: 'rgba(13, 19, 33, 0.88)',
    bgCard: 'rgba(17, 24, 39, 0.78)',
    bgCode: 'rgba(11, 16, 28, 0.94)',
    bgCodeHeader: 'rgba(17, 24, 39, 0.94)',
    bgSubtitle: 'rgba(9, 13, 22, 0.88)',
    subtitleScrim: 'linear-gradient(180deg, rgba(9,13,22,0) 0%, rgba(9,13,22,0.82) 55%, rgba(9,13,22,0.96) 100%)',
    subtitleShadow: '0 2px 16px rgba(0, 0, 0, 0.85), 0 1px 3px rgba(0, 0, 0, 0.95)',
    borderSubtle: 'rgba(148, 163, 184, 0.2)',
    hairline: 'rgba(148, 163, 184, 0.14)',
    gridDot: 'rgba(148, 163, 184, 0.11)',
    showGrid: true,
    showAmbientGlow: true,
    defaultStyle: {
      hud: 'minimal', subtitle: 'cinema', surface: 'glass', typography: 'geometric', motion: 'smooth',
      background: 'dots', accent: 'theme', density: 'balanced', transition: 'fade', chartStyle: 'curved',
    },
    textPrimary: '#F8FAFC',
    textSecondary: '#CBD5E1',
    textMuted: '#94A3B8',
    textSubtitle: '#F8FAFC',
    accentBlue: '#3B82F6',
    accentCyan: '#06B6D4',
    accentGreen: '#10B981',
    accentAmber: '#F59E0B',
    accentRose: '#F43F5E',
    accentPurple: '#A855F7',
  },
  chalkboard: {
    name: 'chalkboard',
    isLight: false,
    bgDeep: '#000000',
    bgPanel: 'rgba(12, 12, 14, 0.88)',
    bgCard: 'rgba(20, 22, 26, 0.58)',
    bgCode: '#0B0D12',
    bgCodeHeader: '#12151E',
    bgSubtitle: 'rgba(0, 0, 0, 0.84)',
    subtitleScrim: 'linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.82) 55%, rgba(0,0,0,0.96) 100%)',
    subtitleShadow: '0 2px 14px rgba(0, 0, 0, 0.95)',
    borderSubtle: 'rgba(255, 255, 255, 0.16)',
    hairline: 'rgba(255, 255, 255, 0.12)',
    gridDot: 'rgba(255, 255, 255, 0.06)',
    showGrid: false,
    showAmbientGlow: false,
    defaultStyle: {
      hud: 'minimal', subtitle: 'cinema', surface: 'borderless', typography: 'editorial', motion: 'smooth',
      background: 'solid', accent: 'theme', density: 'airy', transition: 'fade', chartStyle: 'curved',
    },
    textPrimary: '#F8FAFC',
    textSecondary: '#D4D4D8',
    textMuted: '#8E95A2',
    textSubtitle: '#FFFFFF',
    accentBlue: '#58C4DD',
    accentCyan: '#5CD0B3',
    accentGreen: '#83C167',
    accentAmber: '#FFFF00',
    accentRose: '#FC6255',
    accentPurple: '#C586C0',
  },
  'light-paper': {
    name: 'light-paper',
    isLight: true,
    bgDeep: '#FAF8F5',
    bgPanel: 'rgba(255, 255, 255, 0.92)',
    bgCard: 'rgba(255, 255, 255, 0.86)',
    bgCode: '#141923',
    bgCodeHeader: '#1E2534',
    bgSubtitle: 'rgba(250, 248, 245, 0.95)',
    subtitleScrim: 'linear-gradient(180deg, rgba(250,248,245,0) 0%, rgba(250,248,245,0.9) 50%, rgba(250,248,245,0.98) 100%)',
    subtitleShadow: '0 1px 2px rgba(255, 255, 255, 0.9)',
    borderSubtle: 'rgba(15, 23, 42, 0.16)',
    hairline: 'rgba(15, 23, 42, 0.12)',
    gridDot: 'rgba(15, 23, 42, 0.06)',
    showGrid: false,
    showAmbientGlow: false,
    defaultStyle: {
      hud: 'minimal', subtitle: 'cinema', surface: 'borderless', typography: 'editorial', motion: 'smooth',
      background: 'solid', accent: 'theme', density: 'airy', transition: 'fade', chartStyle: 'minimal',
    },
    textPrimary: '#111827',
    textSecondary: '#374151',
    textMuted: '#6B7280',
    textSubtitle: '#111827',
    accentBlue: '#1D4ED8',
    accentCyan: '#0E7490',
    accentGreen: '#047857',
    accentAmber: '#B45309',
    accentRose: '#BE123C',
    accentPurple: '#6D28D9',
  },
  'apple-keynote': {
    name: 'apple-keynote',
    isLight: false,
    bgDeep: '#0B0B0F',
    bgPanel: 'rgba(24, 24, 30, 0.85)',
    bgCard: 'rgba(28, 28, 36, 0.78)',
    bgCode: '#111116',
    bgCodeHeader: '#1A1A22',
    bgSubtitle: 'rgba(11, 11, 15, 0.86)',
    subtitleScrim: 'linear-gradient(180deg, rgba(11,11,15,0) 0%, rgba(11,11,15,0.82) 55%, rgba(11,11,15,0.96) 100%)',
    subtitleShadow: '0 2px 16px rgba(0, 0, 0, 0.85)',
    borderSubtle: 'rgba(255, 255, 255, 0.14)',
    hairline: 'rgba(255, 255, 255, 0.1)',
    gridDot: 'rgba(255, 255, 255, 0.05)',
    showGrid: false,
    showAmbientGlow: true,
    defaultStyle: {
      hud: 'clean', subtitle: 'cinema', surface: 'glass', typography: 'geometric', motion: 'smooth',
      background: 'spotlight', accent: 'theme', density: 'airy', transition: 'slide', chartStyle: 'curved',
    },
    textPrimary: '#F5F5F7',
    textSecondary: '#A1A1A6',
    textMuted: '#6E6E73',
    textSubtitle: '#F5F5F7',
    accentBlue: '#2997FF',
    accentCyan: '#5AC8FA',
    accentGreen: '#30D158',
    accentAmber: '#FFD60A',
    accentRose: '#FF375F',
    accentPurple: '#BF5AF2',
  },
  'swiss-editorial': {
    name: 'swiss-editorial',
    isLight: true,
    bgDeep: '#FFFFFF',
    bgPanel: '#F4F4F5',
    bgCard: '#FFFFFF',
    bgCode: '#18181B',
    bgCodeHeader: '#27272A',
    bgSubtitle: '#18181B',
    subtitleScrim: 'linear-gradient(180deg, rgba(255,255,255,0) 0%, rgba(255,255,255,0.92) 50%, rgba(255,255,255,1) 100%)',
    subtitleShadow: 'none',
    borderSubtle: '#18181B',
    hairline: 'rgba(24, 24, 27, 0.22)',
    gridDot: 'rgba(24, 24, 27, 0.09)',
    showGrid: true,
    showAmbientGlow: false,
    defaultStyle: {
      hud: 'minimal', subtitle: 'broadcast', surface: 'brutalist', typography: 'geometric', motion: 'snappy',
      background: 'dots', accent: 'theme', density: 'balanced', transition: 'cut', chartStyle: 'sharp',
    },
    textPrimary: '#09090B',
    textSecondary: '#27272A',
    textMuted: '#52525B',
    textSubtitle: '#09090B',
    accentBlue: '#1D4ED8',
    accentCyan: '#0284C7',
    accentGreen: '#15803D',
    accentAmber: '#D97706',
    accentRose: '#E11D48',
    accentPurple: '#7E22CE',
  },
  'cyber-terminal': {
    name: 'cyber-terminal',
    isLight: false,
    bgDeep: '#060E0A',
    bgPanel: 'rgba(9, 22, 16, 0.92)',
    bgCard: 'rgba(10, 26, 19, 0.85)',
    bgCode: '#040A07',
    bgCodeHeader: '#0B1D14',
    bgSubtitle: 'rgba(6, 14, 10, 0.92)',
    subtitleScrim: 'linear-gradient(180deg, rgba(6,14,10,0) 0%, rgba(6,14,10,0.85) 55%, rgba(6,14,10,0.98) 100%)',
    subtitleShadow: '0 2px 14px rgba(0, 0, 0, 0.95)',
    borderSubtle: 'rgba(16, 185, 129, 0.42)',
    hairline: 'rgba(16, 185, 129, 0.22)',
    gridDot: 'rgba(16, 185, 129, 0.12)',
    showGrid: true,
    showAmbientGlow: false,
    defaultStyle: {
      hud: 'full', subtitle: 'pill', surface: 'brutalist', typography: 'mono-tech', motion: 'snappy',
      background: 'dots', accent: 'theme', density: 'compact', transition: 'cut', chartStyle: 'sharp',
    },
    textPrimary: '#ECFDF5',
    textSecondary: '#A7F3D0',
    textMuted: '#34D399',
    textSubtitle: '#ECFDF5',
    accentBlue: '#38BDF8',
    accentCyan: '#2DD4BF',
    accentGreen: '#10B981',
    accentAmber: '#F59E0B',
    accentRose: '#FB7185',
    accentPurple: '#A78BFA',
  },
};

const CANVAS_PALETTE_OVERRIDES: Record<CanvasDimension, Partial<ThemePalette>> = {
  obsidian: {
    name: 'chalkboard',
    isLight: false,
    bgDeep: '#000000',
    bgPanel: 'rgba(14, 14, 16, 0.9)',
    bgCard: 'rgba(22, 24, 28, 0.68)',
    bgCode: '#0B0D12',
    bgCodeHeader: '#12151E',
    bgSubtitle: 'rgba(0, 0, 0, 0.88)',
    subtitleScrim: 'linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.82) 55%, rgba(0,0,0,0.98) 100%)',
    subtitleShadow: '0 2px 14px rgba(0, 0, 0, 0.95)',
    borderSubtle: 'rgba(255, 255, 255, 0.16)',
    hairline: 'rgba(255, 255, 255, 0.12)',
    gridDot: 'rgba(255, 255, 255, 0.08)',
    textPrimary: '#F8FAFC',
    textSecondary: '#D4D4D8',
    textMuted: '#8E95A2',
    textSubtitle: '#FFFFFF',
  },
  'slate-dark': {
    name: 'dark-tech',
    isLight: false,
    bgDeep: '#090D16',
    bgPanel: 'rgba(13, 19, 33, 0.9)',
    bgCard: 'rgba(17, 24, 39, 0.78)',
    bgCode: 'rgba(11, 16, 28, 0.94)',
    bgCodeHeader: 'rgba(17, 24, 39, 0.94)',
    bgSubtitle: 'rgba(9, 13, 22, 0.9)',
    subtitleScrim: 'linear-gradient(180deg, rgba(9,13,22,0) 0%, rgba(9,13,22,0.84) 55%, rgba(9,13,22,0.98) 100%)',
    subtitleShadow: '0 2px 16px rgba(0, 0, 0, 0.85), 0 1px 3px rgba(0, 0, 0, 0.95)',
    borderSubtle: 'rgba(148, 163, 184, 0.22)',
    hairline: 'rgba(148, 163, 184, 0.14)',
    gridDot: 'rgba(148, 163, 184, 0.12)',
    textPrimary: '#F8FAFC',
    textSecondary: '#CBD5E1',
    textMuted: '#94A3B8',
    textSubtitle: '#F8FAFC',
  },
  'warm-paper': {
    name: 'light-paper',
    isLight: true,
    bgDeep: '#FAF8F5',
    bgPanel: 'rgba(255, 255, 255, 0.94)',
    bgCard: 'rgba(255, 255, 255, 0.88)',
    bgCode: '#141923',
    bgCodeHeader: '#1E2534',
    bgSubtitle: 'rgba(250, 248, 245, 0.96)',
    subtitleScrim: 'linear-gradient(180deg, rgba(250,248,245,0) 0%, rgba(250,248,245,0.92) 52%, rgba(250,248,245,1) 100%)',
    subtitleShadow: '0 1px 2px rgba(255, 255, 255, 0.9)',
    borderSubtle: 'rgba(15, 23, 42, 0.16)',
    hairline: 'rgba(15, 23, 42, 0.12)',
    gridDot: 'rgba(15, 23, 42, 0.07)',
    textPrimary: '#111827',
    textSecondary: '#374151',
    textMuted: '#6B7280',
    textSubtitle: '#111827',
  },
  'pure-white': {
    name: 'swiss-editorial',
    isLight: true,
    bgDeep: '#FFFFFF',
    bgPanel: '#F4F4F5',
    bgCard: '#FFFFFF',
    bgCode: '#18181B',
    bgCodeHeader: '#27272A',
    bgSubtitle: '#18181B',
    subtitleScrim: 'linear-gradient(180deg, rgba(255,255,255,0) 0%, rgba(255,255,255,0.92) 50%, rgba(255,255,255,1) 100%)',
    subtitleShadow: 'none',
    borderSubtle: '#18181B',
    hairline: 'rgba(24, 24, 27, 0.2)',
    gridDot: 'rgba(24, 24, 27, 0.09)',
    textPrimary: '#09090B',
    textSecondary: '#27272A',
    textMuted: '#52525B',
    textSubtitle: '#09090B',
  },
  'terminal-dark': {
    name: 'cyber-terminal',
    isLight: false,
    bgDeep: '#060E0A',
    bgPanel: 'rgba(9, 22, 16, 0.94)',
    bgCard: 'rgba(10, 26, 19, 0.86)',
    bgCode: '#040A07',
    bgCodeHeader: '#0B1D14',
    bgSubtitle: 'rgba(6, 14, 10, 0.94)',
    subtitleScrim: 'linear-gradient(180deg, rgba(6,14,10,0) 0%, rgba(6,14,10,0.86) 55%, rgba(6,14,10,0.98) 100%)',
    subtitleShadow: '0 2px 14px rgba(0, 0, 0, 0.95)',
    borderSubtle: 'rgba(16, 185, 129, 0.42)',
    hairline: 'rgba(16, 185, 129, 0.22)',
    gridDot: 'rgba(16, 185, 129, 0.13)',
    textPrimary: '#ECFDF5',
    textSecondary: '#A7F3D0',
    textMuted: '#34D399',
    textSubtitle: '#ECFDF5',
  },
  'blueprint-navy': {
    name: 'dark-tech',
    isLight: false,
    bgDeep: '#0A192F',
    bgPanel: 'rgba(13, 31, 58, 0.94)',
    bgCard: 'rgba(17, 38, 70, 0.82)',
    bgCode: '#071324',
    bgCodeHeader: '#0E2240',
    bgSubtitle: 'rgba(10, 25, 47, 0.94)',
    subtitleScrim: 'linear-gradient(180deg, rgba(10,25,47,0) 0%, rgba(10,25,47,0.86) 55%, rgba(10,25,47,0.98) 100%)',
    subtitleShadow: '0 2px 16px rgba(0, 0, 0, 0.9)',
    borderSubtle: 'rgba(100, 255, 218, 0.34)',
    hairline: 'rgba(100, 255, 218, 0.16)',
    gridDot: 'rgba(100, 255, 218, 0.1)',
    textPrimary: '#E6F1FF',
    textSecondary: '#A8B2D1',
    textMuted: '#64FFDA',
    textSubtitle: '#E6F1FF',
    accentBlue: '#60A5FA',
    accentCyan: '#64FFDA',
  },
};

const ACCENT_DIMENSION_COLORS: Record<AccentDimension, {dark: string; light: string; seq: string[]}> = {
  'electric-blue': {dark: '#60A5FA', light: '#1D4ED8', seq: ['#60A5FA', '#3B82F6', '#2563EB', '#1D4ED8', '#38BDF8', '#93C5FD']},
  'chalk-cyan': {dark: '#58C4DD', light: '#0E7490', seq: ['#58C4DD', '#22D3EE', '#06B6D4', '#0891B2', '#5CD0B3', '#67E8F9']},
  'editorial-red': {dark: '#E11D48', light: '#BE123C', seq: ['#FB7185', '#F43F5E', '#E11D48', '#BE123C', '#FDA4AF', '#9F1239']},
  'warm-amber': {dark: '#F59E0B', light: '#B45309', seq: ['#FCD34D', '#FBBF24', '#F59E0B', '#D97706', '#B45309', '#FDE68A']},
  'terminal-green': {dark: '#10B981', light: '#047857', seq: ['#34D399', '#10B981', '#059669', '#047857', '#6EE7B7', '#2DD4BF']},
  monochrome: {dark: '#E4E4E7', light: '#18181B', seq: ['#F4F4F5', '#D4D4D8', '#A1A1AA', '#71717A', '#52525B', '#27272A']},
};

export function resolveTheme(
  name?: ThemeName,
  overrides?: StyleConfig,
  styleDimensions?: StyleDimensions,
): ResolvedTheme {
  const initialBase = THEMES[name ?? 'dark-tech'] ?? THEMES['dark-tech'];
  const canvasPatch = styleDimensions?.canvas ? CANVAS_PALETTE_OVERRIDES[styleDimensions.canvas] : undefined;
  const base: ThemePalette = canvasPatch ? {...initialBase, ...canvasPatch} : initialBase;

  const mappedMotion: MotionStyle | undefined =
    styleDimensions?.motion === 'snappy'
      ? 'snappy'
      : styleDimensions?.motion === 'cinematic'
        ? 'smooth'
        : styleDimensions?.motion === 'restrained'
          ? 'minimal'
          : undefined;

  const mappedTransition: TransitionStyle | undefined =
    styleDimensions?.motion === 'cinematic'
      ? 'fade'
      : styleDimensions?.motion === 'snappy'
        ? 'slide'
        : styleDimensions?.motion === 'restrained'
          ? 'cut'
          : undefined;

  const mappedChartStyle: ChartVisualStyle | undefined =
    styleDimensions?.chartStyle === 'curved-area'
      ? 'curved'
      : styleDimensions?.chartStyle === 'sharp-bar'
        ? 'sharp'
        : styleDimensions?.chartStyle === 'tufte-minimal'
          ? 'minimal'
          : undefined;

  const mappedBackground: BackgroundStyle | undefined =
    styleDimensions?.backdrop === 'solid'
      ? 'solid'
      : styleDimensions?.backdrop === 'dots'
        ? 'dots'
        : styleDimensions?.backdrop === 'spotlight'
          ? 'spotlight'
          : styleDimensions?.backdrop === 'grid'
            ? 'solid'
            : undefined;

  const hideSubtitle = styleDimensions?.subtitle === 'none';
  const resolvedSubtitle: SubtitleStyle =
    styleDimensions?.subtitle && styleDimensions.subtitle !== 'none'
      ? styleDimensions.subtitle
      : overrides?.subtitle ?? base.defaultStyle.subtitle;

  const style: ResolvedStyle = {
    hud: styleDimensions?.hud ?? overrides?.hud ?? base.defaultStyle.hud,
    subtitle: resolvedSubtitle,
    surface: styleDimensions?.surface ?? overrides?.surface ?? base.defaultStyle.surface,
    typography: styleDimensions?.typography ?? overrides?.typography ?? base.defaultStyle.typography,
    motion: mappedMotion ?? overrides?.motion ?? base.defaultStyle.motion,
    background: mappedBackground ?? overrides?.background ?? base.defaultStyle.background,
    accent: overrides?.accent ?? base.defaultStyle.accent,
    density: styleDimensions?.density ?? overrides?.density ?? base.defaultStyle.density,
    // styleDimensions has no dedicated `transition` axis; explicit legacy overrides.transition
    // takes precedence over the motion-derived default (`mappedTransition`).
    transition: overrides?.transition ?? mappedTransition ?? base.defaultStyle.transition,
    chartStyle: mappedChartStyle ?? overrides?.chartStyle ?? base.defaultStyle.chartStyle,
  };

  const displayFont =
    style.typography === 'editorial'
      ? FONTS.serif
      : style.typography === 'mono-tech'
        ? FONTS.mono
        : FONTS.sans;

  const springConfig =
    styleDimensions?.motion === 'cinematic'
      ? {damping: 18, stiffness: 95, mass: 0.9}
      : style.motion === 'snappy'
        ? {damping: 20, stiffness: 210, mass: 0.6}
        : style.motion === 'minimal'
          ? {damping: 30, stiffness: 260, mass: 0.5}
          : {damping: 16, stiffness: 120, mass: 0.75};

  const accentSpec = styleDimensions?.accent ? ACCENT_DIMENSION_COLORS[styleDimensions.accent] : undefined;
  const accentPrimaryOverride = accentSpec
    ? base.isLight
      ? accentSpec.light
      : accentSpec.dark
    : style.accent === 'cool'
      ? base.isLight
        ? '#1D4ED8'
        : '#38BDF8'
      : style.accent === 'warm'
        ? base.isLight
          ? '#C2410C'
          : '#F59E0B'
        : null;

  let seriesColors: string[];
  if (styleDimensions?.chartPalette === 'sequential') {
    seriesColors = accentSpec
      ? accentSpec.seq
      : ['#60A5FA', '#3B82F6', '#2563EB', '#1D4ED8', '#38BDF8', '#93C5FD'];
  } else if (styleDimensions?.chartPalette === 'diverging') {
    seriesColors = ['#2563EB', '#38BDF8', '#94A3B8', '#FBBF24', '#F97316', '#E11D48'];
  } else if (styleDimensions?.chartPalette === 'categorical') {
    seriesColors = [
      accentPrimaryOverride ?? base.accentBlue,
      base.accentGreen,
      base.accentAmber,
      base.accentRose,
      base.accentPurple,
      base.accentCyan,
    ];
  } else {
    seriesColors =
      style.accent === 'cool'
        ? ['#3B82F6', '#06B6D4', '#10B981', '#8B5CF6', '#38BDF8', '#14B8A6']
        : style.accent === 'warm'
          ? ['#F59E0B', '#E11D48', '#EA580C', '#D97706', '#FB7185', '#CA8A04']
          : [base.accentBlue, base.accentGreen, base.accentAmber, base.accentRose, base.accentPurple, base.accentCyan];
  }

  const showGrid = styleDimensions?.backdrop ? styleDimensions.backdrop === 'dots' : style.background === 'dots';
  const showCoordGrid = styleDimensions?.backdrop === 'grid';
  const showAmbientGlow = styleDimensions?.backdrop
    ? styleDimensions.backdrop === 'spotlight'
    : style.background === 'spotlight';

  const diagramLine: DiagramLineDimension =
    styleDimensions?.diagramLine ??
    (style.chartStyle === 'minimal' ? 'minimal-thin' : style.chartStyle === 'sharp' ? 'ortho-solid' : 'bezier-glow');

  return {
    ...base,
    accentBlue: accentPrimaryOverride ?? base.accentBlue,
    showGrid,
    showCoordGrid,
    showAmbientGlow,
    hideSubtitle,
    diagramLine,
    style,
    displayFont,
    decarded: style.surface === 'borderless',
    cardRadius: style.surface === 'brutalist' ? 2 : style.surface === 'borderless' ? 0 : 16,
    cardBorderWidth: style.surface === 'brutalist' ? 2 : 1.5,
    stagePadX: style.density === 'airy' ? 104 : style.density === 'compact' ? 52 : 72,
    densityGap: style.density === 'airy' ? 24 : style.density === 'compact' ? 12 : 18,
    springConfig,
    motionDistance:
      styleDimensions?.motion === 'cinematic'
        ? 22
        : style.motion === 'minimal'
          ? 4
          : style.motion === 'snappy'
            ? 12
            : 18,
    accentPrimaryOverride,
    seriesColors,
  };
}

export function getTheme(
  name?: ThemeName,
  overrides?: StyleConfig,
  styleDimensions?: StyleDimensions,
): ResolvedTheme {
  return resolveTheme(name, overrides, styleDimensions);
}

export const COLORS = THEMES['dark-tech'];
