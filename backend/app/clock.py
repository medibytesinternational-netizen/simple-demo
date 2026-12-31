from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from .config import settings
from .dates import HOSPITAL_TIMEZONE

# The demo runs on a fixed clinical clock, but actions still need to advance
# in a natural order. Anchor the demo clock at the configured demo time and
# let it move forward with real elapsed time since the process started.
_real_start = datetime.now(timezone.utc).replace(tzinfo=None)
_demo_start = settings.demo_now
# The latest demo time handed out. A host whose wall clock is stepped back (time synchronisation; a Docker VM does
# this every ~30 s by ~0.1 s) would otherwise make the demo clock run backwards, so a record stamped a moment later
# could carry an earlier time (a just-queued message would look not yet due). reset() alone may move it back.
_latest: datetime | None = None
_latest_lock = threading.Lock()


def real_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def now() -> datetime:
    """The time a record is stamped with, as hospital wall time (naive, Asia/Kolkata): the real current
    time, or the demo scenario clock. Never the server's own timezone, which on a host is usually UTC."""
    global _latest
    if settings.clock_mode != "demo":
        return datetime.now(HOSPITAL_TIMEZONE).replace(tzinfo=None)
    with _latest_lock:  # read _real_start under the lock too, so a concurrent reset() is never undone
        current = _demo_start + (real_utcnow() - _real_start)
        if _latest is not None and current < _latest:
            current = _latest  # the host clock stepped back: hold still until it catches up, never run backwards
        _latest = current
    return current


def resume_after(latest: datetime | None) -> None:
    """Carry on after the latest recorded time instead of starting again from the demo time.

    Without this, every server restart sends the clock back, and anything recorded afterwards
    sorts before what was recorded earlier (timeline, drafts, audit).
    """
    global _real_start
    if latest and latest >= now():
        _real_start = real_utcnow() - (latest - _demo_start) - timedelta(seconds=1)


def reset() -> None:
    global _real_start, _latest
    with _latest_lock:
        _real_start = real_utcnow()
        _latest = None  # a demo reset deliberately starts the scenario clock again
