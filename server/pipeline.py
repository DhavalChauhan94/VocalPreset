"""The audio work behind the take flow (analyse -> restore -> fix -> mix export), unchanged in what it does to the
sound. What's new is HOW it runs:
  * a bounded worker pool instead of one thread per request (no CPU exhaustion from a burst of uploads)
  * every state change is saved to Postgres (vp.takes.state), so a restart doesn't lose takes
  * failures are logged server-side; clients get a plain message, never a path or stack trace
"""
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

import analysis
import engine
import fixer
import keys
import restore

from .config import get_settings
from .db import session_scope

log = logging.getLogger("vp.pipeline")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = get_settings().data_dir or os.path.join(HERE, "out")
OUT = os.path.join(DATA, "jobs")                 # generated renders, served only to the take's owner
TAKES = os.path.join(DATA, "takes")              # raw uploads: never served
for _d in (OUT, TAKES):
    os.makedirs(_d, mode=0o700, exist_ok=True)

ID_RE = re.compile(r"^[0-9a-f]{32}$")
SERVABLE = re.compile(r"^([0-9a-f]{32})(_raw|_v\d{1,4})?\.(mp3|wav)$|^([0-9a-f]{32})_s[01]\.flac$")
MIME = {"mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac"}
MEDIA_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".mpeg", ".mp4", ".mov", ".webm", ".3gp",
             ".amr", ".wma", ".aiff", ".aif"}
PUBLIC_DROP = ("input", "beat", "restored", "dry", "t0", "t_fix", "owner", "fix_run")   # server-only keys

LIVE: dict[str, dict] = {}                       # take id -> live state (progress updates many times a second)
RESTORING: dict[str, threading.Event] = {}       # set once restoration finished (or failed / skipped)
_restore_claimed: set[str] = set()               # restorations some worker has STARTED (never wait on a queued one)
_lock = threading.Lock()
_s = get_settings()
HEAVY = ThreadPoolExecutor(max_workers=_s.max_concurrent_jobs, thread_name_prefix="vp-heavy")
LIGHT = ThreadPoolExecutor(max_workers=4, thread_name_prefix="vp-light")
# AI restoration (torch) always runs on this ONE thread. PyTorch's Apple-GPU backend (MPS) hangs forever in
# waitUntilCompleted when a model loaded on one thread is used from another; one owner thread avoids that
# (and keeps restorations one at a time, which restore.py needs for memory anyway).
RESTORER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vp-restore")
RESTORE_TIMEOUT_S = 25 * 60
restore_broken = False                           # set if a restoration ever hangs: later mixes skip it
_pending = 0


class Busy(Exception):
    pass


def submit_heavy(fn, *args):
    """Queue a CPU-heavy render. Refuses (Busy) once max_queued_jobs are waiting, instead of growing forever."""
    global _pending
    with _lock:
        if _pending >= _s.max_queued_jobs:
            raise Busy()
        _pending += 1

    def run():
        global _pending
        try:
            fn(*args)
        finally:
            with _lock:
                _pending -= 1
    HEAVY.submit(run)


def queue_depth() -> int:
    return _pending


# ---------- persistence ----------

def _jsonable(t: dict) -> dict:
    return {k: v for k, v in t.items() if not isinstance(v, threading.Event)}


def save(tid: str):
    """Write the live state to the DB (called on status changes, not on every progress tick)."""
    from .models import Take
    t = LIVE.get(tid)
    if t is None:
        return
    try:
        with session_scope() as db:
            row = db.get(Take, tid)
            if row is not None:
                row.state = _jsonable(t)
                row.status = t.get("status", row.status)
                row.updated_at = datetime.now(timezone.utc)
    except Exception:
        log.exception("could not save take %s", tid)


def load(tid: str, row=None) -> dict | None:
    """Live state, reloading it from the DB after a restart."""
    t = LIVE.get(tid)
    if t is not None:
        return t
    if row is None:
        from .models import Take
        with session_scope() as db:
            row = db.get(Take, tid)
            state = dict(row.state) if row else None
    else:
        state = dict(row.state)
    if not state:
        return None
    state.pop("checking", None)      # a re-check can't survive a restart: don't leave the UI waiting on it
    LIVE[tid] = state
    return state


