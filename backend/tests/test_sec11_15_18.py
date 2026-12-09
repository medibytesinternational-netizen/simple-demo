"""SEC-15 (no internal details in 5xx/upstream errors), SEC-18 (no client-supplied identity fields) and
SEC-11 (append-only audit log). Every test runs on the isolated temporary database conftest sets up."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update

from app.db import SessionLocal
from app.main import app
from app.models import AuditEntry, AuditLogImmutable, Draft
from app.routes import common
from app.services import credits
from app.services.llm import DRAFT_FAILED_MESSAGE, DraftGenerationError

from .helpers import CLIENT_HEADERS, RESET_CONFIRM, api_routes, as_user, generate_note

SECRET = "schema validation: field 'plan' C:\\internal\\prompt-v7"
ME = "Dr. Meera Shah"  # the test client's signed-in user (conftest)
MALLORY = "Mallory Impostor"
TRANSCRIPT = "Fever for three days with cough. Chest clear on exam. Plan paracetamol and review in two days."


# ---------- SEC-15: error details ----------

def _failing_draft(*_args, **_kwargs):
    raise DraftGenerationError(f"Draft failed {SECRET}", "llm_test")


@pytest.mark.parametrize("module, path, body", [
    ("app.routes.discharge", "/api/discharge/generate", None),  # handled by the app-wide handler
    ("app.routes.notes", "/api/notes/generate", {"feature": "F1", "transcript": TRANSCRIPT}),  # handled in the route
])
def test_draft_failure_returns_a_plain_502_and_logs_the_detail(client, monkeypatch, caplog, module, path, body):
    monkeypatch.setattr(f"{module}.generate_draft", _failing_draft)
    with caplog.at_level("WARNING"):
        response = client.post(path, json=body) if body else client.post(path)
    assert response.status_code == 502
    assert response.json() == {"detail": DRAFT_FAILED_MESSAGE}
    assert SECRET in caplog.text and "llm_test" in caplog.text


def test_unexpected_server_error_reveals_nothing(monkeypatch):
    def broken(_db):
        raise RuntimeError("disk C:\\internal\\medibytes.db is locked")

    monkeypatch.setattr(credits, "status", broken)
    with TestClient(app, raise_server_exceptions=False, headers={**CLIENT_HEADERS, **as_user("u_meera")}) as raw:
        response = raw.get("/api/credits")
    assert response.status_code == 500
    assert "internal" not in response.text and "RuntimeError" not in response.text and "Traceback" not in response.text


# ---------- SEC-18: identity comes from the server, never the body ----------

def test_request_models_accept_no_identity_fields():
    for model in vars(common).values():
        if isinstance(model, type) and hasattr(model, "model_fields") and model.__module__ == common.__name__:
            assert not {"actor", "approved_by", "editor"} & set(model.model_fields), model.__name__


def _audit_names(action: str) -> list[str]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEntry.actor_name).where(AuditEntry.action == action)))


def test_client_names_cannot_change_who_edited_rejected_or_approved(client):
    draft = generate_note(client, "F1", TRANSCRIPT)
    edited = client.patch(f"/api/drafts/{draft['id']}", json={"content": draft["content"], "editor": MALLORY})
    assert edited.status_code == 200, edited.text
    with SessionLocal() as db:
        assert db.get(Draft, draft["id"]).edited_by == ME

    other = generate_note(client, "F1", TRANSCRIPT)
    rejected = client.post(f"/api/drafts/{other['id']}/reject", json={"reason": "Wrong patient context", "actor": MALLORY})
    assert rejected.status_code == 200, rejected.text
    assert MALLORY not in _audit_names("draft_rejected") and ME in _audit_names("draft_rejected")

    consent = client.post(f"/api/patients/{draft['patient_id']}/consents", json={"consent_type": "consultation_capture", "actor": MALLORY})
    assert consent.status_code == 200, consent.text
    approved = client.post(f"/api/drafts/{draft['id']}/approve", json={"approved_by": MALLORY})
    assert approved.status_code == 200, approved.text
    assert approved.json()["draft"]["approved_by"] == ME
    with SessionLocal() as db:
        assert db.get(Draft, draft["id"]).approved_by == ME
        names = db.scalars(select(AuditEntry.actor_name)).all()
        assert MALLORY not in names


# ---------- SEC-11: append-only audit log ----------

def _first_audit_id() -> str:
    with SessionLocal() as db:
        return db.scalars(select(AuditEntry.id).order_by(AuditEntry.created_at)).first()


def _count() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(AuditEntry))


def test_an_audit_entry_cannot_be_changed(client):
    entry_id = _first_audit_id()
    with SessionLocal() as db:
        entry = db.get(AuditEntry, entry_id)
        original = entry.actor_name
        entry.actor_name = MALLORY
        with pytest.raises(AuditLogImmutable):
            db.commit()
    with SessionLocal() as db:
        assert db.get(AuditEntry, entry_id).actor_name == original


def test_an_audit_entry_cannot_be_deleted(client):
    entry_id, before = _first_audit_id(), _count()
    with SessionLocal() as db:
        db.delete(db.get(AuditEntry, entry_id))
        with pytest.raises(AuditLogImmutable):
            db.commit()
    assert _count() == before


@pytest.mark.parametrize("statement", [
    update(AuditEntry).values(actor_name=MALLORY),
    delete(AuditEntry),
    delete(AuditEntry.__table__),
], ids=["bulk-update", "bulk-delete", "table-delete"])
def test_bulk_audit_writes_are_refused(client, statement):
    before = _count()
    with SessionLocal() as db:
        with pytest.raises(AuditLogImmutable):
            db.execute(statement)
        db.rollback()
    assert _count() == before
    assert MALLORY not in _audit_names("draft_rejected")


def test_workflows_still_add_audit_entries(client):
    before = _count()
    draft = generate_note(client, "F1", TRANSCRIPT)
    assert client.post(f"/api/drafts/{draft['id']}/reject", json={"reason": "Not for this visit"}).status_code == 200
    assert _count() > before


def test_demo_reset_still_clears_and_reseeds_the_audit_log(client):
    draft = generate_note(client, "F1", TRANSCRIPT)
    client.post(f"/api/drafts/{draft['id']}/reject", json={"reason": "Not for this visit"})
    assert _audit_names("draft_rejected")
    assert client.post("/api/demo/reset?mode=rehearsal", json=RESET_CONFIRM).status_code == 200
    assert not _audit_names("draft_rejected") and _count() > 0


def test_no_api_route_changes_or_deletes_audit_entries():
    audit_routes = [(path, route) for path, route in api_routes(app) if "audit" in path]
    assert audit_routes
    for path, route in audit_routes:
        assert route.methods <= {"GET", "HEAD"}, path
