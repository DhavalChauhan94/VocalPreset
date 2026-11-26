# Architecture

## Big picture
The diagram below is the original **preset engine** (no longer routed; kept for the artist dashboard). The live flow
is the take flow in the next section, served by `server/` under `/api/v1` with accounts and Postgres (see "API").
```
 Browser (React + three.js)                 FastAPI  (legacy, :8080)                    Audio engine (engine.py)
 ─────────────────────────                  ─────────────────────────                   ────────────────────────
 pick vocal / sound / part / key / beat ──► POST /api/jobs ──► thread ──────────────►  process():
                                             returns {id}                                load (ffmpeg → float32)
 poll every 350 ms  ◄────────────────────── GET /api/jobs/{id}  ◄── progress() ◄──────  pre_clean → run_chain(FL chain)
   stage, current plugin slot, key, bpm                                                  → mix with beat → master
 result: waveform peaks, LUFS, files  ◄──── GET /api/file/{id}.mp3 | .wav | _raw.mp3
                                            GET /api/sounds  (presets + their chains)
 serves web/dist (built UI) at "/"

 Offline:  FL Studio .fst ──► fst_reader.py ──► presets/<role>/<sound>.json  (read by engine.load_sound)
```

## Current flow: analyse → (auto-tune key) → fix
The UI no longer offers presets. The preset engine (`engine.process`, `/api/jobs`, `/api/sounds`, the `presets/` folder) stays for the future artist dashboard.

1. **Analyse.** `POST /api/v1/takes` (`vocal`) keeps the upload at `out/takes/{id}_in.ext` (never served; deleted when the take expires: guests 24 h, accounts 7 days). Phantom then writes `analysis` (its report), `score` (0–100 studio readiness) and `plan` (the fix steps it would run).
2. **Key (only if auto-tune is on).** `POST /api/v1/takes/{id}/key` → `keys.detect`. It calls the key-service (`KEY_SERVICE_URL`, Essentia 3-profile vote) and falls back to `engine.detect_key` (librosa) if that's down.
3. **Fix.** `POST /api/v1/takes/{id}/fix` (signed in; charges the free mix or a credit) takes `{autotune: off|light|medium|heavy, key, style: rap|melodic|pop}`.
   - `fixer.plan` turns findings into steps, and `fixer.fix` applies them with pedalboard + librosa + engine helpers.
   - The output is re-analysed and stored as `analysis_after`, `score_after` and `fixed[]`.
   - Clipping and lossy files are never counted as fixed: the damage is baked in, so the score keeps their penalty.
4. **Polling.** `GET /api/v1/takes/{id}` reports status `analysing` → `analysed` → `fixing` → `done` (or `error`). It uses the same `stage`/`slot` fields the Pipeline UI already reads.

**Key detection (`keys.py`).** Essentia (the key-service) is made for full mixes. On dry vocals it got the 7 notes right only 62% of the time, and it picked C major for an F# minor take. Now:

1. **Vocal (primary).**
   - pYIN, then *held notes* (stable within ±30 c for ≥ 100 ms, weighted by duration). Slides and passing pitches are dropped.
   - The 7-note scale that covers the most held time is chosen.
   - The tonic among the candidate scales (within 4% fit) is picked from:
     - Krumhansl-Kessler and Albrecht-Shanahan profiles;
     - phrase-ending notes (the last held note before a ≥ 250 ms pause);
     - time on the note;
     - the longest notes.
   - Essentia on the vocal is only a +0.15 tie-break vote.
2. **Beat (optional, most accurate).** `POST /api/v1/takes/{id}/key` accepts a `beat` file, stored in `out/takes`, never served.
   - The key-service reads the instrumental. Its key is used only if the vocal's held notes fit that scale within 10% of the best scale.
   - A wrong beat reading therefore can't override a clear vocal.
3. **Honest output.** `alternatives` (top 4) are shown as one-tap chips. `low_confidence` plus a plain warning appear when another 7-note set fits just as well (< 1% apart), because the melody never sings the note that separates them.

