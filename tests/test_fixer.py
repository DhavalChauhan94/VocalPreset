import json
import os

import numpy as np
import pyworld as pw

import fixer
import tune

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE = json.load(open(os.path.join(HERE, "..", "docs", "phantom-sample.json")))   # real report, clipped file
SR = fixer.SR


def ids(steps):
    return [s["id"] for s in steps]


def test_plan_from_real_report():
    steps = fixer.plan(SAMPLE)
    assert ids(steps)[0] == "clean" and ids(steps)[-2:] == ["space", "master"]
    assert "note" in ids(steps)                            # clipping flagged honestly
    assert "hum" not in ids(steps)                         # its "hum" has salience 0.005: a clipping side effect
    for s in steps:
        assert s["label"] and s["why"]                     # every step explains itself


def test_plan_without_report_is_full_chain():
    # engineer's order: corrective EQ + levelling -> gate -> compression -> additive EQ -> colour -> de-ess
    assert ids(fixer.plan(None)) == ["clean", "eq", "ride", "gate", "dynamics", "bright", "tone", "sibilance",
                                     "space", "master"]
    mel = ids(fixer.plan(None, style="melodic"))                        # signed off: its old order, no levelling
    assert "ride" not in mel and mel.index("bright") < mel.index("dynamics") < mel.index("gate")
    assert "target" not in next(s for s in fixer.plan(None, style="melodic") if s["id"] == "eq")["params"]
    rap = fixer.settings(style="rap")                                   # up front: just a little room + echo
    assert 0 < rap["reverb"] < 0.2 and 0 < rap["delay"] < 0.2


def test_chunked_world_matches_one_call():
    t = np.arange(int(SR * 25.3)) / SR                                  # 3 chunks, the last one short
    f = 220 * 2 ** (np.sin(2 * np.pi * 0.3 * t) / 2)                   # a slow glide over an octave
    x = (0.3 * np.sin(2 * np.pi * np.cumsum(f) / SR) * (np.sin(2 * np.pi * 0.5 * t) > -0.3)).astype(np.float64)
    f0, _ = pw.harvest(x, SR, f0_floor=60.0, f0_ceil=700.0, frame_period=tune.FRAME_MS)
    g0, gt, sp, ap = tune.analyse(x)
    assert len(g0) == len(f0) == len(gt) == len(sp) == len(ap)          # frames line up across chunk joins
    v = (f0 > 0) & (g0 > 0)
    assert np.mean((f0 > 0) == (g0 > 0)) > 0.99 and np.median(np.abs(1200 * np.log2(g0[v] / f0[v]))) < 1


def test_parallel_synthesis_cuts_only_in_long_gaps():
    n_fr = 4000                                                          # 20 s: phrases of 300 frames, 40-frame gaps
    f0 = np.where((np.arange(n_fr) % 340) < 300, 220.0, 0.0)
    f0[1000:1008] = 0                                                    # a short gap: must never be cut
    x = np.sin(2 * np.pi * 220 * np.arange(int(n_fr * 220.5)) / SR) * 0.3
    t = np.arange(n_fr) * tune.FRAME_MS / 1000
    sp, ap = pw.cheaptrick(x, f0, t, SR), pw.d4c(x, f0, t, SR)
    one = pw.synthesize(f0, sp, ap, SR, tune.FRAME_MS)[: len(x)]
    par = tune.synthesize(f0, sp, ap, len(x))
    assert len(par) == len(x)
    for s in range(0, n_fr - 340, 340):                                  # every phrase: same energy as one call
        a, b = int((s + 20) * 220.5), int((s + 280) * 220.5)
        e1, e2 = np.mean(one[a:b] ** 2), np.mean(par[a:b] ** 2)
        assert abs(10 * np.log10(e2 / e1)) < 0.5
    a, b = int(990 * 220.5), int(1018 * 220.5)                           # around the short gap: untouched
    assert np.allclose(one[a:b], par[a:b], atol=1e-6) or np.mean(par[a:b] ** 2) > 0.5 * np.mean(one[a:b] ** 2)


def test_autotune_mask_stays_aligned_on_long_takes():
    # a 220-sample frame (not 220.5) drifted the voiced mask 0.136 s late by 60 s: it re-synthesised the noise below
    t = np.arange(SR * 60) / SR
    x = np.where(t < 59.0, 0.3 * np.sin(2 * np.pi * 233 * t), 0.0)
    burst = (t >= 59.0) & (t < 59.4)
    x[burst] = 0.05 * np.random.default_rng(1).standard_normal(burst.sum())     # breath / consonant noise
    y = tune.autotune(x[None].astype(np.float32), "heavy", "A major")[0]
    keep = (t >= 59.06) & (t < 59.35)
    assert np.abs(y[keep] - x[keep]).max() < 1e-3


