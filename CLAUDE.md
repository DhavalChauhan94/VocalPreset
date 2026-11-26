# CLAUDE.md: VocalPreset

> A lean index for AI assistants. Details live in the focused docs below, so open the one that matches the task.
> Keep this file **under 150 lines**. New detail goes into the topic doc, not here.

| Doc | Read it when… |
|---|---|
| [SYSTEM-BRIEF.md](SYSTEM-BRIEF.md) | **Start here:** the whole system on one page (flow, fix chain, files, rules, open items) |
| [README.md](README.md) | You need the one-screen overview (GitHub front page) |
| [SETUP.md](SETUP.md) | Installing, running, dev mode, ports, troubleshooting |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Touching the API, engine pipeline, auto-tune, frontend, A/B audio graph |
| [PRESETS.md](PRESETS.md) | Adding an FL preset, decoding a plugin, mapping a new plugin |
| [SECURITY.md](SECURITY.md) | **Anything touching accounts, payments, uploads, the DB or routes**: controls, go-live checklist, rollback |
| [HANDOVER.md](HANDOVER.md) | Current state, measurements, unverified values, known issues, next steps |
| [CHANGELOG.md](CHANGELOG.md) | What changed, day by day (add an entry with every merge to main) |

## What this is
A web app that makes a raw vocal sound studio-finished in one tap:
- **Flow:** a dry vocal → Phantom analysis → pick a **sound** (Rap / Melodic rap / Singer-Pop, `fixer.STYLES`) → optional auto-tune (key from the vocal or a beat) → fix → live mix rack → MP3/WAV.
- **Kept for the artist dashboard, not in the UI:** the FL Studio preset engine (`fst_reader.py`, `engine.process`, `presets/`).
- **Engine:** Python, built on Spotify's pedalboard plus librosa.
- **API:** FastAPI on **:8092**, versioned REST under `/api/v1` (`server/`). PostgreSQL (`vocalpreset` DB) + Redis.
- **Accounts:** guests upload and analyse; **Fix** needs sign-up (email or Google) → 1 free mix (email confirmed) → ₹ credit packs (Razorpay). Roles: `user`, `admin` (`/admin`).
- **UI:** React 18, Vite 6, Tailwind 4.1, three.js and Headless UI in `web/`, built into `web/dist` and served by FastAPI.

## Run
```bash
./start.sh  (Windows: start.bat)   # needs .env; venv + deps + migrations + UI build → http://localhost:8092
cd web && npx vite            # UI hot reload on :5173 (proxies /api → :8092)
.venv/bin/python -m server.cli create-admin you@example.com      # first admin (shell only, never HTTP)
```

## Map
```
fst_reader.py   .fst → presets/<sound>.json   (FLhd/FLdt events; per-plugin blob decoders)
engine.py       load → pre_clean → run_chain (FL plugins) → part tweaks → mix/master
app.py          entry shim: `uvicorn app:app` → server/main.py
server/         main (middleware: CSRF, headers, limits) · routers/{auth,takes,billing,admin} · pipeline (bounded job pool,
                state saved to Postgres) · models + migrations/ (Alembic) · deps (session, owner checks) · security · ratelimit
fixer.py        STYLES (rap / melodic / pop: tone target, dynamics, space, auto-tune default) · studio chain: PREP (clean/hum/resonance/auto-tune, cached) → POLISH (scaled by Mix) → SPACE (doubler, ducked convolution reverb + ping-pong) → TP master · render() for Mix-panel tweaks
restore.py      AI restoration from upload: Roformer de-noise -> de-reverb (audio-separator; models/, optional, one take at a time)
pro.py          Airwindows Consolidated VST3 via pedalboard (Air3 / DeBess / Channel9; plugins/, optional, built-in DSP fallback)
ir/             Dragonfly Reverb room/plate/hall captured as IRs (tools/capture_irs.py): same file on server + browser
tune.py         auto-tune: WORLD vocoder <5 kHz on voiced frames, original air/consonants kept   keys.py  vocal held-note key detector (+ beat via key-service)
analysis.py     Phantom (WSL) full_diagnostic over MCP
match.py        our render vs FL Studio's render (per-band dB, LUFS, peak)
web/src/        App.jsx · api.js (CSRF, /api/v1) · auth.jsx (sign-in, paywall) · Admin.jsx · mixEngine.js (live mixer) · components/{StylePicker,Report,Autotune,MixPanel,Knob,Orb,DotWaves,Pickers,Parts}.jsx · index.css (theme tokens)
presets/        decoded sounds, by part: lead/ backing/ adlib/ (+ fx/, not registered)   samples/  source .fst files
```

