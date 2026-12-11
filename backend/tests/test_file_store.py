"""Every uploaded and generated file is kept in the database (stored_files), never under UPLOADS_DIR."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import Document, StoredFile
from app.services import file_store

from .helpers import FakeMediBytesHTTP, text_pdf
from .test_patient_registration import LAB, _as, _register, _sign_consult


def test_upload_sign_and_intake_never_touch_the_uploads_folder(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    pid = _register(client)["patient"]["id"]
    _sign_consult(client, pid)  # the signed OPD note becomes notes/<event>.html

    pdf = text_pdf(LAB)
    up = client.post("/api/documents/upload", files={"file": ("lab.pdf", pdf, "application/pdf")},
                     data={"doc_type": "lab_report"}, headers=_as(pid))
    assert up.status_code == 200, up.text
    assert client.get(f"/api/documents/{up.json()['id']}/image", headers=_as(pid)).content == pdf

    sent = client.post("/api/intake/audio", files={"file": ("visit.webm", b"abc", "audio/webm")}, data={"consent": "true"})
    assert sent.status_code == 200, sent.text
    intake_id = sent.json()["intake_id"]
    fake.set_success(next(iter(fake.jobs)), "My name is Arjun Menon. I am 45 years old.")
    assert client.get(f"/api/intake/{intake_id}").json()["status"] == "ready"
    reg = client.post("/api/patients", json={"name": "Arjun Menon", "age": 45, "sex": "Male",
                                             "no_known_allergies": True, "intake_ids": [intake_id]})
    assert reg.status_code == 200, reg.text

    with SessionLocal() as db:
        keys = {key for (key,) in db.query(StoredFile.key)}
        paths = [path for (path,) in db.query(Document.path).filter(Document.patient_id == pid)]
    assert f"intake/{intake_id}/meta.json" in keys and f"intake/{intake_id}/visit.webm" in keys
    assert paths and all(path in keys for path in paths)  # every document points at a stored file
    assert not settings.uploads_dir.exists()


def test_import_copies_old_files_once_and_rewrites_absolute_paths(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    (uploads / "notes").mkdir(parents=True)
    (uploads / "intake" / "itk_0123456789ab").mkdir(parents=True)
    (uploads / "notes" / "evt_old.html").write_bytes(b"<p>signed</p>")
    (uploads / "intake" / "itk_0123456789ab" / "visit.mp3").write_bytes(b"audio")
    meta = {"id": "itk_0123456789ab", "kind": "audio", "path": str(uploads / "intake" / "itk_0123456789ab" / "visit.mp3")}
    (uploads / "intake" / "itk_0123456789ab" / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(file_store, "settings", replace(settings, uploads_dir=uploads))

    with SessionLocal() as db:
        db.add(Document(id="doc_import_test", patient_id="pat_ravi", filename="old.html",
                        # Only SQLite ever stored absolute paths; PostgreSQL stored keys from the start.
                        path="notes/evt_old.html" if settings.clinical_pg_schema else str(uploads / "notes" / "evt_old.html"),
                        mime="text/html"))
        db.commit()
        try:
            assert file_store.import_uploads_dir(db) == 3
            assert file_store.import_uploads_dir(db) == 0  # safe to run on every start
            row = db.get(StoredFile, "notes/evt_old.html")
            assert row.content == b"<p>signed</p>" and row.sha256 == hashlib.sha256(b"<p>signed</p>").hexdigest()
            assert db.get(Document, "doc_import_test").path == "notes/evt_old.html"
            stored_meta = json.loads(file_store.get(db, "intake/itk_0123456789ab/meta.json"))
            assert stored_meta["path"] == "intake/itk_0123456789ab/visit.mp3"

            # The database is now the source of truth: a different file on disk never overwrites it.
            (uploads / "notes" / "evt_old.html").write_bytes(b"<p>changed on disk</p>")
            assert file_store.import_uploads_dir(db) == 0
            assert file_store.get(db, "notes/evt_old.html") == b"<p>signed</p>"
        finally:
            db.query(Document).filter(Document.id == "doc_import_test").delete()
            file_store.delete_prefix(db, "intake/itk_0123456789ab/")
            file_store.delete(db, "notes/evt_old.html")
            db.commit()


@pytest.mark.parametrize("key", ["../escape.txt", "/abs.txt", "notes/../x", "", "notes/a b.html"])
def test_unsafe_keys_are_refused(key):
    with SessionLocal() as db, pytest.raises(ValueError):
        file_store.put(db, key, b"x")