def rechecking(tid: str) -> bool:
    """A finished mix whose Phantom re-check is still running on a heavy worker: it still counts as busy."""
    return bool(LIVE.get(tid, {}).get("checking"))


def public_view(t: dict) -> dict:
    j = {k: v for k, v in t.items() if k not in PUBLIC_DROP}
    start = t.get("t_fix") or t.get("t0") or time.time()
    j["elapsed"] = round(time.time() - start, 1)
    if "style" in j:
        j["names"] = {ext: download_name(t, ext) for ext in ("mp3", "wav")}
    return j


def mark_interrupted():
    """On boot: anything that was running when the server stopped can't finish, say so instead of spinning forever."""
    from sqlalchemy import update
    from .models import Take
    try:
        with session_scope() as db:
            rows = db.execute(update(Take).where(Take.status.in_(("analysing", "fixing", "mixing")))
                              .values(status="error").returning(Take.id, Take.state)).all()
            for tid, state in rows:
                state = dict(state or {})
                was = state.get("status")
                state.update(status="analysed" if was in ("fixing", "mixing") and state.get("plan") else "error",
                             stage="Interrupted", error="The server restarted during this step. Press the button again.")
                db.execute(update(Take).where(Take.id == tid).values(state=state, status=state["status"]))
    except Exception:
        log.exception("mark_interrupted failed")


def purge_expired():
    """Delete expired takes and their files (uploads are people's voices: keep them no longer than needed)."""
    from sqlalchemy import delete, select
    from .models import Take
    now = datetime.now(timezone.utc)
    try:
        with session_scope() as db:
            ids = [r for (r,) in db.execute(select(Take.id).where(Take.expires_at <= now).limit(500))]
            if ids:
                db.execute(delete(Take).where(Take.id.in_(ids)))
        for tid in ids:
            LIVE.pop(tid, None)
            RESTORING.pop(tid, None)
            _restore_claimed.discard(tid)
            delete_files(tid)
        # orphans: files with no take row (e.g. a crash between upload and insert)
        with session_scope() as db:
            known = {r for (r,) in db.execute(select(Take.id))}
        cutoff = time.time() - 3600
        for folder in (OUT, TAKES):
            for name in os.listdir(folder):
                tid = name[:32]
                p = os.path.join(folder, name)
                if ID_RE.match(tid) and tid not in known and os.path.getmtime(p) < cutoff:
                    _unlink(p)
        if ids:
            log.info("purged %d expired takes", len(ids))
    except Exception:
        log.exception("purge failed")


def delete_files(tid: str):
    for folder in (OUT, TAKES):
        for name in os.listdir(folder):
            if name.startswith(tid):
                _unlink(os.path.join(folder, name))


def _unlink(p):
    try:
        os.unlink(p)
    except OSError:
        pass


def expiry(user) -> datetime:
    now = datetime.now(timezone.utc)
    return now + (timedelta(days=_s.user_take_days) if user else timedelta(hours=_s.guest_take_hours))


# ---------- helpers (from the original app.py) ----------

def ffmp3(src, dst, kbps=320, title=None):
    """MP3 that every phone and chat app plays: 44.1 kHz CBR, ID3v2.3 (+v1) tags."""
    tags = ["-metadata", f"title={title}"] if title else []
    engine.run_ffmpeg([*engine.ffmpeg_input(src), "-vn", "-ac", "2", "-ar", str(engine.SR), "-c:a", "libmp3lame",
                       "-b:a", f"{kbps}k", "-id3v2_version", "3", "-write_id3v1", "1", *tags, dst])


def title_of(filename):
    """The upload's name, made safe for a download name and a tag: "Recording (154).wav" -> "Recording (154)".
    Splits on both / and \\ so a Windows path from any browser loses its folders on every server OS."""
    base = re.split(r"[\\/]", filename or "")[-1]
    stem = os.path.splitext(base)[0]
    return re.sub(r"[^\w \-()]+", "", stem, flags=re.ASCII).strip()[:60] or "vocal"


