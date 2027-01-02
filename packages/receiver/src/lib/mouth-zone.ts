/**
 * "Right fist in front of the mouth", in 3D. The same maths as
 * `services/gestures/orbit_gestures/dictation_zone.py`; see there for the why.
 * Camera space: x right, y down, z away. Landmarks are the raw (unmirrored) ones.
 */
export interface Landmark { x: number; y: number; z: number }

export interface MouthReading {
  enter: boolean;
  hold: boolean;
  nearFace: boolean;
  eyeContact: boolean;
  /** Everything was right except the eyes. */
  eyesOnlyMissing: boolean;
}

type Vec = [number, number, number];

const FOCAL_RATIO = 0.8;
const FACE_WIDTH_CM = 14;
const CORRIDOR_CM = 18;
const ENTER = { lateral: 6, above: 5, below: 7, depth: 12 };
const HOLD = { lateral: 10, above: 9, below: 11, depth: 18 };
const ENTER_CURL = 0.52;
const HOLD_CURL = 0.3;
const POINTING_CURL = 0.4;
const MAX_HEAD_YAW_DEG = 55;
const EYE_CONTACT_DEG = 20;
const IRIS_GAIN = 2.6;
const EYE_CONTACT_MEMORY_MS = 500;
export const REARM_MS = 500;
const KNUCKLES = [5, 6, 9, 10, 13, 14, 17, 18];
const FINGERS: [number, number, number][] = [[5, 6, 8], [9, 10, 12], [13, 14, 16], [17, 18, 20]];

const add = (a: Vec, b: Vec): Vec => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const sub = (a: Vec, b: Vec): Vec => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const mul = (a: Vec, k: number): Vec => [a[0] * k, a[1] * k, a[2] * k];
const dot = (a: Vec, b: Vec): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: Vec, b: Vec): Vec => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const len = (a: Vec): number => Math.sqrt(dot(a, a));
const unit = (a: Vec): Vec | null => (len(a) < 1e-9 ? null : mul(a, 1 / len(a)));
const deg = (r: number): number => (r * 180) / Math.PI;

/** 0 = straight, 1 = closed, per finger (index first). */
function curls(points: Landmark[]): number[] {
  const d = (a: Landmark, b: Landmark) => Math.hypot(a.x - b.x, a.y - b.y, (a.z ?? 0) - (b.z ?? 0));
  return FINGERS.map(([mcp, pip, tip]) => {
    const bone = d(points[pip]!, points[mcp]!);
    if (bone <= 1e-6) return 0;
    return Math.min(1, Math.max(0, (1.9 - d(points[tip]!, points[mcp]!) / bone) / 1.3));
  });
}

interface FaceFrame {
  mouth: Vec; right: Vec; down: Vec; forward: Vec; headYaw: number; eyes: boolean;
}

function faceFrame(face: Landmark[], width: number, height: number, focal: number): FaceFrame | null {
  if (face.length < 478) return null;
  const px = (i: number): Vec => [face[i]!.x * width, face[i]!.y * height, face[i]!.z * width];
  const a = px(234);
  const b = px(454);
  let across = sub(b, a);
  if (across[0] < 0) across = mul(across, -1);
  const span = len(across);
  const right = unit(across);
  if (!right || span < 0.04 * width) return null;
  const vertical = sub(px(152), px(10));
  const down = unit(sub(vertical, mul(right, dot(vertical, right))));
  if (!down) return null;
  let forward = unit(cross(down, right));
  if (!forward) return null;
  if (forward[2] > 0) forward = mul(forward, -1);

  const cmPerPx = FACE_WIDTH_CM / span;
  const faceZ = focal * cmPerPx;
  const midZ = (a[2] + b[2]) / 2;
  const toCm = (p: Vec): Vec => {
    const z = Math.max(5, faceZ + (p[2] - midZ) * cmPerPx);
    return [((p[0] - width / 2) * z) / focal, ((p[1] - height / 2) * z) / focal, z];
  };

  let eyeYaw = 0;
  let eyeMid: Vec = [0, 0, 0];
  let count = 0;
  for (const [i, j, iris] of [[33, 133, 468], [362, 263, 473]] as const) {
    const pa = px(i);
    const pb = px(j);
    const eyeWidth = len(sub(pb, pa));
    if (eyeWidth < 2) continue;
    const centre = mul(add(pa, pb), 0.5);
    const offset = dot(sub(px(iris), centre), right) / eyeWidth;
    eyeYaw += deg(Math.asin(Math.max(-1, Math.min(1, offset * IRIS_GAIN))));
    eyeMid = add(eyeMid, toCm(centre));
    count += 1;
  }
  if (count === 0) return null;
  eyeMid = mul(eyeMid, 1 / count);
  const headYaw = deg(Math.atan2(forward[0], -forward[2]));
  const toCamera = mul(eyeMid, -1 / len(eyeMid));
  const cameraYaw = deg(Math.atan2(toCamera[0], -toCamera[2]));
  const eyes = Math.abs(headYaw + eyeYaw / count - cameraYaw) <= EYE_CONTACT_DEG;
  return { mouth: toCm(mul(add(px(13), px(14)), 0.5)), right, down, forward, headYaw, eyes };
}

