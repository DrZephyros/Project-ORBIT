import { GestureArt } from '../guide/GestureArt';
import { FEATURES, GESTURES } from '../guide/guide-data';

/** Every feature and every gesture, with a picture of each. */
export function GuidePage() {
  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Features &amp; Gestures</h1>
          <p>What ORBIT can do, and the hand shape for each action.</p>
        </div>
      </div>
      <div className="guide-grid">
        {GESTURES.map((g) => (
          <article key={g.art} className="card guide-card">
            <GestureArt art={g.art} label={g.name} />
            <span className="guide-hand">{g.hand}</span>
            <h2>{g.name}</h2>
            <p>{g.how}</p>
            <p className="guide-result">{g.result}</p>
            {g.tip && <p className="note">{g.tip}</p>}
          </article>
        ))}
      </div>
      <h2 className="guide-title">Features</h2>
      <div className="guide-grid">
        {FEATURES.map((f) => (
          <article key={f.title} className="card guide-card">
            <h2>{f.title}</h2>
            <p>{f.body}</p>
          </article>
        ))}
      </div>
    </div>
  );
}
