import type { Art } from './guide-data';

const INK = '#e9e4d8';
const GOLD = '#f2c879';
const ICE = '#9fd8ff';

type Finger = 'up' | 'down' | 'pinch';

/** A stylised hand: four fingers and a thumb as round-capped strokes. */
function Hand({ fingers, x, y, left, scale = 1 }: { fingers: [Finger, Finger, Finger, Finger, Finger]; x: number; y: number; left?: boolean; scale?: number }) {
  const [thumb, ...rest] = fingers;
  const pinching = fingers.includes('pinch');
  const meet: [number, number] = [-27, -25];
  return (
    <g transform={`translate(${x} ${y}) scale(${left ? -scale : scale} ${scale})`} fill="none" stroke={INK} strokeLinecap="round" strokeLinejoin="round">
      <path d="M-19 -12 L19 -12 L18 16 Q14 27 0 27 Q-13 27 -17 17 Z" fill="#232a3d" strokeWidth="2.5" />
      <path d="M-10 27 L-9 44 M10 27 L9 44" strokeWidth="2.5" />
      {rest.map((state, i) => {
        const fx = -14 + i * 9.4;
        const length = [36, 41, 37, 29][i]!;
        if (state === 'pinch') return <path key={i} d={`M${fx} -12 Q${fx - 2} -40 ${meet[0] + i * 2} ${meet[1]}`} strokeWidth="7.5" />;
        if (state === 'down') return <path key={i} d={`M${fx} -11 L${fx} -20`} strokeWidth="8.5" />;
        const tilt = (i - 1.5) * 3.5;
        return <path key={i} d={`M${fx} -12 L${fx + tilt} ${-12 - length}`} strokeWidth="7.5" />;
      })}
      {thumb === 'up' && <path d="M-18 10 L-34 -8" strokeWidth="8" />}
      {thumb === 'down' && <path d="M-18 9 Q-12 -6 3 -2" strokeWidth="8" />}
      {thumb === 'pinch' && <path d={`M-18 11 Q-36 -4 ${meet[0]} ${meet[1]}`} strokeWidth="8" />}
      {pinching && <circle cx={meet[0]} cy={meet[1]} r="6" stroke={GOLD} strokeWidth="2.5" />}
    </g>
  );
}

const OPEN: [Finger, Finger, Finger, Finger, Finger] = ['up', 'up', 'up', 'up', 'up'];
const FIST: [Finger, Finger, Finger, Finger, Finger] = ['down', 'down', 'down', 'down', 'down'];
const PINCH: [Finger, Finger, Finger, Finger, Finger] = ['pinch', 'pinch', 'up', 'up', 'up'];
const THREE: [Finger, Finger, Finger, Finger, Finger] = ['pinch', 'pinch', 'pinch', 'up', 'up'];
const PEACE: [Finger, Finger, Finger, Finger, Finger] = ['down', 'up', 'up', 'down', 'down'];

const Arrow = ({ d }: { d: string }) => (
  <path d={d} fill="none" stroke={GOLD} strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
);
const Screen = ({ x, y, w, h, tone = ICE }: { x: number; y: number; w: number; h: number; tone?: string }) => (
  <g fill="none" stroke={tone} strokeWidth="2">
    <rect x={x} y={y} width={w} height={h} rx="4" />
    <path d={`M${x - 4} ${y + h + 5} H${x + w + 4}`} strokeLinecap="round" />
  </g>
);

