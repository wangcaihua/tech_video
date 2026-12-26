export interface ChartScale {
  yMin: number;
  yMax: number;
  ticks: number[];
}

function roundToPrecision(value: number, stepExponent: number): number {
  if (!Number.isFinite(value) || value === 0) return 0;
  const rawDecimals = -stepExponent + 2;
  if (rawDecimals > 10) {
    const sig = Number(value.toPrecision(6));
    return Object.is(sig, -0) ? 0 : sig;
  }
  const decimals = Math.max(0, rawDecimals);
  const factor = Math.pow(10, decimals);
  const scaled = value * factor;
  if (!Number.isFinite(scaled)) {
    const sig = Number(value.toPrecision(12));
    return Object.is(sig, -0) ? 0 : sig;
  }
  const rounded = Math.round(scaled) / factor;
  return Object.is(rounded, -0) ? 0 : rounded;
}

/**
 * Computes nice Y-axis bounds and tick marks for arbitrary finite datasets:
 * - Filters non-finite inputs (NaN / Infinity) and falls back to [0, 1] when empty.
 * - Preserves negative exponents (including < 1e-8) so tiny decimals get fine readable ticks without rounding to 0.
 * - Handles Infinity overflow on extreme magnitudes cleanly.
 * - Dynamically handles negative-only and mixed negative/positive ranges without clamping to 0.
 */
export function computeChartScale(allVals: number[]): ChartScale {
  const finite = Array.isArray(allVals) ? allVals.filter((v) => Number.isFinite(v)) : [];
  if (finite.length === 0) {
    return {yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1]};
  }

  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);

  if (rawMin === 0 && rawMax === 0) {
    return {yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1]};
  }

  const padMin = rawMin * 1.08;
  const padMax = rawMax * 1.08;
  let lo: number;
  let hi: number;
  if (rawMin >= 0) {
    lo = 0;
    hi = Number.isFinite(padMax) ? padMax : rawMax;
  } else if (rawMax <= 0) {
    lo = Number.isFinite(padMin) ? padMin : rawMin;
    hi = 0;
  } else {
    lo = Number.isFinite(padMin) ? padMin : rawMin;
    hi = Number.isFinite(padMax) ? padMax : rawMax;
  }

  // Divide before subtracting to avoid Infinity overflow on [-1e308, 1e308]
  const rawStep = hi / 5 - lo / 5;
  if (!Number.isFinite(rawStep) || rawStep <= 0) {
    return {yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1]};
  }

  const exp = Math.floor(Math.log10(rawStep));
  const mag = Math.pow(10, exp);
  const norm = rawStep / mag;

  const niceMult = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  const step = niceMult * mag;
  if (!Number.isFinite(step) || step <= 0) {
    const mid = (lo + hi) / 2;
    return {yMin: lo, yMax: hi, ticks: [lo, mid, hi]};
  }

  const rawYMin = lo === 0 ? 0 : Math.floor(lo / step) * step;
  const rawYMax = hi === 0 ? 0 : Math.ceil(hi / step) * step;
  const yMin = lo === 0 ? 0 : roundToPrecision(Number.isFinite(rawYMin) ? rawYMin : lo, exp);
  const yMax = hi === 0 ? 0 : roundToPrecision(Number.isFinite(rawYMax) ? rawYMax : hi, exp);

  const ticks: number[] = [];
  const stepCountRaw = yMax / step - yMin / step;
  const count = Number.isFinite(stepCountRaw) ? Math.max(1, Math.min(12, Math.round(stepCountRaw))) : 4;
  for (let i = 0; i <= count; i++) {
    const tv = i === count ? yMax : yMin + i * step;
    ticks.push(roundToPrecision(Number.isFinite(tv) ? tv : yMax, exp));
  }
  if (ticks[ticks.length - 1] !== yMax) {
    ticks[ticks.length - 1] = yMax;
  }

  return {yMin, yMax, ticks};
}
