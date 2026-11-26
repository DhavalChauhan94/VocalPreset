# Setup

## Requirements
| Tool | Version | Install |
|---|---|---|
| Python | 3.11+ (developed on 3.14) | python.org or `brew install python` |
| Node.js | 20+ (developed on 24) | nodejs.org or `brew install node` |
| ffmpeg | any recent version | `brew install ffmpeg` · `sudo apt install ffmpeg` · `winget install ffmpeg` |

ffmpeg reads every input format (mp3, wav, m4a, WhatsApp `.mpeg`/`.opus`, and the audio track of a video) and writes the MP3 downloads.

## Database and Redis (one time)
The app keeps accounts, takes, credits and payments in **PostgreSQL 14+** and its rate-limit counters in **Redis 6+**.
```bash
brew install postgresql@16 redis && brew services start postgresql@16 && brew services start redis   # mac
```
Create the database with two roles: an **owner** that runs migrations, and a least-privilege **app** role the server uses.
Put two long random passwords in place of `OWNER_PW` and `APP_PW`:
```bash
psql -d postgres <<'SQL'
CREATE ROLE vocalpreset_owner LOGIN PASSWORD 'OWNER_PW' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE ROLE vocalpreset_app   LOGIN PASSWORD 'APP_PW'   NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 40;
CREATE DATABASE vocalpreset OWNER vocalpreset_owner TEMPLATE template0;
REVOKE ALL ON DATABASE vocalpreset FROM PUBLIC;
GRANT CONNECT ON DATABASE vocalpreset TO vocalpreset_app;
SQL
psql -d vocalpreset <<'SQL'
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA vp AUTHORIZATION vocalpreset_owner;
GRANT USAGE ON SCHEMA vp TO vocalpreset_app;
ALTER DEFAULT PRIVILEGES FOR ROLE vocalpreset_owner IN SCHEMA vp GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO vocalpreset_app;
ALTER DEFAULT PRIVILEGES FOR ROLE vocalpreset_owner IN SCHEMA vp GRANT USAGE, SELECT ON SEQUENCES TO vocalpreset_app;
ALTER ROLE vocalpreset_app   IN DATABASE vocalpreset SET search_path = vp;
ALTER ROLE vocalpreset_owner IN DATABASE vocalpreset SET search_path = vp;
ALTER ROLE vocalpreset_app SET statement_timeout = '15s';
SQL
cp .env.example .env && chmod 600 .env     # then fill in VP_SECRET_KEY and both passwords
```
For the tests, repeat the two `psql` blocks with `vocalpreset_test` in place of `vocalpreset` (the tests empty that DB on every run).

## Run it (one command)
```bash
./start.sh                 # http://localhost:8092
PORT=9000 ./start.sh       # another port
.venv/bin/python -m server.cli create-admin you@example.com   # first admin account (asks for a password)
```
`start.sh` does five things:
1. creates `.venv` and runs `pip install -r requirements.txt`
2. migrates the database (`alembic upgrade head`, as the owner role)
3. runs `npm install` in `web/` (first time only)
4. builds the React app into `web/dist`
5. starts the server on **127.0.0.1** (local only; production goes behind an HTTPS proxy, see SECURITY.md)

Emails (verify, reset) go to `out/mail/*.eml` until `VP_SMTP_URL` is set: open the newest file to click the link.
**Windows:** `start.bat` / `start.ps1` don't run the migrations yet: run `.venv\Scripts\alembic upgrade head` once yourself.

