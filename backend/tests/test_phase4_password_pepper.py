"""Phase 4, task 2: password pepper (services/password_pepper.py, app/password_pepper.py).

The Argon2id hash is stored encrypted under a key outside the database, bound to the account; off while no key is
set; key ids, rotation and an operator command that seals and unseals (the recovery path); fails closed.
"""

from __future__ import annotations

import base64
import dataclasses
import os

import pytest

from app import password_pepper as pepper_cli
from app.config import settings
from app.db import SessionLocal
from app.models import StaffUser
from app.services import auth, login_limits, password_pepper

from .helpers import JUNIOR, SENIOR
from .test_phase2_mfa_and_accounts import PASSWORD, browser, sign_in  # noqa: F401 (fixtures)

K1, K2 = (base64.b64encode(os.urandom(32)).decode() for _ in range(2))


@pytest.fixture(autouse=True)
def _fresh(client):
    login_limits.reset()
    yield
    login_limits.reset()


def pepper(monkeypatch, key="", key_id="p1", previous="", required=False):
    monkeypatch.setattr(password_pepper, "settings", dataclasses.replace(
        settings, password_pepper_key=key, password_pepper_key_id=key_id, password_pepper_previous_keys=previous,
        password_pepper_required=required))


def stored(user_id):
    with SessionLocal() as db:
        return db.get(StaffUser, user_id).password_hash


def set_password(user_id):
    with SessionLocal() as db:
        auth.set_password(db, user_id, PASSWORD)


def signs_in(browser, user_id=SENIOR, password=PASSWORD):
    login_limits.reset()
    return "user" in sign_in(browser(), user_id, password).json()


def test_off_by_default_hashes_are_plain_argon2(browser):
    assert not password_pepper.enabled()
    assert stored(SENIOR).startswith("$argon2id$") and signs_in(browser)


def test_on_hashes_are_sealed_and_bound_to_the_account(monkeypatch, browser):
    pepper(monkeypatch, K1)
    set_password(SENIOR)
    sealed = stored(SENIOR)
    assert sealed.startswith("pep1$p1$") and "argon2" not in sealed
    assert signs_in(browser) and not signs_in(browser, password="not-the-password-1")
    with SessionLocal() as db:  # moved to another account it opens for nobody
        db.get(StaffUser, JUNIOR).password_hash = sealed
        db.commit()
    assert password_pepper.unseal(JUNIOR, sealed) is None and not signs_in(browser, JUNIOR)


def test_a_plain_hash_still_signs_in_and_is_sealed_then(monkeypatch, browser):
    assert stored(SENIOR).startswith("$argon2id$")
    pepper(monkeypatch, K1)
    assert signs_in(browser)
    assert stored(SENIOR).startswith("pep1$p1$") and signs_in(browser)


def test_without_its_key_a_sealed_hash_never_matches(monkeypatch, browser):
    pepper(monkeypatch, K1)
    set_password(SENIOR)
    pepper(monkeypatch, "")  # key gone
    assert not signs_in(browser)
    pepper(monkeypatch, K2)  # a different key under the same id
    assert not signs_in(browser)
    pepper(monkeypatch, K2, "p2")  # no key with the sealed id
    assert not signs_in(browser)


def test_rotation_keeps_signing_in_and_the_command_re_seals(monkeypatch, browser):
    pepper(monkeypatch, K1)
    set_password(SENIOR)
    pepper(monkeypatch, K2, "p2", previous=f"p1:{K1}")
    assert password_pepper.needs_reseal(stored(SENIOR))
    with SessionLocal() as db:
        assert pepper_cli.convert(db, "seal")["changed"] >= 1
        assert pepper_cli.status(db)["sealed:p2"] >= 1 and "sealed:p1" not in pepper_cli.status(db)
    pepper(monkeypatch, K2, "p2")  # the old key retired
    assert stored(SENIOR).startswith("pep1$p2$") and signs_in(browser)


def test_seal_and_unseal_every_hash_is_the_recovery_path(monkeypatch, browser):
    pepper(monkeypatch, K1)
    with SessionLocal() as db:
        before = {r.id: r.password_hash for r in pepper_cli._rows(db)}
        pepper_cli.convert(db, "seal")
        counts = pepper_cli.status(db)
    assert set(counts) == {"sealed:p1"} and counts["sealed:p1"] == len(before)
    assert signs_in(browser)
    with SessionLocal() as db:
        pepper_cli.convert(db, "unseal")
        after = {r.id: r.password_hash for r in pepper_cli._rows(db)}
    assert after == before  # exactly the original Argon2id hashes back
    pepper(monkeypatch, "")
    assert signs_in(browser)


def test_a_hash_that_cannot_be_opened_is_reported_and_left_alone(monkeypatch):
    pepper(monkeypatch, K1)
    set_password(SENIOR)
    sealed = stored(SENIOR)
    pepper(monkeypatch, K2, "p2")
    with SessionLocal() as db:
        assert pepper_cli.convert(db, "seal")["cannot_open"] == 1
    assert stored(SENIOR) == sealed  # never overwritten


def test_the_command_refuses_to_seal_without_a_key(capsys):
    assert pepper_cli.main(["seal"]) == 1
    assert pepper_cli.main(["rotate"]) == 2


def test_startup_fails_closed_and_never_names_a_key():
    base = dataclasses.replace(settings, password_pepper_key="", password_pepper_required=True)
    assert password_pepper.config_problems(base) == ["PASSWORD_PEPPER_REQUIRED is set but PASSWORD_PEPPER_KEY is not"]
    bad = dataclasses.replace(settings, password_pepper_key="not-base64-of-32-bytes")
    [problem] = password_pepper.config_problems(bad)
    assert "PASSWORD_PEPPER_KEY" in problem and "not-base64" not in problem
    assert password_pepper.config_problems(dataclasses.replace(settings, password_pepper_key=K1)) == []


def test_a_kms_provider_plugs_in(monkeypatch, browser):
    class FakeKms:
        def current(self):
            return "kms1", b"k" * 32

        def get(self, key_id):
            return b"k" * 32 if key_id == "kms1" else None

    monkeypatch.setattr(password_pepper, "_provider", FakeKms())
    set_password(SENIOR)
    assert stored(SENIOR).startswith("pep1$kms1$") and signs_in(browser)
