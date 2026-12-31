"""AUD-21: a message written for the user reaches the user; the text of an unexpected error does not."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from .helpers import ADMIN, SENIOR, user

APP = Path(__file__).resolve().parent.parent / "app"
INTERNAL = "invalid literal for int() with base 10: '/var/secret/path'"


def test_an_unexpected_value_error_gets_a_fixed_message(client, monkeypatch, caplog):
    def boom(*_a, **_k):
        raise ValueError(INTERNAL)

    monkeypatch.setattr("app.services.credits.add_pack", boom)
    with caplog.at_level(logging.WARNING):
        response = client.post("/api/credits/packs", json={"size": 5000}, headers=user(ADMIN))
    assert response.status_code == 400
    assert "secret" not in response.text and "invalid literal" not in response.text
    assert response.json()["detail"] == "The request could not be processed. Check what was entered and try again."
    assert any("ValueError" in r.getMessage() for r in caplog.records)  # the class is logged
    assert not any("secret" in r.getMessage() for r in caplog.records)  # the text may carry data: not logged


def test_a_message_written_for_the_user_still_reaches_them(client):
    response = client.post("/api/credits/packs", json={"size": 123}, headers=user(ADMIN))
    assert response.status_code == 400 and response.json()["detail"] == "Packs are 5000, 15000, 50000 credits"


def test_the_sign_in_layer_keeps_its_message_for_an_unknown_user(client):
    response = client.get("/api/tasks", headers={"X-User-Id": "u_nobody"})
    assert response.status_code == 400 and "Unknown user" in response.json()["detail"]


def test_a_draft_that_fails_its_format_check_does_not_show_the_validator_text(client, monkeypatch):
    from app.schemas import FEATURE_MODELS

    def fail(cls, *_a, **_k):
        raise ValueError("SECRET-VALIDATOR-TEXT: field 'x' got 'patient name'")

    monkeypatch.setattr(FEATURE_MODELS["F1"], "model_validate", classmethod(fail))
    response = client.post("/api/notes/generate", json={"feature": "F1", "transcript": "Patient has fever for two days."}, headers=user(SENIOR))
    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert "SECRET" not in detail and "patient name" not in detail
    assert "format" in detail


def test_a_route_that_re_raises_a_service_error_does_not_pass_on_an_unexpected_one(client, monkeypatch):
    from app.db import SessionLocal
    from app.models import Draft
    from app.services import referral_form

    db = SessionLocal()
    try:
        db.add(Draft(id="drf_aud21", feature="F11", patient_id="pat_ravi", encounter_id="enc_ipd_1", status="draft_ready",
                     content={"format": referral_form.REFERRAL_FORMAT}, evidence_event_ids=[], created_from_event_ids=[]))
        db.commit()
    finally:
        db.close()

    def boom(*_a, **_k):
        raise ValueError(INTERNAL)

    monkeypatch.setattr("app.routes.referrals.approve_draft", boom)
    response = client.post("/api/referrals/form/drf_aud21/approve", headers=user(SENIOR))
    assert response.status_code == 400, response.text
    assert "secret" not in response.text


# Files whose plain ValueErrors are internal (start-up, command line, parsing of our own data); every other
# module raises UserFacingError for text meant for the user. A new `raise ValueError(` elsewhere fails this test.
INTERNAL_FILES = {
    "audit_verify.py", "build_password_list.py", "db.py", "db_migrations.py", "db_roles.py", "migrate_files.py", "prompts/__init__.py",
    "services/file_store.py", "services/ocr.py", "services/llm.py", "services/note_structure.py",
    "services/report_templates.py", "services/cached/__init__.py", "services/medibytes_note.py",
}
PYDANTIC_VALIDATORS = {"routes/icu.py", "routes/medications.py:61"}


def test_user_facing_modules_raise_user_facing_errors():
    stray = []
    for path in sorted(APP.rglob("*.py")):
        relative = path.relative_to(APP).as_posix()
        if relative in INTERNAL_FILES or relative == "errors.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"raise ValueError\(", line) and relative != "routes/icu.py" and f"{relative}:{number}" not in PYDANTIC_VALIDATORS:
                if relative == "routes/medications.py" and "drug is required" in line:
                    continue
                stray.append(f"{relative}:{number}")
    assert stray == [], stray
