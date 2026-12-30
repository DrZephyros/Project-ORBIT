/* The soundwave shown while dictating. A classic script: it runs from file://. */
(function () {
  const LAYERS = [
    { color: '0, 209, 255', freq: 1.6, speed: 1.0, amp: 1.0 },
    { color: '255, 61, 172', freq: 2.1, speed: -1.35, amp: 0.82 },
    { color: '122, 92, 255', freq: 2.7, speed: 1.7, amp: 0.68 },
    { color: '64, 255, 176', freq: 1.2, speed: -0.8, amp: 0.55 },
  ];

  window.createSiriWave = function createSiriWave(canvas) {
    const ctx = canvas.getContext('2d');
    let target = 0;
    let shown = 0;
    let phase = 0;
    let frame = 0;
    let last = 0;
    let mode = 'listening';

    function draw(now) {
      const dt = Math.min(0.05, (now - (last || now)) / 1000);
      last = now;
      const ratio = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
        canvas.width = Math.round(w * ratio);
        canvas.height = Math.round(h * ratio);
      }
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.clearRect(0, 0, w, h);

      // Fast attack, slow release, so syllables read as pulses.
      const wanted = mode === 'listening' ? 0.12 + target * 0.88 : 0.16 + 0.06 * Math.sin(now / 220);
      shown += (wanted - shown) * (wanted > shown ? 0.35 : 0.1);
      phase += dt * (mode === 'listening' ? 7 + shown * 6 : 4);

      ctx.globalCompositeOperation = 'lighter';
      for (const layer of LAYERS) {
        ctx.beginPath();
        const points = [];
        for (let px = 0; px <= w; px += 3) {
          const x = (px / w) * 4 - 2; // -2..2
          const envelope = Math.pow(4 / (4 + Math.pow(x * 1.9, 4)), 2);
          const y =
            Math.sin(x * layer.freq * Math.PI - phase * layer.speed + layer.freq * 2.3) *
            envelope * shown * layer.amp * (h * 0.6) * (0.75 + 0.25 * Math.sin(phase * 0.37 * layer.freq));
          points.push([px, y]);
        }
        ctx.moveTo(0, h / 2);
        for (const [px, y] of points) ctx.lineTo(px, h / 2 - y);
        for (let i = points.length - 1; i >= 0; i--) ctx.lineTo(points[i][0], h / 2 + points[i][1]);
        ctx.closePath();
        ctx.fillStyle = `rgba(${layer.color}, 0.32)`;
        ctx.shadowColor = `rgba(${layer.color}, 0.9)`;
        ctx.shadowBlur = 14;
        ctx.fill();
      }
      ctx.shadowBlur = 0;
      const line = ctx.createLinearGradient(0, 0, w, 0);
      line.addColorStop(0, 'rgba(255,255,255,0)');
      line.addColorStop(0.5, 'rgba(255,255,255,0.85)');
      line.addColorStop(1, 'rgba(255,255,255,0)');
      ctx.fillStyle = line;
      ctx.fillRect(0, h / 2 - 0.75, w, 1.5);
      ctx.globalCompositeOperation = 'source-over';
      frame = requestAnimationFrame(draw);
    }

    return {
      start() {
        if (!frame) {
          last = 0;
          frame = requestAnimationFrame(draw);
        }
      },
      stop() {
        cancelAnimationFrame(frame);
        frame = 0;
      },
      level(value) {
        target = Math.max(0, Math.min(1, value));
      },
      mode(value) {
        mode = value;
      },
    };
  };
})();
