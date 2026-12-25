"""Follow-ups from the code audit of f09b6c9:

1. Wrong passwords typed at the sign-in screen by anyone must not lock a signed-in person out of re-authentication
   (and so password change, second-factor management and Admin recovery): those checks have their own counter.
2. The failure count must keep climbing across cooldowns, not start again the moment the longest one ends.
3. An automatic security check (a passkey blocked for review) must not be shown as done by the server operator.
"""

from __future__ import annotations

import dataclasses
import threading
from types import SimpleNamespace

import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import LoginThrottle, PasswordResetCode, UserNotice
from app.services import login_limits as ll
from app.services import passkeys, user_notices

from .helpers import ADMIN, NURSE, SENIOR
from .test_phase2_mfa_and_accounts import (CSRF, NEW_PASSWORD, PASSWORD, _issue, _use, browser, reauth,  # noqa: F401
                                           sign_in, signed_in)

WRONG = "wrong-password-123"


@pytest.fixture(autouse=True)
def _fresh_counts(client):  # each test starts with no sign-in counts or reset codes, whatever ran before it
    ll.reset()
    yield
    ll.reset()
    with SessionLocal() as db:
        db.query(PasswordResetCode).delete()
        db.commit()


# ---------- 1. signed-in checks have their own counter ----------

def test_wrong_sign_ins_by_someone_else_do_not_block_the_signed_in_person(browser):
    page = signed_in(browser, SENIOR)
    stranger = browser()
    for _ in range(settings.login_max_failures_per_account):
        assert sign_in(stranger, SENIOR, WRONG).status_code == 401
    assert sign_in(stranger, SENIOR).status_code == 429  # the public sign-in counter is still enforced
    assert page.post("/api/auth/reauth", json={"password": PASSWORD}, headers=CSRF).status_code == 200
    wrong_current = page.post("/api/auth/password", json={"current_password": WRONG, "new_password": PASSWORD * 2},
                              headers=CSRF)
    assert wrong_current.status_code == 400  # checked, not throttled


def test_guessing_from_an_open_session_is_still_throttled_and_leaves_sign_in_alone(browser):
    page = signed_in(browser, SENIOR)
    answers = [page.post("/api/auth/reauth", json={"password": f"{WRONG}-{i}"}, headers=CSRF).status_code
               for i in range(settings.login_max_failures_per_account + 2)]
    assert answers.count(400) == settings.login_max_failures_per_account and answers[-1] == 429
    assert sign_in(browser(), SENIOR).status_code == 200  # a session's guesses do not lock the sign-in screen


def test_the_signed_in_key_cannot_be_reached_by_a_typed_name(client):
    signed = ll._key_hash(ll.SIGNED_IN, SENIOR)
    for typed in (SENIOR, f"{ll.SIGNED_IN}\n{SENIOR}", f"{ll.SIGNED_IN}\\n{SENIOR}"):
        assert ll._key_hash(ll.ACCOUNT, typed) != signed


# ---------- 1b. reset-code attempts have their own counter ----------

def test_wrong_sign_ins_by_someone_else_do_not_block_a_valid_reset_code(browser):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    stranger = browser()
    for _ in range(settings.login_max_failures_per_account):
        assert sign_in(stranger, NURSE, WRONG).status_code == 401
    assert sign_in(stranger, NURSE).status_code == 429  # sign-in is still locked
    assert _use(browser(), NURSE, code).status_code == 200
    assert sign_in(browser(), NURSE, NEW_PASSWORD).status_code == 429  # the reset does not lift the sign-in lock


def test_reset_code_guesses_are_throttled_on_their_own(browser):
    code = _issue(signed_in(browser, ADMIN), NURSE)
    page = browser()
    answers = [_use(page, NURSE, f"WRONG-CODE-{i:04d}").status_code for i in range(settings.login_max_failures_per_account + 2)]
    assert answers.count(400) == settings.login_max_failures_per_account and answers[-1] == 429
    assert _use(page, NURSE, code).status_code == 429  # even the right code waits out the cooldown
    assert sign_in(browser(), NURSE).status_code == 200  # reset guesses do not lock sign-in
    assert ll._key_hash(ll.RESET, NURSE) not in {ll._key_hash(ll.ACCOUNT, NURSE), ll._key_hash(ll.SIGNED_IN, NURSE)}


# ---------- 2. the count survives the longest cooldown ----------

class Clock:
    now = 10_000.0

    def __call__(self):
        return self.now


