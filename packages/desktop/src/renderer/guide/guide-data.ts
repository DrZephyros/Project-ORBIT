/** Everything ORBIT does, in one list. The Guide tab renders exactly this. */
export type Art =
  | 'move' | 'click' | 'double' | 'drag' | 'scroll' | 'grab' | 'transfer'
  | 'dictate' | 'gaze' | 'switcher' | 'desktop' | 'peace';

export interface GestureInfo {
  art: Art;
  name: string;
  hand: 'Right hand' | 'Left hand' | 'Eyes' | 'Either hand';
  how: string;
  result: string;
  tip?: string;
}

export const GESTURES: GestureInfo[] = [
  { art: 'move', name: 'Point', hand: 'Right hand', how: 'Open hand, move it. The centre of the camera frame is the centre of the screen.', result: 'Moves the real cursor on the screen you are looking at.' },
  { art: 'click', name: 'Click', hand: 'Right hand', how: 'Touch thumb to index finger, then let go.', result: 'Left click.' },
  { art: 'double', name: 'Double click', hand: 'Right hand', how: 'Pinch twice quickly.', result: 'Opens the item under the cursor.' },
  { art: 'drag', name: 'Drag', hand: 'Right hand', how: 'Pinch, hold and move. Open to drop.', result: 'Drags, selects or resizes.' },
  { art: 'scroll', name: 'Scroll', hand: 'Right hand', how: 'Pinch thumb, index and middle together, then sweep up or down.', result: 'Turns the scroll wheel.' },
  { art: 'grab', name: 'Grab a window', hand: 'Right hand', how: 'Make a fist in front of your chest, away from your face, and hold briefly.', result: 'Picks up the window under the cursor. Move to drag it, open to set it down.' },
  { art: 'transfer', name: 'Send a window across', hand: 'Right hand', how: 'Grab with a fist while looking at the laptop, look at the second screen, then open your hand.', result: 'The window flows onto the second device.', tip: 'Opening your hand while still looking at the laptop keeps it there.' },
  { art: 'dictate', name: 'Dictate', hand: 'Right hand', how: 'Hold your fist just in front of your lips, not resting on your face, with your eyes on the camera. Your head may be turned.', result: 'Speech is typed into the focused field, or copied.', tip: 'Take the hand away to finish. Each session needs a fresh gesture. A fist on your cheek does nothing.' },
  { art: 'gaze', name: 'Handoff', hand: 'Eyes', how: 'Simply look at the other screen.', result: 'Cursor, clicks, scrolling and dictation follow you.' },
  { art: 'switcher', name: 'Window switcher', hand: 'Left hand', how: 'Three-finger pinch and slide sideways; release to choose.', result: 'Steps through open windows.' },
  { art: 'desktop', name: 'Switch desktop', hand: 'Left hand', how: 'Make a fist and slide sideways.', result: 'Changes virtual desktop. On the second device it pages between sent windows.' },
  { art: 'peace', name: 'Pause / resume', hand: 'Either hand', how: 'Hold a peace sign, palm to the camera, until the counter fills.', result: 'Turns hand control off or on.' },
];

export interface FeatureInfo { title: string; body: string }

export const FEATURES: FeatureInfo[] = [
  { title: 'Gesture control', body: 'Webcam hand tracking drives the real Windows cursor: click, drag, scroll, move windows.' },
  { title: 'Gaze handoff', body: 'Whichever screen you face most squarely takes control, with hysteresis so it never flickers.' },
  { title: 'One second screen', body: 'Pair one phone, tablet or laptop with a QR code or six-digit code. Further devices are refused until it disconnects.' },
  { title: 'Window transfer', body: 'Carry a window across by looking, with a celestial stream on the way out and a liquid arrival on the other side.' },
  { title: 'On-device dictation', body: 'Whisper runs inside the app. No cloud account; works offline after the first model download.' },
  { title: 'Eclipse voice overlay', body: 'A solar corona that reacts to your voice, then collapses into a line of light as it writes.' },
  { title: 'Touch control', body: 'Use the second device as a trackpad and keyboard: tap, two-finger tap, two-finger scroll, hold to drag.' },
  { title: 'Hold to talk', body: 'A button on the second device records on its microphone and types on the laptop.' },
  { title: 'Workspace broadcast', body: 'Stream chosen windows to the second screen, arrange panels and operate them by touch.' },
  { title: 'Local and private', body: 'Traffic stays on your network over HTTPS with a local certificate. Camera frames never leave the device.' },
];
