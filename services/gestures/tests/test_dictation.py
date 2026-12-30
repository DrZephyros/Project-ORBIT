import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from orbit_gestures.dictation import BYTES_PER_SECOND, Dictation  # noqa: E402


class Stream:
    closed = False

    def stop(self):
        pass

    def close(self):
        self.closed = True


def run(coro):
    return asyncio.run(coro)


def make(engine=lambda pcm: f"{len(pcm)} bytes", microphone=None):
    return Dictation(microphone or (lambda add: Stream()), engine, tail_seconds=0)


def test_laptop_recording_uses_the_microphone_and_closes_it():
    stream = Stream()

    def microphone(add):
        add(b"\0" * BYTES_PER_SECOND)
        return stream

    d = make(microphone=microphone)

    async def go():
        d.begin(1, "laptop")
        return await d.finish(1)

    assert run(go()) == {"id": 1, "text": f"{BYTES_PER_SECOND} bytes"}
    assert stream.closed


def test_tablet_audio_arrives_in_chunks_without_opening_the_laptop_mic():
    def microphone(add):
        raise AssertionError("laptop mic must stay closed")

    d = make(microphone=microphone)

    async def go():
        d.begin(2, "tablet")
        d.chunk(2, b"\0" * 8000)
        d.chunk(2, b"\0" * 8000)
        return await d.finish(2)

    assert run(go())["text"] == "16000 bytes"


def test_a_tap_too_short_to_hold_words_is_not_transcribed():
    d = make(engine=lambda pcm: "hallucination")

    async def go():
        d.begin(3, "tablet")
        d.chunk(3, b"\0" * 100)
        return await d.finish(3)

    assert run(go())["text"] == ""


def test_a_missing_microphone_is_reported():
    def microphone(add):
        raise OSError("no device")

    d = make(microphone=microphone)

    async def go():
        d.begin(4, "laptop")
        return await d.finish(4)

    assert "no device" in run(go())["error"]


def test_cancel_discards_the_audio():
    d = make()

    async def go():
        d.begin(5, "tablet")
        d.cancel(5)
        return await d.finish(5)

    assert run(go())["error"]
