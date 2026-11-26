import { useEffect, useRef, useState } from "react";
import "../sections.css";

// The empty studio: purple-red at night (dark theme), daylight in the light theme; beams that follow the cursor; click flares them.
// Lag-free: its own small canvas, rendered only while on screen, at a modest resolution.
const frag = /* glsl */ `
  precision highp float;
  uniform sampler2D tStudio, tDay; uniform vec2 uRes, uMouse; uniform float uAsp, uDayAsp, uTime, uDolly, uKick, uLight;
  varying vec2 vUv;
  float h21(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
  float n2(vec2 p){ vec2 i = floor(p), f = fract(p); f = f*f*(3.-2.*f);
    return mix(mix(h21(i), h21(i+vec2(1,0)), f.x), mix(h21(i+vec2(0,1)), h21(i+vec2(1,1)), f.x), f.y); }
  float fbm(vec2 p){ float s = 0., a = .5; for (int i = 0; i < 4; i++){ s += a * n2(p); p = p * 2.02 + 17.; a *= .5; } return s; }
  void main(){
    vec2 uv = vUv; float aspect = uRes.x / uRes.y, t = uTime;
    vec2 sc = aspect > uAsp ? vec2(1., uAsp / aspect) : vec2(aspect / uAsp, 1.);
    float z = 1.06 + uDolly * .2;
    vec2 suv = (uv - .5) * sc / z + .5 + vec2((uDolly - .5) * .05, uDolly * .01) + (uMouse - .5) * .012;
    vec3 st = texture2D(tStudio, suv).rgb;
    float l = dot(st, vec3(.3, .55, .15));
    // the room graded dark with red neon; some of its own purple left in
    vec3 neon = vec3(1., .2, .14) * smoothstep(.25, .75, st.b - st.r * .6 + l * .3);
    vec3 col = mix(vec3(l) * vec3(.85, .55, .5), st * vec3(1., .72, .66), .35) * .9 + neon * .55;
    vec2 sp = uv * vec2(aspect, 1.);
    // light beams sweeping down from the ceiling, leaning toward the cursor; a click flares them
    float beams = 0.;
    for (int k = 0; k < 3; k++) {
      vec2 d = sp - vec2(aspect * (.25 + float(k) * .25), 1.05);
      vec2 m = uMouse * vec2(aspect, 1.) - vec2(aspect * (.25 + float(k) * .25), 1.05);
      float ang = atan(d.x, -d.y) - atan(m.x, -m.y) * .75 + sin(t * (.25 + float(k) * .07) + float(k) * 2.) * .2;
      beams += pow(max(0., cos(ang * 7.)), 18.) * exp(-length(d) * 1.1);
    }
    col += vec3(1., .28, .18) * beams * .55 * (1. + uKick * 1.4) * (.75 + .25 * fbm(sp * 3. + t * .1));
    col += vec3(.5, .06, .05) * uKick * .18;
    // light theme: a real daylight studio, lightly cooled; the beams become soft sunbeams
    vec2 sd = aspect > uDayAsp ? vec2(1., uDayAsp / aspect) : vec2(aspect / uDayAsp, 1.);
    vec3 dc = texture2D(tDay, (uv - .5) * sd / z + .5 + vec2((uDolly - .5) * .05, uDolly * .01) + (uMouse - .5) * .012).rgb;
    vec3 day = mix(dc, vec3(dot(dc, vec3(.3, .55, .15))), .12) * vec3(1.01, 1.02, 1.06) + .03;
    day += vec3(.85, .92, 1.) * beams * .22 * (1. + uKick);
    col = mix(col, day, uLight);
    vec2 v = uv - .5; col *= 1. - dot(v, v) * mix(1.1, .2, uLight);
    col += (h21(uv * uRes + fract(t) * 91.) - .5) * .04;
    gl_FragColor = vec4(clamp(col, 0., 1.), 1.);
  }`;

