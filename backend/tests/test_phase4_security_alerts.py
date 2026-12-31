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
    monkeypatch.setattr(security_alerts, "_reported_at", {"losses": float("-inf"), "errors": float("-inf")})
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
    # the worker merges what arrives before it runs, so the count is the true total when it fired: 10 to 12 of the 12
    assert alert.get("account") is None and 10 <= alert["count"] <= 12 and alert["threshold"] == 10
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
    # repeats within a second are applied together (N1), so the alert reports the true total seen when it fired
    assert alert["account"] == SENIOR and 5 <= alert["count"] <= 9 and alert["threshold"] == 5


def test_every_passkey_counter_rollback_alerts(events):
    for _ in range(2):
        security_events.record_account_event(security_events.PASSKEY_COUNTER_ROLLBACK, account=SENIOR, status=400)
    rollbacks = alerts(events, "passkey_counter_rollback")
    assert len(rollbacks) == 2 and all(a["severity"] == "critical" and a["account"] == SENIOR for a in rollbacks)


def test_break_glass_frequency_is_off_until_a_threshold_is_agreed(events):
    assert settings.alert_break_glass_count == 0 and settings.alert_break_glass_window_seconds == 86400
    for _ in range(10):
        security_alerts.break_glass(SENIOR, 30)
    assert [a["rule"] for a in alerts(events)] == ["break_glass"] * 10
    with SessionLocal() as db:  # nothing is even counted while off
        assert db.query(SecurityAlertCounter).filter_by(rule=security_alerts.BREAK_GLASS_DECLARED).count() == 0


def test_break_glass_frequency_alerts_once_per_person_and_window(monkeypatch, events, _fresh):
    thresholds(monkeypatch, alert_break_glass_count=3, alert_break_glass_window_seconds=3600)
    for _ in range(2):
        security_alerts.break_glass(SENIOR, 30)
        security_alerts.break_glass("u_other", 30)
    assert alerts(events, "break_glass_frequency") == []
    for _ in range(3):
        security_alerts.break_glass(SENIOR, 30)
    [alert] = alerts(events, "break_glass_frequency")
    assert alert["account"] == SENIOR and 3 <= alert["count"] <= 5 and alert["threshold"] == 3
    assert alert["severity"] == "high" and alert["mode"] == "log_only" and "patient" not in str(alert)
    _fresh["now"] += 3601  # a new window starts counting again
    for _ in range(2):
        security_alerts.break_glass(SENIOR, 30)
    assert len(alerts(events, "break_glass_frequency")) == 1
    security_alerts.break_glass(SENIOR, 30)
    assert len(alerts(events, "break_glass_frequency")) == 2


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
    monkeypatch.setattr(security_alerts, "RETRY_DELAYS", (0, 0, 0))
    assert sign_in(browser(), SENIOR, "wrong-password-x").status_code == 401
    assert "user" in sign_in(browser(), SENIOR).json()
    security_alerts.flush()
    logged = events()
    assert logged[0]["event"] == security_events.SIGN_IN_FAILED
    # the raw event is kept; the lost detection is reported, not silent (N1)
    assert {e["rule"] for e in logged[1:]} == {"alert_detection_error", "alert_events_dropped"}


# --- N1: alert worker reliability (saturation, database failure and recovery, worker restart) ---------------------


def test_a_flood_on_one_account_is_merged_not_dropped(monkeypatch, events):
    """Ten thousand failures for one name in one second take one pending slot and are all counted."""
    thresholds(monkeypatch, alert_spray_names=0)
    gate = threading.Event()
    real = security_alerts._failed_sign_in
    monkeypatch.setattr(security_alerts, "_failed_sign_in", lambda *a: (gate.wait(5), real(*a)))
    security_alerts.failed_sign_in("fp-warmup")  # occupies the worker, so the flood waits in the pending map
    for _ in range(10_000):
        security_alerts.failed_sign_in("fp-flood")
    assert security_alerts.pending() <= 2
    gate.set()
    [alert] = alerts(events, "account_failures")
    with SessionLocal() as db:
        assert db.query(SecurityAlertCounter).filter_by(rule="sign_in_failed", subject="fp-flood").one().failures == 10_000
    assert alert["name_fp"] == "fp-flood" and alert["count"] == 10_000
    assert alerts(events, "alert_events_dropped") == []


