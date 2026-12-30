"""The exposure governor, against simulated cameras."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orbit_gestures.exposure import AUTO, ExposureGovernor  # noqa: E402
from orbit_gestures.tracker import FrameGrabber  # noqa: E402


def run(governor, start, seconds, fps, mean):
    actions = []
    for i in range(int(seconds * 10)):
        action = governor.observe(start + i / 10, fps, mean)
        if action is not None:
            actions.append(action)
    return actions


def test_a_full_rate_camera_is_left_alone() -> None:
    assert run(ExposureGovernor(), 0, 60, 30.0, 110) == []


def test_a_short_dip_is_ignored() -> None:
    governor = ExposureGovernor()
    assert run(governor, 0, 2, 16.5, 110) == []
    assert run(governor, 2, 10, 30.0, 110) == []


def test_a_halved_rate_gets_a_short_exposure_and_keeps_it() -> None:
    governor = ExposureGovernor()
    assert run(governor, 0, 4, 16.5, 115) == [-5]
    assert run(governor, 4, 30, 30.0, 70) == []
    assert governor.state == "locked"


def test_a_dark_room_returns_to_auto_and_backs_off() -> None:
    governor = ExposureGovernor()
    assert run(governor, 0, 4, 16.5, 60) == [-5]
    assert run(governor, 4, 4, 30.0, 12) == [AUTO]
    assert run(governor, 8, 40, 16.5, 60) == []


def test_exposure_that_does_not_help_is_undone() -> None:
    assert run(ExposureGovernor(), 0, 15, 16.5, 100) == [-5, -6, AUTO]


def test_a_locked_exposure_is_released_when_the_light_goes() -> None:
    governor = ExposureGovernor()
    run(governor, 0, 4, 16.5, 115)
    run(governor, 4, 5, 30.0, 70)
    assert run(governor, 9, 8, 30.0, 10) == [AUTO]


def test_a_camera_that_refuses_is_not_asked_again() -> None:
    governor = ExposureGovernor()
    run(governor, 0, 4, 16.5, 115)
    governor.reject()
    assert run(governor, 4, 500, 16.5, 115) == []
    assert not governor.manual


def test_settings_run_on_the_grabber_and_reset_the_rate() -> None:
    applied = []
    grabber = FrameGrabber(lambda: (True, object()))
    grabber.interval_ms = 60.0
    grabber.submit(lambda: applied.append(True))
    grabber._run_pending()
    assert applied == [True]
    assert grabber.interval_ms == 0.0
