export interface Point2D {
  x: number;
  y: number;
}

/** Exact Cubic Bezier evaluation B(t) matching SVG `M p0 C p1 p2 p3`. */
export function getCubicBezierPoint(
  p0: Point2D,
  p1: Point2D,
  p2: Point2D,
  p3: Point2D,
  t: number
): Point2D {
  const u = 1 - t;
  const tt = t * t;
  const uu = u * u;
  const uuu = uu * u;
  const ttt = tt * t;
  return {
    x: uuu * p0.x + 3 * uu * t * p1.x + 3 * u * tt * p2.x + ttt * p3.x,
    y: uuu * p0.y + 3 * uu * t * p1.y + 3 * u * tt * p2.y + ttt * p3.y,
  };
}

/** Exact Quadratic Bezier evaluation B(t) matching SVG `M p0 Q p1 p2`. */
export function getQuadBezierPoint(
  p0: Point2D,
  p1: Point2D,
  p2: Point2D,
  t: number
): Point2D {
  const u = 1 - t;
  return {
    x: u * u * p0.x + 2 * u * t * p1.x + t * t * p2.x,
    y: u * u * p0.y + 2 * u * t * p1.y + t * t * p2.y,
  };
}

/** Returns the active 0-based beat index for `localFrame` given `beatFrames`. */
export function getActiveBeatIndex(localFrame: number, beatFrames: number[]): number {
  if (!Array.isArray(beatFrames) || beatFrames.length === 0) {
    return 0;
  }
  let idx = 0;
  for (let i = 0; i < beatFrames.length; i++) {
    if (localFrame >= beatFrames[i] - 2) {
      idx = i;
    }
  }
  return idx;
}
