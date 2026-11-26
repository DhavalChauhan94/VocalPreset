"""Fixed-window rate limits in Redis (shared by every worker and server). Falls back to in-process counters if Redis
is down, so a Redis outage weakens limits to per-process instead of switching them off."""
import logging
import threading
import time

from fastapi import HTTPException

from .config import get_settings

log = logging.getLogger("vp.ratelimit")
_redis = None
_mem: dict[str, tuple[int, float]] = {}
_lock = threading.Lock()
PREFIX = "vp:rl:"


def _client():
    global _redis
    url = get_settings().redis_url
    if not url:
        return None
    if _redis is None:
        import redis
        _redis = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
    return _redis


def hit(key: str, limit: int, window_s: int) -> tuple[bool, int]:
    """Count one hit. Returns (allowed, seconds until the window resets)."""
    k = f"{PREFIX}{key}:{int(time.time() // window_s)}"
    r = _client()
    if r is not None:
        try:
            pipe = r.pipeline()
            pipe.incr(k)
            pipe.expire(k, window_s + 1)
            n, _ = pipe.execute()
            return n <= limit, window_s - int(time.time() % window_s)
        except Exception as e:      # Redis down: degrade, don't fail open
            log.warning("redis unavailable for rate limit: %s", type(e).__name__)
    now = time.time()
    with _lock:
        n, exp = _mem.get(k, (0, now + window_s))
        n += 1
        _mem[k] = (n, exp)
        if len(_mem) > 50_000:
            for kk in [kk for kk, (_, e) in _mem.items() if e < now]:
                _mem.pop(kk, None)
    return n <= limit, window_s - int(now % window_s)


def peek(key: str, window_s: int) -> int:
    k = f"{PREFIX}{key}:{int(time.time() // window_s)}"
    r = _client()
    if r is not None:
        try:
            return int(r.get(k) or 0)
        except Exception:
            pass
    return _mem.get(k, (0, 0))[0]


def enforce(key: str, limit: int, window_s: int, what: str = "requests"):
    ok, retry = hit(key, limit, window_s)
    if not ok:
        raise HTTPException(429, f"Too many {what}. Try again in {max(retry, 1)} s.", headers={"Retry-After": str(retry)})


def reset_all():
    """Tests only."""
    _mem.clear()
    r = _client()
    if r is not None:
        for k in r.scan_iter(f"{PREFIX}*"):
            r.delete(k)