export function GestureArt({ art, label }: { art: Art; label: string }) {
  return (
    <svg viewBox="0 0 220 150" role="img" aria-label={label} style={{ width: '100%', height: 'auto', display: 'block' }}>
      <rect width="220" height="150" rx="14" fill="#0b0f1c" />
      {[[18, 22], [196, 30], [170, 128], [40, 124], [110, 14], [205, 92]].map(([cx, cy]) => (
        <circle key={`${cx}-${cy}`} cx={cx} cy={cy} r="1.2" fill="#fff" opacity=".5" />
      ))}
      {art === 'move' && (<><Hand fingers={OPEN} x={110} y={92} /><Arrow d="M52 80 H28 l8 -7 m-8 7 l8 7 M168 80 h24 l-8 -7 m8 7 l-8 7" /></>)}
      {art === 'click' && (<><Hand fingers={PINCH} x={120} y={92} /><circle cx="93" cy="67" r="15" fill="none" stroke={GOLD} opacity=".6" /></>)}
      {art === 'double' && (<><Hand fingers={PINCH} x={120} y={92} /><circle cx="93" cy="67" r="13" fill="none" stroke={GOLD} opacity=".7" /><circle cx="93" cy="67" r="21" fill="none" stroke={GOLD} opacity=".4" /><text x="166" y="58" fill={GOLD} fontSize="22">×2</text></>)}
      {art === 'drag' && (<><Hand fingers={PINCH} x={140} y={92} /><path d="M24 104 Q60 40 106 66" fill="none" stroke={GOLD} strokeWidth="2.5" strokeDasharray="5 6" /></>)}
      {art === 'scroll' && (<><Hand fingers={THREE} x={112} y={94} /><Arrow d="M178 40 v70 M178 40 l-7 9 m7 -9 l7 9 M178 110 l-7 -9 m7 9 l7 -9" /></>)}
      {art === 'grab' && (<><Screen x={28} y={24} w={92} h={62} /><path d="M28 37 h92" stroke={ICE} /><Hand fingers={FIST} x={128} y={94} /></>)}
      {art === 'transfer' && (
        <>
          <Screen x={14} y={46} w={68} h={44} />
          <Screen x={154} y={38} w={50} h={60} tone={GOLD} />
          <path d="M60 46 Q112 4 170 46" fill="none" stroke={GOLD} strokeWidth="2" strokeDasharray="2 7" strokeLinecap="round" />
          {[[86, 31], [108, 25], [132, 28], [152, 36]].map(([cx, cy], i) => <circle key={i} cx={cx} cy={cy} r={2 + i * 0.6} fill={GOLD} />)}
          <Hand fingers={FIST} x={72} y={120} scale={0.6} />
          <Arrow d="M96 118 h28 l-6 -5 m6 5 l-6 5" />
          <Hand fingers={OPEN} x={152} y={124} scale={0.6} />
        </>
      )}
      {art === 'dictate' && (
        <>
          <path d="M50 22 Q94 16 100 56 L110 78 L99 82 Q102 88 97 92 Q101 99 94 102 Q96 124 70 120 L64 142" fill="none" stroke={INK} strokeWidth="2.5" strokeLinecap="round" />
          <circle cx="86" cy="58" r="3.5" fill={ICE} />
          <path d="M92 58 H196" stroke={ICE} strokeDasharray="3 6" />
          <rect x="197" y="50" width="12" height="16" rx="3" fill="none" stroke={ICE} strokeWidth="2" />
          <Hand fingers={FIST} x={145} y={104} scale={0.85} />
          <path d="M104 88 q8 6 0 14 M111 83 q14 11 0 24" fill="none" stroke={GOLD} strokeWidth="2.5" strokeLinecap="round" />
        </>
      )}
      {art === 'gaze' && (
        <>
          <Screen x={18} y={34} w={70} h={46} tone="#55607a" />
          <Screen x={146} y={30} w={50} h={58} tone={GOLD} />
          <circle cx="104" cy="118" r="17" fill="#232a3d" stroke={INK} strokeWidth="2.5" />
          <circle cx="111" cy="112" r="3" fill={GOLD} /><circle cx="99" cy="111" r="3" fill={GOLD} />
          <path d="M116 106 L144 82 M122 114 L150 92" stroke={GOLD} strokeDasharray="4 5" />
        </>
      )}
      {art === 'switcher' && (<><Screen x={20} y={30} w={56} h={38} tone="#55607a" /><Screen x={42} y={44} w={56} h={38} /><Screen x={64} y={58} w={56} h={38} tone={GOLD} /><Hand fingers={THREE} x={168} y={92} left /><Arrow d="M42 122 h70 l-8 -7 m8 7 l-8 7 M42 122 l8 -7 m-8 7 l8 7" /></>)}
      {art === 'desktop' && (<><Screen x={20} y={36} w={58} h={40} tone="#55607a" /><Screen x={92} y={36} w={58} h={40} /><Hand fingers={FIST} x={178} y={90} left /><Arrow d="M36 112 h100 l-9 -8 m9 8 l-9 8" /></>)}
      {art === 'peace' && (<><Hand fingers={PEACE} x={96} y={96} /><circle cx="164" cy="70" r="24" fill="none" stroke={GOLD} strokeWidth="3" strokeDasharray="110 151" transform="rotate(-90 164 70)" /><path d="M157 60 v20 M171 60 v20" stroke={INK} strokeWidth="5" strokeLinecap="round" /></>)}
    </svg>
  );
}
