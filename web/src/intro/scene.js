// The intro: a real mic photo set on fire in real time, a headline burning behind it, then the mic gets
// snatched and the screen burns through into an empty studio full of moving light.
// One full-screen shader; the only inputs are two photos (mic cut-out, studio) and the headline drawn to a canvas.
import * as THREE from "three";

const clamp01 = (v) => Math.min(1, Math.max(0, v));
const smooth = (a, b, v) => { const t = clamp01((v - a) / (b - a)); return t * t * (3 - 2 * t); };

// scroll progress -> what the shader shows
export function shotAt(p) {
  return {
    zoom: 1 + smooth(0, 0.3, p) * 0.12 + smooth(0.3, 0.6, p) * 2.4,      // settle, then push into the head
    fire: 1 + smooth(0.35, 0.6, p) * 0.7,
    textFade: 1 - smooth(0.38, 0.55, p),
    flash: smooth(0.575, 0.61, p) * (1 - smooth(0.61, 0.69, p)),
    yank: smooth(0.6, 0.675, p),                                           // someone grabs it
    burn: smooth(0.7, 1, p),                                               // the frame burns away as the scan section arrives
  };
}

async function headline() {
  try { await document.fonts.load('400 200px "Tanker"'); } catch { /* fallback face */ }
  const c = document.createElement("canvas"); c.width = 4096; c.height = 2048;
  const g = c.getContext("2d");
  g.fillStyle = "#fff"; g.textBaseline = "alphabetic";
  g.font = '400 980px "Tanker", Impact, sans-serif';
  // GOT and FIRE stand either side of the mic's head, so nothing hides behind it
  const gapAt = 2000, gap = 260;
  g.textAlign = "right"; g.fillText("GOT", gapAt - gap, 1000);
  g.textAlign = "left"; g.fillText("FIRE", gapAt + gap, 1000);
  g.textAlign = "center"; g.fillText("VOCALS?", 2048, 1930, 4000);
  const t = new THREE.CanvasTexture(c); t.anisotropy = 8;
  return t;
}

