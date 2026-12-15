/**
 * Remembering whether ORBIT is really the window under the hand.
 *
 * `ownFrameHit` can only treat a press as ORBIT's own caption when ORBIT is the
 * window the press would reach. That used to be decided by asking whether ORBIT
 * had keyboard focus. Focus is a good proxy while the user is working in ORBIT,
 * but not the moment they have clicked another app: the next pinch on ORBIT's
 * top bar is then forwarded to Windows, which enters its modal move loop on the
 * main thread and freezes gesture control until the pinch opens.
 *
 * The other direction is worse. Dropping the focus check outright would claim a
 * pinch aimed at whatever *covers* ORBIT's caption, and move ORBIT instead of
 * clicking that app. So the window under the point is asked directly, through
 * the pointer helper's `OWN` command, and the answer is cached for the short
 * time between the last pointer frame and the press.
 *
 * These are the cache rules, kept pure so they can be tested without Electron
 * or a running helper.
 */

/** A helper's answer about the top-level window under one screen point. */
export interface OwnPointProbe {
  x: number;
  y: number;
  /** True when the window under the point belongs to ORBIT's process. */
  owns: boolean;
  /** When the answer arrived, in `Date.now()` milliseconds. */
  at: number;
}

/** How long an answer is trusted. A hand hovers; z-order rarely changes. */
export const OWN_PROBE_TTL_MS = 400;
/** How far the press may be from the probed point and still be covered. */
export const OWN_PROBE_RADIUS_PX = 24;
/** How often a moving hand is re-probed while over ORBIT. */
export const OWN_PROBE_INTERVAL_MS = 200;
/** A smaller move is hover jitter, not a new point worth a round trip. */
export const OWN_PROBE_MOVE_PX = 8;

/** How close a *denial* must be to the press to authorise forwarding it. */
export const OWN_PROBE_DENY_RADIUS_PX = 8;

const within = (
  point: { x: number; y: number },
  probe: { x: number; y: number },
  radius: number,
): boolean =>
  Number.isFinite(point.x) &&
  Number.isFinite(point.y) &&
  Math.abs(point.x - probe.x) <= radius &&
  Math.abs(point.y - probe.y) <= radius;

/**
 * True when a recent answer proves ORBIT owns the top-level window at `point`.
 *
 * A positive answer from the same neighbourhood is enough: the hand's cursor is
 * held a few pixels from the press point, and the press detail repeats the hand
 * position. A negative, stale or distant answer is not proof, and the caller
 * must fall back to the old focus rule rather than start an in-process drag.
 */
export function probeCovers(
  probe: OwnPointProbe | null,
  point: { x: number; y: number },
  now: number,
  ttlMs: number = OWN_PROBE_TTL_MS,
  radiusPx: number = OWN_PROBE_RADIUS_PX,
): boolean {
  if (!probe || !probe.owns) return false;
  if (!Number.isFinite(now) || !Number.isFinite(probe.at)) return false;
  const age = now - probe.at;
  if (age < 0 || age > ttlMs) return false;
  return within(point, probe, radiusPx);
}

/**
 * True when a fresh answer *excludes* ORBIT at `point`.
 *
 * This is the safe half of an unfocused-frame press: the top-level window under
 * the hand is somebody else's, so the press belongs to that window and must be
 * forwarded rather than claimed. A negative, stale or distant answer is not
 * proof of anything; the caller treats only a fresh, near, explicit "no" as
 * permission to reach the window underneath.
 *
 * The radius is deliberately tighter than a positive answer's: a wrong yes
 * starts an unwanted drag of ORBIT, but a wrong no lets the press reach
 * Windows and can freeze the app. Only a press essentially on the same pixel
 * may use a denial.
 */
export function probeDenies(
  probe: OwnPointProbe | null,
  point: { x: number; y: number },
  now: number,
  ttlMs: number = OWN_PROBE_TTL_MS,
  radiusPx: number = OWN_PROBE_DENY_RADIUS_PX,
): boolean {
  if (!probe || probe.owns) return false;
  if (!Number.isFinite(now) || !Number.isFinite(probe.at)) return false;
  const age = now - probe.at;
  if (age < 0 || age > ttlMs) return false;
  return within(point, probe, radiusPx);
}

/**
 * True when a fresh `OWN` query is worth sending for `point`.
 *
 * Re-probing on a timer covers a window moving under a still hand; re-probing
 * on a small move covers the hand arriving at a new target. One query every
 * 200 ms is invisible on the helper's serial loop and keeps the cache warm
 * through the hover that precedes a pinch.
 */
export function needsOwnProbe(
  probe: OwnPointProbe | null,
  point: { x: number; y: number },
  now: number,
  intervalMs: number = OWN_PROBE_INTERVAL_MS,
  movePx: number = OWN_PROBE_MOVE_PX,
): boolean {
  if (!probe) return true;
  if (!Number.isFinite(now) || !Number.isFinite(probe.at)) return true;
  if (now - probe.at >= intervalMs) return true;
  return !within(point, probe, movePx);
}