def test_ride_evens_words_but_never_lifts_gaps():
    t = np.arange(SR * 6) / SR
    tone = np.sin(2 * np.pi * 220 * t).astype(np.float32)
    amp = np.select([t < 2, t < 3, t < 5], [0.5, 0.0, 0.1], 0.0)        # loud phrase, gap, phrase 14 dB quieter, gap
    y = fixer.ride(tone * amp, range_db=6.0)
    rms = lambda a, b: 20 * np.log10(np.sqrt(np.mean(y[int(a * SR):int(b * SR)] ** 2)) + 1e-12)
    loud, quiet = rms(0.5, 1.5) - 20 * np.log10(0.5 / np.sqrt(2)), rms(3.5, 4.5) - 20 * np.log10(0.1 / np.sqrt(2))
    assert quiet - loud > 5.0                                                # the 14 dB gap shrinks by 5+ dB
    assert abs(loud) <= 6.01 and abs(quiet) <= 6.01                          # never more than range_db
    assert rms(2.3, 2.7) < -100 and rms(5.3, 5.9) < -100                     # silence stays silent


def test_autotune_step_and_levels():
    st = next(s for s in fixer.plan(None, "heavy", "A minor") if s["id"] == "autotune")
    assert st["params"] == {"level": "heavy", "key": "A minor"}
    assert "autotune" not in ids(fixer.plan(None, "off"))
    L = tune.LEVELS   # stronger = more correction, faster snap
    assert L["light"]["amount"] < L["heavy"]["amount"] and L["light"]["retune_ms"] > L["heavy"]["retune_ms"] == 0


def test_target_f0_snaps_with_hysteresis():
    pcs = tune.scale_pcs("A major")
    f0 = np.array([446.0] * 5 + [0.0] + [452.0] * 5)        # ~24 c then ~46 c sharp of A4
    out = tune.target_f0(f0, pcs, amount=1.0, retune_ms=0)
    assert np.allclose(out[f0 > 0], 440.0, atol=0.5) and out[5] == 0


