"""Phase 3 D: passkeys (WebAuthn) as a second factor after the password.

A software authenticator below makes real WebAuthn responses (P-256 key, CBOR attestation object "none", signed
assertions), so every check runs through the real library: challenge, origin, RP ID, signature, counter. Test-only
keys are generated per run; none is a real credential."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import timedelta
import os
import struct

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import delete, text, update

import app.routes.accounts as accounts_routes
import app.routes.auth as auth_routes
from app.config import Settings, settings
from app.db import SessionLocal
from app.main import app
from app.models import (AuditEntry, MfaBackupCode, MfaFactor, PasskeyChallenge, PasskeyCredential, PasskeyException,
                        UserSession)
from app.services import auth, breached_passwords, identity, login_limits, mfa, passkeys, security_events

from .helpers import ADMIN, JUNIOR, SENIOR
from .test_phase2_mfa_and_accounts import PASSWORD, TEST_MFA_KEY, code_now, enrol, reauth, sign_in, signed_in

CSRF = {"X-Requested-With": "MediBytes"}
RP_ID = "localhost"
ORIGIN = "http://localhost:5173"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SoftKey:
    """A software passkey. counting=False keeps the signature counter at 0, as many real passkeys do."""

    def __init__(self, *, counting: bool = True, attachment: str | None = "cross-platform"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(32)
        self.counting, self.count, self.attachment = counting, 0, attachment

    def _cose(self) -> bytes:
        numbers = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})

    @staticmethod
    def _client(kind: str, options: dict, origin: str) -> bytes:
        return json.dumps({"type": kind, "challenge": options["challenge"], "origin": origin, "crossOrigin": False}).encode()

    def create(self, options: dict, *, origin: str = ORIGIN, rp_id: str = RP_ID, transports=("usb",)) -> dict:
        client = self._client("webauthn.create", options, origin)
        auth_data = (hashlib.sha256(rp_id.encode()).digest() + bytes([0x41]) + struct.pack(">I", 0) + bytes(16)
                     + struct.pack(">H", len(self.credential_id)) + self.credential_id + self._cose())
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        credential = {"id": b64(self.credential_id), "rawId": b64(self.credential_id), "type": "public-key",
                      "response": {"clientDataJSON": b64(client), "attestationObject": b64(attestation),
                                   "transports": list(transports)},
                      "clientExtensionResults": {}}
        if self.attachment:
            credential["authenticatorAttachment"] = self.attachment
        return credential

    def get(self, options: dict, *, origin: str = ORIGIN, rp_id: str = RP_ID, count: int | None = None,
            signer=None) -> dict:
        if count is None:
            self.count += 1 if self.counting else 0
            count = self.count
        client = self._client("webauthn.get", options, origin)
        auth_data = hashlib.sha256(rp_id.encode()).digest() + bytes([0x01]) + struct.pack(">I", count)
        signature = (signer or self.key).sign(auth_data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.credential_id), "rawId": b64(self.credential_id), "type": "public-key",
                "authenticatorAttachment": self.attachment or "cross-platform",
                "response": {"clientDataJSON": b64(client), "authenticatorData": b64(auth_data),
                             "signature": b64(signature)},
                "clientExtensionResults": {}}


def use_settings(monkeypatch, **changes) -> Settings:
    import dataclasses

    changed = dataclasses.replace(settings, **changes)
    for module in (auth, mfa, passkeys, breached_passwords, auth_routes, accounts_routes):
        monkeypatch.setattr(module, "settings", changed)
    return changed


@pytest.fixture()
def keys_on(monkeypatch):
    return use_settings(monkeypatch, mfa_mode="log", mfa_required_roles=frozenset(), mfa_encryption_key=TEST_MFA_KEY,
                        mfa_encryption_key_id="test1", passkeys_enabled=True, webauthn_rp_id=RP_ID,
                        webauthn_origins=ORIGIN)


@pytest.fixture(autouse=True)
def _fresh(client):
    login_limits.reset()
    security_events.reset()
    with SessionLocal() as db:  # the demo reset keeps challenges; a test must not count the previous tests' ones
        db.execute(delete(PasskeyChallenge))
        db.commit()
    yield
    login_limits.reset()
    security_events.reset()
    with SessionLocal() as db:
        for model in (PasskeyCredential, PasskeyChallenge, PasskeyException, MfaBackupCode, MfaFactor):
            db.query(model).delete()
        db.commit()


@pytest.fixture()
def browser(client):
    with SessionLocal() as db:
        for user_id in (ADMIN, SENIOR, JUNIOR):
            auth.set_password(db, user_id, PASSWORD)
    return lambda: TestClient(app)


@pytest.fixture()
def events():
    import logging

    lines: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    yield lambda: [json.loads(line) for line in lines]
    security_events.log.removeHandler(handler)


def start_adding(page, code: str | None = None):
    assert reauth(page).status_code == 200
    return page.post("/api/auth/passkeys/options", json={"code": code} if code else None, headers=CSRF)


def add(page, key: SoftKey, code: str | None = None, name: str = "Blue key", **create):
    started = start_adding(page, code)
    assert started.status_code == 200, started.text
    return page.post("/api/auth/passkeys", json={"credential": key.create(started.json()["options"], **create),
                                                 "name": name}, headers=CSRF)


def added(page, key: SoftKey, code: str | None = None) -> dict:
    response = add(page, key, code)
    assert response.status_code == 200, response.text
    return response.json()


def password_step(browser, user_id=SENIOR) -> TestClient:
    page = browser()
    response = sign_in(page, user_id)
    assert response.status_code == 200 and response.json()["mfa"] == "verify", response.text
    return page


def finish_with(page, key: SoftKey, **get):
    options = page.post("/api/auth/login/passkey/options", headers=CSRF)
    assert options.status_code == 200, options.text
    return page.post("/api/auth/login/passkey", json={"credential": key.get(options.json()["options"], **get)},
                     headers=CSRF)


def rows(user_id=SENIOR) -> list[PasskeyCredential]:
    with SessionLocal() as db:
        return db.query(PasskeyCredential).filter(PasskeyCredential.user_id == user_id).all()


def audit(action: str) -> list[AuditEntry]:
    """Oldest first, in audit-chain order (PostgreSQL returns rows in no fixed order without one)."""
    with SessionLocal() as db:
        return db.query(AuditEntry).filter(AuditEntry.action == action).order_by(AuditEntry.seq, AuditEntry.created_at).all()


# ---------- configuration: RP ID and origins only from settings, fail closed ----------

def _problems(**values) -> list[str]:
    import dataclasses

    base = dict(passkeys_enabled=True, medibytes_env="production", webauthn_rp_id="", webauthn_origins="")
    return passkeys.config_problems(dataclasses.replace(settings, **{**base, **values}))


def test_configuration_fails_closed_and_refuses_shared_hosting_names():
    assert passkeys.config_problems(settings) == [] or settings.passkeys_enabled  # off: nothing to check
    assert _problems()  # enabled without RP ID or origins
    assert _problems(webauthn_rp_id="medibytes.example")  # no origin
    assert _problems(webauthn_rp_id="up.railway.app", webauthn_origins="https://up.railway.app")
    assert _problems(webauthn_rp_id="netlify.app", webauthn_origins="https://netlify.app")
    # A site's own name under a hosting platform: only that exact host, never a sibling or a subdomain.
    assert _problems(webauthn_rp_id="mb.up.railway.app", webauthn_origins="https://mb.up.railway.app") == []
    assert _problems(webauthn_rp_id="mb.up.railway.app", webauthn_origins="https://x.mb.up.railway.app")
    assert _problems(webauthn_rp_id="mb.up.railway.app", webauthn_origins="https://other.up.railway.app")
    # A custom domain may serve the app from a subdomain.
    assert _problems(webauthn_rp_id="medibytes.example", webauthn_origins="https://app.medibytes.example") == []
    assert _problems(webauthn_rp_id="medibytes.example", webauthn_origins="https://evil.example")
    assert _problems(webauthn_rp_id="medibytes.example", webauthn_origins="http://app.medibytes.example")  # https only
    assert _problems(webauthn_rp_id="medibytes.example", webauthn_origins="https://app.medibytes.example/path")
    assert _problems(webauthn_rp_id="https://medibytes.example", webauthn_origins="https://medibytes.example")
    assert _problems(webauthn_rp_id="10.0.0.5", webauthn_origins="https://10.0.0.5")
    assert _problems(webauthn_rp_id="localhost", webauthn_origins="https://localhost")  # not in production
    assert _problems(medibytes_env="development", webauthn_rp_id="localhost", webauthn_origins="http://localhost:5173") == []
    assert _problems(medibytes_env="development", webauthn_rp_id="lan.example", webauthn_origins="http://lan.example")


def test_start_up_refuses_enabled_passkeys_without_their_configuration():
    import dataclasses

    from app.config import startup_problems

    problems = startup_problems(dataclasses.replace(settings, passkeys_enabled=True, webauthn_rp_id="", webauthn_origins=""), True)
    assert any("PASSKEYS_ENABLED" in p for p in problems)


def test_the_rp_id_and_origin_never_come_from_the_request(browser, keys_on):
    page = signed_in(browser, SENIOR)
    started = page.post("/api/auth/passkeys/options", headers={**CSRF, "Host": "evil.example", "Origin": "https://evil.example"})
    assert started.status_code == 403  # no recent password yet
    started = start_adding(page)
    assert started.json()["options"]["rp"]["id"] == RP_ID
    forged = SoftKey().create(started.json()["options"], origin="https://evil.example", rp_id="evil.example")
    response = page.post("/api/auth/passkeys", json={"credential": forged}, headers={**CSRF, "Host": "evil.example"})
    assert response.status_code == 400 and rows() == []


# ---------- registration ----------

def test_registering_needs_a_real_session_and_a_recent_password(browser, keys_on, client):
    assert client.post("/api/auth/passkeys/options", headers={**CSRF, "X-User-Id": SENIOR}).status_code == 403
    page = signed_in(browser, SENIOR)
    refused = page.post("/api/auth/passkeys/options", headers=CSRF)
    assert refused.status_code == 403 and refused.headers.get(auth.REAUTH_HEADER) == "required"


def test_the_first_passkey_is_stored_without_key_material_and_issues_backup_codes(browser, keys_on):
    page = signed_in(browser, SENIOR)
    started = start_adding(page)
    options = started.json()["options"]
    assert options["attestation"] == "none"
    assert options["authenticatorSelection"]["residentKey"] == "discouraged"
    assert options["authenticatorSelection"]["authenticatorAttachment"] == "cross-platform"
    assert options["timeout"] == 300000 and SENIOR not in options["user"]["id"]
    key = SoftKey()
    done = page.post("/api/auth/passkeys", json={"credential": key.create(options), "name": "Blue key"}, headers=CSRF)
    assert done.status_code == 200 and len(done.json()["backup_codes"]) == mfa.BACKUP_CODES
    listed = page.get("/api/auth/passkeys").json()["passkeys"]
    assert [(p["name"], p["kind"], p["needs_review"]) for p in listed] == [("Blue key", "security_key_or_phone", False)]
    assert not ({"credential_id", "public_key", "sign_count"} & set(listed[0]))
    [row] = rows()
    assert row.credential_id == key.credential_id and row.status == "active" and row.sign_count == 0
    entry = audit("passkey_registered")[-1]
    assert entry.entity_id == SENIOR and b64(key.credential_id) not in json.dumps(entry.meta, default=str)
    assert page.get("/api/auth/mfa").json()["has_second_factor"] is True


def test_adding_another_needs_a_current_code_and_uses_up_a_backup_code(browser, keys_on):
    page = signed_in(browser, SENIOR)
    codes = added(page, SoftKey())["backup_codes"]
    refused = start_adding(page)
    assert refused.status_code == 400 and "code" in refused.json()["detail"]
    assert start_adding(page, "AAAA-BBBB-CCCC-DDDD").status_code == 400
    assert add(page, SoftKey(), codes[0]).status_code == 200
    assert start_adding(page, codes[0]).status_code == 400  # used up
    assert len(rows()) == 2


def next_step(monkeypatch, steps: int = 1) -> None:
    """Move the authenticator clock on: the step used at enrolment is never accepted again."""
    import time as _time

    monkeypatch.setattr(mfa, "_epoch", lambda: _time.time() + mfa.STEP_SECONDS * steps)


def test_someone_with_an_authenticator_app_adds_a_passkey_with_a_current_code(browser, keys_on, monkeypatch):
    page = signed_in(browser, SENIOR)
    seed, _codes = enrol(page)
    assert start_adding(page).status_code == 400
    next_step(monkeypatch)
    response = add(page, SoftKey(), code_now(seed))
    assert response.status_code == 200 and "backup_codes" not in response.json()  # their codes stay as they were


def test_a_registration_challenge_is_single_use_and_runs_out(browser, keys_on):
    page = signed_in(browser, SENIOR)
    key = SoftKey()
    started = start_adding(page)
    credential = key.create(started.json()["options"])
    with SessionLocal() as db:
        db.execute(update(PasskeyChallenge).values(expires_at=auth._now()))
        db.commit()
    assert page.post("/api/auth/passkeys", json={"credential": credential}, headers=CSRF).status_code == 400
    started = start_adding(page)
    credential = key.create(started.json()["options"])
    with SessionLocal() as db:  # the id lives in the signed cookie; the test reads it from the database
        challenge_id = db.query(PasskeyChallenge.id).filter(PasskeyChallenge.used_at.is_(None),
                                                           PasskeyChallenge.expires_at > auth._now()).scalar()
    assert page.post("/api/auth/passkeys", json={"credential": credential}, headers=CSRF).status_code == 200
    assert reauth(page).status_code == 200
    assert page.post("/api/auth/passkeys", json={"credential": credential}, headers=CSRF).status_code == 400  # replay
    with SessionLocal() as db:  # the same challenge straight at the service: already used
        with pytest.raises(passkeys.PasskeyError):
            passkeys.register(db, identity.DIRECTORY[SENIOR], challenge_id, credential, "again")
    assert len(rows()) == 1


def test_a_challenge_is_bound_to_its_person_and_a_passkey_to_one_account(browser, keys_on):
    senior, junior = signed_in(browser, SENIOR), signed_in(browser, JUNIOR)
    key = SoftKey()
    started = start_adding(senior)
    with SessionLocal() as db:
        challenge_id = db.query(PasskeyChallenge.id).filter(PasskeyChallenge.user_id == SENIOR).scalar()
        with pytest.raises(passkeys.PasskeyError):  # Senior's challenge cannot register a key for Junior
            passkeys.register(db, identity.DIRECTORY[JUNIOR], challenge_id, key.create(started.json()["options"]), "x")
    assert rows(JUNIOR) == []
    # Junior's attempt did not use up Senior's challenge: Senior finishes normally.
    assert senior.post("/api/auth/passkeys", json={"credential": key.create(started.json()["options"])},
                       headers=CSRF).status_code == 200
    taken = add(junior, key)  # the same passkey for a second person
    assert taken.status_code == 400 and "already registered" in taken.json()["detail"]
    assert rows(JUNIOR) == []


def test_a_wrong_origin_or_rp_id_is_refused_at_registration(browser, keys_on):
    page = signed_in(browser, SENIOR)
    assert add(page, SoftKey(), origin="https://evil.example").status_code == 400
    assert add(page, SoftKey(), rp_id="evil.example").status_code == 400
    assert rows() == []


# ---------- shared ward computers ----------

def test_a_passkey_stored_in_the_computer_is_refused_without_an_exception(browser, keys_on, events):
    page = signed_in(browser, SENIOR)
    refused = add(page, SoftKey(attachment="platform"), transports=("internal",))
    assert refused.status_code == 403 and "security key or your phone" in refused.json()["detail"]
    assert add(page, SoftKey(attachment=None)).status_code == 403  # not reported: treated as the computer itself
    assert rows() == []
    assert [e["event"] for e in events()].count(security_events.PASSKEY_POLICY_REFUSED) == 2


def test_an_exception_needs_two_named_approvers_and_is_audited(browser, keys_on, monkeypatch):
    from app import passkey_exception

    monkeypatch.setattr(passkey_exception, "init_db", lambda: None)
    assert passkey_exception.main([SENIOR, "allow", "--it-approver", "A. Lead", "--reason", "own office PC"]) == 1
    assert passkey_exception.main([SENIOR, "allow", "--it-approver", "A. Lead", "--department-approver", "a. lead",
                                   "--reason", "own office PC"]) == 1
    assert passkey_exception.main(["nobody", "allow"]) == 1
    assert passkey_exception.main([SENIOR, "maybe"]) == 2
    assert audit("passkey_exception_granted") == []
    assert passkey_exception.main([SENIOR, "allow", "--it-approver", "A. Lead", "--department-approver", "B. Head",
                                   "--reason", "own office PC"]) == 0
    entry = audit("passkey_exception_granted")[-1]
    assert entry.actor_name == "Operator command line"
    assert {k: entry.meta[k] for k in ("it_approver", "department_approver", "reason")} == {
        "it_approver": "A. Lead", "department_approver": "B. Head", "reason": "own office PC"}

    page, other = signed_in(browser, SENIOR), signed_in(browser, SENIOR)  # two sessions, before any passkey
    started = start_adding(page)
    assert "authenticatorAttachment" not in started.json()["options"]["authenticatorSelection"]
    computer = SoftKey(attachment="platform")
    assert page.post("/api/auth/passkeys", json={"credential": computer.create(started.json()["options"])},
                     headers=CSRF).status_code == 200
    codes_key = SoftKey()

    # Withdrawing removes the passkeys stored in a computer (not the others) and ends every session.
    with SessionLocal() as db:
        db.add(PasskeyCredential(id="k" * 32, user_id=SENIOR, credential_id=codes_key.credential_id, public_key=b"x",
                                 sign_count=0, attachment="cross-platform", name="Key", status="active",
                                 created_at=auth._now()))
        db.commit()
    assert passkey_exception.main([SENIOR, "withdraw", "--reason", "moved to a shared ward"]) == 0
    assert {r.attachment: r.status for r in rows()} == {"platform": "removed", "cross-platform": "active"}
    assert page.get("/api/auth/me").status_code == 401 and other.get("/api/auth/me").status_code == 401
    assert audit("passkey_exception_withdrawn")[-1].meta["passkeys_removed"] == 1


# ---------- signing in with a passkey ----------

def test_a_passkey_finishes_the_pending_sign_in_and_is_recorded(browser, keys_on):
    key = SoftKey()
    added(signed_in(browser, SENIOR), key)
    page = browser()
    first = sign_in(page, SENIOR)
    assert first.json() == {"mfa": "verify", "passkey": True}
    assert page.get("/api/auth/me").status_code == 401  # no session from the password alone
    done = finish_with(page, key)
    assert done.status_code == 200 and done.json()["user"]["id"] == SENIOR
    with SessionLocal() as db:  # by method, not by time: two sign-ins can share a timestamp
        methods = sorted(s.auth_method for s in db.query(UserSession).filter(UserSession.user_id == SENIOR,
                                                                              UserSession.revoked_at.is_(None)))
    assert methods == ["password", "password_passkey"]  # the earlier password session, and this passkey one
    assert audit("sign_in")[-1].meta["method"] == "password_passkey"
    assert rows()[0].sign_count == 1 and rows()[0].last_used_at is not None
    sessions = page.get("/api/auth/sessions").json()["sessions"]
    assert sessions[0]["method"] == "password_passkey"


def test_a_passkey_alone_never_signs_in(browser, keys_on):
    key = SoftKey()
    added(signed_in(browser, SENIOR), key)
    page = browser()
    assert page.post("/api/auth/login/passkey/options", headers=CSRF).status_code == 401
    assert page.post("/api/auth/login/passkey", json={"credential": {}}, headers=CSRF).status_code == 401


def test_a_sign_in_challenge_cannot_be_replayed(browser, keys_on):
    key = SoftKey()
    added(signed_in(browser, SENIOR), key)
    page = password_step(browser)
    options = page.post("/api/auth/login/passkey/options", headers=CSRF).json()["options"]
    response = key.get(options)
    assert page.post("/api/auth/login/passkey", json={"credential": response}, headers=CSRF).status_code == 200
    again = password_step(browser)
    assert again.post("/api/auth/login/passkey/options", headers=CSRF).status_code == 200  # a new challenge in this session
    assert again.post("/api/auth/login/passkey", json={"credential": response}, headers=CSRF).status_code == 401


def test_a_bad_signature_origin_rp_id_or_someone_elses_passkey_is_refused(browser, keys_on, events):
    key, juniors = SoftKey(), SoftKey()
    added(signed_in(browser, SENIOR), key)
    added(signed_in(browser, JUNIOR), juniors)
    for get in ({"signer": ec.generate_private_key(ec.SECP256R1())}, {"origin": "https://evil.example"},
                {"rp_id": "evil.example"}):
        login_limits.reset()  # each case on its own; the throttle has its own test
        assert finish_with(password_step(browser), key, **get).status_code == 401
    login_limits.reset()
    assert finish_with(password_step(browser), juniors).status_code == 401  # Junior's passkey for Senior's sign-in
    login_limits.reset()
    assert sum(e["event"] == security_events.MFA_FAILED for e in events()) == 4
    assert {r.status for r in rows()} == {"active"}  # none of these blocks the passkey
    assert finish_with(password_step(browser), key).status_code == 200


def test_a_counter_of_zero_is_accepted_every_time(browser, keys_on):
    key = SoftKey(counting=False)
    added(signed_in(browser, SENIOR), key)
    for _ in range(3):
        assert finish_with(password_step(browser), key).status_code == 200
    assert rows()[0].sign_count == 0 and rows()[0].status == "active"


def test_a_counter_that_goes_back_refuses_and_blocks_the_passkey_for_review(browser, keys_on, events):
    key = SoftKey()
    codes = added(signed_in(browser, SENIOR), key)["backup_codes"]
    assert finish_with(password_step(browser), key, count=5).status_code == 200
    forged = finish_with(password_step(browser), key, count=2, signer=ec.generate_private_key(ec.SECP256R1()))
    assert forged.status_code == 401 and rows()[0].status == "active"  # an unsigned low counter blocks nothing
    login_limits.reset()  # the throttle has its own test
    refused = finish_with(password_step(browser), key, count=3)  # validly signed, counter went back: a copy
    assert refused.status_code == 401 and "blocked" in refused.json()["detail"]
    [row] = rows()
    assert row.status == "review" and row.flagged_at is not None and row.sign_count == 5
    assert audit("passkey_blocked_for_review")[-1].meta["reason"] == "signature_counter_went_backwards"
    assert any(e["event"] == security_events.PASSKEY_COUNTER_ROLLBACK for e in events())
    login_limits.reset()
    page = password_step(browser)  # still asked for a second factor, but the blocked passkey is not offered
    assert page.post("/api/auth/login/passkey/options", headers=CSRF).status_code == 409
    assert page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200
    assert page.get("/api/auth/passkeys").json()["passkeys"][0]["needs_review"] is True
    admin = signed_in(browser, ADMIN)
    listed = {r["id"]: r for r in admin.get("/api/accounts").json()["accounts"]}
    assert listed[SENIOR]["passkeys_needing_review"] == 1


def test_failed_passkey_responses_count_in_the_shared_throttle(browser, keys_on):
    key = SoftKey()
    added(signed_in(browser, SENIOR), key)
    page = password_step(browser)
    statuses = []
    for _ in range(settings.login_max_failures_per_account + 1):
        options = page.post("/api/auth/login/passkey/options", headers=CSRF)
        if options.status_code != 200:
            break
        bad = key.get(options.json()["options"], signer=ec.generate_private_key(ec.SECP256R1()))
        statuses.append(page.post("/api/auth/login/passkey", json={"credential": bad}, headers=CSRF).status_code)
    first = statuses.index(429)  # the right password still waiting for its second step counts too (Phase 2)
    assert first >= 1 and set(statuses[:first]) == {401}
    assert finish_with(page, key).status_code == 429  # cooling down: even the right passkey waits


def test_a_sign_in_finished_with_a_passkey_after_failed_attempts_is_reported(browser, keys_on, monkeypatch):
    """ASVS 6.3.5 (independent review): the count taken at the password step reaches the passkey step."""
    import dataclasses

    from app.models import UserNotice
    from app.services import user_notices

    monkeypatch.setattr(user_notices, "settings", dataclasses.replace(settings, user_notices="on"))
    key = SoftKey()
    added(signed_in(browser, SENIOR), key)
    stranger = browser()
    try:
        for _ in range(3):
            assert sign_in(stranger, SENIOR, "a wrong synthetic password").status_code == 401
        assert finish_with(password_step(browser), key).status_code == 200
        with SessionLocal() as db:
            counts = [n.count for n in db.query(UserNotice).filter_by(user_id=SENIOR,
                                                                      kind=user_notices.SIGNED_IN_AFTER_FAILURES)]
        assert counts == [3]
    finally:
        with SessionLocal() as db:  # notices are not part of the demo reset
            db.query(UserNotice).delete()
            db.commit()


# ---------- removal, recovery and the other factors ----------

def test_removing_ones_own_passkey(browser, keys_on):
    key = SoftKey()
    page = signed_in(browser, SENIOR)
    codes = added(page, key)["backup_codes"]
    elsewhere = password_step(browser)
    assert elsewhere.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200
    [listed] = page.get("/api/auth/passkeys").json()["passkeys"]
    junior = signed_in(browser, JUNIOR)
    assert reauth(junior).status_code == 200
    assert junior.post("/api/auth/passkeys/remove", json={"id": listed["id"]}, headers=CSRF).status_code == 404
    with SessionLocal() as db:  # let the five-minute re-authentication lapse
        db.execute(update(UserSession).values(reauth_at=None))
        db.commit()
    assert page.post("/api/auth/passkeys/remove", json={"id": listed["id"]}, headers=CSRF).status_code == 403
    assert reauth(page).status_code == 200
    refused = page.post("/api/auth/passkeys/remove", json={"id": listed["id"]}, headers=CSRF)
    assert refused.status_code == 400 and "last second factor" in refused.json()["detail"]  # the password is not enough
    assert page.post("/api/auth/passkeys/remove", json={"id": listed["id"], "code": codes[1]}, headers=CSRF).status_code == 200
    assert page.get("/api/auth/me").status_code == 200 and elsewhere.get("/api/auth/me").status_code == 401
    assert rows()[0].status == "removed" and rows()[0].removed_reason == "user"
    assert audit("passkey_removed")[-1].meta["other_sessions"] == 1
    with SessionLocal() as db:
        reasons = {s.revoked_reason for s in db.query(UserSession).filter(UserSession.user_id == SENIOR)}
    assert "passkey_removed" in reasons
    # That was the only second factor, confirmed with a backup code: the next sign-in needs only the password (log
    # mode; under enforce a required role sets up an authenticator again).
    assert "user" in sign_in(browser(), SENIOR).json()
    with SessionLocal() as db:  # and the removed passkey can never come back into use
        assert passkeys.usable(db, SENIOR) == []


def test_removing_the_last_second_factor_needs_a_code_or_the_passkey(browser, keys_on, events):
    key, spare = SoftKey(), SoftKey()
    page = signed_in(browser, SENIOR)
    codes = added(page, key)["backup_codes"]
    [only] = page.get("/api/auth/passkeys").json()["passkeys"]
    remove = lambda **extra: page.post("/api/auth/passkeys/remove", json={"id": only["id"], **extra}, headers=CSRF)
    assert remove().status_code == 400
    assert remove(code="AAAA-BBBB-CCCC-DDDD").status_code == 400  # wrong code: refused and counted
    assert any(e["event"] == security_events.MFA_FAILED for e in events())
    assert remove(credential=key.get({"challenge": b64(os.urandom(32))})).status_code == 400  # no challenge issued
    assert rows()[0].status == "active"
    login_limits.reset()
    # The passkey itself confirms it, through a single-use challenge.
    options = page.post("/api/auth/passkeys/confirm-options", headers=CSRF)
    assert options.status_code == 200
    assert remove(credential=key.get(options.json()["options"])).status_code == 200
    assert rows()[0].status == "removed"
    # With another second factor left, the password alone is enough (no code asked).
    fresh = added(page, SoftKey())["backup_codes"]  # nothing left before it: a first factor again, new codes
    assert codes[0] not in fresh
    assert add(page, spare, fresh[0]).status_code == 200
    first = page.get("/api/auth/passkeys").json()["passkeys"][0]
    assert page.post("/api/auth/passkeys/remove", json={"id": first["id"]}, headers=CSRF).status_code == 200
    assert len(page.get("/api/auth/passkeys").json()["passkeys"]) == 1


def test_someone_with_an_authenticator_app_removes_a_passkey_with_the_password(browser, keys_on, monkeypatch):
    page = signed_in(browser, SENIOR)
    seed, _codes = enrol(page)
    next_step(monkeypatch)
    added(page, SoftKey(), code_now(seed))
    [only] = page.get("/api/auth/passkeys").json()["passkeys"]
    assert page.post("/api/auth/passkeys/remove", json={"id": only["id"]}, headers=CSRF).status_code == 200


def test_an_admin_reset_removes_passkeys_and_keeps_the_separation_rule(browser, keys_on):
    key = SoftKey()
    victim = signed_in(browser, JUNIOR)
    added(victim, key)
    admin = signed_in(browser, ADMIN)
    assert reauth(admin).status_code == 200
    assert admin.post(f"/api/accounts/{JUNIOR}/mfa-reset", headers=CSRF).status_code == 200
    assert rows(JUNIOR)[0].status == "removed" and rows(JUNIOR)[0].removed_reason == "mfa_reset"
    assert victim.get("/api/auth/me").status_code == 401
    assert audit("mfa_reset")[-1].meta["passkeys_removed"] == 1
    assert sign_in(browser(), JUNIOR).json().get("mfa") is None  # nothing left: signs in with the password (log mode)
    # H2 still holds: the same Admin cannot now also issue Junior a reset code within 24 hours.
    assert admin.post(f"/api/accounts/{JUNIOR}/reset-code", headers=CSRF).status_code == 403


def test_the_operator_command_line_reset_removes_passkeys(browser, keys_on, monkeypatch):
    from app import reset_mfa

    added(signed_in(browser, ADMIN), SoftKey())
    monkeypatch.setattr(reset_mfa, "init_db", lambda: None)
    assert reset_mfa.main([ADMIN, "--reason", "Lost phone, confirmed in person", "--operator", "IT on-call (test)"]) == 0
    assert {r.status for r in rows(ADMIN)} == {"removed"}
    assert audit("mfa_reset")[-1].actor_name == "Operator command line"


def test_the_authenticator_app_and_backup_codes_keep_working_beside_a_passkey(browser, keys_on, monkeypatch):
    page = signed_in(browser, SENIOR)
    seed, codes = enrol(page)
    next_step(monkeypatch)
    added(page, SoftKey(), code_now(seed))
    next_step(monkeypatch, 2)
    one = password_step(browser)
    assert one.post("/api/auth/login/mfa", json={"code": code_now(seed)}, headers=CSRF).status_code == 200
    two = password_step(browser)
    assert two.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200
    with SessionLocal() as db:
        methods = [s.auth_method for s in db.query(UserSession).filter(UserSession.user_id == SENIOR)]
    assert {"password_totp", "password_backup_code"} <= set(methods)


def test_someone_with_only_a_passkey_can_sign_in_with_a_backup_code(browser, keys_on):
    codes = added(signed_in(browser, SENIOR), SoftKey())["backup_codes"]
    page = password_step(browser)
    assert page.post("/api/auth/login/mfa", json={"code": "123456"}, headers=CSRF).status_code == 401
    assert page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200


def test_switched_off_passkeys_are_neither_offered_nor_accepted(browser, keys_on, monkeypatch):
    key = SoftKey()
    codes = added(signed_in(browser, SENIOR), key)["backup_codes"]
    use_settings(monkeypatch, mfa_mode="log", mfa_encryption_key=TEST_MFA_KEY, mfa_encryption_key_id="test1",
                 passkeys_enabled=False)
    page = password_step(browser)
    assert sign_in(browser(), SENIOR).json() == {"mfa": "verify", "passkey": False}
    assert page.post("/api/auth/login/passkey/options", headers=CSRF).status_code == 409
    assert page.post("/api/auth/login/mfa", json={"code": codes[0]}, headers=CSRF).status_code == 200
    assert start_adding(signed_in(browser, JUNIOR)).status_code == 409


# ---------- PostgreSQL: tenant isolation ----------

pg_only = pytest.mark.skipif(not settings.database_url.startswith("postgresql") or not settings.clinical_pg_schema,
                             reason="row-level security exists in the migrated clinical PostgreSQL schema only")


@pg_only
def test_passkey_tables_have_forced_tenant_row_level_security(browser, keys_on):
    added(signed_in(browser, SENIOR), SoftKey())
    with SessionLocal() as db:
        for table in ("passkey_credentials", "passkey_challenges", "passkey_exceptions"):
            flags = db.execute(text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = :t"),
                               {"t": table}).one()
            policies = db.execute(text("SELECT count(*) FROM pg_policy WHERE polrelid = CAST(:t AS regclass)"),
                                  {"t": table}).scalar_one()
            assert tuple(flags) == (True, True) and policies == 1, table
        bypasses = db.execute(text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")).scalar_one()
        if settings.migration_database_url and settings.migration_database_url != settings.database_url:
            assert not bypasses  # the restricted application login: row security applies to it
        if not bypasses:  # a superuser (the plain clinical job) sees every hospital by design; the restricted job checks
            db.execute(text("SELECT set_config('app.tenant_id', 'another_hospital', true)"))
            assert db.execute(text("SELECT count(*) FROM passkey_credentials")).scalar_one() == 0
            assert db.execute(text("SELECT count(*) FROM passkey_challenges")).scalar_one() == 0


def test_challenges_are_capped_per_person_and_old_ones_can_be_purged(browser, keys_on):
    """A loop of option requests used to add a row each, without limit (closure audit L2)."""
    page = signed_in(browser, SENIOR)
    cap = passkeys.MAX_RECENT_CHALLENGES
    answers = [start_adding(page).status_code for _ in range(cap + 1)]
    assert answers == [200] * cap + [409]  # the route answers a refused passkey step with 409
    with SessionLocal() as db:
        assert db.query(PasskeyChallenge).filter_by(user_id=SENIOR).count() == cap
        long_ago = auth._now() - timedelta(days=2)  # the clinical schema requires expiry after creation
        db.execute(update(PasskeyChallenge).values(created_at=long_ago - timedelta(minutes=5), expires_at=long_ago))
        db.commit()
    assert start_adding(page).status_code == 200  # old ones no longer count
    with SessionLocal() as db:
        assert passkeys.delete_stale(db) == cap
        db.commit()
        assert db.query(PasskeyChallenge).filter_by(user_id=SENIOR).count() == 1
