import { useEffect, useRef, useState } from "react";
import "../sections.css";

// A sample take seen through a thermal camera: time left to right, pitch low to high, heat = energy.
// The raw take carries what the app checks for (noise, hum, harsh spots, clipping, sibilance);
// the fixed one is the same voice with those gone and the level evened out.
const W = 480, H = 180;
const PROBLEMS = [
  { x: 12, y: 6, raw: "Hum, low and constant", fixed: "Hum removed" },
  { x: 163, y: 90, raw: "Clipped peak", fixed: "Peak restored" },
  { x: 214, y: 120, raw: "Harsh spot", fixed: "Harshness tamed" },
  { x: 306, y: 154, raw: "Sibilance", fixed: "Esses softened" },
  { x: 404, y: 40, raw: "Room noise between lines", fixed: "Noise floor gone" },
];

function makeTake() {
  const raw = new Float32Array(W * H), fixed = new Float32Array(W * H);
  const phrases = [[18, 122, 0.72], [138, 252, 1], [268, 342, 0.5], [358, 466, 0.88]];
  const g = (d, w) => Math.exp(-(d * d) / (2 * w * w));
  const formant = (y) => 0.35 + 0.65 * g(y - 42, 16) + 0.5 * g(y - 98, 22) + 0.25 * g(y - 140, 14);
  for (let x = 0; x < W; x++) {
    const ph = phrases.find(([a, b]) => x >= a && x <= b);
    let env = 0;
    if (ph) { const [a, b, loud] = ph, k = (x - a) / (b - a); env = loud * Math.pow(Math.sin(Math.PI * k), 0.45) * (0.85 + 0.15 * Math.sin(x * 0.3)); }
    const envFixed = ph ? 0.78 + (env - 0.78) * 0.35 : 0;             // compression: the swings pulled in
    const f0 = 20 + 5 * Math.sin(x * 0.045) + 2.5 * Math.sin(x * 0.17);
    for (let y = 0; y < H; y++) {
      let voice = 0;
      for (let h = 1; h <= 9; h++) voice += g(y - f0 * h, 1.4 + h * 0.15) / Math.pow(h, 0.55);
      voice *= formant(y);
      const i = y * W + x;
      raw[i] = env * voice;
      fixed[i] = envFixed * voice;
      // what a raw phone take carries
      raw[i] += 0.1 + 0.07 * (1 - y / H) + (x % 7 === 0 ? 0.02 : 0);                   // noise floor
      raw[i] += 0.55 * g(y - 4, 0.9) + 0.35 * g(y - 8, 0.9);                             // hum
      if (x > 200 && x < 232) raw[i] += 0.65 * g(y - 120, 7) * g(x - 216, 9);           // harsh spot
      if (x > 158 && x < 168) raw[i] += 0.75 * g(x - 163, 2.2);                          // clipped peak: broadband
      for (const s of [306, 448]) raw[i] += 0.55 * g(x - s, 5) * (y > 128 ? 1 : 0) * (0.6 + 0.4 * Math.sin(y * 0.6));  // esses
      if (x > 200 && x < 232) fixed[i] += 0.12 * g(y - 120, 7) * g(x - 216, 9);
      for (const s of [306, 448]) fixed[i] += 0.12 * g(x - s, 5) * (y > 128 ? 1 : 0);
      fixed[i] += 0.015;
    }
  }
  return { raw, fixed };
}

// ironbow: the thermal camera palette, kept in the page's reds
const ICE = [[0, [6, 10, 26]], [0.2, [12, 34, 90]], [0.42, [22, 86, 200]], [0.62, [60, 150, 240]], [0.8, [150, 210, 255]], [1, [240, 250, 255]]];
const STOPS = [[0, [6, 3, 10]], [0.18, [40, 8, 44]], [0.38, [150, 16, 40]], [0.58, [232, 64, 18]], [0.78, [255, 166, 40]], [1, [255, 246, 214]]];
const makeLut = (STOPS) => {
  const t = new Uint8ClampedArray(256 * 3);
  for (let i = 0; i < 256; i++) {
    const v = i / 255; let k = 0;
    while (k < STOPS.length - 2 && v > STOPS[k + 1][0]) k++;
    const [a, ca] = STOPS[k], [b, cb] = STOPS[k + 1], f = (v - a) / (b - a);
    for (let c = 0; c < 3; c++) t[i * 3 + c] = ca[c] + (cb[c] - ca[c]) * f;
  }
  return t;
};
const LUTS = { dark: makeLut(STOPS), light: makeLut(ICE) };
const clamp01 = (v) => Math.min(1, Math.max(0, v));

