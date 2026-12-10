export type GazeTarget = 'laptop' | 'tablet';

export interface TabletGazeReading {
  looking: boolean | null;
  fresh: boolean;
}

export function arbitrateGaze(
  local: GazeTarget | null,
  tablet: TabletGazeReading,
  fallback: GazeTarget | null,
): GazeTarget {
  if (tablet.fresh && tablet.looking !== null) return tablet.looking ? 'tablet' : 'laptop';
  return local ?? fallback ?? 'laptop';
}
