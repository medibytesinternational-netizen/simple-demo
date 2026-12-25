"""Phase 4, task 1: suspicious-login detection, log only (services/security_alerts.py).

Alerts on many failures for one name, password spraying across names, bursts of MFA failures and every passkey
counter rollback; database counters shared by workers; one alert per window; never blocks or locks anyone.
"""

from __future__ import annotations

import dataclasses
import threading

import pytest
from sqlalchemy import text

from app.config import settings
from app.db import SessionLocal
from app.models import SecurityAlertCounter
from app.services import login_limits, security_alerts, security_events

from .helpers import SENIOR
from .test_phase2_mfa_and_accounts import PASSWORD, browser, events, sign_in  # noqa: F401 (fixtures)

T0 = 1_900_000_000.0


@pytest.fixture(autouse=True)
def _fresh(client, monkeypatch):
    security_alerts.flush()
    login_limits.reset()
    security_events.reset()
    with SessionLocal() as db:
        db.execute(text("DELETE FROM security_alert_counters"))
        db.commit()
    clock = {"now": T0}
    monkeypatch.setattr(security_alerts, "_now", lambda: clock["now"])
    yield clock
    security_alerts.flush()
    login_limits.reset()


def thresholds(monkeypatch, **changes):
    monkeypatch.setattr(security_alerts, "settings", dataclasses.replace(settings, **changes))


def alerts(events, rule=None):
    security_alerts.flush()
    return [e for e in events() if e["event"] == "alert" and (rule is None or e["rule"] == rule)]


def test_provisional_defaults():
    assert (settings.alert_account_failures, settings.alert_account_window_seconds) == (10, 900)
    assert (settings.alert_spray_names, settings.alert_spray_window_seconds) == (20, 600)
    assert (settings.alert_mfa_failures, settings.alert_mfa_window_seconds) == (5, 600)


def test_ten_failed_sign_ins_for_one_account_alert_once_and_never_block(browser, events):
    page = browser()
    codes = [sign_in(page, SENIOR, "wrong-password-x").status_code for _ in range(12)]
    assert set(codes) <= {401, 429}  # exactly the throttle's answers: detection adds no lock of its own
    [alert] = alerts(events, "account_failures")
    # The 10th attempt was refused by the throttle, which never looks the account up: the alert names the typed
    # name's fingerprint, the same one the failed sign-ins carry (and their account id).
    failed = [e for e in events() if e["event"] == security_events.SIGN_IN_FAILED]
    assert {e["name_fp"] for e in failed} == {alert["name_fp"]} and {e["account"] for e in failed} == {SENIOR}
    assert alert.get("account") is None and alert["count"] == 10 and alert["threshold"] == 10
    assert alert["mode"] == "log_only" and alert["severity"] == "high" and alert["window_seconds"] == 900
    assert alert["request_id"]  # the request that crossed the threshold, carried through the queue
    assert SENIOR not in alert["name_fp"]
    with SessionLocal() as db:  # only the keyed fingerprint is stored, never the typed name
        assert all(SENIOR not in row.subject for row in db.query(SecurityAlertCounter))
    login_limits.reset()  # the throttle's own cooldown over: the right password signs in as before
    assert "user" in sign_in(browser(), SENIOR).json()


def test_failures_age_out_and_a_new_window_can_alert_again(events, _fresh):
    for _ in range(9):
        security_alerts.failed_sign_in("fp-one")
    _fresh["now"] = T0 + 901  # the first nine are outside the 15-minute window now
    security_alerts.failed_sign_in("fp-one")
    assert alerts(events) == []
    for _ in range(9):
        security_alerts.failed_sign_in("fp-one")
    assert len(alerts(events, "account_failures")) == 1
    for _ in range(20):  # a flood inside the same window: still one alert
        security_alerts.failed_sign_in("fp-one")
    assert len(alerts(events, "account_failures")) == 1
    _fresh["now"] = T0 + 901 + 901
    for _ in range(10):
        security_alerts.failed_sign_in("fp-one")
    assert len(alerts(events, "account_failures")) == 2