export default function ThermalScan({ light = false }) {
  const lightRef = useRef(light);
  lightRef.current = light;
  const track = useRef(null), canvas = useRef(null), cross = useRef(null);
  const [state, setState] = useState({ scan: 0, cool: 0 });

  useEffect(() => {
    // built only when the section is about a screen away, in idle time: never during the hero's first frames
    let raw = null, fixed = null;
    const idle = window.requestIdleCallback || ((f) => setTimeout(f, 200));
    const warm = new IntersectionObserver(([e]) => {
      if (!e.isIntersecting) return;
      warm.disconnect();
      idle(() => { ({ raw, fixed } = makeTake()); });
    }, { rootMargin: "120% 0px" });
    warm.observe(track.current);
    const ctx = canvas.current.getContext("2d");
    const img = ctx.createImageData(W, H), px = img.data;
    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
    let lastShimmer = 0, drawnTheme = null;
    let raf = 0, visible = false, scan = 0, cool = 0, target = { scan: 0, cool: 0 }, last = "";
    const progress = () => {
      const r = track.current.getBoundingClientRect();
      const p = clamp01(-r.top / (r.height - innerHeight));
      target = { scan: clamp01(p / 0.62), cool: clamp01((p - 0.7) / 0.22) };
    };
    const draw = () => {
      raf = requestAnimationFrame(draw);
      if (!visible || !raw) return;
      scan += (target.scan - scan) * 0.12; cool += (target.cool - cool) * 0.12;
      // redraw only when something changed; the sensor shimmer refreshes at ~20 fps, enough to read as live
      const now = performance.now(), settled = Math.abs(target.scan - scan) < 0.0005 && Math.abs(target.cool - cool) < 0.0005;
      const theme = lightRef.current;
      if (settled && theme === drawnTheme && (reduce || cool >= 1 || now - lastShimmer < 50)) return;
      lastShimmer = now; drawnTheme = theme;
      const sx = scan * W, live = !reduce && cool < 1, LUT = theme ? LUTS.light : LUTS.dark;
      for (let y = 0; y < H; y++) {
        const row = (H - 1 - y) * W;                      // low frequencies at the bottom
        for (let x = 0; x < W; x++) {
          const i = y * W + x, o = (row + x) * 4;
          let v = raw[i] + (fixed[i] - raw[i]) * cool;
          if (live) v += (Math.random() - 0.5) * 0.05 * (1 - cool);
          if (x > sx) {                                     // not scanned yet: a dim grey picture
            const gv = Math.min(255, v * 70 + 10); px[o] = gv; px[o + 1] = gv * 0.92; px[o + 2] = gv * 0.92;
          } else {
            const k = Math.min(255, Math.max(0, v * 205)) | 0;
            px[o] = LUT[k * 3]; px[o + 1] = LUT[k * 3 + 1]; px[o + 2] = LUT[k * 3 + 2];
          }
          px[o + 3] = 255;
        }
      }
      ctx.putImageData(img, 0, 0);
      if (scan < 0.999) {                                   // the scan line
        const gr = ctx.createLinearGradient(sx - 14, 0, sx + 2, 0);
        gr.addColorStop(0, "rgba(255,90,40,0)"); gr.addColorStop(1, "rgba(255,230,210,.9)");
        ctx.fillStyle = gr; ctx.fillRect(sx - 14, 0, 16, H);
      }
      const key = `${Math.round(scan * 100)}|${Math.round(cool * 20)}`;
      if (key !== last) { last = key; setState({ scan, cool }); }
    };
    const onScroll = () => progress();
    const io = new IntersectionObserver(([e]) => { visible = e.isIntersecting; if (visible) progress(); });
    io.observe(track.current);
    addEventListener("scroll", onScroll, { passive: true });
    progress(); draw();
    return () => { cancelAnimationFrame(raf); io.disconnect(); warm.disconnect(); removeEventListener("scroll", onScroll); };
  }, []);

  const { scan, cool } = state;
  const status = cool > 0.5 ? "Fixed" : scan > 0.99 ? "Scan complete: 5 problems" : `Scanning ${Math.round(scan * 100)}%`;
  return (
    <section className="ts" ref={track} aria-labelledby="ts-title">
      <div className="ts-stage">
        <header className="ts-head" data-reveal>
          <h2 id="ts-title">We hear what you can’t.</h2>
          <p>Every take gets a full scan before we touch it. Then each problem gets fixed, and only the problems.</p>
        </header>
        <figure className="ts-frame" data-fixed={cool > 0.5 || undefined} onPointerMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = 1 - (e.clientY - r.top) / r.height;
          e.currentTarget.style.setProperty("--cx", `${x * 100}%`); e.currentTarget.style.setProperty("--cy", `${(1 - y) * 100}%`);
          cross.current.textContent = `0:${String(Math.floor(x * 12)).padStart(2, "0")}  ${y < 0.25 ? "lows" : y < 0.6 ? "mids" : "highs"}`;
        }}>
          <span className="ts-cross" aria-hidden="true"><b ref={cross} /></span>
          <canvas ref={canvas} width={W} height={H} aria-label="Thermal view of a sample vocal take" role="img" />
          {PROBLEMS.map((pr) => (
            <span key={pr.raw} className="ts-pin" data-on={scan * W > pr.x || undefined}
              style={{ left: `${(pr.x / W) * 100}%`, bottom: `${(pr.y / H) * 100}%`, "--flip": pr.x > W * 0.7 ? 1 : 0 }}>
              <i aria-hidden="true" />
              <b>{cool > 0.5 ? pr.fixed : pr.raw}</b>
            </span>
          ))}
          <span className="ts-corner ts-corner--tl">Sample take</span>
          <span className="ts-corner ts-corner--tr" aria-live="polite">{status}</span>
          <span className="ts-corner ts-corner--bl">Low</span>
          <span className="ts-corner ts-corner--br">0:12</span>
        </figure>
        <ul className="ts-list" aria-hidden="true">
          {PROBLEMS.map((pr) => <li key={pr.raw} data-on={scan * W > pr.x || undefined}>{cool > 0.5 ? pr.fixed : pr.raw}</li>)}
        </ul>
      </div>
    </section>
  );
}