export default function StudioSection({ light = false }) {
  const lightRef = useRef(light);
  lightRef.current = light;
  const root = useRef(null), canvas = useRef(null);
  const [glFailed, setGlFailed] = useState(false);

  useEffect(() => {
    let alive = true, cleanup = () => {};
    import("three").then((THREE) => {
      if (!alive) return;
      let renderer;
      try { renderer = new THREE.WebGLRenderer({ canvas: canvas.current, antialias: false, powerPreference: "high-performance" }); }
      catch { setGlFailed(true); return; }
      const small = matchMedia("(max-width: 48rem)").matches, reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
      renderer.setPixelRatio(small ? 0.75 : 1);
      const scene = new THREE.Scene(), cam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
      const blank = new THREE.DataTexture(new Uint8Array([10, 4, 6, 255]), 1, 1); blank.needsUpdate = true;
      const u = { tStudio: { value: blank }, tDay: { value: blank }, uDayAsp: { value: 1.25 }, uRes: { value: new THREE.Vector2(1, 1) }, uMouse: { value: new THREE.Vector2(.5, .5) },
        uAsp: { value: 4 / 3 }, uTime: { value: 0 }, uDolly: { value: 0 }, uKick: { value: 0 }, uLight: { value: lightRef.current ? 1 : 0 } };   // start in the current theme, fade only on a switch
      const loader = new THREE.TextureLoader();
      loader.load("/intro/studio.jpg", (tx) => { tx.colorSpace = THREE.SRGBColorSpace; u.tStudio.value = tx; u.uAsp.value = tx.image.width / tx.image.height; });
      loader.load("/intro/studio-day.jpg", (tx) => { tx.colorSpace = THREE.SRGBColorSpace; u.tDay.value = tx; u.uDayAsp.value = tx.image.width / tx.image.height; });
      scene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({ uniforms: u, fragmentShader: frag,
        vertexShader: "varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }" })));
      const resize = () => { const c = canvas.current, w = c.clientWidth, h = c.clientHeight; if (w && h) { renderer.setSize(w, h, false); u.uRes.value.set(w, h); } };
      resize(); addEventListener("resize", resize);
      let raf = 0, visible = false, mouse = [.5, .5]; const t0 = performance.now();
      const move = (e) => { mouse = [e.clientX / innerWidth, 1 - e.clientY / innerHeight]; };
      addEventListener("pointermove", move, { passive: true });
      const kick = () => { u.uKick.value = 1; };                         // click: a bass hit through the lights
      root.current.addEventListener("pointerdown", kick);
      const frame = () => {
        raf = requestAnimationFrame(frame);
        if (!visible) return;
        const r = root.current.getBoundingClientRect();
        const p = Math.min(1, Math.max(0, (innerHeight - r.top) / (innerHeight + r.height)));
        u.uDolly.value += (p - u.uDolly.value) * 0.08;                    // the camera pushes in as you scroll through
        u.uMouse.value.x += (mouse[0] - u.uMouse.value.x) * 0.05; u.uMouse.value.y += (mouse[1] - u.uMouse.value.y) * 0.05;
        u.uTime.value = reduce ? 4 : (performance.now() - t0) / 1000;
        u.uKick.value *= 0.9;
        u.uLight.value += ((lightRef.current ? 1 : 0) - u.uLight.value) * 0.1;   // the theme switch fades, not cuts
        renderer.render(scene, cam);
      };
      const io = new IntersectionObserver(([e]) => { visible = e.isIntersecting; });
      io.observe(root.current); frame();
      cleanup = () => { cancelAnimationFrame(raf); io.disconnect(); removeEventListener("resize", resize); removeEventListener("pointermove", move); root.current?.removeEventListener("pointerdown", kick); renderer.dispose(); };
    });
    return () => { alive = false; cleanup(); };
  }, []);

  const toStudio = () => document.getElementById("studio")?.scrollIntoView({ behavior: "smooth" });

  return (
    <section className="ss" id="begin" ref={root} aria-labelledby="ss-title">
      <canvas ref={canvas} className="ss-canvas" aria-hidden="true" data-failed={glFailed || undefined} />
      <div className="ss-copy" data-reveal>
        <h2 id="ss-title">Begin your mix now.</h2>
        <p>Your first <strong>5 takes are free</strong>. Drop a vocal, pick your sound, hear it finished.</p>
        <p className="ss-hint">Click anywhere in the room to flare the lights.</p>
        <button type="button" className="ss-btn" data-magnetic onClick={toStudio}>Start mixing</button>
      </div>
      <p className="ss-credit">Photographs: <a href="https://commons.wikimedia.org/wiki/File:AKG_C214_condenser_microphone_with_H85_shock_mount.jpg">AKG C214</a> (CC BY-SA 3.0), <a href="https://commons.wikimedia.org/wiki/File:Iconica_Vegas_Recording_Studio,_Control_Room.jpg">Iconica Vegas control room</a> (CC BY-SA 4.0), <a href="https://commons.wikimedia.org/wiki/File:Small_cozy_music_studio_at_home.jpg">home studio by Jan Kalinowski</a> (CC BY-SA 4.0), <a href="https://commons.wikimedia.org/wiki/File:Shure_SM7.jpg">SM7 by The Midnite Wolf</a> (CC0), <a href="https://commons.wikimedia.org/wiki/File:Night_Rain_mode.jpg">night rain by Nadinviki</a> (CC BY-SA 4.0), <a href="https://commons.wikimedia.org/wiki/File:Neumann_U87_Condenser_Microphone_-_Studio_A,_In_Your_Ear_Studios.jpg">U87 by Will Fisher</a> (CC BY-SA 2.0), all via Wikimedia Commons.</p>
    </section>
  );
}
