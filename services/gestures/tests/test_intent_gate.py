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
