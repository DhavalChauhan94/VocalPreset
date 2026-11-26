import { VOCAL_STYLES } from "./StylePicker.jsx";
import "../sections.css";

// The three sounds as three records. Each sleeve carries a real photograph; hover and the record slides out and spins.
// Clicking one picks that sound in the tool (App listens for "vp:pick-style") and takes you there.
const SLEEVES = {
  rap: { cover: "/intro/cover-rap.jpg", cat: "VP 01", label: "#c8281c" },
  melodic: { cover: "/intro/cover-melodic.jpg", cat: "VP 02", label: "#e8a23a" },
  pop: { cover: "/intro/cover-pop.jpg", cat: "VP 03", label: "#f1e4cf" },
};

export default function RecordSleeves() {
  const pick = (id) => {
    window.dispatchEvent(new CustomEvent("vp:pick-style", { detail: id }));
    document.getElementById("studio")?.scrollIntoView({ behavior: "smooth" });
  };
  // the sleeve leans toward the cursor
  const tilt = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--rx", `${((e.clientX - r.left) / r.width - 0.5) * 14}deg`);
    e.currentTarget.style.setProperty("--ry", `${-((e.clientY - r.top) / r.height - 0.5) * 10}deg`);
  };
  const reset = (e) => { e.currentTarget.style.setProperty("--rx", "0deg"); e.currentTarget.style.setProperty("--ry", "0deg"); };

  return (
    <section className="rs" id="sounds" aria-labelledby="rs-title">
      <header className="rs-head" data-reveal>
        <h2 id="rs-title">Pick your sound.</h2>
        <p>Three finished sounds, pressed and ready. Click one to start a mix with it, and switch any time.</p>
      </header>
      <ul className="rs-shelf">
        {VOCAL_STYLES.map((s, i) => {
          const v = SLEEVES[s.id];
          return (
            <li key={s.id} className="rs-item" data-reveal style={{ "--d": `${i * 0.12}s` }}>
              <button type="button" className="rs-record" onClick={() => pick(s.id)} onPointerMove={tilt} onPointerLeave={reset}
                aria-label={`${s.label}: ${s.tag}. Start a mix with this sound`}>
                <span className="rs-disc" aria-hidden="true">
                  <span className="rs-spin"><span className="rs-label" style={{ "--lc": v.label }}><b>{s.label}</b><i>{v.cat}</i></span></span>
                </span>
                <span className="rs-sleeve" style={{ backgroundImage: `url(${v.cover})` }} aria-hidden="true">
                  <span className="rs-cat">VocalPreset {v.cat}</span>
                  <span className="rs-title">{s.label}</span>
                </span>
              </button>
              <p className="rs-tag">{s.tag}</p>
              <p className="rs-tip">{s.tip}</p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
