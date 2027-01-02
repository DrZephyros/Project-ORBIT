"use strict";
var OrbitEclipse = (() => {
  var __defProp = Object.defineProperty;
  var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
  var __getOwnPropNames = Object.getOwnPropertyNames;
  var __hasOwnProp = Object.prototype.hasOwnProperty;
  var __export = (target, all) => {
    for (var name in all)
      __defProp(target, name, { get: all[name], enumerable: true });
  };
  var __copyProps = (to, from, except, desc) => {
    if (from && typeof from === "object" || typeof from === "function") {
      for (let key of __getOwnPropNames(from))
        if (!__hasOwnProp.call(to, key) && key !== except)
          __defProp(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
    }
    return to;
  };
  var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);
  var eclipse_exports = {};
  __export(eclipse_exports, {
    createEclipse: () => createEclipse
  });
  const TAU = Math.PI * 2;
  const RAYS = 140;
  function createEclipse(canvas) {
    const ctx = canvas.getContext("2d");
    const calm = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
    const motes = [];
    let mode = "listening";
    let target = 0;
    let voice = 0;
    let gather = 0;
    let frame = 0;
    let last = 0;
    let born = 0;
    let modeAt = 0;
    const spawn = (reach) => ({
      angle: Math.random() * TAU,
      radius: reach * (0.55 + Math.random() * 0.45),
      speed: 0.35 + Math.random() * 0.9,
      size: 0.5 + Math.random() * 1.4
    });
    function draw(now) {
      frame = requestAnimationFrame(draw);
      const dt = Math.min(0.05, (now - (last || now)) / 1e3);
      last = now;
      born ||= now;
      modeAt ||= now;
      const ratio = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (!w || !h) return;
      if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
        canvas.width = Math.round(w * ratio);
        canvas.height = Math.round(h * ratio);
      }
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const t = now / 1e3;
      const wanted = mode === "listening" ? target : 0.12;
      voice += (wanted - voice) * (wanted > voice ? 0.4 : 0.07);
      gather += ((mode === "thinking" ? 1 : 0) - gather) * Math.min(1, dt * 5);
      const cx = w / 2;
      const cy = h / 2;
      const R = Math.min(h * 0.2, w * 0.14) * (1 - gather * 0.22);
      const reach = Math.min(w / 2 - 6, R * 5.5);
      const enter = Math.min(1, (now - born) / 650);
      const ease = 1 - (1 - enter) ** 3;
      const done = mode === "done" ? Math.min(1, (now - modeAt) / 900) : 0;
      const warm = mode === "error" ? "255, 112, 96" : "242, 200, 121";
      const cool = mode === "error" ? "255, 170, 160" : "159, 216, 255";
      ctx.globalCompositeOperation = "lighter";
      const glow = ctx.createRadialGradient(cx, cy, R * 0.8, cx, cy, R * (2.4 + voice * 1.4));
      glow.addColorStop(0, `rgba(${warm}, ${0.45 * ease})`);
      glow.addColorStop(0.45, `rgba(${cool}, ${0.1 * ease})`);
      glow.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = glow;
      ctx.fillRect(0, 0, w, h);
      ctx.lineWidth = 1;
      ctx.lineCap = "round";
      for (let i = 0; i < RAYS; i += 1) {
        const a = i / RAYS * TAU + (calm ? 0 : t * 0.08);
        const n = 0.5 + 0.5 * Math.sin(a * 3 + t * 1.7) * Math.sin(a * 7 - t * 2.3) + 0.25 * Math.sin(a * 17 + t * 5);
        const streamer = 1 + Math.abs(Math.cos(a)) ** 6 * 1.6;
        const fit = 0.5 + 0.5 * Math.abs(Math.cos(a));
        const length = R * (0.12 + Math.max(0, n) * (0.25 + voice * 1.1)) * streamer * fit * ease * (1 - gather * 0.7);
        ctx.strokeStyle = `rgba(${i % 5 === 0 ? cool : warm}, ${0.18 + voice * 0.4})`;
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(a) * R, cy + Math.sin(a) * R);
        ctx.lineTo(cx + Math.cos(a) * (R + length), cy + Math.sin(a) * (R + length));
        ctx.stroke();
      }
      while (motes.length < 46) motes.push(spawn(reach));
      for (let i = 0; i < motes.length; i += 1) {
        const m = motes[i];
        if (!calm) {
          m.angle += dt * m.speed * (0.6 + R / Math.max(R, m.radius) * 2 + gather * 2.5);
          m.radius -= dt * (10 + voice * 90) * m.speed * (1 - gather);
          m.radius += (R * 1.75 - m.radius) * Math.min(1, dt * 4) * gather;
        }
        if (m.radius < R * 1.05) motes[i] = spawn(reach);
        const squash = 0.42 + gather * 0.58;
        const x = cx + Math.cos(m.angle) * m.radius;
        const y = cy + Math.sin(m.angle) * m.radius * squash;
        const tail = 0.1 + voice * 0.2 + gather * 0.25;
        ctx.strokeStyle = `rgba(${cool}, ${ease * (1 - m.radius / (reach * 1.1)) * 0.9 + gather * 0.3})`;
        ctx.lineWidth = m.size;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(cx + Math.cos(m.angle - tail) * m.radius, cy + Math.sin(m.angle - tail) * m.radius * squash);
        ctx.stroke();
      }
      ctx.globalCompositeOperation = "source-over";
      const mx = cx + (1 - ease) * R * 2.2;
      const disc = ctx.createRadialGradient(mx - R * 0.3, cy - R * 0.4, 1, mx, cy, R);
      disc.addColorStop(0, "#1a2036");
      disc.addColorStop(1, "#04050b");
      ctx.fillStyle = disc;
      ctx.beginPath();
      ctx.arc(mx, cy, R * 0.97, 0, TAU);
      ctx.fill();
      ctx.globalCompositeOperation = "lighter";
      ctx.strokeStyle = `rgba(255, 244, 220, ${0.85 * ease})`;
      ctx.lineWidth = 1.4 + voice * 2;
      ctx.beginPath();
      ctx.arc(cx, cy, R, 0, TAU);
      ctx.stroke();
      if (gather > 0.02) {
        const spin = t * 3.4;
        ctx.lineWidth = 2.4;
        for (let i = 0; i < 2; i += 1) {
          ctx.strokeStyle = `rgba(${i ? cool : warm}, ${gather})`;
          ctx.beginPath();
          ctx.arc(cx, cy, R * (1.28 + i * 0.22), spin * (i ? -1 : 1), spin * (i ? -1 : 1) + 1.9);
          ctx.stroke();
        }
      }
      if (mode === "done") {
        const open = 1 - (1 - done) ** 3;
        const px = cx + Math.cos(-0.7) * R;
        const py = cy + Math.sin(-0.7) * R;
        const flare = ctx.createRadialGradient(px, py, 0, px, py, R * 1.5);
        flare.addColorStop(0, `rgba(255,255,255,${1 - done})`);
        flare.addColorStop(1, "rgba(255,255,255,0)");
        ctx.fillStyle = flare;
        ctx.fillRect(0, 0, w, h);
        const line = ctx.createLinearGradient(cx - w / 2 * open, 0, cx + w / 2 * open, 0);
        line.addColorStop(0, "rgba(255,255,255,0)");
        line.addColorStop(0.5, `rgba(255,246,226,${1 - done * 0.6})`);
        line.addColorStop(1, "rgba(255,255,255,0)");
        ctx.fillStyle = line;
        ctx.fillRect(cx - w / 2 * open, cy - 1, w * open, 2);
      }
      ctx.globalCompositeOperation = "source-over";
    }
    return {
      start() {
        if (frame) return;
        last = 0;
        born = 0;
        frame = requestAnimationFrame(draw);
      },
      stop() {
        cancelAnimationFrame(frame);
        frame = 0;
      },
      level(value) {
        target = Math.max(0, Math.min(1, value));
      },
      mode(value) {
        if (value !== mode) modeAt = 0;
        mode = value;
      }
    };
  }
  return __toCommonJS(eclipse_exports);
})();
