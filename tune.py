"""Auto-tune for the fix flow: WORLD vocoder pitch correction, band-split with the original take.

Why WORLD and not the alternatives (measured on a real 83 s take, see HANDOVER/ARCHITECTURE):
- engine.autotune (Rubber Band per note chunk) barely tuned (median 19 cents off) and warbled.
- Praat PSOLA tuned well but added ~350 audible clicks.
- WORLD tunes to ~1 cent. It is used only below 5 kHz and only on voiced audio; consonants and the
  original air above 5 kHz stay untouched, which brings new clicks down to the raw take's level.
"""
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pyworld as pw
from scipy.ndimage import binary_dilation, uniform_filter1d
from scipy.signal import butter, sosfiltfilt

import engine
import keys

SR = engine.SR
FRAME_MS = 5.0
SPLIT_HZ = 5000.0
# amount: how far toward the note (1 = all the way). retune_ms: glide time (0 = instant, robotic).
LEVELS = {"light": {"amount": 0.8, "retune_ms": 120.0},
          "medium": {"amount": 1.0, "retune_ms": 35.0},
          "heavy": {"amount": 1.0, "retune_ms": 0.0}}


def scale_pcs(key):
    root, mode = key.split()
    return {(engine.PC[root] + i) % 12 for i in (engine.MAJOR if mode == "major" else engine.MINOR)}


def target_f0(f0, pcs, amount, retune_ms):
    """Snap each voiced frame toward the nearest scale note. Hysteresis keeps a note until the
    singer is clearly nearer another one (no flip-flopping between two notes). The correction,
    not the pitch, is smoothed, so vibrato survives on slower settings."""
    out, prev, c = f0.copy(), None, None
    k = 1 - np.exp(-FRAME_MS / retune_ms) if retune_ms > 0 else 1.0
    for i, f in enumerate(f0):
        if f <= 0:                                   # unvoiced: reset, so the next phrase starts clean
            prev = c = None
            continue
        m = 69 + 12 * np.log2(f / 440)
        if prev is None or abs(m - prev) >= 0.75:
            prev = min((n for n in range(int(m) - 2, int(m) + 3) if n % 12 in pcs), key=lambda n: abs(n - m))
        want = (prev - m) * amount
        c = want if c is None else c + (want - c) * k
        out[i] = 440 * 2 ** ((m + c - 69) / 12)
    return out


CHUNK_PAD = 441 * 100     # 1 s of context each side (a multiple of 441 = 2 frames, so chunk frames line up)


def _world_chunk(mono, a, b):
    """harvest + cheaptrick + d4c on samples [a, b) with context, trimmed back to that span's frames."""
    lo = max(0, a - CHUNK_PAD)
    seg = mono[lo:min(len(mono), b + CHUNK_PAD)]
    f0, t = pw.harvest(seg, SR, f0_floor=60.0, f0_ceil=700.0, frame_period=FRAME_MS)
    sp, ap = pw.cheaptrick(seg, f0, t, SR), pw.d4c(seg, f0, t, SR)
    i, j = (a - lo) * 2 // 441, (b - lo) * 2 // 441 if b < len(mono) else len(f0)
    return f0[i:j], sp[i:j], ap[i:j]


def analyse(mono):
    """WORLD analysis in >=10 s chunks on parallel threads (pyworld releases the GIL): 2.6x (52 s) to 3.9x (196 s)
    faster on 12 cores. Pitch matches one whole-take call to <1 cent on >98% of frames; where harvest is ambiguous it
    may pick another octave, as it would on a shorter upload (tests/test_fixer: test_chunked_world_matches_one_call)."""
    workers = min(8, os.cpu_count() or 1)
    step = max(441 * 1000, -(-len(mono) // workers // 441) * 441)     # >= 10 s, a multiple of 441 samples
    spans = [(a, min(a + step, len(mono))) for a in range(0, len(mono), step)]
    with ThreadPoolExecutor(len(spans)) as ex:
        parts = list(ex.map(lambda s: _world_chunk(mono, *s), spans))
    f0, sp, ap = (np.concatenate([p[k] for p in parts]) for k in range(3))
    return f0, np.arange(len(f0)) * FRAME_MS / 1000, sp, ap


def synthesize(f0, sp, ap, n):
    """pw.synthesize in pieces on parallel threads, cut in the middle of unvoiced runs of 12+ frames (60 ms): there the
    voiced mask in autotune() is 0 (3-frame dilation + 12 ms smoothing reach < 6 frames), so the cuts are never heard."""
    workers = min(8, os.cpu_count() or 1)
    voiced = np.concatenate([[1], f0 > 0, [1]]).astype(np.int8)
    d = np.diff(voiced)
    runs = [(s, e) for s, e in zip(np.where(d == -1)[0], np.where(d == 1)[0]) if e - s >= 12]
    want = len(f0) / workers
    cuts, nxt = [], want
    for s, e in runs:                                   # first long gap past each ideal cut point
        m = (s + e) // 2 // 2 * 2                       # even frame -> integer sample (2 frames = 441 samples)
        if m >= nxt and m < len(f0):
            cuts.append(m); nxt = m + want
    edges = [0, *cuts, len(f0)]

    def piece(i, j):
        return pw.synthesize(f0[i:j], sp[i:j], ap[i:j], SR, FRAME_MS)

    with ThreadPoolExecutor(len(edges) - 1) as ex:
        parts = list(ex.map(lambda k: piece(edges[k], edges[k + 1]), range(len(edges) - 1)))
    out = np.zeros(n)
    for k, p in enumerate(parts):                       # each piece starts at its first frame's sample
        a = edges[k] * 441 // 2
        b = n if k == len(parts) - 1 else edges[k + 1] * 441 // 2
        p = p[: b - a]
        out[a:a + len(p)] = p
    return out


def autotune(x, level, key="auto"):
    """x: (channels, samples) float32. Returns the same shape. Sets autotune.last_key."""
    mono = x.mean(axis=0).astype(np.float64)
    f0, t, sp, ap = analyse(mono)
    if not key or key == "auto":   # same held-note detector as the UI's key step (keys.py)
        midi = np.where(f0 > 0, 69 + 12 * np.log2(np.maximum(f0, 1e-9) / 440), np.nan)
        ranked, _ = keys.rank_keys(midi, hop_s=FRAME_MS / 1000)
        key = ranked[0]["key"] if ranked else engine.detect_key(midi)[0]
    autotune.last_key = key
    p = LEVELS[level]
    tuned = synthesize(target_f0(f0, scale_pcs(key), p["amount"], p["retune_ms"]), sp, ap, len(mono))
    lo = butter(4, SPLIT_HZ, "low", fs=SR, output="sos")
    hi = butter(4, SPLIT_HZ, "high", fs=SR, output="sos")
    tuned = sosfiltfilt(lo, tuned) + sosfiltfilt(hi, mono)          # tuned body, original air
    voiced = binary_dilation(f0 > 0, iterations=3)
    # frame of each sample: a frame is 220.5 samples, so np.repeat(…, 220) drifted 0.44 s late by the end of a 3-min take
    frame = np.minimum(np.arange(len(mono)) * 1000 // int(SR * FRAME_MS), len(voiced) - 1)
    mask = uniform_filter1d(voiced[frame].astype(float), int(SR * 0.012))
    y = mask * tuned + (1 - mask) * mono                              # consonants/breaths stay original
    return np.repeat(y[None].astype(np.float32), x.shape[0], axis=0)


autotune.last_key = None
