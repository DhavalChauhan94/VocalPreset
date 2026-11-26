import { useEffect, useRef, useState } from "react";
import "../intro.css";

// Each beat's window on the camera's progress: [fade in from, fully in, fade out from, gone]
const BEATS = {
  hero: [-1, 0, 0.2, 0.32],
  hint: [-1, 0, 0.05, 0.1],
};
const fade = (p, [a, b, c, d]) => (p <= a || p >= d ? 0 : p < b ? (p - a) / (b - a) : p > c ? 1 - (p - c) / (d - c) : 1);
const clamp01 = (v) => Math.min(1, Math.max(0, v));

export default function Intro({ onPast, light = false, themeSwitch }) {
  const track = useRef(null), canvas = useRef(null), stage = useRef(null);
  const els = useRef({});
  const scene = useRef(null);
  const [glFailed, setGlFailed] = useState(false);
  const [listening, setListening] = useState(false);
  const [micError, setMicError] = useState("");
  const mic = useRef(null);

  // the words follow the camera (not raw scroll), so they land with their shot
  const apply = (p) => {
    for (const [k, range] of Object.entries(BEATS)) {
      const el = els.current[k];
      if (!el) continue;
      const o = fade(p, range);
      el.style.opacity = o;
      el.style.visibility = o > 0.01 ? "visible" : "hidden";
    }
  };
  const progress = () => {
    const r = track.current.getBoundingClientRect();
    return clamp01(-r.top / (r.height - window.innerHeight));
  };

  useEffect(() => {
    let alive = true;
    const small = matchMedia("(max-width: 48rem)").matches;
    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const ready = () => stage.current?.setAttribute("data-ready", "");
    import("../intro/scene.js").then(({ createIntroScene }) => {
      if (!alive) return;
      try {
        scene.current = createIntroScene(canvas.current, { small, reduce, onFrame: apply, onReady: ready });
        scene.current.setLight(document.documentElement.dataset.theme === "light");
        scene.current.setProgress(progress());
      } catch { setGlFailed(true); ready(); }
    });
    const io = new IntersectionObserver(([e]) => scene.current?.setPaused(!e.isIntersecting));
    io.observe(track.current);
    return () => { alive = false; io.disconnect(); scene.current?.dispose(); scene.current = null; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { scene.current?.setLight(light); }, [light]);
  const past = useRef(false);
  useEffect(() => {
    let queued = false;
    const tick = () => {
      queued = false;
      const p = progress();
      if (scene.current) scene.current.setProgress(p); else apply(p);
      if (!past.current && track.current.getBoundingClientRect().bottom < window.innerHeight * 0.6) { past.current = true; onPast?.(); }
    };
    const handler = () => { if (!queued) { queued = true; requestAnimationFrame(tick); } };
    const move = (e) => scene.current?.setPointer((e.clientX / innerWidth) * 2 - 1, -((e.clientY / innerHeight) * 2 - 1));
    tick();
    addEventListener("scroll", handler, { passive: true });
    addEventListener("resize", handler);
    addEventListener("pointermove", move, { passive: true });
    return () => { removeEventListener("scroll", handler); removeEventListener("resize", handler); removeEventListener("pointermove", move); };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // "Feed the fire": the visitor's voice makes the flames, embers and equaliser jump. Audio never leaves the browser.
  const stopMic = () => {
    if (!mic.current) return;
    cancelAnimationFrame(mic.current.raf);
    mic.current.stream.getTracks().forEach((t) => t.stop());
    mic.current.ctx.close();
    mic.current = null;
  };
  const toggleMic = async () => {
    if (mic.current) { stopMic(); setListening(false); scene.current?.setLevel(null); return; }
    setMicError("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false } });
      const ctx = new AudioContext();
      const an = ctx.createAnalyser(); an.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(an);
      const buf = new Float32Array(an.fftSize);
      mic.current = { stream, ctx, raf: 0 };
      const read = () => {
        an.getFloatTimeDomainData(buf);
        let sum = 0; for (const x of buf) sum += x * x;
        scene.current?.setLevel(Math.min(1, Math.sqrt(sum / buf.length) * 6));
        mic.current.raf = requestAnimationFrame(read);
      };
      read(); setListening(true);
    } catch {
      setMicError("Your browser blocked the mic. Allow it in the site settings to try this.");
    }
  };
  useEffect(() => stopMic, []);

  const set = (k) => (el) => { els.current[k] = el; };
  const toStudio = () => document.getElementById("studio")?.scrollIntoView({ behavior: "smooth" });

  return (
    <section className="in" ref={track} aria-labelledby="in-title">
      <div className="in-stage" ref={stage} data-failed={glFailed || undefined}>
        <canvas ref={canvas} className="in-canvas" aria-hidden="true" />

        <header className="in-top in-after" style={{ "--i": 0 }}>
          <a className="in-mark" href="/" aria-label="VocalPreset, home">VocalPreset</a>
          <div className="in-top__end">{themeSwitch}<button type="button" className="in-top__cta" onClick={toStudio}>Start mixing</button></div>
        </header>

        {/* the big headline burns in the scene; this is its text for screen readers and the no-WebGL fallback */}
        <h1 id="in-title" className={glFailed ? "in-fallback" : "in-sr"}>Got fire vocals?</h1>

        <div ref={set("hero")} className="in-hero">
          <p className="in-lead in-after" style={{ "--i": 1 }}>Turn a raw take into a release-ready track. No studio, no engineer, no waiting.</p>
          <div className="in-actions in-after" style={{ "--i": 2 }}>
            <button type="button" className="in-btn in-btn--primary" data-magnetic onClick={toStudio}>Mix my vocals</button>
            <button type="button" className="in-btn" aria-pressed={listening} onClick={toggleMic}>
              <span className="in-btn__dot" data-on={listening || undefined} aria-hidden="true" />
              {listening ? "Listening. Tap to stop" : "Feed the fire"}
            </button>
          </div>
          {micError && <p className="in-note" role="alert">{micError}</p>}
        </div>
        <p ref={set("hint")} className="in-hint in-after" style={{ "--i": 3 }}>Scroll</p>

      </div>
    </section>
  );
}