def download_name(t, ext):
    return f"{t.get('title', 'vocal')} - {fixer.STYLES[t.get('style', fixer.DEFAULT_STYLE)]['file']} mix.{ext}"


def peaks(path, n=600):
    x = engine.load(path).mean(axis=0)
    x = x[: len(x) // n * n].reshape(n, -1)
    return np.round(np.abs(x).max(axis=1), 3).tolist()


# ---------- the steps ----------

def analyse_take(tid):
    t = LIVE[tid]
    try:
        t["peaks_before"] = peaks(t["input"])
        ffmp3(t["input"], os.path.join(OUT, f"{tid}_raw.mp3"), 192)
        t["raw"] = f"/api/v1/files/{tid}_raw.mp3"
        try:
            rep = fixer.visible(analysis.analyze(t["input"]))
            t.update(analysis=rep, score=fixer.score(rep), lufs_raw=rep.get("loudness", {}).get("integrated_lufs"))
        except Exception as e:
            log.warning("analysis %s: %s", tid, e)
            t["analysis_error"] = "Detailed analysis unavailable; the fix still runs."
        t.update(plan=fixer.plan(t.get("analysis")), status="analysed", stage="Analysed")
    except Exception as e:
        log.warning("take %s unreadable: %s", tid, e)
        t.update(status="error", error="We couldn't read this file as audio. Try an mp3, wav, m4a or a voice note.")
    save(tid)
    if tid in RESTORING and t.get("status") == "analysed":
        submit_restore(tid)


def start_restore_if_needed(tid, prestart=True):
    """Signed-in uploads start AI restoration in the background straight after analysis (prestart), so it's often
    done by the time Fix is pressed. Guests never trigger it: anonymous traffic can't burn minutes of CPU each.
    At Fix time (prestart=False) we only mark it wanted; the mix job runs it inline if no one has yet."""
    if restore.available() and not restore_broken and tid not in RESTORING:
        RESTORING[tid] = threading.Event()
        t = LIVE.get(tid, {})
        if prestart and t.get("status") in ("analysed", "done"):
            submit_restore(tid)


def submit_restore(tid):
    try:
        submit_heavy(restore_take, tid)
    except Busy:
        RESTORING[tid].set()          # skip restoration rather than block the fix


def _claim_restore(tid) -> bool:
    with _lock:
        if tid in _restore_claimed:
            return False
        _restore_claimed.add(tid)
        return True


def restore_take(tid):
    """Runs the restoration unless another worker already started it. Whoever claims it first does the work;
    a mix that finds it unclaimed does it inline, so no worker ever blocks on a job still sitting in the queue."""
    if not _claim_restore(tid):
        return
    global restore_broken
    t = LIVE[tid]
    out = os.path.join(TAKES, f"{tid}_restored.wav")
    try:
        if not t.get("restored") and not restore_broken:
            RESTORER.submit(restore.restore, t["input"], out).result(timeout=RESTORE_TIMEOUT_S)
            os.chmod(out, 0o600)
            t["restored"] = out
            save(tid)
    except TimeoutError:
        restore_broken = True
        log.error("restore %s hung for %d s: AI restoration is OFF until the server restarts", tid, RESTORE_TIMEOUT_S)
    except Exception as e:
        log.warning("restore %s: %s", tid, e)
    finally:
        RESTORING[tid].set()


def detect_key(tid):
    t = LIVE[tid]
    t["key_info"] = keys.detect(t["input"], t.get("beat"))
    save(tid)
    return t["key_info"]


def fix_take(tid, autotune, key, style, on_fail=None):
    t = LIVE[tid]
    run = t["fix_run"] = t.get("fix_run", 0) + 1     # a newer Fix makes this run's late re-check stale

    def progress(kind, **kw):
        if kind == "plugin":
            t.update(stage=kw["plugin"], slot=kw["slot"])
        elif kind == "meta":
            t.update({k: v for k, v in kw.items() if v is not None})

    try:
        restoring = tid in RESTORING
        steps = fixer.plan(t.get("analysis"), autotune, key, style, restore=restoring)
        t.update(steps=steps, chain=[s["label"] for s in steps], slot=0)
        if restoring and not RESTORING[tid].is_set():
            t.update(stage="Restoring your recording (AI)")
            restore_take(tid)                       # inline if nobody has started it yet
            if not RESTORING[tid].wait(timeout=1800):   # else wait for the worker that is running it
                log.warning("restore %s timed out", tid)
        wav = os.path.join(OUT, f"{tid}.wav")
        dry = os.path.join(TAKES, f"{tid}_dry.wav")
        t.update(settings=fixer.settings(style=style), mix_version=0, dry=dry)
        stems = [os.path.join(OUT, f"{tid}_s{i}.flac") for i in (0, 1)]
        duck = fixer.fix(t.get("restored") or t["input"], wav, steps, progress, dry_path=dry, stem_paths=stems,
                         style=style)
        ts = int(time.time())
        t.update(stems=[f"/api/v1/files/{tid}_s{i}.flac?t={ts}" for i in (0, 1)],
                 duck=np.round(duck, 4).tolist(), fx=fixer.FX)
        t.update(stage="Checking the result", slot=len(steps))
        ffmp3(wav, wav[:-4] + ".mp3", title=download_name(t, "mp3")[:-4])
        y, _ = engine.sf.read(wav, always_2d=True)
        t.update(lufs_out=round(float(engine.lufs(y.T)), 2), peaks_after=peaks(wav),
                 wav=f"/api/v1/files/{tid}.wav?t={ts}", mp3=f"/api/v1/files/{tid}.mp3?t={ts}")
    except Exception:
        log.exception("fix %s failed", tid)
        t.update(status="error", error="Something went wrong while mixing. You weren't charged; please try again.")
        if on_fail:
            on_fail()
        save(tid)
        return
    # the vocal is ready: hand it over now; the Phantom re-check (~20-45 s) fills in the report after (UI polls `checking`)
    t.update(status="done", stage="Done", seconds=round(time.time() - t["t_fix"], 1), checking=True,
             analysis_after=None, score_after=None, fixed=None, analysis_after_error=None)
    save(tid)
    try:
        tuned = t.get("key") if autotune != "off" else None
        after = fixer.visible(analysis.analyze(dry), tuned_key=tuned)
        if t.get("fix_run") == run:
            t.update(analysis_after=after, score_after=fixer.score(after, t.get("analysis")),
                     fixed=fixer.fixed(t.get("analysis"), after))
    except Exception as e:
        log.warning("analysis-after %s: %s", tid, e)
        if t.get("fix_run") == run:
            t["analysis_after_error"] = "Detailed analysis unavailable."
    finally:
        if t.get("fix_run") == run:
            t["checking"] = False
    save(tid)


def mix_take(tid, version, s):
    t = LIVE[tid]
    try:
        s0, s1 = (fixer.read_stem(os.path.join(OUT, f"{tid}_s{i}.flac")) for i in (0, 1))
        name = f"{tid}_v{version}"
        wav = os.path.join(OUT, f"{name}.wav")
        fixer.render(s0, s1, np.asarray(t["duck"], dtype=np.float32), s, wav)
        if t.get("mix_version") != version:
            _unlink(wav)
            return
        ffmp3(wav, wav[:-4] + ".mp3", title=download_name(t, "mp3")[:-4])
        y, _ = engine.sf.read(wav, always_2d=True)
        old = [t.get("wav"), t.get("mp3")]
        t.update(settings=s, lufs_out=round(float(engine.lufs(y.T)), 2),
                 wav=f"/api/v1/files/{name}.wav", mp3=f"/api/v1/files/{name}.mp3", status="done", stage="Done")
        for url in old:
            if url and "_v" in url:
                _unlink(os.path.join(OUT, url.rsplit("/", 1)[1].split("?")[0]))
    except Exception:
        if t.get("mix_version") == version:
            log.exception("mix %s failed", tid)
            t.update(status="done", stage="Done", mix_error="Couldn't export that mix. Try again.")
    save(tid)