## Manual steps (what start.sh does)
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/alembic upgrade head
cd web && npm install && npx vite build && cd ..
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8092
```

## Dev mode (hot reload for the UI)
Run two terminals:
```bash
.venv/bin/uvicorn app:app --port 8092 --reload     # API
cd web && npx vite                                 # UI on http://localhost:5173
```
Vite forwards `/api/*` to `:8092` (see `web/vite.config.js`), keeping the browser's Host, so the CSRF origin check
passes in dev too. After UI changes, run `npx vite build` so `:8092` serves them.

## Test without the UI
```bash
.venv/bin/python fst_reader.py samples/nofalltypeshi.fst      # prints every decoded plugin
.venv/bin/python engine.py my_vocal.wav lead out.wav --sound studio_air
.venv/bin/python engine.py my_vocal.wav adlib out.wav --sound no_fall --beat beat.mp3
```
The repo ships **no vocal audio**, since the test vocal belongs to an artist. Use any dry vocal of your own.

## Raw-take analysis (Phantom, optional)
Each upload is analysed by [Phantom](https://fadelab.net) before mixing (`analysis.py`). If Phantom is missing, the mix still runs and the job shows `analysis_error`.

Phantom doesn't support Windows, so on Windows it runs in WSL. Do this once:
1. In an **admin** PowerShell: `wsl --install -d Ubuntu`, then reboot and create the Ubuntu user.
2. In Ubuntu:
   ```bash
   sudo apt update && sudo apt install -y ffmpeg
   curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.local/bin/env
   PHANTOM_NO_TELEMETRY=1 uv tool install phantom-audio --python 3.13   # core only, ~50 MB
   phantom doctor
   ```
3. Back in Windows, check it: `.venv\Scripts\python analysis.py some_vocal.wav` prints the JSON report.

We don't use `curl https://fadelab.net/install | bash`: piped like that, it installs every extra (~2.5 GB of PyTorch), sends install telemetry and adds a Claude Code plugin. On Linux or macOS, skip WSL and set `PHANTOM_CMD=phantom-mcp` (that's already the default off Windows). `PHANTOM_TIMEOUT` (default 120 s) caps how long a job waits for the analysis.

## Key service for auto-tune (optional, in WSL)
`key-service/` detects a song's key from the **beat** someone adds in the auto-tune card. Without it, the app still works: `keys.py` uses its own vocal-based detector.
Build and start it once inside Ubuntu (WSL):
```bash
sudo apt install -y docker.io && sudo systemctl enable --now docker
cd /mnt/c/<path-to>/VocalPreset/key-service
docker build -t key-service:1.0 .
docker run -d --restart unless-stopped --name keysvc -p 8001:8001 key-service:1.0
curl localhost:8001/health      # {"status":"ok"}
```
`start.bat` keeps a WSL session open while the site runs, so the container stays up. Details and tests: `key-service/README.md`.

## Sound engine extras (installed by the start scripts)
The winning sound from the blind A/B (2026-11-13) needs two downloads. Both are optional: without them the site still
runs, just without that part.
| What | Where | Without it |
|---|---|---|
| **AI restoration models** (Roformer de-noise + de-reverb, ~1.8 GB) | `models/`, fetched by `python restore.py --download` | takes skip restoration |
| **Airwindows Consolidated** VST3 (Air3, DeBess, Channel9) | `plugins/`, a pinned, SHA-256-checked download (Windows, Linux) | built-in exciter / de-esser / saturation |

On macOS, install the `.dmg` from [airwin2rack releases](https://github.com/baconpaul/airwin2rack/releases) and copy
`Airwindows Consolidated.vst3` into `plugins/`.
The reverbs are Dragonfly's, captured as impulse responses in `ir/` (in git), so no reverb plugin is needed.
To change them: install [Dragonfly Reverb](https://michaelwillis.github.io/dragonfly-reverb/) and run
`python tools/capture_irs.py "<folder with the Dragonfly .vst3 files>"`.

**NVIDIA GPU (strongly recommended for restoration):** `requirements.txt` installs CPU torch, where restoration takes
about 7x the take's length. With an NVIDIA card, swap in the CUDA build once:
```powershell
.venv\Scripts\python -m pip install --no-cache-dir "torch==2.14.1+cu130" --index-url https://download.pytorch.org/whl/cu130
```
Restoration then runs on the GPU automatically (check: `python -c "import torch; print(torch.cuda.is_available())"`).
Restoration starts the moment a take is uploaded, one take at a time (two at once ran a 16 GB PC out of memory).

## Troubleshooting
| Symptom | Fix |
|---|---|
| `ffmpeg: command not found` / "Could not process audio" | Install ffmpeg and make sure it's on PATH |
| Page shows `{"detail":"Not Found"}` | `web/dist` wasn't built: run `cd web && npx vite build`, then restart the server |
| `Address already in use` | Something else uses 8092: `PORT=9000 ./start.sh`, or `lsof -i :8092` to find it |
| `403 Security token missing` | The page is older than the server: reload it (it fetches a fresh CSRF cookie) |
| `/api/v1/ready` says `db:false` | Postgres isn't running, or `.env` passwords are wrong |
| pip fails building `pedalboard`/`librosa` | Use Python 3.11–3.14 with wheels; upgrade pip: `.venv/bin/pip install -U pip` |
| npm warns `install-scripts … esbuild` | Harmless on npm 11; the build still works |
| No Fall takes ~15 s | Expected: pitch tracking for auto-tune is the slow part. Studio Air takes ~3 s |
| Before button silent | Re-process: Before plays a server-made MP3 of the upload (`<job>_raw.mp3`) |