def test_password_spraying_across_twenty_names(events, _fresh):
    for n in range(19):
        security_alerts.failed_sign_in(f"fp-{n}")
    assert alerts(events) == []
    security_alerts.failed_sign_in("fp-19")
    [alert] = alerts(events, "password_spraying")
    assert alert["names"] == 20 and alert["threshold"] == 20 and alert["window_seconds"] == 600
    for n in range(20, 40):  # suppressed for the rest of the window
        security_alerts.failed_sign_in(f"fp-{n}")
    assert len(alerts(events, "password_spraying")) == 1
    assert alerts(events, "account_failures") == []  # one failure per name: no per-name alert


def test_spraying_counts_only_names_that_failed_within_the_window(events, _fresh):
    for n in range(15):
        security_alerts.failed_sign_in(f"old-{n}")
    _fresh["now"] = T0 + 601
    for n in range(10):
        security_alerts.failed_sign_in(f"new-{n}")
    assert alerts(events, "password_spraying") == []


def test_mfa_failure_burst_alerts_once(events):
    for _ in range(4):
        security_events.record_account_event(security_events.MFA_FAILED, account=SENIOR, status=400)
    assert alerts(events) == []
    for _ in range(5):
        security_events.record_account_event(security_events.MFA_FAILED, account=SENIOR, status=400)
    [alert] = alerts(events, "mfa_failures")
    assert alert["account"] == SENIOR and alert["count"] == 5 and alert["threshold"] == 5


def test_every_passkey_counter_rollback_alerts(events):
    for _ in range(2):
        security_events.record_account_event(security_events.PASSKEY_COUNTER_ROLLBACK, account=SENIOR, status=400)
    rollbacks = alerts(events, "passkey_counter_rollback")
    assert len(rollbacks) == 2 and all(a["severity"] == "critical" and a["account"] == SENIOR for a in rollbacks)


def test_thresholds_are_configurable_and_zero_turns_a_rule_off(monkeypatch, events):
    thresholds(monkeypatch, alert_account_failures=3, alert_spray_names=0, alert_mfa_failures=0)
    for n in range(3):
        security_alerts.failed_sign_in("fp-x")
        security_alerts.failed_sign_in(f"fp-{n}")
        security_alerts.mfa_failed(SENIOR)
    assert [a["rule"] for a in alerts(events)] == ["account_failures"]


def test_a_sign_in_never_waits_for_detection(monkeypatch, browser):
    """Detection is queued: a stuck detector does not slow or block the sign-in path."""
    gate = threading.Event()
    monkeypatch.setattr(security_alerts, "_failed_sign_in", lambda *args: gate.wait(5))
    try:
        assert sign_in(browser(), SENIOR, "wrong-password-x").status_code == 401
        assert "user" in sign_in(browser(), SENIOR).json()
    finally:
        gate.set()
        security_alerts.flush()


def test_settings_parse_zero_and_reject_junk():
    from app.config import _non_negative_int

    assert _non_negative_int("0", 10) == 0 and _non_negative_int("7", 10) == 7
    assert _non_negative_int("-1", 10) == 10 and _non_negative_int("x", 10) == 10 and _non_negative_int(None, 10) == 10


def test_workers_share_counts_and_only_one_writes_the_alert(events):
    """Eight workers' worth of concurrent failures for one name: every one counted, exactly one alert."""
    security_alerts.flush()
    start = threading.Barrier(8)

    def worker():
        start.wait()
        for _ in range(5):  # each thread stands for another worker process's detector
            security_alerts._failed_sign_in("fp-shared", None, T0)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with SessionLocal() as db:
        row = db.query(SecurityAlertCounter).filter_by(rule="sign_in_failed", subject="fp-shared").one()
    assert row.failures == 40
    assert len(alerts(events, "account_failures")) == 1


def test_the_alert_claim_is_taken_by_one_session_only():
    with SessionLocal() as first, SessionLocal() as second:
        assert security_alerts._claim(first, "account_failures", "fp-race", 900, T0)
        first.commit()
        assert not security_alerts._claim(second, "account_failures", "fp-race", 900, T0)
        second.commit()


def test_a_broken_detector_never_changes_a_sign_in(monkeypatch, browser, events):
    def broken():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(security_alerts, "SessionLocal", broken)
    assert sign_in(browser(), SENIOR, "wrong-password-x").status_code == 401
    assert "user" in sign_in(browser(), SENIOR).json()
    security_alerts.flush()
    assert [e["event"] for e in events()] == [security_events.SIGN_IN_FAILED]