def test_autotune_pulls_a_sharp_note_onto_pitch():
    t = np.arange(int(SR * 1.5)) / SR
    x = (0.3 * sum(np.sin(2 * np.pi * 446 * k * t) / k for k in range(1, 6))).astype(np.float32)
    y = tune.autotune(x[None], "heavy", "A major")[0]
    f0, _ = pw.harvest(y.astype(np.float64), SR, f0_floor=100, f0_ceil=800, frame_period=5)
    mid = f0[len(f0) // 4: -len(f0) // 4]
    assert abs(1200 * np.log2(np.median(mid[mid > 0]) / 440)) < 5    # within 5 cents of A4


def test_master_is_loud_and_true_peak_safe():
    rng = np.random.default_rng(0)
    x = (rng.normal(0, 0.1, (2, SR * 4)) * np.sin(np.linspace(0, 20, SR * 4)) ** 2).astype(np.float32)
    y = fixer.master(x)
    assert abs(fixer.engine.lufs(y) - fixer.TARGET_LUFS) < 0.5
    assert 20 * np.log10(fixer._tp_envelope(y).max()) <= fixer.CEILING_DBTP + 0.15


def test_match_tone_converges_on_target():
    rng = np.random.default_rng(1)
    x = rng.normal(0, 0.05, SR * 6).astype(np.float32)          # flat (white) start, far from target
    y = fixer.match_tone(x)
    assert np.abs(np.array(fixer.TARGET) - fixer.band_spectrum(y)).max() < 2.0


def test_score_bounds_and_fixed():
    assert 0 <= fixer.score(SAMPLE) < 60                          # clipped + hum + loud -> poor
    clean = {"problems": {"problems": []}, "loudness": {"integrated_lufs": -12.0, "true_peak_dbtp": -1.2}}
    assert fixer.score(clean) == 100
    assert fixer.score(None) is None
    real_hum = {"loudness": {"integrated_lufs": -20.0}, "problems": {"problems": [
        {"type": "hum", "severity": "significant", "details": {"primary_frequency_hz": 50.0, "primary_salience": 0.995}}]}}
    assert "hum" in ids(fixer.plan(real_hum)) and "hum" in fixer.fixed(real_hum, clean)
    assert "clipping" not in fixer.fixed(SAMPLE, clean)           # baked in: never "fixed"
    assert fixer.score(clean, before=SAMPLE) == 70                # ...and keeps its penalty


def test_safe_inter_sample_peaks_are_not_problems():
    rep = {"loudness": {"true_peak_dbtp": -2.0},
           "problems": {"problems": [{"type": "inter_sample_peak", "severity": "moderate"}]}}
    assert fixer.score(rep) is not None and fixer.visible(rep)["problems"]["problems"] == []
    rep["loudness"]["true_peak_dbtp"] = 0.3
    assert len(fixer.visible(rep)["problems"]["problems"]) == 1


def test_tuned_note_harmonics_are_not_resonances():
    # harmonics of A4 (440) and E5 (659.3), both in A major, plus one off-key ring
    res = [{"frequency_hz": f} for f in (440.0, 880.0, 1320.0, 659.3, 1318.5, 1000.0)]
    rep = {"loudness": {"true_peak_dbtp": -1.2},
           "problems": {"problems": [{"type": "resonant_peak", "severity": "significant", "details": {"resonances": res}}]}}
    assert fixer.visible(rep, tuned_key="A major")["problems"]["problems"] == []
    assert len(fixer.visible(rep)["problems"]["problems"]) == 1          # untuned: still reported


def test_settings_are_validated():
    s = fixer.settings({"mix": 7, "warmth": -9, "reverb_style": "<script>", "delay_style": "quarter", "evil": 1})
    assert s["mix"] == 1.0 and s["warmth"] == -1.0 and s["reverb_style"] == "plate" and s["delay_style"] == "quarter"
    assert "evil" not in s and fixer.settings() == fixer.DEFAULTS


def test_mix_zero_is_your_cleaned_voice():
    rng = np.random.default_rng(2)
    s0 = (rng.normal(0, 0.05, SR * 3) * np.sin(np.linspace(0, 9, SR * 3)) ** 2).astype(np.float32)
    s1 = s0 * 0.5 + 0.01
    duck = fixer.duck_curve(s1)
    st = fixer.mixdown(s0, s1, duck, fixer.settings({"mix": 0.0}))
    assert np.allclose(st[0], s0, atol=1e-6) and np.allclose(st[1], s0, atol=1e-6)   # no polish, reverb, echo, double
    half = fixer.mixdown(s0, s1, duck, fixer.settings({"mix": 0.5, "reverb": 0, "delay": 0, "width": 0}))
    assert np.allclose(half[0], 0.5 * s0 + 0.5 * s1, atol=1e-6)                       # Mix = plain dry/wet


def test_duck_curve_round_trips():
    t = np.arange(SR * 4) / SR
    v = (0.3 * np.sin(2 * np.pi * 1000 * t) * (t < 2)).astype(np.float32)
    c = fixer.duck_curve(v)
    assert len(c) == int(np.ceil(len(v) / (SR // fixer.FX["duck_rate"])))
    assert np.abs(fixer._duck_at(c, len(v)) - fixer._duck(v)).max() < 0.05     # what the browser plays ~ server


def test_effects_duck_under_the_voice():
    t = np.arange(SR * 4) / SR
    voice = (0.3 * np.sin(2 * np.pi * 1000 * t) * (t < 2)).astype(np.float32)   # 2 s of voice, then silence
    g = fixer._duck(voice)
    assert g[int(SR * 1.5)] < 0.5                    # reverb/echo turned down ~6+ dB while the voice plays
    assert g[int(SR * 3.0)] > 0.95                   # and fully back once it stops, so tails bloom


def test_styles_have_their_own_space():
    rap, mel, pop = (fixer.settings(style=s) for s in ("rap", "melodic", "pop"))
    assert rap["reverb"] < pop["reverb"] < mel["reverb"] and rap["width"] < pop["width"] < mel["width"]   # dry -> wet
    assert mel["mod"] > pop["mod"] > rap["mod"] and mel["delay_style"] == "quarter"
    assert fixer.settings({"feedback": 5}, "rap")["feedback"] == 0.7                  # never a runaway echo
    assert fixer.settings({"mix": 0.3}, "rap")["reverb"] == rap["reverb"]              # tweaks keep the style's defaults
    assert fixer.settings(style="nope") == fixer.DEFAULTS


def test_plan_speaks_the_style():
    for style, conf in fixer.STYLES.items():
        steps = {s["id"]: s for s in fixer.plan(None, style=style)}
        assert steps["dynamics"]["label"] == f"{conf['label']} dynamics" and steps["space"]["why"] == conf["why"]["space"]


def test_wobble_moves_the_double():
    t = np.arange(SR * 2) / SR
    y = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    still, moving = fixer.doubler(y, 1.0, 0.0), fixer.doubler(y, 1.0, 1.0)
    assert np.abs(still - moving).max() > 0.01
