export type GazeTarget = 'laptop' | 'tablet';

export interface TabletGazeReading {
  looking: boolean | null;
  fresh: boolean;
}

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
 * The laptop's own router is the authority whenever it has an opinion. Its
 * webcam is the camera the user is actually facing while they work on the
 * laptop, and it measures the head on every frame. The iPad sits on a stand and
 * its camera often sees a face for the whole session, so letting its opinion win
 * made it answer for the laptop: the moment it said "looking at the tablet"
 * every pointer frame was routed away, the OS cursor froze in bursts and window
 * drags broke up. That is exactly the regression this ordering fixes.
 *
 * The iPad is a witness, not a second authority. It is consulted only while the
 * laptop has no opinion at all - which is the hand-off case, because the moment
 * the user turns to the iPad the laptop camera is pointing at the side of their
 * head and its router reports nothing.
 */
export function arbitrateGaze(
  local: GazeTarget | null,
  tablet: TabletGazeReading,
  fallback: GazeTarget | null,
): GazeTarget {
  if (local !== null) return local;
  if (tablet.fresh && tablet.looking !== null) return tablet.looking ? 'tablet' : 'laptop';
  return fallback ?? 'laptop';
}