**Measured:**
- **Benchmark:** 96 synthetic sung melodies in all 24 keys, with ±35 c detune, vibrato, jitter, slides, noise, and phrases ending on the tonic only half the time. Set A is used for weights; held-out set B uses different seeds.
- **Results:** new detector 88% exact key / **96% right 7 notes** on held-out B. On set A: old detector 81% / 88%, Essentia on the vocal 46% / 62%.
- **Real take (Recording 261, user says F# minor):**
  - vocal alone → C# minor, flagged "fits C# minor and F# minor equally", with an F# minor chip;
  - with an F# minor beat → F# minor;
  - Heavy auto-tune in F# minor → 29% → 90% of voiced frames within 15 c.

**Studio chain (`fixer.py`), v2.** v1 measured right but sounded over-bright and thin ("laptop mix"). The chain is split into three stages so the Mix panel can re-render fast:

| Stage | Step | What it does |
|---|---|---|
| RESTORE (`restore.py`, from upload, optional) | restore | AI: MelBand-Roformer de-noise (aufr33) → de-reverb (anvuew) via audio-separator: a booth-like dry take |
| PREP (full strength; cached as `out/takes/{id}_prep.npy`) | clean | 24 dB/oct 75 Hz HPF + stationary spectral denoise → -18 LUFS |
| | hum | scipy notches at the hum frequency and its 2×/3×/4× (only when Phantom's salience ≥ 0.1) |
| | eq | measured resonance cuts (before auto-tune: tuned harmonics look like resonances) |
| | autotune | `tune.py` (WORLD below 5 kHz, voiced frames only) |
| POLISH (every move scaled by **Mix**) | bright | EQ toward the target + **Airwindows Air3** (air 0.58–0.62 by style) |
| | dynamics | 4:1 (10 ms) → 3:1 (15 ms) + 35% parallel "New York" compression + look-ahead peak control |
| | sibilance | dynamic cut for 2.5–5 kHz (harshness) + **Airwindows DeBess** (S/T) |
| | tone | **Airwindows Channel9** console colour (drive 0.45–0.62 by style) → iterative EQ to the target → rumble HPF again |
| | gate | gap expander (floor -32 dB) |
| SPACE | doubler | 14/21 ms modulated copies, panned L/R |
| | reverb | **convolution** with **Dragonfly Reverb**'s Room/Plate/Hall, captured as IRs (`ir/`, `tools/capture_irs.py`) |
| | delay | ping-pong delay |
| | master | -12 LUFS, ≤ -1.2 dBTP (4×-oversampled peaks into `engine.brickwall`) |

- **Pro processors (`pro.py`):** Airwindows Consolidated (VST3) through `pedalboard.load_plugin`; the effect is picked by rewriting the plugin's JUCE state. Without the plugin the old built-ins run instead (exciter, `dyn_band` de-esser, tanh saturation).
- **Ducking:** reverb and delay both duck about 6 dB while the voice plays and bloom in the gaps.
- **TARGET v2** (dB vs 1 kHz, loud frames, marked **check**): `[-4, -5.5, -5, 0, -4, -9, -14, -19]` across 113 Hz–12.8 kHz. That's warm body and a top end 4–5 dB below v1.
- **Brightness/Warmth** are shelves after the chain (`tone_knobs`: +-6 dB at 8 kHz, +-3 dB at 200 Hz), the same biquads in the browser.

**Mix rack (live).** The fix writes two level-matched mono stems (-16 LUFS, 24-bit FLAC, sample-accurate) plus the ducking curve (100 Hz), and the job carries `fixer.FX`:
- `{id}_s0.flac`: your cleaned/tuned voice;
- `{id}_s1.flac`: the polished voice.

`web/src/mixEngine.js` decodes the stems and rebuilds `fixer.mixdown()` + `space()` in Web Audio:
- the Mix crossfade s0↔s1;
- Warmth/Brightness shelves (biquads at Q 0.7071, the same as pedalboard's shelves on the server);
- the doubler (LFO-modulated DelayNodes);
- a 2nd-order Butterworth send into a ConvolverNode, using the server's own IRs from `/api/v1/ir/{room|plate|hall}.wav` with normalization off;
- a feedback ping-pong echo;
- ducking via `setValueCurveAtTime` with the server's curve;
- a preview limiter.

**Every knob changes the audio graph directly, with no server call** (measured: Mix to 45% in 32 ms while playing).

**Download** = `POST /api/v1/takes/{id}/mix` with the rack settings. The server runs `fixer.render(s0, s1, duck, s)` and writes the true-peak -12 LUFS master as `{id}_v{n}`; the newest export wins. It's skipped when the settings are unchanged.

The **Mix** knob is plain dry/wet between the two stems, and it starts at **40%** (`fixer.DEFAULTS`). Both have the same tuning and no latency between them, so there's no comb filtering.

**Measured on Recording 154 with v2:**
- Phantom score 68 → 98 (off/light), 92 (heavy), 82 (medium; mud and SNR sit right at Phantom's limits)
- 2–5 kHz harsh spikes 6.4 → 3.5–4.1 dB (v1: 4.0)
- new clicks +15 (off) to +49
- full fix about 8 s (off) / about 35 s (auto-tune); a Mix-panel re-render takes about 9 s on 83 s, including the MP3 encode

### Vocal styles (`fixer.STYLES`): Rap · Melodic rap · Singer / Pop
These aren't presets: each style is one set of numbers that shapes the same studio chain. The user picks a style first, right after upload, in `StylePicker.jsx` (it animates the way that sound moves). The style also sets the auto-tune default: Rap off, Melodic Heavy, Pop Medium. `FixRequest.style` sends it to `plan()` (step labels/why), `polish()` (tone target, compression, saturation, exciter, de-ess, gate) and `settings()` (the rack's starting point). It's stored on the take, so **Back to our mix** returns to that style.

| | Rap | Melodic rap | Singer / Pop |
|---|---|---|---|
| Sources (engineers' own accounts, Sound On Sound *Inside Track* unless noted) | Moneybagg Yo: "in your face and bone-dry", no "delay throws, reverb swells", dbx 160 "really crushes" + parallel 1176; 40 (Drake): Auto-Tune only to "centre the pitch" | Antares on Travis Scott: retune 0–5, quarter-note delay, long dark reverb; Future: flanger wobble; The Weeknd: detuned doubles, MicroShift, Decapitator | Nigro: "double compressing", reverb "is always the flavour"; Charlie Holmes: "hate harsh 3-4 kHz"; Dua Lipa: ducked reverb |
| Compression | -27/-23 dB, 5:1 → 3:1, 60% parallel, peaks held 5.5 dB over RMS | -22/-20 dB, 4:1 → 3:1, 35% parallel | -22/-20 dB, 3:1 → 2.5:1, 25% parallel |
| Gate (opens below loudest) | 17 dB, floor -40 (tight between bars) | 24 dB, floor -32 | 24 dB, floor -32 |
| Space | room 6%, slap 8%, width 12%, no wobble | hall 55%, 1/4 echo 40% with 30% repeats, width 60%, wobble 45% | plate 42%, 1/8 echo 20%, width 45%, wobble 10% |

**Mix rack additions:** **Repeats** (`feedback`, 0–0.7, clamped so an echo always dies away) and **Wobble** (`mod`, 0–1). Wobble deepens the doubler's LFO by `1 + 6·mod` and speeds it up by `1 + 2.5·mod` (`FX.mod_depth`/`mod_rate`). `mixEngine.js` drives both live.

**Measured** on both real takes. Every row hits -12 LUFS with true peak ≤ -1.09 dBTP and tone within 1.8 dB of the style's target.

| Take | Rap | Melodic | Pop |
|---|---|---|---|
| 154: score / reverb level (dB vs dry) / width (dB) | 68→98 / -27.7 / -28 | 68→98 / -11.5 / -12 | 68→98 / -15.1 / -15 |
| 261: score | 67→88* | 67→100 | 67→100 |
| crest, 154 / 261 (dB, lower = denser) | 13.2 / 12.5 | 13.6 / 12.5 | 14.3 / 12.9 |

\* 261 is a sung melody, and rap leaves auto-tune off. Phantom reads the held notes' harmonics as a resonance: read as F# minor notes, the flag goes away.

Two dead ends, kept here so nobody retries them:
- **Compressing melodic/pop below -22 dB** lifted take 154's room noise (score 98 → 80).
- **A final limiter after the tone EQ** cost 2–8 dB of tone accuracy for about 1 dB of crest.

**Downloads that send anywhere:**
- **WAV:** 16-bit / 44.1 kHz with TPDF dither (`engine.save_16`).
- **MP3:** 320k CBR at 44.1 kHz, with ID3v2.3 + v1 tags and a title.
- **File names:** `"<upload name> - <Style> mix.mp3"`. The header carries both `filename` and `filename*`.
- **Share MP3:** the Web Share API with files, opening the phone or desktop share sheet (WhatsApp etc.).
- **WhatsApp size limit:** WhatsApp caps audio at 16 MB, and a 16-bit stereo WAV runs about 10.6 MB a minute. Longer WAVs go as a Document, and the UI says so.

Unit tests: `PYTHONPATH=. .venv/Scripts/python -m pytest tests/`.

## Files
| Path | Role |
|---|---|
| `fst_reader.py` | Decodes an FL mixer-track preset (`.fst`) into a JSON plugin chain |
| `presets/<role>/*.json` | Decoded presets, one file per "sound", sorted by part: `lead/` (6), `backing/` (3), `adlib/` (3). `fx/` holds decoded effect presets that are not registered |
| `engine.py` | All DSP: loading, cleanup, each FL plugin's equivalent, auto-tune, mixing, mastering |
| `app.py` | FastAPI: job API, file downloads, serves the built UI |
| `fixer.py` | Rules-based fixer: `plan()` (findings → steps with plain-English why), `fix()`, `score()`, `fixed()` |
| `keys.py` | Key for auto-tune: key-service, with a librosa backup |
| `analysis.py` | Raw-take report from **Phantom** (FadeLab, AGPL, local). Called over MCP stdio before mixing; on Windows it runs inside WSL. Failure never blocks the mix |
| `match.py` | Compares our render with an FL Studio export (per-band tone, loudness, peak) |
| `web/` | React 18 + Vite 6 + Tailwind 4.1 + three.js + Headless UI |
| `samples/*.fst` | Source FL presets (raw vocals are git-ignored) |
| `out/` | Renders and job files (git-ignored) |

## The `.fst` format (what fst_reader.py understands)
`FLhd` header + `FLdt` event stream, the same layout as a `.flp` project. Each event is a 1-byte id followed by:
- **id < 64** → 1 byte · **< 128** → 2 bytes · **< 192** → 4 bytes · **≥ 192** → varint length + bytes

| Event | Meaning |
|---|---|
| 199 | FL version string (UTF-16) |
| 201 | Plugin name (UTF-16): starts a new slot |
| 213 | Plugin state blob: layout is per plugin, see [PRESETS.md](PRESETS.md) |
| 225 | Mixer params: 12-byte records `(u32 0, u32 id, i32 value)`. Per slot `n`: `base + (n<<16)` = enabled, `+1` = slot mix (12800 = 100%). `base + 0xC0` = track volume |

**Before the engine:** `app._run` asks Phantom for a `full_diagnostic` of the raw upload (`analysis.analyze`). The upload is first converted to a lossless float WAV, because Phantom can't decode WhatsApp/m4a/video. The report is stored on the job for the next step (a LangChain agent). It doesn't change the mix yet. Report format (a real example on a clipped file): `docs/phantom-sample.json`. Typical time: ~3 s for a short take, ~11 s for 3 minutes.

## Audio engine pipeline (`engine.process`)
1. **load**: ffmpeg → 44.1 kHz float32 stereo. Any format works, including video.
2. **pre_clean**:
   - remove DC offset, convert to centred mono
   - set the level to **-18 LUFS** (FL-style gain staging, so presets behave the same on quiet and loud recordings)
   - 70 Hz high-pass
   - gentle noise gate
   - de-esser (6 kHz band, gain smoothed over 25 ms)
3. **run_chain**: each enabled slot of the preset, in FL's order, mapped like this:

| FL plugin | Engine function | How |
|---|---|---|
| Fruity Parametric EQ 2 | `peq2` | pedalboard Peak/Shelf/HP/LP filters per active band |
| Fruity Limiter | `limiter` + `brickwall` | own lookahead limiter with a true ceiling (pedalboard's JUCE Limiter adds ~4 dB, so it's unusable here) |
| Soundgoodizer | `soundgoodizer` | 3-band split (200 Hz / 3 kHz), compressor per band, ceiling |
| Fruity Reeverb 2 | `reeverb2` | pedalboard Reverb (size, dry, wet; wet is scaled for each part) |
| Fruity Phaser | `phaser` | pedalboard Phaser; the slot mix comes from the mixer |
| Pitcher | `autotune` | see below |
| Fruity Delay 3 | `delay3` | pedalboard Delay, timed to the beat's BPM (default 140) |

4. **part tweaks** (`ROLE`): Backing and Ad-libs add their own filters, reverb amount, delay, and Haas widening.
5. **mix and master**:
   - **No beat:** master to **-16 LUFS**.
   - **With a beat:** beat at -16 LUFS with a 2 dB dip at 3 kHz to make room for the voice, vocal set relative to it, then mastered to **-14 LUFS**.
   - Either way the ceiling is **-1 dBFS**.

### Auto-tune (`autotune`, `_shift_by_notes`)
1. **Track the pitch:** pYIN on a 22.05 kHz mono copy, one reading every 11.6 ms.
2. **Pick the key:** `detect_key` compares the singer's note histogram with Krumhansl major/minor profiles. Alternatively the user picks a key, or uses the preset's own scale.
3. **Snap:** each voiced frame goes to the nearest note in the key, gliding toward it at the Pitcher speed.
4. **Shift (click-free):** the shift is rounded to 10-cent steps, and runs shorter than 60 ms are merged. Each run gets a **constant** Rubber Band pitch shift with formants preserved, and runs are joined with 20 ms equal-power crossfades.
   - Why: passing a per-sample pitch *array* to `pedalboard.time_stretch` clicks at every 1024-sample chunk, which doubled the clicks. This is the crackle bug that was fixed.

## API (`server/`, all under `/api/v1`)
REST, JSON, versioned: a breaking change goes to `/api/v2` while v1 keeps working. Every write needs the
`X-CSRF-Token` header (`web/src/api.js` adds it). Access rules and limits are in SECURITY.md.

| Method | Path | Who | Body / result |
|---|---|---|---|
| GET | `/auth/me` | anyone | `{user|null, google_enabled, payments_enabled}`; sets the CSRF cookie |
| POST | `/auth/signup` · `/auth/login` · `/auth/logout` · `/auth/logout-all` | — | session cookie (HttpOnly) |
| POST | `/auth/verify-email` · `/auth/resend-verification` · `/auth/forgot-password` · `/auth/reset-password` · `/auth/change-password` | — | one-time tokens from email |
| GET | `/auth/google/start` → `/auth/google/callback` | — | OIDC + PKCE, then redirect to `/?signed_in=1` |
| GET | `/sounds` · `/ir/{room|plate|hall}.wav` | anyone | preset list, reverb IRs |
| POST | `/takes` | guest or user | multipart `vocal` → `{id}` (32 hex) |
| GET | `/takes` · `/takes/{id}` | owner | list (users) · live status: `analysing → analysed → fixing → done | error`, `stage`, `slot`, results, `charged` |
| DELETE | `/takes/{id}` | owner | removes the row and every file |
| POST | `/takes/{id}/key` | owner | optional `beat` file → key info |
| POST | `/takes/{id}/fix` | signed-in owner | `{autotune, key, style}` → `{id, charged}`; **401** sign in, **403** `email_unverified`, **402** paywall `{plans}`, **503** busy |
| POST | `/takes/{id}/mix` | signed-in owner, paid take | rack settings → `{version}` |
| GET | `/files/{name}` | owner (renders: paid takes only) | `{id}.mp3/.wav`, `{id}_raw.mp3`, `{id}_s0/1.flac` |
| GET | `/billing/plans` · `/billing/history` | anyone · user | ₹ packs (paise) · credit ledger |
| POST | `/billing/orders` → `/billing/verify` | user | Razorpay order → HMAC-checked payment → credits |
| POST | `/billing/webhook` | Razorpay | signed `payment.captured` / `order.paid` |
| GET/PATCH/POST/PUT | `/admin/stats` · `/admin/users[/{id}]` · `/admin/users/{id}/credits` · `/admin/takes` · `/admin/payments` · `/admin/audit` · `/admin/plans` | admin | management |
| GET | `/health` · `/ready` | anyone | liveness · DB + Redis check |

**State.** Each take is a row in `vp.takes` (owner, status, `charged`, expiry) whose `state` JSONB holds what the
pipeline produced. Progress ticks live in memory (`pipeline.LIVE`) and are saved on every status change, so a restart
keeps finished takes. Takes caught mid-mix are marked "interrupted" (already-paid ones re-run free).

**Work.** `pipeline.HEAVY` is a bounded pool (`VP_MAX_CONCURRENT_JOBS`, queue cap `VP_MAX_QUEUED_JOBS`) for fix,
restore and mix exports; `LIGHT` (4 threads) runs analyses. AI restoration: pre-started for signed-in uploads,
never for anonymous guests; a mix that finds it unstarted runs it inline (no worker waits on a queued job).
The torch work itself always runs on ONE thread (`pipeline.RESTORER`): on a Mac, PyTorch's GPU backend (MPS) hangs
forever when a model loaded on one thread is used from another. If a restoration ever exceeds 25 min, restoration is
switched off until restart (`/api/v1/ready` shows `restore_ok:false`) and mixes continue without it.
**Stuck job?** `kill -USR1 <server pid>` prints every thread's Python stack into the server log. A purge thread deletes expired takes and orphan files every 10 min.

**Tables** (`server/models.py`, migrations in `migrations/versions/`): `users`, `sessions`, `email_tokens`, `takes`,
`credit_ledger` (append-only), `plans`, `payments`, `audit_log` (append-only).

The legacy preset engine (`engine.process`, FL `.fst` sounds) is still in the code for the future artist dashboard,
but no route runs it any more (`POST /api/jobs` was removed).

## Frontend (`web/src`)
| File | What it does |
|---|---|
| `App.jsx` | State machine: setup → processing → result. Job polling, the A/B audio graph, theme |
| `components/Orb.jsx` | three.js orb (simplex-noise shader) that reacts to an `AnalyserNode`, a particle ring, a colour for each plugin stage, and light/dark blending |
| `components/DotWaves.jsx` | Full-screen LED dot-matrix background (one fragment shader, behind the orb at `-z-20`). Red/orange/amber wave ribbons that always move; dots light up around the pointer, and a click or tap sends a ripple. It listens on `window` and stays `pointer-events: none`. It reuses `NOISE` from `Orb.jsx`. Light mode draws faint warm dots |
| `components/Pickers.jsx` | Headless UI dropdowns (`SoundPicker`, `KeyPicker`) and the `PartPicker` segmented control |
| `components/Parts.jsx` | `Dropzone`, `Pipeline` (the live plugin list), `Waveform` (canvas, click to seek) |
| `index.css` | Tailwind 4 `@theme inline` tokens. Colours are CSS variables (`--bg --fg --mist --panel --line --pop`), with dark as the default and `[data-theme=light]` as the override |

**A/B audio graph:**
- Two always-mounted `<audio>` elements (After and Before), each feeding a `GainNode`, both into one `AnalyserNode`, then the speakers.
- Both play in sync; switching just cross-fades the gains (15 ms), so there's no reload.
- "Level-match Before" sets the Before gain to `10^((lufs_out − lufs_raw)/20)`.
- The theme choice (`light` / `dark` / `system`) is stored in `localStorage` under the key `vp-theme`.
