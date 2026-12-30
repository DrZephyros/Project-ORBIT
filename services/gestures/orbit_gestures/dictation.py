"""Hold-to-talk dictation with a local Whisper model.

No external dictation app and no cloud service. The laptop records its own
microphone while the cup is held; the iPad streams its microphone here. Both are
turned into text by the same offline model.

Audio is held in memory only and dropped as soon as it has been transcribed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import threading
from typing import Any, Callable

SAMPLE_RATE = 16_000
# 16-bit mono.
BYTES_PER_SECOND = SAMPLE_RATE * 2
MAX_BYTES = BYTES_PER_SECOND * 95
MIN_BYTES = BYTES_PER_SECOND // 4
# Keep listening this long after the release, so the last word is not clipped.
TAIL_SECONDS = 0.25
MODEL_NAME = os.environ.get("ORBIT_WHISPER_MODEL", "base.en")

_model: Any = None
_model_lock = threading.Lock()


def _load_model() -> Any:
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8")
        return _model


def missing_backend(names: tuple[str, ...] = ("faster_whisper", "sounddevice")) -> str | None:
    """Why dictation cannot work on this interpreter, or None when it can.

    Names the interpreter, because a machine often has several and the package
    is usually installed into a different one from the one running ORBIT.
    """
    missing = [name for name in names if importlib.util.find_spec(name) is None]
    if not missing:
        return None
    packages = " ".join(name.replace("_", "-") for name in missing)
    message = (
        f"Dictation is not installed. Run: \"{sys.executable}\" -m pip install {packages}"
    )
    if sys.version_info >= (3, 15) and "faster_whisper" in missing:
        # faster-whisper needs onnxruntime, which has no 3.15 wheel yet.
        message += " (if that fails on Python 3.15, use Python 3.12 or 3.13 and set ORBIT_PYTHON)"
    return message


def warm_up() -> None:
    """Load (and on first run download) the model without blocking anything."""

    reason = missing_backend(("faster_whisper",))
    if reason is not None:
        print(f"[orbit-gestures] {reason}", file=sys.stderr)
        return

    def run() -> None:
        try:
            _load_model()
            print(f"[orbit-gestures] dictation ready (whisper {MODEL_NAME})", file=sys.stderr)
        except Exception as exc:  # reported again on first use
            print(f"[orbit-gestures] dictation unavailable: {exc}", file=sys.stderr)

    threading.Thread(target=run, name="orbit-whisper-load", daemon=True).start()


def transcribe(pcm: bytes) -> str:
    """Text for 16 kHz mono PCM16 audio. Silence gives an empty string."""
    import numpy as np

    audio = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype=np.int16).astype(np.float32) / 32768.0
    segments, _info = _load_model().transcribe(
        audio,
        beam_size=1,
        # Whisper invents words for silence; the voice filter removes it first.
        vad_filter=True,
        language="en" if MODEL_NAME.endswith(".en") else None,
        condition_on_previous_text=False,
    )
    return " ".join(segment.text.strip() for segment in segments).strip()


def open_microphone(on_audio: Callable[[bytes], None]) -> Any:
    """Start recording the default microphone; returns the running stream."""
    import sounddevice

    stream = sounddevice.RawInputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        callback=lambda data, _frames, _time, _status: on_audio(bytes(data)),
    )
    stream.start()
    return stream


class Recording:
    def __init__(self) -> None:
        self.data = bytearray()
        self.stream: Any = None
        self.error: str | None = None

    def add(self, chunk: bytes) -> None:
        if len(self.data) < MAX_BYTES:
            self.data.extend(chunk)

    def close(self) -> None:
        stream, self.stream = self.stream, None
        if stream is None:
            return
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass


class Dictation:
    def __init__(
        self,
        microphone: Callable[[Callable[[bytes], None]], Any] = open_microphone,
        engine: Callable[[bytes], str] = transcribe,
        tail_seconds: float = TAIL_SECONDS,
    ) -> None:
        self._microphone = microphone
        self._engine = engine
        self._tail = tail_seconds
        self._recordings: dict[int, Recording] = {}
        # One transcription at a time, so results keep the order they were said.
        self._lock = asyncio.Lock()

    def begin(self, ident: int, source: str) -> None:
        recording = Recording()
        self._recordings[ident] = recording
        if source != "laptop":
            return
        try:
            recording.stream = self._microphone(recording.add)
        except Exception as exc:
            recording.error = f"Microphone unavailable: {exc}"

    def chunk(self, ident: int, data: bytes) -> None:
        recording = self._recordings.get(ident)
        if recording is not None:
            recording.add(data)

    def cancel(self, ident: int) -> None:
        recording = self._recordings.pop(ident, None)
        if recording is not None:
            recording.close()

    def cancel_all(self) -> None:
        for ident in list(self._recordings):
            self.cancel(ident)

    async def finish(self, ident: int) -> dict[str, Any]:
        """The result detail for one recording: its text, or why there is none."""
        recording = self._recordings.pop(ident, None)
        if recording is None:
            return {"id": ident, "text": "", "error": "Nothing was recorded."}
        if recording.stream is not None:
            await asyncio.sleep(self._tail)
            recording.close()
        if recording.error:
            return {"id": ident, "text": "", "error": recording.error}
        if len(recording.data) < MIN_BYTES:
            return {"id": ident, "text": ""}
        try:
            async with self._lock:
                text = await asyncio.to_thread(self._engine, bytes(recording.data))
        except ImportError as exc:
            reason = missing_backend() or f"Dictation backend failed to load: {exc}"
            return {"id": ident, "text": "", "error": reason}
        except Exception as exc:
            return {"id": ident, "text": "", "error": f"Transcription failed: {exc}"}
        return {"id": ident, "text": text}
