import type { GazeTarget } from './gaze-owner.js';

/**
 * When a carry should survive the moment the laptop loses sight of the hand.
 *
 * The physical drag and the *carry* are different things. The laptop ends the
 * drag as soon as the fist leaves its grab band, which happens while the user is
 * turning to the iPad. Whether the window is still "in the hand" has to be
 * decided separately, and only the iPad camera can witness the hand opening on
 * the far side. These helpers are pure so the rule can be tested directly; the
 * callers live in `ipc.ts`.
 */

/** Inputs to the decision made when the laptop emits `window.release`. */
export interface ReleaseDecision {
  /** Gestures were switched off; a cancel stays on the laptop. */
  cancelled: boolean;
  /** A carry was live when the release arrived. */
  wasCarrying: boolean;
  receiverConnected: boolean;
  /** The arbitrated target for this release. */
  gaze: GazeTarget;
  /** The laptop router's raw reading carried on the release event. */
  localGaze: unknown;
  /** The iPad is fresh and clearly says the user is back at the laptop. */
  tabletSaysLaptop: boolean;
}

/**
 * True when the release should leave the carry open for the iPad camera.
 *
 * A release routed to the tablet always waits - that verdict came from the
 * laptop router seeing the head actually turn, and the iPad's own reading can
 * still be lagging a moment behind. So does a release where the laptop router
 * has no opinion at all, because that is the same head-turn: the laptop lost the
 * face and the iPad is the only camera still looking. Only a release where the
 * laptop is certain the user stayed is an ordinary drop, and the iPad's fresh
 * "back at the laptop" ends the no-opinion case.
 */
export function releaseWaitsForTablet(decision: ReleaseDecision): boolean {
  if (decision.cancelled || !decision.wasCarrying || !decision.receiverConnected) return false;
  if (decision.gaze === 'tablet') return true;
  const local = decision.localGaze;
  return (local === null || local === undefined) && !decision.tabletSaysLaptop;
}

/** Inputs to the decision made when the gesture service resets. */
export interface ResetDecision {
  grabHeld: boolean;
  receiverConnected: boolean;
  /** The live laptop-router opinion, `null` when it has none. */
  freshLaptop: GazeTarget | null;
  /** The iPad is fresh and clearly says the user is back at the laptop. */
  tabletSaysLaptop: boolean;
}

/**
 * True when a tracking reset is not a cancel.
 *
 * A reset fires when the user turns to the iPad and the laptop loses the face.
 * That is the carry's intended path, not its end. A reset while the laptop still
 * says "laptop" (hand lowered, gesture abandoned) is a cancel, as is one where
 * the iPad clearly sees the user facing the laptop again.
 */
export function keepCarryOnReset(decision: ResetDecision): boolean {
  return (
    decision.grabHeld &&
    decision.receiverConnected &&
    decision.freshLaptop !== 'laptop' &&
    !decision.tabletSaysLaptop
  );
}

/** Inputs to the decision made when the iPad reports its hand state. */
export interface TabletFistDecision {
  grabHeld: boolean;
  /** The iPad saw the hand closed at least once during this carry. */
  sawFist: boolean;
  /** The laptop has already let go and is waiting for the second device. */
  awaiting?: boolean;
  /** The second device says, right now, that the user is looking at it. */
  looking?: boolean;
}

/**
 * True when an iPad "hand open" report finishes the carry.
 *
 * A closed-then-open hand seen by the iPad is the transfer, and nothing else is
 * required of it. In particular the iPad's gaze is deliberately not re-checked:
 * the iPad runs its hand model while it believes it is being looked at, so the
 * fist report already carries that meaning, and its face reading drops to `null`
 * (or a lagging `false`) regularly. Gating on a live gaze discarded real
 * releases, which is why the window stayed on the laptop.
 *
 * An open while the user is really back at the laptop cannot be mistaken for
 * this: the iPad only reports a fist once it has been tracking the hand, and the
 * laptop ends the carry itself when it sees the user stay or the hand open.
 */
export function tabletFistCompletesHandoff(decision: TabletFistDecision): boolean {
  if (!decision.grabHeld) return false;
  // A quick hand can open before the second camera ever saw it closed. Once the
  // laptop has let go and is waiting, an open hand in front of the screen being
  // looked at is the set-down.
  return decision.sawFist || (decision.awaiting === true && decision.looking === true);
}
