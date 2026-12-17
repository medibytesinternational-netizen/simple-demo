"""AUD-08: a document already on the timeline cannot be edited through confirm-field.

`/fields` already refused a confirmed document (409). `confirm-field` did not: it changed the stored value and,
when every field was then confident, set the status back to `reviewed`, so `/commit` could run again and write
altered or duplicate lab events. Both routes now apply the same rule.
"""

from __future__ import annotations

from .helpers import SENIOR, text_pdf, user

DOCTOR = user(SENIOR)
CLEAN = ["CITY LAB REPORT", "Collected: 03 Sep 2026 07:40", "Creatinine 1.0 mg/dL (0.7-1.3)", "Potassium 4.1 mmol/L (3.5-5.1)"]
UNSURE = ["Creatinine 1.0 (0.7-1.3)"]  # no unit: low confidence, so a person must confirm it first


def _upload(client, lines):
    response = client.post(
        "/api/documents/upload", files={"file": ("lab.pdf", text_pdf(lines), "application/pdf")},
        data={"doc_type": "lab_report"}, headers=DOCTOR,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _doc(client, doc_id):
    return next(d for d in client.get("/api/documents", headers=DOCTOR).json()["documents"] if d["id"] == doc_id)


def _events(client, doc_id):
    rows = client.get("/api/patients/pat_ravi/timeline?limit=500", headers=DOCTOR).json()["events"]
    return [e for e in rows if (e.get("payload") or {}).get("document_id") == doc_id]


def _audit(client, doc_id):
    return client.get(f"/api/audit/{doc_id}", headers=user("u_meera")).json()["audit"]


def _confirm(client, doc_id, value):
    return client.post(f"/api/documents/{doc_id}/confirm-field", json={"index": 0, "value": value}, headers=DOCTOR)


def test_a_committed_document_cannot_be_edited_and_committed_again(client):
    doc = _upload(client, UNSURE)
    assert _confirm(client, doc["id"], "1.0").status_code == 200  # fine while it is still being reviewed
    assert client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR).status_code == 200
    events, audits = len(_events(client, doc["id"])), len(_audit(client, doc["id"]))

    refused = _confirm(client, doc["id"], "9.9")  # the altered value
    assert refused.status_code == 409 and "already on the timeline" in refused.json()["detail"]

    after = _doc(client, doc["id"])
    assert after["ocr_status"] == "confirmed"  # not put back to "reviewed"
    assert after["extracted"]["fields"][0]["value"] == "1.0"
    assert client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR).status_code == 409
    assert len(_events(client, doc["id"])) == events  # no duplicate or altered lab events
    assert len(_audit(client, doc["id"])) == audits  # a refused edit leaves no "confirmed" audit entry


def test_a_clean_report_saved_automatically_cannot_be_edited_either(client):
    doc = _upload(client, CLEAN)
    assert _doc(client, doc["id"])["ocr_status"] == "confirmed"  # auto-committed on upload
    before = _doc(client, doc["id"])["extracted"]["fields"][0]["value"]
    assert _confirm(client, doc["id"], "99").status_code == 409
    assert _doc(client, doc["id"])["extracted"]["fields"][0]["value"] == before


def test_a_document_still_under_review_can_be_confirmed(client):
    doc = _upload(client, UNSURE)
    assert doc["ocr_status"] == "needs_confirmation"
    done = _confirm(client, doc["id"], "1.0")
    assert done.status_code == 200 and done.json()["ocr_status"] == "reviewed"


def test_both_routes_refuse_a_confirmed_document_the_same_way(client):
    doc = _upload(client, CLEAN)
    typed = client.post(f"/api/documents/{doc['id']}/fields", json={"name": "Sodium", "value": "140"}, headers=DOCTOR)
    edited = _confirm(client, doc["id"], "99")
    assert (typed.status_code, typed.json()) == (edited.status_code, edited.json()) == (409, {"detail": "This document is already on the timeline"})