const frag = /* glsl */ `
  precision highp float;
  uniform sampler2D tMic, tText;
  uniform vec2 uRes, uMouse; uniform float uMicAsp, uTime, uLevel, uIntro;
  uniform float uZoom, uFire, uTextFade, uFlash, uYank, uBurn, uLight;
  varying vec2 vUv;

  float h21(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
  float n2(vec2 p){ vec2 i = floor(p), f = fract(p); f = f*f*(3.-2.*f);
    return mix(mix(h21(i), h21(i+vec2(1,0)), f.x), mix(h21(i+vec2(0,1)), h21(i+vec2(1,1)), f.x), f.y); }
  float fbm(vec2 p){ float s = 0., a = .5; for (int i = 0; i < 6; i++){ s += a * n2(p); p = p * 2.02 + 17.; a *= .5; } return s; }

  // blackbody-ish ramp: ember red -> orange -> yellow -> white
  // blue fire for the light theme: deep blue edges, cyan body, a near-white core
  vec3 blueCol(float x){ return mix(vec3(.08, .3, .95), vec3(.35, .75, 1.), smoothstep(.25, .7, x)) * (.9 + smoothstep(.75, 1., x) * .15); }
  vec3 fireCol(float x){
    return vec3(1.5, .32, .06) * smoothstep(.0, .35, x) + vec3(.5, .55, .18) * smoothstep(.35, .75, x) + vec3(.4, .45, .55) * smoothstep(.78, 1., x);
  }

  vec2 micC; vec2 micS;
  vec4 mic(vec2 muv){ if (muv.x < 0. || muv.x > 1. || muv.y < 0. || muv.y > 1.) return vec4(0.); return texture2D(tMic, muv); }
  vec2 micUv(vec2 p){ return (p - micC) / micS + .5; }

  void main(){
    float aspect = uRes.x / uRes.y, t = uTime;
    vec2 uv = vUv, p = uv * vec2(aspect, 1.);
    // the mic: tall in the frame, a touch right of centre on wide screens
    float H = aspect < .9 ? .62 : .9;
    micS = vec2(H * uMicAsp, H);
    micC = vec2(aspect * (aspect < .9 ? .5 : .56), aspect < .9 ? .34 : .46);
    vec2 head = micC + (vec2(.3, .84) - .5) * micS;           // the capsule: where the camera pushes in
    micC.y += uYank * 1.6;                                    // snatched upward
    head.y += uYank * 1.6;
    vec2 cam = head + (p - head) / uZoom;                     // camera push
    vec3 col = vec3(0.);
    if (uBurn < .999) {                                       // the fire half: skipped once burned through

    // heat haze: everything behind the fire wobbles
    vec2 haze = (vec2(fbm(cam * 7. - vec2(0., t * 2.6)), fbm(cam * 7. + 3.1 - vec2(0., t * 2.6))) - .5) * .022 * uFire;
    float nearFire = 0.;
    for (int k = 0; k < 5; k++) nearFire = max(nearFire, mic(micUv(cam - vec2(0., float(k) * .06))).a * (1. - float(k) * .17));

    // ---------- background: dark, smoky, lit by the fire ----------
    col = mix(vec3(.018, .008, .008), vec3(.95, .97, 1.), uLight);
    float glow = exp(-length((cam - head) * vec2(.9, 1.1)) * 2.2);
    col += mix(vec3(.55, .12, .03), vec3(-.22, -.1, .0), uLight) * glow * (.6 + .06 * sin(t * 9.) + uLevel) * uFire;   // light: a cool shade round the fire
    float smoke = fbm(cam * 2.3 + vec2(t * .04, -t * .12) + fbm(cam * 3. - t * .05));
    col += mix(vec3(.16, .05, .03), vec3(-.07, -.04, -.01), uLight) * pow(smoke, 2.) * (.6 + glow);

    // ---------- the headline behind the mic, burning in ----------
    vec2 tz = head + (p - head) / (1. + (uZoom - 1.) * .45);  // it sits further back: moves less
    vec2 tuv = (tz + haze * .25 - vec2(aspect * .5, .6)) / vec2(min(aspect * .84, 1.5), min(aspect * .42, .75)) + .5;
    if (aspect < .9) tuv = (tz + haze * .25 - vec2(aspect * .5, .82)) / vec2(aspect * .92, aspect * .46) + .5;
    float ink = (tuv.x > 0. && tuv.x < 1. && tuv.y > 0. && tuv.y < 1.) ? texture2D(tText, tuv).a : 0.;
    float burnIn = fbm(tuv * vec2(9., 4.)) * .55 + (1. - tuv.y) * .45;
    float rev = uIntro * 1.25;
    float shown = 1. - smoothstep(rev - .06, rev - .01, burnIn);
    float edge = smoothstep(.0, .05, rev - burnIn) * (1. - smoothstep(.05, .14, rev - burnIn));
    float flick = .85 + .15 * n2(vec2(t * 7., tuv.x * 3.));
    vec3 hot = mix(mix(vec3(1.25, 1.12, .95), vec3(1.4, .55, .12), smoothstep(.3, 1., 1. - tuv.y) * .75) * flick,
                   mix(vec3(.05, .08, .14), vec3(.12, .42, .9), smoothstep(.3, 1., 1. - tuv.y) * .8), uLight);
    col = mix(col, hot, ink * shown * uTextFade);
    col += mix(vec3(1., .42, .08) * 2.2, vec3(-.6, -.2, .4), uLight) * ink * edge * uTextFade;

    // ---------- the mic, lit by its own fire ----------
    vec2 muv = micUv(cam);
    vec4 m = vec4(0.);
    if (uYank > .001) { for (int k = 0; k < 10; k++) m += mic(muv - vec2(0., float(k) * .035 * uYank)); m /= 10.; }
    else m = mic(muv);
    float flicker = .78 + .22 * n2(vec2(t * 11., 0.)) + uLevel * .5;
    float rim = clamp(m.a - mic(muv + vec2(.012, -.01)).a, 0., 1.) + clamp(m.a - mic(muv + vec2(-.012, -.01)).a, 0., 1.);
    vec3 lit = m.rgb * (mix(.22, .55, uLight) + mix(vec3(1.25, .55, .22), vec3(.45, .7, 1.1), uLight) * flicker * (.45 + .55 * smoothstep(.2, .9, muv.y)));
    lit += mix(vec3(1., .5, .15), vec3(.25, .6, 1.), uLight) * rim * 1.4 * flicker;
    col = mix(col, lit, m.a);

    // ---------- the fire ----------
    // it rises off the mic's upper edges: where there is metal and, just above, air.
    // each sample point is pushed sideways by rising turbulence, so tongues lick and split instead of stacking
    float src = 0.;
    float jit = h21(uv * uRes) * .012;                                            // dither the steps: no banding
    vec2 sway = vec2((fbm(vec2(cam.x * 4., cam.y * 2.6 - t * 2.)) - .5), 0.);
    for (int k = 0; k < 22; k++) {
      float off = float(k) * .012 + jit;
      vec2 sp = cam - vec2(0., off) + sway * off * 2.6 + vec2((uMouse.x - .5) * off * 1.6, 0.);   // the fire leans toward the cursor
      float here = mic(micUv(sp)).a, above = mic(micUv(sp + vec2(0., .045))).a;
      src += here * (1. - above) * exp(-off * 8.) * .32;
    }
    src = clamp(src * (.55 + .8 * smoothstep(.3, .9, muv.y)), 0., 1.2);         // the head burns hardest
    vec2 q = vec2(cam.x * 7., cam.y * 3.2 - t * 3.1);
    float tongues = fbm(q + vec2(fbm(q * .7 + t * .4) * 1.6, 0.));
    float flame = smoothstep(.15, .95, src * (.45 + tongues * 1.15)) * uFire * (1. + uLevel * .7);
    flame *= 1. - uYank * .5;
    flame *= 1. - m.a * .55;                                                    // the mic shows through its own fire
    col += fireCol(flame * .95) * (1. + .25 * uLevel) * (1. - uLight);
    col = mix(col, blueCol(flame), smoothstep(.05, .45, flame) * uLight);
    col += mix(vec3(.9, .25, .05), vec3(-.1, -.03, .05), uLight) * src * .18 * uFire;   // heat bloom around the edges

    }

    // ---------- the burn-through: the frame burns away to smoky dark ----------
    if (uBurn > 0.) {
      vec3 sc2 = mix(vec3(.02, .008, .008) + vec3(.12, .035, .025) * pow(fbm(p * 2. + vec2(t * .04, -t * .08)), 2.2), vec3(.95, .97, 1.), uLight);
      float bmask = fbm(uv * 2.6 + 4.) * .55 + (1. - uv.y) * .45;
      float front = uBurn * 1.35;
      float gone = uBurn >= .999 ? 1. : smoothstep(front - .015, front - .045, bmask);
      float charLine = smoothstep(front - .08, front - .015, bmask) * (1. - smoothstep(front - .015, front + .02, bmask));
      col = mix(col, sc2, gone);
      col = mix(col, vec3(.02, .005, .0), charLine * .7 * (1. - smoothstep(.9, 1., uBurn)));
      col += mix(vec3(1.4, .45, .08), vec3(-.5, .1, .9), uLight) * smoothstep(.02, .0, abs(bmask - front + .02)) * (1. - smoothstep(.9, 1., uBurn)) * 1.4;
    }

    // ---------- finish: flash of the grab, the opening fade, vignette, grain ----------
    col += vec3(1., .7, .45) * uFlash * 1.6;
    col *= smoothstep(0., .25, uIntro);
    vec2 v = uv - .5; col *= 1. - dot(v, v) * mix(1.1, .25, uLight);
    col = col / (1. + col * .18);                                       // soft highlight roll-off
    col += (h21(uv * uRes + fract(t) * 91.) - .5) * .05;
    gl_FragColor = vec4(clamp(col, 0., 1.), 1.);
  }`;