## Rules (non-negotiable)
1. **Never commit audio of a person.** Raw vocals stay git-ignored (`samples/*.mpeg|wav|mp3…`, `out/`).
2. **Don't hand-tune audio by ear.** Measure: LUFS/peak, the click count (see HANDOVER), and `match.py` against an FL render.
3. **Keep decoding and DSP separate.** Plugin layouts go in `fst_reader.py`, sound processing in `engine.py`. A new feature, e.g. cleanup, goes in a new module called from `process()`.
4. **Never use pedalboard's `Limiter` as a ceiling.** It's a JUCE maximiser that adds about 4 dB. Use `brickwall()` / `ceiling()`.
5. **Never pass a per-sample pitch array to `time_stretch`.** It clicks at every 1024-sample chunk. Use `_shift_by_notes()`, which applies a constant shift per note with crossfades.
6. **UI colours come from CSS variables** (`--bg --fg --mist --panel --line --pop`) through the Tailwind tokens `bg`, `fg`, `mist` and so on. Never hard-code white or black on neutral surfaces, or light mode breaks. `text-white` is fine only on ember/violet fills.
7. **The result player is `web/src/mixEngine.js`** (decoded stems, sample-accurate). It mirrors `fixer.space()`/`mixdown()` using the numbers in `fixer.FX` and the server's IRs (`/api/v1/ir/`). Change both sides together, or the preview and the download drift apart.
8. **Values marked "check" in PRESETS.md are unverified.** Don't present them as exact FL settings.
9. **Every take query goes through `deps.owner_filter` / `get_owned_take`.** Someone else's take must answer 404. Never look up a take by ID alone.
10. **Never trust the client with money or roles.** Prices come from `vp.plans` (paise, int), charging locks the user row, credits only after an HMAC-verified payment. New request models use `extra="forbid"`.
11. **Schema changes = a new Alembic migration** (`alembic revision --autogenerate`), run as the owner role. The app role can't ALTER, and `credit_ledger`/`audit_log` are append-only.
12. **Back up a file before a risky edit** (`cp -a f f.bak-$(date +%Y%m%d-%H%M%S)`). Backups are git-ignored.

## Conventions
- Audio inside the engine is `float32`, shape `(channels, samples)`, at 44.1 kHz. Use `load()` / `save()`.
- Loudness targets: -18 LUFS before the chain, stems at -16 LUFS, the fixed vocal mastered to -12 LUFS / -1.2 dBTP (legacy preset engine: -16 vocal, -14 with a beat).
- `engine.process(..., progress=cb)` reports `stage`, `plugin` (with its slot) and `meta` (key, bpm, lufs_raw). The UI's live pipeline depends on these.
- Adding a sound means: decode it into `presets/<id>.json`, then add an entry to `engine.SOUNDS`. The UI picks it up from `/api/v1/sounds`.

## Verify after a change
```bash
.venv/Scripts/python -m pytest tests                                # Windows; macOS/Linux: .venv/bin/python (uses DB vocalpreset_test)
cd web && npx vite build                                            # UI must build clean
```
Then open the UI, drop a real take, pick each sound, fix, turn knobs while it plays, and download both formats.
Legacy preset engine:
```bash
.venv/bin/python fst_reader.py samples/nofalltypeshi.fst >/dev/null && echo decode-ok
.venv/bin/python engine.py <vocal> lead /tmp/t.wav --sound no_fall   # expect -16.0 LUFS, peak -1.0
```
