"""Temporal stabilisers that sit between MediaPipe and the gesture rules.

MediaPipe answers each frame almost independently. Three of those answers are
too unsteady to act on directly:

* handedness, which can flip for a few frames and turn a right fist into a left
  one (`HandIdentity`);
* the knuckle positions of a partly closed hand, which made the cursor zig-zag
  (`PalmStabilizer`);
* the three-finger scroll pose, which blinks on and off (`ScrollLatch`).
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Sequence

from .geometry import (
    _closure_curls,
    middle_pinch_distance,
    pinch_distance,
    pointer_anchor,
)

# ---------------------------------------------------------------------------
# Which hand is which
# ---------------------------------------------------------------------------

_SIDES = {1: "Right", -1: "Left"}


@dataclass
class _Track:
    x: float
    y: float
    seen_ms: int
    evidence: float = 0.0
    side: int = 0
    frames: int = 0


class HandIdentity:
    """Gives each physical hand one side and keeps it.

    Detections are matched to the previous frame's hands by position. Each
    hand's side is a running vote of MediaPipe's labels, so changing it takes a
    sustained run of opposite labels, not one bad frame.
    """

    MATCH_DISTANCE = 0.22     # frame widths a hand may move between frames
    FORGET_MS = 500           # how long a vanished hand keeps its identity
    LIMIT = 10.0              # vote saturation, in frames
    FLIP = 6.0                # opposite evidence needed to change side
    LEFT_CONFIRM_FRAMES = 4   # a brand-new "Left" hand is withheld this long

    def __init__(self) -> None:
        self._tracks: list[_Track] = []

    def reset(self) -> None:
        self._tracks = []

    def assign(
        self,
        anchors: Sequence[tuple[float, float] | None],
        labels: Sequence[str],
        now_ms: int,
        locked: bool = False,
    ) -> list[str]:
        """Return the steadied label for every detection.

        `locked` is true while a gesture is in progress: sides never change in
        the middle of a grab, press or window switch.
        """
        self._tracks = [t for t in self._tracks if now_ms - t.seen_ms <= self.FORGET_MS]

        pairs = []
        for i, anchor in enumerate(anchors):
            if anchor is None:
                continue
            for j, track in enumerate(self._tracks):
                gap = ((anchor[0] - track.x) ** 2 + (anchor[1] - track.y) ** 2) ** 0.5
                if gap <= self.MATCH_DISTANCE:
                    pairs.append((gap, i, j))
        matched: dict[int, _Track] = {}
        used: set[int] = set()
        for _, i, j in sorted(pairs):
            if i not in matched and j not in used:
                matched[i] = self._tracks[j]
                used.add(j)

        for i, anchor in enumerate(anchors):
            if anchor is None:
                continue
            track = matched.get(i)
            if track is None:
                track = _Track(anchor[0], anchor[1], now_ms)
                self._tracks.append(track)
                matched[i] = track
            track.x, track.y, track.seen_ms = anchor[0], anchor[1], now_ms
            track.frames += 1
            label = str(labels[i]).strip().lower() if i < len(labels) else ""
            vote = 1.0 if label == "right" else -1.0 if label == "left" else 0.0
            track.evidence = max(-self.LIMIT, min(self.LIMIT, track.evidence + vote))
            if track.side == 0:
                track.side = 1 if track.evidence > 0 else -1 if track.evidence < 0 else 0
            elif not locked and track.evidence * track.side < 0:
                # A young track has little history, so it corrects quickly.
                if abs(track.evidence) >= min(self.FLIP, max(2.0, track.frames / 3)):
                    track.side = -track.side

        # Two hands cannot both be the same side: the better-established one
        # keeps its vote and the other takes the remaining side.
        live = [(i, t) for i, t in matched.items() if t.side]
        if len(live) == 2 and live[0][1].side == live[1][1].side:
            keeper, other = sorted(
                live, key=lambda item: (abs(item[1].evidence), item[1].frames), reverse=True
            )
            other[1].side = -keeper[1].side
            other[1].evidence = 2.0 * other[1].side

        result = []
        for i in range(len(labels)):
            track = matched.get(i)
            if track is None:
                result.append(str(labels[i]))
            elif track.side == -1 and track.frames < self.LEFT_CONFIRM_FRAMES:
                result.append("")
            else:
                result.append(_SIDES.get(track.side, ""))
        return result


# ---------------------------------------------------------------------------
# A cursor anchor that survives a curling palm
# ---------------------------------------------------------------------------

_PALM_POINTS = (0, 5, 9, 13, 17)


class PalmStabilizer:
    """Estimates the palm anchor from five rigid points instead of two.

    While the hand is open, the offset from each palm point to the anchor is
    learned. When the palm curls, each point predicts where the anchor is and
    the predictions that disagree most (usually the hidden pinky knuckle) are
    discarded. An open hand gets exactly the plain anchor.
    """

    OPEN_CURL = 0.12
    FULL_CURL = 0.30
    MAX_GAP_MS = 250

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._offsets: list[tuple[float, float]] | None = None
        self._history: list[tuple[float, float]] = []
        self._last_ms: int | None = None
        self.curl = 0.0

    def update(
        self,
        hand: Sequence[object],
        world_hand: Sequence[object] | None,
        now_ms: int,
    ) -> tuple[float, float] | None:
        anchor = pointer_anchor(hand)
        if anchor is None or len(hand) <= max(_PALM_POINTS):
            return None
        if self._last_ms is not None and now_ms - self._last_ms > self.MAX_GAP_MS:
            self.reset()
        self._last_ms = now_ms

        points = [_xy(hand[i]) for i in _PALM_POINTS]
        wrist = points[0]
        scale = sum(
            ((p[0] - wrist[0]) ** 2 + (p[1] - wrist[1]) ** 2) ** 0.5 for p in points[1:4]
        ) / 3.0
        if scale <= 1e-6:
            return (anchor.x, anchor.y)
        curls = _closure_curls(hand, world_hand)
        self.curl = sum(curls) / len(curls) if curls else 0.0
        weight = max(0.0, min(1.0, (self.curl - self.OPEN_CURL) / (self.FULL_CURL - self.OPEN_CURL)))

        fresh = [((anchor.x - px) / scale, (anchor.y - py) / scale) for px, py in points]
        if self._offsets is None:
            self._offsets = fresh
        else:
            # Learn quickly from an open hand, very slowly from a curled one.
            rate = 0.35 * (1.0 - weight) + 0.01
            self._offsets = [
                (ox + (fx - ox) * rate, oy + (fy - oy) * rate)
                for (ox, oy), (fx, fy) in zip(self._offsets, fresh)
            ]

        guesses = [
            (px + ox * scale, py + oy * scale)
            for (px, py), (ox, oy) in zip(points, self._offsets)
        ]
        mx = median(g[0] for g in guesses)
        my = median(g[1] for g in guesses)
        best = sorted(guesses, key=lambda g: (g[0] - mx) ** 2 + (g[1] - my) ** 2)[:3]
        rx = sum(g[0] for g in best) / 3.0
        ry = sum(g[1] for g in best) / 3.0

        x = anchor.x + (rx - anchor.x) * weight
        y = anchor.y + (ry - anchor.y) * weight

        self._history = (self._history + [(x, y)])[-3:]
        if weight > 0.0 and len(self._history) == 3:
            # A median of three removes single-frame back-and-forth.
            x += (median(p[0] for p in self._history) - x) * weight
            y += (median(p[1] for p in self._history) - y) * weight
        return (x, y)


def _xy(value: object) -> tuple[float, float]:
    if hasattr(value, "x"):
        return (float(value.x), float(value.y))  # type: ignore[attr-defined]
    return (float(value[0]), float(value[1]))  # type: ignore[index]


# ---------------------------------------------------------------------------
# A steady three-finger scroll
# ---------------------------------------------------------------------------


class ScrollLatch:
    """Hysteresis for the right-hand three-finger pinch.

    Entering needs two frames of the pose. Once in, the fingers may drift and
    frames may drop without ending the scroll.
    """

    ENTER_FRAMES = 2
    OFF_MS = 180
    HOLD_INDEX = 0.75
    HOLD_MIDDLE = 0.90

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.on = False
        self._count = 0
        self._off_since: int | None = None

    def update(
        self,
        hand: Sequence[object] | None,
        world_hand: Sequence[object] | None,
        posed: bool,
        now_ms: int,
    ) -> bool:
        index = middle = float("inf")
        curls: list[float] = []
        if hand is not None:
            index = pinch_distance(hand)
            middle = middle_pinch_distance(hand)
            curls = _closure_curls(hand, world_hand)
        # Three tips together with ring and pinky plainly open cannot be a
        # fist, however much the index is bent.
        clear = (
            len(curls) == 4
            and index <= 0.50
            and middle <= 0.55
            and curls[2] < 0.35
            and curls[3] < 0.35
        )

        if not self.on:
            self._count = self._count + 1 if posed or clear else 0
            if self._count >= self.ENTER_FRAMES:
                self.on = True
                self._off_since = None
            return self.on

        fist = not posed and len(curls) == 4 and curls[1] >= 0.60 and curls[2] >= 0.42 and curls[3] >= 0.42
        holding = posed or (
            not fist and index <= self.HOLD_INDEX and middle <= self.HOLD_MIDDLE
        )
        if holding:
            self._off_since = None
        else:
            if self._off_since is None:
                self._off_since = now_ms
            # A fist is a deliberate change of gesture: let go at once.
            if fist or now_ms - self._off_since >= self.OFF_MS:
                self.reset()
        return self.on