@pytest.fixture()
def clock(monkeypatch, client):
    fake = Clock()
    monkeypatch.setattr(ll, "_now", fake)
    monkeypatch.setattr(ll, "settings", dataclasses.replace(settings, login_max_failures_per_account=3,
                                                            login_cooldown_seconds=60))
    ll.reset()
    yield fake
    ll.reset()


def _row(name: str) -> LoginThrottle:
    with SessionLocal() as db:
        return db.query(LoginThrottle).filter(LoginThrottle.key_hash == ll._key_hash(ll.ACCOUNT, name)).one()


def _fail_until_capped(clock, name: str) -> None:
    """Fail, wait out each cooldown, fail again, until the cooldown reaches the 15-minute cap."""
    while True:
        ll.start(name, None)
        row = _row(name)
        if row.locked_until - clock.now >= ll.MAX_COOLDOWN_SECONDS:
            return
        clock.now = max(clock.now, row.locked_until)


def test_the_count_keeps_climbing_when_the_longest_cooldown_ends(clock):
    _fail_until_capped(clock, "u_target")
    capped = _row("u_target").failures
    for wait in (0, 1, 1):  # several cap-length cooldowns in a row: exactly at the lock's end, and just after
        clock.now = _row("u_target").locked_until + wait
        ll.start("u_target", None)
        row = _row("u_target")
        assert row.failures == capped + 1 and row.locked_until - clock.now == ll.MAX_COOLDOWN_SECONDS
        capped = row.failures
    with pytest.raises(ll.Throttled):  # and nothing gets in while it is locked
        ll.start("u_target", None)


def test_failures_are_forgotten_only_after_a_quiet_window_after_the_lock(clock):
    _fail_until_capped(clock, "u_target")
    capped = _row("u_target").failures
    clock.now = _row("u_target").locked_until + ll.WINDOW_SECONDS  # boundary: not yet a full quiet window
    ll.start("u_target", None)
    assert _row("u_target").failures == capped + 1
    clock.now = _row("u_target").locked_until + ll.WINDOW_SECONDS + 1
    ll.start("u_target", None)
    assert _row("u_target").failures == 1  # a real person who stopped long enough starts afresh


def test_a_few_failures_with_no_lock_are_still_forgotten_after_the_window(clock):
    ll.start("u_target", None)
    clock.now += ll.WINDOW_SECONDS + 1
    ll.start("u_target", None)
    assert _row("u_target").failures == 1


def test_attempts_racing_at_the_end_of_the_longest_cooldown_get_one_guess(clock):
    _fail_until_capped(clock, "u_target")
    capped = _row("u_target").failures
    clock.now = _row("u_target").locked_until + 1
    gate, outcomes = threading.Barrier(5), []

    def attempt():
        gate.wait()
        try:
            ll.start("u_target", None)
            outcomes.append("counted")
        except ll.Throttled:
            outcomes.append("throttled")

    threads = [threading.Thread(target=attempt) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("counted") == 1 and _row("u_target").failures == capped + 1


# ---------- 3. automatic actions are not the operator's ----------

@pytest.fixture()
def notices_on(monkeypatch, client):
    monkeypatch.setattr(user_notices, "settings", dataclasses.replace(settings, user_notices="on"))
    with SessionLocal() as db:
        db.query(UserNotice).delete()
        db.commit()
    yield
    with SessionLocal() as db:
        db.query(UserNotice).delete()
        db.commit()


def test_a_passkey_blocked_by_the_counter_check_is_shown_as_automatic(notices_on):
    with SessionLocal() as db:
        passkeys._block_for_review(db, SimpleNamespace(id="pk_absent", user_id=SENIOR), 5, 3)
    with SessionLocal() as db:
        (notice,) = user_notices.open_for(db, SENIOR)
        stored = db.query(UserNotice).one()
    assert notice["kind"] == "passkey_blocked_for_review" and stored.actor is None
    assert "operator" not in notice["text"] and "automatically" in notice["text"]


@pytest.mark.parametrize("actor_name, expected", [("Operator command line", "operator"), ("Session check", None),
                                                  ("Passkey counter check", None), (None, None)])
def test_only_the_operator_commands_count_as_the_operator(notices_on, actor_name, expected):
    with SessionLocal() as db:
        user_notices.on_audit(db, "password_change", SENIOR, "system", None, actor_name)
        db.flush()
        assert db.query(UserNotice).one().actor == expected
        db.rollback()
