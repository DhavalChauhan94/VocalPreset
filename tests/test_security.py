import os
import subprocess

import pytest
from fastapi.testclient import TestClient

import app
import engine
from server import pipeline as P
from server.config import get_settings

from .helpers import Browser


def test_disguised_playlist_is_refused(tmp_path):
    # an HLS playlist renamed to .wav must not make ffmpeg fetch URLs (SSRF) or read other files
    p = tmp_path / "evil.wav"
    p.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://127.0.0.1:9/secret\n#EXT-X-ENDLIST\n")
    with pytest.raises(subprocess.CalledProcessError):
        engine.load(str(p))


def test_concat_list_is_refused(tmp_path):
    p = tmp_path / "evil.mp3"
    p.write_text("ffconcat version 1.0\nfile 'C:/Windows/win.ini'\n")
    with pytest.raises(subprocess.CalledProcessError):
        engine.load(str(p))


def test_oversized_upload_refused_before_reading():
    b = Browser()
    big = (get_settings().max_upload_mb + 5) * 1024 * 1024
    r = b.c.post("/api/v1/takes", content=b"x", headers={"content-length": str(big), "x-csrf-token": b.csrf,
                 "content-type": "multipart/form-data; boundary=x"})
    assert r.status_code == 413


def test_uploads_and_paths_are_never_served():
    tid = "0123456789abcdef0123456789abcdef"
    for name in (f"{tid}_in.wav", f"{tid}_beat.wav", "..%2Fapp.py", f"{tid}_s2.flac", "..%2F..%2F.env"):
        assert Browser().get(f"/api/v1/files/{name}").status_code == 404


def test_expired_takes_and_orphan_files_are_deleted():
    """Uploads are people's voices: once a take expires its row and files go; files with no take go after an hour."""
    import os
    import time
    from datetime import datetime, timedelta, timezone
    from server.db import session_scope
    from server.models import Take
    old, orphan = "a" * 32, "b" * 32
    with session_scope() as db:
        db.add(Take(id=old, title="x", status="done", state={}, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    paths = [os.path.join(P.OUT, f"{old}.mp3"), os.path.join(P.TAKES, f"{old}_in.wav"), os.path.join(P.OUT, f"{orphan}.mp3")]
    for p in paths:
        open(p, "wb").write(b"x")
    os.utime(paths[2], (time.time() - 7200, time.time() - 7200))
    P.purge_expired()
    assert not any(os.path.exists(p) for p in paths)
