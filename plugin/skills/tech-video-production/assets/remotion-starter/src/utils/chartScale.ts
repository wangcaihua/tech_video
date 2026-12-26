export interface ChartScale {
  yMin: number;
  yMax: number;
  ticks: number[];
}

function roundToPrecision(value: number, stepExponent: number): number {
  const decimals = Math.max(0, Math.min(10, -stepExponent + 2));
  const factor = Math.pow(10, decimals);
  const rounded = Math.round(value * factor) / factor;
  return Object.is(rounded, -0) ? 0 : rounded;
}

/**
 * Computes nice Y-axis bounds and tick marks for arbitrary finite datasets:
 * - Filters non-finite inputs (NaN / Infinity) and falls back to [0, 1] when empty.
 * - Preserves negative exponents so (0, 1] and sub-0.01 decimals get fine readable ticks.
 * - Dynamically handles negative-only and mixed negative/positive ranges without clamping to 0.
 */
export function computeChartScale(allVals: number[]): ChartScale {
  const finite = allVals.filter((v) => Number.isFinite(v));
  if (finite.length === 0) {
    return {yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1]};
  }

  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);

  if (rawMin === 0 && rawMax === 0) {
    return {yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1]};
  }

  let lo: number;
  let hi: number;
  if (rawMin >= 0) {
    lo = 0;
    hi = rawMax * 1.08;
  } else if (rawMax <= 0) {
    lo = rawMin * 1.08;
    hi = 0;
  } else {
    lo = rawMin * 1.08;
    hi = rawMax * 1.08;
  }

  const span = Math.max(1e-12, hi - lo);
  const rawStep = span / 5;
  const exp = Math.floor(Math.log10(rawStep));
  const mag = Math.pow(10, exp);
  const norm = rawStep / mag;

  const niceMult = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  const step = niceMult * mag;

  const yMin = lo === 0 ? 0 : roundToPrecision(Math.floor(lo / step) * step, exp);
  const yMax = hi === 0 ? 0 : roundToPrecision(Math.ceil(hi / step) * step, exp);

  const ticks: number[] = [];
  const count = Math.max(1, Math.min(12, Math.round((yMax - yMin) / step)));
  for (let i = 0; i <= count; i++) {
    ticks.push(roundToPrecision(yMin + i * step, exp));
  }
  if (ticks[ticks.length - 1] !== yMax) {
    ticks[ticks.length - 1] = yMax;
  }

  return {yMin, yMax, ticks};
}
