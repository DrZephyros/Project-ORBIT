"""The cursor must survive a hand passing in front of the face.

Reported: *"as my finger passes in front of my face, the cursor stops working
until it exits the vicinity."*

The face-distance guard compares the hand's projected centre with the mouth, so
a raised hand crossing the face looks exactly like one resting on the chin. It
used to deactivate the gesture zone on the first such frame, and entry needs the
hand back out at 0.90 face widths, so the cursor stayed dead for the whole
crossing. The guard now gives an already-active cursor a grace period: a rest is
held for seconds, a crossing lasts a moment.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import serve  # noqa: E402
from orbit_gestures.geometry import PointerReading  # noqa: E402


def test_a_brief_pass_in_front_of_the_face_keeps_the_cursor_alive() -> None:
    service = serve.GestureService()
    service._intent_active = True
    now = 0

    # ~900 ms of a hand between the camera and the face, well inside the grace.
    for _ in range(27):
        now += 33
        service._update_intent(now, dot=1.0, fd=0.30)

    assert service._intent_active, "a crossing switched the cursor off"
    assert service._face_close_since is not None

    # Moving away ends the crossing; the next close hand gets the grace again.
    now += 33
    service._update_intent(now, dot=1.0, fd=2.0)
    assert service._intent_active
    assert service._face_close_since is None


def test_a_hand_parked_at_the_chin_still_stops_the_cursor() -> None:
    service = serve.GestureService()
    service._intent_active = True
    now = 0

    # 3 s at the chin: past the 1.2 s grace plus the 8-frame exit window.
    for _ in range(90):
        now += 33
        service._update_intent(now, dot=1.0, fd=0.30)
        if not service._intent_active:
            break

    assert not service._intent_active, "a resting hand never released the cursor"


def test_the_grace_does_not_let_a_chin_hand_start_the_cursor() -> None:
    service = serve.GestureService()
    now = 0

    # Close to the face from the start: the grace is for holding, never entry.
    for _ in range(200):
        now += 33
        service._update_intent(now, dot=1.0, fd=0.30)

    assert not service._intent_active


def test_a_sideways_palm_does_not_wake_the_cursor() -> None:
    service = serve.GestureService()
    now = 0

    for _ in range(30):
        now += 33
        service._update_intent(now, dot=0.1, fd=2.0)

    assert not service._intent_active


def test_a_pinch_outside_the_zone_still_presses() -> None:
    """A pinch must reach the machine even while the cursor is frozen.

    The intent gate freezes the cursor when the palm rolls off camera. It used to
    do that by zeroing `pinch` and setting `hand_visible=False`, which the machine
    treats as a lost hand: `_update_pointer` released the button with "Hand left
    the frame." A mouse grip rolls the wrist, so the palm is often just outside the
    zone when the fingers close - reported as "clicks don't register at all or
    intermittently". The gate must freeze the position and keep the pinch.
    """
    from dataclasses import replace

    service = serve.GestureService()
    service._intent_active = False
    service.pointer = (0.42, 0.61)

    raw = PointerReading(
        x=0.9,
        y=0.9,
        pinch=True,
        pinch_distance=0.1,
        hand_visible=True,
        confidence=1.0,
        reason="",
        scrolling=False,
    )

    gated = service._freeze_pointer_out_of_zone(raw, now_ms=0, dot=0.1, fd=2.0)

    assert gated.pinch, "the gate threw away the pinch"
    assert gated.hand_visible, "the gate hid the hand, so the machine releases"
    assert (gated.x, gated.y) == (0.42, 0.61), "the gate let the cursor wander"
    assert gated is not raw, "an out-of-zone reading must be replaced, not reused"
