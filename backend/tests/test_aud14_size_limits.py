"""AUD-14: upload reads are bounded, oversized bodies are refused before any route runs, and stored text fields have limits."""

from __future__ import annotations

import tempfile

import pytest

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, text_pdf, user

MB = 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n"


# ---- the document upload reads at most the limit plus one byte ---------------------------------
def test_document_upload_never_reads_the_whole_file_at_once(client, monkeypatch):
    sizes: list[int | None] = []
    original = tempfile.SpooledTemporaryFile.read

    def spy(self, size=-1):
        sizes.append(size)
        return original(self, size)

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "read", spy)
    response = client.post("/api/documents/upload", files={"file": ("big.png", PNG + b"\x00" * (13 * MB), "image/png")})
    assert response.status_code == 400 and "12 MB" in response.json()["detail"]  # same answer as before
    assert sizes, "the upload was never read, so this test proves nothing"
    assert all(size is not None and size > 0 for size in sizes), sizes
    assert max(sizes) == 12 * MB + 1


def test_a_file_exactly_at_the_limit_is_still_accepted(client):
    response = client.post("/api/documents/upload", files={"file": ("ok.png", PNG + b"\x00" * (12 * MB - len(PNG)), "image/png")})
    try:
        assert response.status_code == 200, response.text
    finally:
        # A demo reset does not remove stored files; a 12 MB row left behind is copied into every later test's
        # database snapshot by the PostgreSQL coverage capture (tens of GB in total).
        from sqlalchemy import select

        from app.db import SessionLocal
        from app.models import StoredFile
        from app.services import file_store

        with SessionLocal() as db:
            file_store.delete(db, *db.scalars(select(StoredFile.key).where(StoredFile.key.like("%\\_ok.png", escape="\\"))))
            db.commit()


# ---- a body-size limit in front of every route -------------------------------------------------
def test_a_huge_json_body_is_refused_before_the_route_runs(client):
    before = len(client.get("/api/tasks").json())
    response = client.post("/api/tasks", json={"title": "x" * (5 * MB), "detail": ""})
    assert response.status_code == 413
    assert "too large" in response.json()["detail"].lower()
    assert len(client.get("/api/tasks").json()) == before


def test_a_huge_upload_is_refused_before_it_is_parsed(client):
    response = client.post("/api/documents/upload", files={"file": ("big.png", PNG + b"\x00" * (30 * MB), "image/png")})
    assert response.status_code == 413


def test_a_body_without_a_length_is_counted_as_it_arrives(client):
    def chunks():
        yield b'{"title": "'
        for _ in range(6):
            yield b"x" * MB
        yield b'"}'

    response = client.post("/api/tasks", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def test_the_audio_limit_still_answers_from_its_own_route(fresh):
    # 25 MB + 1 audio is below the front limit, so the route's own 413 and message are unchanged
    fresh.headers["X-User-Id"] = ADMIN
    response = fresh.post(
        "/api/intake/audio", files={"file": ("a.wav", b"0" * (25 * MB + 1), "audio/wav")}, data={"consent": "true"}
    )
    assert response.status_code == 413
    assert "25 MB" in response.json()["detail"]


def test_ordinary_requests_and_reads_are_not_limited(client):
    assert client.get("/api/health").status_code == 200
    assert client.post("/api/tasks", json={"title": "Check the drip", "detail": "x" * 10_000}).status_code in (200, 201)


# ---- limits on stored text fields --------------------------------------------------------------
@pytest.mark.parametrize(
    "path,body,who",
    [
        ("/api/notes/generate", {"feature": "F1", "transcript": "a" * 300_000}, SENIOR),
        ("/api/notes/generate", {"feature": "F1", "transcript": "long enough text", "title": "t" * 1000}, SENIOR),
        ("/api/patients", {"name": "Test Person", "age": 40, "sex": "Male", "phone": "9" * 500}, ADMIN),
        ("/api/patients", {"name": "Test Person", "age": 40, "sex": "Male", "allergies": ["x"] * 500}, ADMIN),
        ("/api/patients", {"name": "Test Person", "age": 40, "sex": "Male", "allergies": ["x" * 5000]}, ADMIN),
        ("/api/patients", {"name": "Test Person", "age": 40, "sex": "Male", "problems": ["x"] * 500}, ADMIN),
        ("/api/patients", {"name": "Test Person", "age": 40, "sex": "Male", "intake_ids": ["i"] * 500}, ADMIN),
        ("/api/icu/readings", {"category": "vitals", "label": "L" * 5000, "value": "1", "unit": "u", "recorded_at": "2026-10-19T06:00:00"}, NURSE),
        ("/api/icu/readings", {"category": "vitals", "label": "HR", "value": "1" * 5000, "unit": "u", "recorded_at": "2026-10-19T06:00:00"}, NURSE),
        ("/api/icu/readings", {"category": "vitals", "label": "HR", "value": "1", "unit": "u", "device": "d" * 5000, "recorded_at": "2026-10-19T06:00:00"}, NURSE),
    ],
)
def test_oversized_text_fields_are_refused_with_422(client, path, body, who):
    response = client.post(path, json=body, headers=user(who))
    assert response.status_code == 422, (path, response.status_code, response.text[:200])


def test_an_oversized_manual_field_is_refused(client):
    doc = client.post("/api/documents/upload", files={"file": ("lab.pdf", text_pdf(["Creatinine 1.0 mg/dL (0.7-1.3)"]), "application/pdf")}).json()
    response = client.post(f"/api/documents/{doc['id']}/fields", json={"name": "n" * 1000, "value": "1"})
    assert response.status_code == 422
    response = client.post(f"/api/documents/{doc['id']}/fields", json={"name": "Impression", "value": "v" * 50_000})
    assert response.status_code == 422


def test_ordinary_values_still_pass_validation(client):
    ok = client.post(
        "/api/icu/readings",
        json={"category": "vitals", "label": "Heart rate", "value": "80", "unit": "bpm", "device": "mon1", "recorded_at": "2026-10-19T06:00:00", "encounter_id": "enc_ipd_1"},
        headers=user(NURSE),
    )
    assert ok.status_code == 200, ok.text