function handDepth(hand: Landmark[], world: Landmark[] | undefined, width: number, height: number, focal: number): number | null {
  if (world && world.length >= 21) {
    const m = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    const v = [0, 0, 0];
    for (let n = 0; n < 21; n += 1) {
      const X = world[n]!.x * 100;
      const Y = world[n]!.y * 100;
      const Z = world[n]!.z * 100;
      const a = hand[n]!.x * width - width / 2;
      const b = hand[n]!.y * height - height / 2;
      for (const [row, rhs] of [[[focal, 0, -a], a * Z - focal * X], [[0, focal, -b], b * Z - focal * Y]] as [number[], number][]) {
        for (let i = 0; i < 3; i += 1) {
          v[i]! += row[i]! * rhs;
          for (let j = 0; j < 3; j += 1) m[i]![j]! += row[i]! * row[j]!;
        }
      }
    }
    const det = (x: number[][]) =>
      x[0]![0]! * (x[1]![1]! * x[2]![2]! - x[1]![2]! * x[2]![1]!) -
      x[0]![1]! * (x[1]![0]! * x[2]![2]! - x[1]![2]! * x[2]![0]!) +
      x[0]![2]! * (x[1]![0]! * x[2]![1]! - x[1]![1]! * x[2]![0]!);
    const base = det(m);
    if (Math.abs(base) > 1e-6) {
      const replaced = m.map((r, i) => [r[0]!, r[1]!, v[i]!]);
      const z = det(replaced) / base + (KNUCKLES.reduce((s, i) => s + world[i]!.z, 0) * 100) / KNUCKLES.length;
      if (z > 5 && z < 300) return z;
    }
  }
  const palm = Math.hypot((hand[9]!.x - hand[0]!.x) * width, (hand[9]!.y - hand[0]!.y) * height);
  return palm < 4 ? null : (focal * 8.5) / palm;
}

export function assessMouth(
  hand: Landmark[] | null,
  world: Landmark[] | undefined,
  face: Landmark[] | null,
  width: number,
  height: number,
): MouthReading | null {
  if (!face || width <= 0 || height <= 0) return null;
  // A phone's portrait frame has a narrower horizontal field of view.
  const focal = FOCAL_RATIO * Math.max(width, height);
  const frame = faceFrame(face, width, height, focal);
  if (!frame) return null;
  const none = { enter: false, hold: false, nearFace: false, eyeContact: frame.eyes, eyesOnlyMissing: false };
  if (!hand || hand.length < 21) return none;

  const u = (KNUCKLES.reduce((s, i) => s + hand[i]!.x, 0) / KNUCKLES.length) * width;
  const v = (KNUCKLES.reduce((s, i) => s + hand[i]!.y, 0) / KNUCKLES.length) * height;
  const ray = unit([(u - width / 2) / focal, (v - height / 2) / focal, 1])!;
  const end = add(frame.mouth, mul(frame.forward, CORRIDOR_CM));
  end[2] = Math.max(8, end[2]);

  let best = { score: Infinity, lateral: 0, vertical: 0, z: 0 };
  for (let step = 0; step <= 24; step += 1) {
    const point = add(frame.mouth, mul(sub(end, frame.mouth), step / 24));
    const miss = sub(mul(ray, dot(point, ray)), point);
    const lateral = dot(miss, frame.right);
    const vertical = dot(miss, frame.down);
    const score = (lateral / ENTER.lateral) ** 2 + (vertical / ENTER.below) ** 2;
    if (score < best.score) best = { score, lateral, vertical, z: point[2] };
  }
  const depth = handDepth(hand, world, width, height, focal);
  const depthError = depth === null ? 0 : depth - best.z;
  const inside = (z: typeof ENTER) =>
    (best.lateral / z.lateral) ** 2 + (best.vertical / (best.vertical > 0 ? z.below : z.above)) ** 2 <= 1 &&
    Math.abs(depthError) <= z.depth;

  const c = curls(world && world.length >= 21 ? world : hand);
  const mean3 = (c[1]! + c[2]! + c[3]!) / 3;
  const closed = mean3 >= ENTER_CURL && c[0]! >= POINTING_CURL;
  const stillClosed = mean3 >= HOLD_CURL;
  const mouthU = width / 2 + (frame.mouth[0] * focal) / frame.mouth[2];
  const mouthV = height / 2 + (frame.mouth[1] * focal) / frame.mouth[2];
  const nearFace = stillClosed && Math.hypot(u - mouthU, v - mouthV) <= (16 * focal) / frame.mouth[2];

  const placed = closed && inside(ENTER) && Math.abs(frame.headYaw) <= MAX_HEAD_YAW_DEG;
  return {
    enter: placed && frame.eyes,
    hold: stillClosed && inside(HOLD),
    nearFace,
    eyeContact: frame.eyes,
    eyesOnlyMissing: placed && !frame.eyes,
  };
}

/** One gesture, one session: a finished one re-arms only after the hand leaves. */
export class DictationLatch {
  spent = false;
  private wasListening = false;
  private releasedSince: number | null = null;
  private eyesAt: number | null = null;

  update(now: number, reading: MouthReading | null, handPresent: boolean, listening: boolean): boolean {
    if (this.wasListening && !listening) {
      this.spent = true;
      this.releasedSince = null;
    }
    this.wasListening = listening;
    if (listening) return reading ? reading.hold : handPresent;
    if (this.spent) {
      const released = !handPresent || (reading !== null && !reading.hold);
      if (!released) this.releasedSince = null;
      else {
        this.releasedSince ??= now;
        if (now - this.releasedSince >= REARM_MS) this.spent = false;
      }
      if (this.spent) return false;
    }
    if (!reading) return false;
    if (reading.eyeContact) this.eyesAt = now;
    if (reading.enter) return true;
    return reading.eyesOnlyMissing && this.eyesAt !== null && now - this.eyesAt <= EYE_CONTACT_MEMORY_MS;
  }
}
