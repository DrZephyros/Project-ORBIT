"""Keep the webcam at full frame rate.

A webcam on auto exposure may lengthen its shutter past one frame interval
("low-light compensation"). A 30 fps camera then delivers about 16 fps at every
frame size, usually starting some seconds after it was opened, and everything
driven by the hand - window dragging most visibly - moves at half speed.

The governor watches the delivered rate. When it stays low it asks for a short
manual exposure, checks that the change helped and that the picture is still
bright enough to track a hand, and otherwise hands control back to the camera.

This module holds only the decisions; the tracker applies them to the device.
Exposure values are log2 seconds, as DirectShow and Media Foundation take them:
-5 is 1/32 s, which fits inside a 30 fps frame.
"""

from __future__ import annotations

AUTO = "auto"

LOW_FPS = 24.0
GOOD_FPS = 25.0
LOW_CONFIRM_S = 3.0
SETTLE_S = 2.5
STEPS = (-5, -6)
# Mean brightness (0-255) a manual step must keep for tracking to stay usable.
MIN_MEAN_ACCEPT = 35.0
# A locked exposure is given up when the picture stays outside these.
MIN_MEAN_HOLD = 28.0
MAX_MEAN_HOLD = 225.0
BAD_HOLD_S = 5.0
FIRST_BACKOFF_S = 60.0
MAX_BACKOFF_S = 600.0


class ExposureGovernor:
    """Feed it `(now_s, device_fps, frame_mean)`; it returns what to apply.

    The return value is None (leave the camera alone), AUTO, or an integer
    manual exposure.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget everything, for a freshly opened device."""
        self.state = "auto"
        self.step = 0
        self.unsupported = False
        self._bad_since: float | None = None
        self._tried_at = 0.0
        self._retry_at = 0.0
        self._backoff = FIRST_BACKOFF_S

    @property
    def manual(self) -> bool:
        return self.state in ("trying", "locked")

    def reject(self) -> None:
        """The driver refused the setting; do not ask again."""
        self.unsupported = True
        self.state = "auto"

    def _give_up(self, now_s: float) -> str:
        self.state = "auto"
        self._bad_since = None
        self._retry_at = now_s + self._backoff
        self._backoff = min(self._backoff * 2.0, MAX_BACKOFF_S)
        return AUTO

    def _sustained(self, bad: bool, now_s: float, hold_s: float) -> bool:
        if not bad:
            self._bad_since = None
            return False
        if self._bad_since is None:
            self._bad_since = now_s
        return now_s - self._bad_since >= hold_s

    def _try(self, step: int, now_s: float) -> int:
        self.state = "trying"
        self.step = step
        self._tried_at = now_s
        self._bad_since = None
        return STEPS[step]

    def observe(self, now_s: float, fps: float, mean: float) -> int | str | None:
        if self.unsupported or fps <= 0:
            return None

        if self.state == "auto":
            if now_s < self._retry_at:
                return None
            if self._sustained(fps < LOW_FPS, now_s, LOW_CONFIRM_S):
                return self._try(0, now_s)
            return None

        if self.state == "trying":
            if now_s - self._tried_at < SETTLE_S:
                return None
            if mean < MIN_MEAN_ACCEPT:
                # A shorter exposure would only be darker.
                return self._give_up(now_s)
            if fps >= GOOD_FPS:
                self.state = "locked"
                return None
            if self.step + 1 < len(STEPS):
                return self._try(self.step + 1, now_s)
            return self._give_up(now_s)

        # locked
        bad = mean < MIN_MEAN_HOLD or mean > MAX_MEAN_HOLD or fps < LOW_FPS
        if self._sustained(bad, now_s, BAD_HOLD_S):
            return self._give_up(now_s)
        return None
