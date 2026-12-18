"""AUD-12: long PDFs are read to a stated cap (50 pages); a longer one is never saved as clean; failures are recorded."""

from __future__ import annotations

import io
import json
import logging
from types import SimpleNamespace

import pytest
from pypdf import PdfReader, PdfWriter
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import AuditEntry
from app.services import ocr

from .helpers import text_pdf
from .test_f08_documents import events_of, upload

FILLER = ["CITY LAB REPORT", "Collected: 03 Sep 2026 07:40"]


def pdf_of(pages: list[list[str]]) -> bytes:
    """One real text page per entry."""
    writer = PdfWriter()
    for lines in pages:
        for page in PdfReader(io.BytesIO(text_pdf(lines))).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def long_report(total: int, late_page: int | None = None) -> bytes:
    pages = [FILLER + ["Creatinine 1.0 mg/dL (0.7-1.3)"]] + [[f"Page {n} narrative text"] for n in range(2, total + 1)]
    if late_page:
        pages[late_page - 1] = ["Potassium 4.1 mmol/L (3.5-5.1)"]
    return pdf_of(pages)


def ocr_audit(document_id: str) -> dict:
    db = SessionLocal()
    try:
        row = db.scalars(select(AuditEntry).where(AuditEntry.entity_id == document_id, AuditEntry.action == "document_ocr_completed")).one()
        return row.meta or {}
    finally:
        db.close()


def names(body) -> set[str]:
    return {f["name"] for f in body["extracted"]["fields"]}


def test_a_result_on_page_12_is_read(client):
    body = upload(client, "lab.pdf", long_report(12, late_page=12), "application/pdf").json()
    assert names(body) == {"Creatinine", "Potassium"}
    assert not body["extracted"].get("warnings")


def test_exactly_50_pages_is_read_in_full_without_a_warning(client):
    body = upload(client, "lab.pdf", long_report(50, late_page=50), "application/pdf").json()
    assert names(body) == {"Creatinine", "Potassium"}
    assert not body["extracted"].get("warnings")
    assert body["ocr_status"] == "confirmed"  # a clean report is still saved automatically


def test_a_longer_pdf_reads_the_first_50_warns_and_needs_a_person(client):
    body = upload(client, "lab.pdf", long_report(60, late_page=55), "application/pdf").json()
    assert names(body) == {"Creatinine"}  # page 55 is past the cap
    assert any("first 50 of 60 pages" in w for w in body["extracted"]["warnings"])
    assert body["ocr_status"] == "needs_confirmation"  # never "reviewed", so never saved on its own
    assert body["auto_committed"] is False
    assert events_of(client, body["id"]) == []
    meta = ocr_audit(body["id"])
    assert (meta["pages_total"], meta["pages_read"], meta["truncated"]) == (60, 50, True)


def test_a_person_can_still_confirm_and_commit_a_truncated_document(client):
    body = upload(client, "lab.pdf", long_report(60), "application/pdf").json()
    assert body["ocr_status"] == "needs_confirmation"
    confirmed = client.post(f"/api/documents/{body['id']}/confirm-field", json={"index": 0})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["ocr_status"] == "reviewed"  # a person has now looked at every value
    assert client.post(f"/api/documents/{body['id']}/commit").status_code == 200


def test_an_unreadable_pdf_is_recorded_not_swallowed(client, caplog):
    with caplog.at_level(logging.WARNING):
        body = upload(client, "broken.pdf", b"%PDF-1.4 this is not a real pdf", "application/pdf").json()
    assert body["ocr_status"] == "needs_manual_entry"
    assert any("could not be read" in w for w in body["extracted"]["warnings"])
    assert ocr_audit(body["id"])["read_error"]
    assert any("broken.pdf" in r.getMessage() or "could not be read" in r.getMessage() for r in caplog.records)


def test_a_scan_with_no_text_layer_has_no_read_error(client):
    body = upload(client, "scan.pdf", pdf_of([[""]]), "application/pdf").json()
    assert body["ocr_status"] == "needs_manual_entry"
    assert "read_error" not in ocr_audit(body["id"])


def test_a_failed_live_read_is_recorded_without_its_message(client, monkeypatch):
    monkeypatch.setattr(type(settings), "effective_llm_mode", property(lambda _self: "live"))

    def broken(*_a, **_k):
        raise RuntimeError("secret-key-sk-123 rejected")

    monkeypatch.setattr(ocr, "_live_extract", broken)
    body = upload(client, "lab.pdf", long_report(3), "application/pdf").json()
    assert names(body) == {"Creatinine"}  # the text-layer reader still ran
    meta = ocr_audit(body["id"])
    assert meta["live_error"] == "RuntimeError"
    assert "secret" not in str(meta)


def test_the_live_text_cut_is_a_warning_too(client, monkeypatch):
    monkeypatch.setattr(type(settings), "effective_llm_mode", property(lambda _self: "live"))
    sent = {}

    class Client:
        def __init__(self, **_k):
            self.chat = self
            self.completions = self

        def create(self, **kwargs):
            sent["prompt"] = kwargs["messages"][1]["content"]
            field = {"name": "Creatinine", "value": "1.0", "unit": "mg/dL", "reference_range": "0.7-1.3", "confidence": 0.95, "page": 1}
            message = SimpleNamespace(content=json.dumps({"document_type": "lab_report", "fields": [field], "raw_text": ""}))
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr("openai.OpenAI", Client)
    pages = [["Creatinine 1.0 mg/dL (0.7-1.3)"] + [f"filler line number {i} " + "x" * 60 for i in range(10)] for _ in range(40)]
    body = upload(client, "lab.pdf", pdf_of(pages), "application/pdf").json()
    assert len(sent["prompt"]) < 21000  # the model was sent a cut text
    assert any("model" in w.lower() and "20000" in w for w in body["extracted"].get("warnings", []))
    assert body["ocr_status"] != "confirmed"
