import assert from 'node:assert/strict';
import {
  keepCarryOnReset,
  releaseWaitsForTablet,
  tabletFistCompletesHandoff,
} from '../dist/main/carry-routing.js';

const cases = [
  // --- window.release ------------------------------------------------------
  {
    what: 'a release routed to the tablet keeps the carry alive',
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: true,
      receiverConnected: true,
      gaze: 'tablet',
      localGaze: 'tablet',
      tabletSaysLaptop: false,
    }),
    want: true,
  },
  {
    what: 'a release with no laptop opinion keeps the carry for the iPad',
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: true,
      receiverConnected: true,
      gaze: 'laptop',
      localGaze: null,
      tabletSaysLaptop: false,
    }),
    want: true,
  },
  {
    what: 'a release while the laptop clearly says laptop is a drop',
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: true,
      receiverConnected: true,
      gaze: 'laptop',
      localGaze: 'laptop',
      tabletSaysLaptop: false,
    }),
    want: false,
  },
  {
    what: 'the iPad saying the user returned ends a carry with no laptop opinion',
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: true,
      receiverConnected: true,
      gaze: 'laptop',
      localGaze: null,
      tabletSaysLaptop: true,
    }),
    want: false,
  },
  {
    what: "the laptop's confident turn outranks a lagging iPad laptop reading",
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: true,
      receiverConnected: true,
      gaze: 'tablet',
      localGaze: 'tablet',
      tabletSaysLaptop: true,
    }),
    want: true,
  },
  {
    what: 'a cancelled release never waits',
    got: releaseWaitsForTablet({
      cancelled: true,
      wasCarrying: true,
      receiverConnected: true,
      gaze: 'tablet',
      localGaze: 'tablet',
      tabletSaysLaptop: false,
    }),
    want: false,
  },
  {
    what: 'no iPad means no wait',
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: true,
      receiverConnected: false,
      gaze: 'tablet',
      localGaze: 'tablet',
      tabletSaysLaptop: false,
    }),
    want: false,
  },
  {
    what: 'a release with no carry behind it never waits',
    got: releaseWaitsForTablet({
      cancelled: false,
      wasCarrying: false,
      receiverConnected: true,
      gaze: 'tablet',
      localGaze: 'tablet',
      tabletSaysLaptop: false,
    }),
    want: false,
  },

  // --- gesture.reset -------------------------------------------------------
  {
    what: 'a reset while the laptop has no face keeps the carry',
    got: keepCarryOnReset({
      grabHeld: true,
      receiverConnected: true,
      freshLaptop: null,
      tabletSaysLaptop: false,
    }),
    want: true,
  },
  {
    what: 'a reset while the laptop still says laptop is a cancel',
    got: keepCarryOnReset({
      grabHeld: true,
      receiverConnected: true,
      freshLaptop: 'laptop',
      tabletSaysLaptop: false,
    }),
    want: false,
  },
  {
    what: 'a reset the iPad calls "back at the laptop" is a cancel',
    got: keepCarryOnReset({
      grabHeld: true,
      receiverConnected: true,
      freshLaptop: null,
      tabletSaysLaptop: true,
    }),
    want: false,
  },
  {
    what: 'a reset with no carry behind it does nothing',
    got: keepCarryOnReset({
      grabHeld: false,
      receiverConnected: true,
      freshLaptop: null,
      tabletSaysLaptop: false,
    }),
    want: false,
  },

  // --- iPad fist -> open ---------------------------------------------------
  {
    what: 'a fist seen closed then opened finishes the carry',
    got: tabletFistCompletesHandoff({ grabHeld: true, sawFist: true }),
    want: true,
  },
  {
    what: 'the open is accepted even though the iPad gaze has dropped by then',
    got: tabletFistCompletesHandoff({ grabHeld: true, sawFist: true }),
    want: true,
  },
  {
    what: 'an open without a closed fist in this carry is ignored',
    got: tabletFistCompletesHandoff({ grabHeld: true, sawFist: false }),
    want: false,
  },
  {
    what: 'an open with no carry in hand is ignored',
    got: tabletFistCompletesHandoff({ grabHeld: false, sawFist: true }),
    want: false,
  },
];

let failed = 0;
for (const test of cases) {
  try {
    assert.equal(test.got, test.want);
    console.log(`ok   ${test.what}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL ${test.what}\n     ${error.message}`);
  }
}

if (failed > 0) process.exitCode = 1;
else console.log(`${cases.length} passed, 0 failed`);