def test_saturation_is_bounded_and_every_drop_is_reported(monkeypatch, events):
    monkeypatch.setattr(security_alerts, "MAX_PENDING", 5)
    gate = threading.Event()
    monkeypatch.setattr(security_alerts, "_failed_sign_in", lambda *a: gate.wait(5))
    security_alerts.failed_sign_in("fp-busy")
    for n in range(12):
        security_alerts.failed_sign_in(f"fp-{n}")  # distinct names: cannot be merged
    assert security_alerts.pending() <= 5
    gate.set()
    reports = alerts(events, "alert_events_dropped")  # the first at once, the rest within a minute (here: at flush)
    assert all(r["severity"] == "high" for r in reports) and sum(r["total"] for r in reports) >= 7
    assert {k for r in reports for k in r["counts"]} == {"overflow:<lambda>"}
    assert "fp-" not in str(reports)  # no subject, name fingerprint or patient in a loss report


def test_a_database_outage_is_retried_then_recovers_without_loss(monkeypatch, events):
    thresholds(monkeypatch, alert_account_failures=3, alert_spray_names=0)
    monkeypatch.setattr(security_alerts, "RETRY_DELAYS", (0.05, 0.05, 0.05))
    real, calls = security_alerts.SessionLocal, {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] <= 2:  # down for the first two attempts, then back
            raise RuntimeError("database unavailable")
        return real()

    monkeypatch.setattr(security_alerts, "SessionLocal", flaky)
    for _ in range(3):
        security_alerts.failed_sign_in("fp-outage")
    [alert] = alerts(events, "account_failures")
    assert alert["count"] == 3
    errors = alerts(events, "alert_detection_error")
    assert sum(e["counts"]["RuntimeError"] for e in errors) == 2 and "database unavailable" not in str(errors)
    assert alerts(events, "alert_events_dropped") == []
    with SessionLocal() as db:  # applied once: the retry did not double-count
        assert db.query(SecurityAlertCounter).filter_by(rule="sign_in_failed", subject="fp-outage").one().failures == 3


def test_a_long_outage_drops_after_the_retries_and_says_so(monkeypatch, events):
    monkeypatch.setattr(security_alerts, "RETRY_DELAYS", (0, 0, 0))

    def broken():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(security_alerts, "SessionLocal", broken)
    for _ in range(4):
        security_alerts.mfa_failed(SENIOR)
    [report] = alerts(events, "alert_events_dropped")
    assert report["counts"] == {"failed:_mfa_failed": 4} and SENIOR not in str(report)  # four merged: one entry
    errors = alerts(events, "alert_detection_error")
    assert sum(e["counts"]["RuntimeError"] for e in errors) == 4  # the first try and three retries; flush() does not hang


def test_loss_reports_are_rate_limited(monkeypatch, events, _fresh):
    for _ in range(3):
        security_alerts._tally("losses", "overflow:x")
    assert len([e for e in events() if e.get("rule") == "alert_events_dropped"]) == 1  # the first straight away
    security_alerts._report()
    assert len([e for e in events() if e.get("rule") == "alert_events_dropped"]) == 1  # the rest wait a minute
    _fresh["now"] += security_alerts.REPORT_EVERY
    security_alerts._report()
    reports = [e for e in events() if e.get("rule") == "alert_events_dropped"]
    assert len(reports) == 2 and reports[1]["total"] == 2


def test_a_dead_worker_is_restarted_and_pending_counts_survive(monkeypatch, events):
    thresholds(monkeypatch, alert_account_failures=2, alert_spray_names=0)
    gate = threading.Event()
    with pytest.MonkeyPatch.context() as stuck:
        stuck.setattr(security_alerts, "_run", lambda: gate.wait(5))  # a worker that never processes anything
        with security_alerts._cv:
            security_alerts._worker = None  # the real one is idle; this stands in for its death
        security_alerts.failed_sign_in("fp-restart")
        security_alerts.failed_sign_in("fp-restart")
        assert security_alerts.pending() == 1
    gate.set()
    security_alerts._worker.join(5)  # the stand-in worker has now died
    [alert] = alerts(events, "account_failures")  # flush() starts a new worker, which applies the kept counts
    assert alert["name_fp"] == "fp-restart" and alert["count"] == 2
