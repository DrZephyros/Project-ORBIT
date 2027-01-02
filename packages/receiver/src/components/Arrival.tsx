import { useEffect, useRef, useState } from 'react';

const DURATION = 1500;

/**
 * A window landing on this screen: a pool of liquid starlight wells up from the
 * lower edge, spreads until it has the window's exact shape, then clears from
 * the middle to show the live picture underneath.
 */
export function Arrival() {
  const ref = useRef<HTMLCanvasElement>(null);
  const [done, setDone] = useState(false);

  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx || matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setDone(true);
      return;
    }
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    canvas.width = w * ratio;
    canvas.height = h * ratio;
    ctx.scale(ratio, ratio);
    const full = Math.hypot(w / 2, h);
    const stars = Array.from({ length: 90 }, () => ({
      a: -Math.PI * Math.random(),
      d: Math.random(),
      s: 0.6 + Math.random() * 1.8,
    }));
    let frame = 0;
    let start = 0;

    const blob = (x: number, y: number, r: number, t: number) => {
      ctx.beginPath();
      for (let i = 0; i <= 72; i += 1) {
        const a = (i / 72) * Math.PI * 2;
        const wobble = 1 + 0.09 * Math.sin(a * 3 + t * 7) + 0.06 * Math.sin(a * 5 - t * 11);
        const px = x + Math.cos(a) * r * wobble;
        const py = y + Math.sin(a) * r * wobble;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
    };

    const draw = (now: number) => {
      start ||= now;
      const p = Math.min(1, (now - start) / DURATION);
      const spread = 1 - (1 - Math.min(1, p / 0.62)) ** 3;
      const clear = Math.max(0, (p - 0.5) / 0.5) ** 2;
      ctx.clearRect(0, 0, w, h);

      const fill = ctx.createLinearGradient(0, h, w, 0);
      fill.addColorStop(0, '#2a1456');
      fill.addColorStop(0.45, '#12275c');
      fill.addColorStop(1, '#070a18');
      ctx.fillStyle = fill;
      blob(w / 2, h, full * 1.12 * spread, p);
      ctx.fill();
      ctx.strokeStyle = `rgba(242, 200, 121, ${1 - p})`;
      ctx.lineWidth = 3;
      ctx.stroke();

      for (const s of stars) {
        const d = s.d * full * spread;
        const a = s.a + p * 0.9 * (1 - s.d);
        ctx.fillStyle = `rgba(${s.s > 1.7 ? '242, 200, 121' : '200, 228, 255'}, ${(1 - p) * 0.95})`;
        ctx.beginPath();
        ctx.arc(w / 2 + Math.cos(a) * d, h + Math.sin(a) * d, s.s, 0, Math.PI * 2);
        ctx.fill();
      }

      if (clear > 0) {
        ctx.globalCompositeOperation = 'destination-out';
        ctx.fillStyle = '#000';
        blob(w / 2, h / 2, Math.hypot(w, h) * 0.75 * clear, p);
        ctx.fill();
        ctx.globalCompositeOperation = 'source-over';
      }
      if (p < 1) frame = requestAnimationFrame(draw);
      else setDone(true);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, []);

  return done ? null : (
    <canvas
      ref={ref}
      aria-hidden="true"
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 20 }}
    />
  );
}
