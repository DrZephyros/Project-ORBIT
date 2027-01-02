export type GazeTarget = 'laptop' | 'tablet';

export interface TabletGazeReading {
  looking: boolean | null;
  fresh: boolean;
  /** Head turn away from the second device's camera, degrees. */
  yaw?: number | null;
}

/** One camera must be faced this much more squarely than the other to take over. */
export const YAW_ADVANTAGE_DEG = 8;

/** Pointer frames stop counting as a live opinion after this long. */
export const POINTER_OPINION_TTL_MS = 1000;
/**
 * A lost face still counts as the laptop's own opinion for this long.
 *
 * The router holds its target through a 700 ms lost-face grace, so the target
 * alone would keep saying 'laptop' after the user turned away. That is exactly
 * the window in which a carry reset fires, and trusting the held answer there
 * cancelled the hand-off the turn was beginning.
 */
export const FACE_OPINION_GRACE_MS = 350;

/**
 * The laptop's opinion, but only while it is genuinely its own.
 *
 * Two gates: pointer frames must still be arriving, and the camera must have
 * seen the face recently. Otherwise there is no laptop opinion and the iPad is
 * allowed to act as the witness.
 */
export function laptopOpinionNow(
  opinion: GazeTarget | null,
  lastPointerAt: number,
  lastFaceAt: number,
  now: number,
): GazeTarget | null {
  if (lastPointerAt === 0 || now - lastPointerAt > POINTER_OPINION_TTL_MS) return null;
  if (lastFaceAt === 0 || now - lastFaceAt > FACE_OPINION_GRACE_MS) return null;
  return opinion;
}

/**
 * Decide which screen a pointer or gesture belongs to.
 *
 * When both cameras can see the face and the second device says it is being
 * looked at, the two head angles are compared: the screen faced more squarely
 * wins, and a near tie keeps whoever already has control, so it cannot flicker.
 *
 * Without both angles, the laptop's own router is the authority whenever it has
 * an opinion, and the second device is a witness consulted only when the laptop
 * has none (the user turned so far that it lost the face).
 */
export function arbitrateGaze(
  local: GazeTarget | null,
  tablet: TabletGazeReading,
  fallback: GazeTarget | null,
  localYaw: number | null = null,
): GazeTarget {
  if (local !== null) {
    if (tablet.fresh && tablet.looking === true && localYaw !== null && typeof tablet.yaw === 'number') {
      const advantage = Math.abs(localYaw) - Math.abs(tablet.yaw);
      if (advantage >= YAW_ADVANTAGE_DEG) return 'tablet';
      if (advantage <= -YAW_ADVANTAGE_DEG) return 'laptop';
      return fallback ?? local;
    }
    return local;
  }
  if (tablet.fresh && tablet.looking !== null) return tablet.looking ? 'tablet' : 'laptop';
  return fallback ?? 'laptop';
}
