"""AUD-20: flooding the throttle with junk user names must not push a lock in force out of its table.

Since Phase 2 the counts live in the login_throttle table (one row per name or device, never evicted), so the
protection holds by construction; these tests keep proving it, and that what is stored is not the typed name."""

from __future__ import annotations

import dataclasses

import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import LoginThrottle
from app.services import login_limits as ll


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture()
def throttle(monkeypatch, client):  # client: the app has created its tables
    clock = Clock()
    monkeypatch.setattr(ll, "_now", clock)
    monkeypatch.setattr(ll, "settings", dataclasses.replace(settings, login_max_failures_per_account=3, login_max_failures_per_device=3, login_cooldown_seconds=60))
    ll.reset()
    yield clock
    ll.reset()


def _lock(name):
    for _ in range(3):
        try:
            ll.start(name, None)
        except ll.Throttled:
            pass
    with pytest.raises(ll.Throttled):
        ll.check(name, None)


def _flood(count):
    for i in range(count):
        ll.start(f"junk-{i}", None)


def test_a_lock_survives_a_flood_of_junk_names(throttle):
    _lock("u_meera")
    _flood(50)  # many times the table size
    with pytest.raises(ll.Throttled):
        ll.check("u_meera", None)
    with pytest.raises(ll.Throttled):
        ll.start("u_meera", None)


def test_every_lock_is_kept_however_many_are_in_force(throttle):
    for i in range(20):
        _lock(f"locked-{i}")
    for i in range(20):
        with pytest.raises(ll.Throttled):
            ll.check(f"locked-{i}", None)


def test_a_lock_that_has_ended_lets_the_name_try_again(throttle):
    _lock("u_meera")
    throttle.now += 3600  # the cooldown is long over
    _flood(50)
    ll.check("u_meera", None)
    ll.start("u_meera", None)


def test_the_table_holds_keyed_hashes_never_the_names_typed(throttle):
    _flood(5)
    _lock("u_meera")
    with SessionLocal() as db:
        rows = db.query(LoginThrottle).all()
    assert len(rows) == 6 and {row.kind for row in rows} == {"account"}
    assert all(len(row.key_hash) == 32 and b"junk" not in row.key_hash and b"meera" not in row.key_hash for row in rows)


def test_trusted_browsers_have_the_same_protection(throttle):
    for _ in range(3):
        try:
            ll.start("u_meera", "nonce-1")
        except ll.Throttled:
            pass
    for i in range(50):
        ll.start("someone", f"nonce-junk-{i}")
    with pytest.raises(ll.Throttled):
        ll.check("u_meera", "nonce-1")


def test_the_cooldown_and_limit_are_unchanged(throttle):
    for _ in range(2):
        ll.start("u_x", None)
    ll.check("u_x", None)  # two failures, limit three: not locked yet
    ll.start("u_x", None)  # the third is counted, and locks
    with pytest.raises(ll.Throttled) as info:
        ll.check("u_x", None)
    assert info.value.retry_after == 61
    throttle.now += 61
    ll.check("u_x", None)  # the lock ends by itself
