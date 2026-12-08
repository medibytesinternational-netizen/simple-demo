"""SEC-09: an uploaded file is stored and served inline only as PDF, PNG, JPEG or WebP. Anything else is
refused at upload; a file stored before the check is only ever downloaded. Harmless markup only (no script);
every test runs on the temporary database and uploads folder conftest sets up."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import Document
from app.services import intake
from app.services.note_document import GENERATED_KIND
from app.services.ocr import new_document
from app.services.timeline import get_encounter, get_patient

from .helpers import snapshot, text_pdf

UPLOAD = "/api/documents/upload"
INTAKE = "/api/intake/document"
NOSNIFF = ("x-content-type-options", "nosniff")
HTML = b"<!doctype html><p>sec09 marker</p>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><text>sec09 marker</text></svg>'
PDF = text_pdf(["Creatinine 1.0 mg/dL (0.7-1.3)"])
FILES = {
    "application/pdf": ("lab.pdf", PDF),
    "image/png": ("scan.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 16),
    "image/jpeg": ("scan.jpg", b"\xff\xd8\xff\xe0" + b"\0" * 16),
    "image/webp": ("scan.webp", b"RIFF\x10\0\0\0WEBPVP8 " + b"\0" * 8),
}


def _nosniff(response) -> None:
    assert response.headers.get(NOSNIFF[0]) == NOSNIFF[1]


def _no_type(name: str, content: bytes) -> dict:
    """A multipart body whose file part has no Content-Type at all (httpx would guess one from the name)."""
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n\r\n'.encode()
        + content + f"\r\n--{boundary}--\r\n".encode()
    )
    return {"content": body, "headers": {"Content-Type": f"multipart/form-data; boundary={boundary}"}}


# ---------- refused at upload ----------

UNSAFE = [
    ("page.html", "text/html", HTML),
    ("page.html", "TEXT/HTML", HTML),
    ("page.html", " text/html; charset=utf-8 ", HTML),
    ("scan.svg", "image/svg+xml", SVG),
    ("page.xhtml", "application/xhtml+xml", HTML),
    ("data.xml", "text/xml", SVG),
    ("data.xml", "application/xml", SVG),
    ("notes.txt", "text/plain", b"sec09 marker"),
    ("lab.pdf", "text/html", HTML),  # the name alone never makes a type acceptable
    ("lab.pdf", "application/octet-stream", PDF),  # the normal upload has no octet-stream fallback
]


@pytest.mark.parametrize("name, mime, content", UNSAFE, ids=[f"{n}|{m.strip()}" for n, m, _ in UNSAFE])
def test_unsafe_document_upload_is_refused_and_leaves_nothing(client, name, mime, content):
    before = snapshot()
    response = client.post(UPLOAD, files={"file": (name, content, mime)})
    assert response.status_code == 415, response.text
    assert snapshot() == before  # no document row, no file, no credit charge


@pytest.mark.parametrize("name, mime, content", [
    ("scan.svg", "image/svg+xml", SVG),
    ("lab.pdf", "text/html", HTML),
    ("page.html", "text/html", HTML),
    ("photo.png", "application/octet-stream", b"\x89PNG\r\n\x1a\n"),
])
def test_unsafe_intake_upload_is_refused_and_leaves_nothing(client, name, mime, content):
    before = snapshot()
    response = client.post(INTAKE, files={"file": (name, content, mime)})
    assert response.status_code == 415, response.text
    assert snapshot() == before  # no intake folder, no file, no credit charge


def test_intake_without_any_type_is_refused_unless_named_pdf(client):
    before = snapshot()
    assert client.post(INTAKE, **_no_type("scan.svg", SVG)).status_code == 415
    assert snapshot() == before


# ---------- accepted ----------

@pytest.mark.parametrize("mime", sorted(FILES))
def test_allowed_types_upload_and_are_served_inline(client, mime):
    name, content = FILES[mime]
    response = client.post(UPLOAD, files={"file": (name, content, mime)})
    assert response.status_code == 200, response.text
    document_id = response.json()["id"]
    for route in ("image", "file"):
        served = client.get(f"/api/documents/{document_id}/{route}")
        assert served.status_code == 200
        assert served.headers["content-type"].split(";")[0] == mime
        assert "attachment" not in served.headers.get("content-disposition", "")
        assert served.content == content
        _nosniff(served)


def test_declared_type_is_normalised_before_storing(client):
    response = client.post(UPLOAD, files={"file": ("scan.png", FILES["image/png"][1], " IMAGE/PNG; q=1")})
    assert response.status_code == 200, response.text
    assert response.json()["mime"] == "image/png"


def test_missing_type_on_document_upload_keeps_the_png_default(client):
    response = client.post(UPLOAD, **_no_type("scan", FILES["image/png"][1]))
    assert response.status_code == 200, response.text
    assert response.json()["mime"] == "image/png"


@pytest.mark.parametrize("how", ["octet-stream", "missing", "pdf"])
def test_intake_pdf_is_stored_as_application_pdf(client, how):
    if how == "missing":
        response = client.post(INTAKE, **_no_type("old-discharge.pdf", PDF))
    else:
        mime = "application/octet-stream" if how == "octet-stream" else "application/pdf"
        response = client.post(INTAKE, files={"file": ("old-discharge.pdf", PDF, mime)})
    assert response.status_code == 200, response.text
    assert intake.load(response.json()["intake_id"])["mime"] == "application/pdf"


def test_intake_photo_is_accepted(client):
    response = client.post(INTAKE, files={"file": ("rx.jpg", FILES["image/jpeg"][1], "image/jpeg")})
    assert response.status_code == 200, response.text
    assert intake.load(response.json()["intake_id"])["mime"] == "image/jpeg"


# ---------- documents stored before the check ----------

def _stored(mime: str, content: bytes, *, kind: str = "file", filename: str = "old upload.html") -> tuple[str, Path]:
    """A document row and file as an upload before SEC-09 would have left them (direct insert, temp DB)."""
    path = settings.uploads_dir / f"{uuid.uuid4().hex[:10]}_legacy"
    path.write_bytes(content)
    db = SessionLocal()
    try:
        patient = get_patient(db)
        document = new_document(
            db, patient_id=patient.id, encounter_id=get_encounter(db, patient=patient).id,
            filename=filename, path=str(path), mime=mime, image_kind=kind,
        )
        db.commit()
        return document.id, path
    finally:
        db.close()


@pytest.mark.parametrize("mime, content", [
    ("text/html", HTML), ("image/svg+xml", SVG), ("application/xhtml+xml", HTML), ("text/html; charset=utf-8", HTML),
])
def test_unsafe_stored_upload_is_only_downloaded_and_kept(client, mime, content):
    document_id, path = _stored(mime, content)
    for route in ("image", "file"):
        served = client.get(f"/api/documents/{document_id}/{route}")
        assert served.status_code == 200
        assert served.headers["content-type"] == "application/octet-stream"
        assert served.headers["content-disposition"].startswith("attachment;")
        assert served.content == content
        _nosniff(served)
    assert path.read_bytes() == content  # the file is neither deleted nor changed
    db = SessionLocal()
    try:
        row = db.get(Document, document_id)
        assert row is not None and row.mime == mime and row.image_kind == "file"
    finally:
        db.close()


def test_attachment_filename_is_quoted_safely(client):
    document_id, _ = _stored("text/html", HTML, filename='a"; filename=evil.html')
    disposition = client.get(f"/api/documents/{document_id}/file").headers["content-disposition"]
    assert disposition.startswith("attachment; filename*=utf-8''") and '"' not in disposition


# ---------- trusted server content keeps working ----------

def test_generated_note_stays_html_with_nosniff(client):
    made = client.post("/api/discharge/report")
    assert made.status_code == 200, made.text
    served = client.get(f"/api/documents/{made.json()['document_id']}/file")
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("text/html")
    assert "attachment" not in served.headers.get("content-disposition", "")
    _nosniff(served)


def test_only_the_server_kind_makes_html_inline(client):
    generated, _ = _stored("text/html", HTML, kind=GENERATED_KIND)
    uploaded, _ = _stored("text/html", HTML, kind="file")
    assert client.get(f"/api/documents/{generated}/file").headers["content-type"].startswith("text/html")
    assert client.get(f"/api/documents/{uploaded}/file").headers["content-type"] == "application/octet-stream"


def test_seed_svg_scan_is_still_served(client):
    documents = client.get("/api/documents").json()["documents"]
    seed = next(d for d in documents if d["mime"] == "image/svg+xml")
    served = client.get(f"/api/documents/{seed['id']}/image")
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in served.content
    _nosniff(served)


# ---------- ownership (SEC-06) ----------

def test_another_patients_document_is_still_404(client):
    other = client.post("/api/patients", json={"name": "Sec Nine", "age": 50, "sex": "Female", "no_known_allergies": True})
    assert other.status_code == 200, other.text
    as_other = {"X-Patient-Id": other.json()["patient"]["id"]}
    upload = client.post(UPLOAD, files={"file": FILES["application/pdf"] + ("application/pdf",)}, headers=as_other)
    assert upload.status_code == 200, upload.text
    document_id = upload.json()["id"]
    assert client.get(f"/api/documents/{document_id}/file", headers=as_other).status_code == 200
    for route in ("image", "file"):
        refused = client.get(f"/api/documents/{document_id}/{route}")  # default patient
        assert refused.status_code == 404
        _nosniff(refused)


# ---------- timeline iframe ----------

def test_timeline_iframe_cannot_act_as_the_app():
    source = (Path(__file__).resolve().parents[2] / "frontend/src/features/f16/EventBody.tsx").read_text(encoding="utf-8")
    sandboxes = re.findall(r'sandbox="([^"]*)"', source)
    assert sandboxes == ["allow-modals allow-scripts"]