export function createIntroScene(canvas, { small = false, reduce = false, onFrame, onReady } = {}) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: false, powerPreference: "high-performance" });
  // fire is soft: it renders at a fraction of the screen's pixels and the browser scales it up
  const full = small ? 0.85 : Math.min(window.devicePixelRatio, 1.5);
  let scale = full * 0.72;   // starts light while the page settles, climbs to full once frames run smooth
  renderer.setPixelRatio(scale);
  const scene = new THREE.Scene(), camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const blank = new THREE.DataTexture(new Uint8Array([0, 0, 0, 0]), 1, 1); blank.needsUpdate = true;
  const u = {
    tMic: { value: blank }, tText: { value: blank },
    uRes: { value: new THREE.Vector2(1, 1) }, uMouse: { value: new THREE.Vector2(0.5, 0.5) },
    uMicAsp: { value: 0.664 }, uTime: { value: 0 }, uLevel: { value: 0 }, uIntro: { value: reduce ? 1 : 0 },
    uZoom: { value: 1 }, uFire: { value: 1 }, uTextFade: { value: 1 }, uFlash: { value: 0 }, uYank: { value: 0 },
    uBurn: { value: 0 }, uLight: { value: 0 },
  };
  const loader = new THREE.TextureLoader();
  let loaded = 0, introStart = 0;
  const ready = () => { if (++loaded === 2) { introStart = performance.now(); onReady?.(); } };
  loader.load("/intro/mic.webp", (tx) => { tx.colorSpace = THREE.SRGBColorSpace; u.tMic.value = tx; u.uMicAsp.value = tx.image.width / tx.image.height; ready(); });
  headline().then((tx) => { u.tText.value = tx; ready(); });
  scene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({
    uniforms: u, fragmentShader: frag,
    vertexShader: "varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }",
  })));

  const resize = () => {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false); u.uRes.value.set(w, h);
  };
  resize();
  window.addEventListener("resize", resize);

  let target = 0, p = 0, level = 0, levelIn = null, mouse = [0.5, 0.5], paused = false, raf = 0;
  const t0 = performance.now(); let tPrev = t0;
  let slow = 0, fast = 0, frames = 0;
  const frame = () => {
    raf = requestAnimationFrame(frame);
    if (paused) return;
    const now = performance.now(), dt = Math.min(0.05, (now - tPrev) / 1000); tPrev = now;
    p += (target - p) * (reduce ? 1 : 1 - Math.pow(0.004, dt));
    if (Math.abs(target - p) < 1e-4) p = target;
    const s = shotAt(p);
    u.uZoom.value = s.zoom; u.uFire.value = s.fire; u.uTextFade.value = s.textFade; u.uFlash.value = reduce ? 0 : s.flash;
    u.uYank.value = s.yank; u.uBurn.value = s.burn;
    u.uMouse.value.x += (mouse[0] - u.uMouse.value.x) * 0.06; u.uMouse.value.y += (mouse[1] - u.uMouse.value.y) * 0.06;
    level += ((levelIn ?? 0) - level) * 0.2; u.uLevel.value = level;
    u.uTime.value = reduce ? 4 : (now - t0) / 1000;
    if (!reduce) u.uIntro.value = introStart ? Math.min(1, (now - introStart) / 2200) : 0;
    // adaptive quality: if frames run long, drop the internal resolution (down to a floor)
    // adaptive quality: step down on sustained slow frames, climb back once frames run smooth again
    if (++frames > 30 && dt > 0.022) { if (++slow > 15 && scale > 0.55) { scale *= 0.85; renderer.setPixelRatio(scale); resize(); slow = 0; } }
    else if (scale < full && ++fast > 45) { scale = Math.min(full, scale / 0.85); renderer.setPixelRatio(scale); resize(); fast = 0; }
    else slow = Math.max(0, slow - 1);
    renderer.render(scene, camera);
    onFrame?.(p);
  };
  frame();

  return {
    setProgress: (v) => { target = clamp01(v); },
    setPointer: (x, y) => { mouse = [(x + 1) / 2, (y + 1) / 2]; },
    setLevel: (v) => { levelIn = v == null ? null : clamp01(v); },
    setLight: (on) => { u.uLight.value = on ? 1 : 0; },
    setPaused: (b) => {
      const back = paused && !b;   // returning from off screen (not the first load): straight back to full quality
      paused = b;
      if (back) { tPrev = performance.now(); frames = slow = fast = 0; if (scale !== full) { scale = full; renderer.setPixelRatio(scale); resize(); } }
    },
    dispose: () => { cancelAnimationFrame(raf); window.removeEventListener("resize", resize); renderer.dispose(); },
  };
}
