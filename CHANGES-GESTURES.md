# Gesture reliability fixes

Verified with synthetic hands and automated tests only. Not yet tried on a real
camera or on Windows.

| Problem | Cause | Fix |
|---|---|---|
| Right fist also switched windows | Handedness label trusted on every frame | `stability.HandIdentity`: one side per physical hand; a right fist blocks left-hand gestures |
| Cursor zig-zag with a part-closed palm | Cursor followed two knuckles, one of which hides | `stability.PalmStabilizer` uses five palm points and smooths more when curled |
| Glitchy scrolling | No hysteresis; wheel disarmed after 0.4 s; tremor turned it | `stability.ScrollLatch`, 1.2 s pause allowance, slack filter |
| Dictation never starting | Depth test compared hand z (wrist origin) with face z (head origin); face hidden by the fist | Contact range judged in the image plane; face position kept while the hand covers it |
| Window switcher closing early | 80 ms release | 130 ms |

Behaviour changes to know about:
- A closed right hand held right over your lips now starts dictation.
- While your right fist is in the grab position, left-hand gestures are ignored.
- Three old tests that required the depth rule were replaced by one.

## Test checklist (after `npm install`, `pip install -r services/gestures/requirements.txt`, `npm start`)

1. Move the right hand open, then half closed: the path stays smooth.
2. Single pinch, double pinch, pinch and hold to drag.
3. Right three-finger pinch: sweep up and down, pause a second, sweep again.
4. Right fist: grab and move a window. No window switcher should appear.
5. Right fist just in front of your lips for half a second: soundwave appears.
6. Left three-finger pinch and slide: window switcher.
7. Left fist and slide: desktop switch.

If dictation fails, look in the log for `fist near face:` (what the camera
measured) and for `speech:` lines (microphone or model problem).
