"""SUS-05 (replaces T4b auto-commit): reading a report is not reviewing it.

However confident the reader (the AI model or the PDF text layer), an uploaded report waits for a person
with ``confirm_document`` to check it. Nothing reaches the timeline, and no alert is raised from it, until
that person commits it; the commit is recorded under their name. No AI key is used: text-layer reader and
mocks only.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from .helpers import as_user, snapshot, text_pdf

DOCTOR = as_user("u_meera")
PNG = b"\x89PNG\r\n\x1a\n"

CRITICAL = ["CITY LAB REPORT", "Collected: 03 Sep 2026 07:40", "Sodium 118 mmol/L (135-145)", "Potassium 6.8 mmol/L (3.5-5.1)"]
NORMAL = ["Sodium 140 mmol/L (135-145)"]
NO_UNIT = ["Sodium 118 (135-145)"]  # no unit: confidence 0.7

NEW_KEYS = {"auto_committed", "auto_commit_error", "labs", "events", "new_alerts"}
OLD_KEYS = {
    "id", "filename", "mime", "doc_type", "ocr_status", "raw_text", "extracted", "uploaded_by",
    "uploaded_at", "confirmed_by", "confirmed_at", "image_url",
}


def upload(client, content, doc_type="lab_report", name="report.pdf", mime="application/pdf"):
    response = client.post(
        "/api/documents/upload", files={"file": (name, content, mime)}, data={"doc_type": doc_type}, headers=DOCTOR,
    )
    assert response.status_code == 200, response.text
    return response.json()


def lab_upload(client, lines):
    return upload(client, text_pdf(lines))


def events_of(client, doc_id, types=None):
    url = "/api/patients/pat_ravi/timeline?limit=500" + (f"&types={types}" if types else "")
    return [e for e in client.get(url).json()["events"] if e.get("payload", {}).get("document_id") == doc_id]


def r3(client):
    return [a for a in client.get("/api/alerts").json()["alerts"] if a["rule_id"] == "R3"]


def audit_of(client, doc_id):
    return client.get(f"/api/audit/{doc_id}").json()["audit"]


def balance(client):
    return client.get("/api/credits").json()["balance"]


def _assert_pending(client, doc, before_alerts):
    assert doc["ocr_status"] == "needs_confirmation" and doc["auto_committed"] is False
    assert doc["confirmed_by"] is None and doc["confirmed_at"] is None
    assert doc["labs"] == [] and doc["events"] == [] and doc["new_alerts"] == []
    assert events_of(client, doc["id"]) == []
    assert [a for a in r3(client) if a["id"] not in before_alerts] == []
    actions = [e["action"] for e in audit_of(client, doc["id"])]
    assert "document_confirmed" not in actions and "timeline_committed" not in actions


# ---------- a confident reading still waits for a person ----------

def test_high_confidence_abnormal_lab_waits_with_no_timeline_entry_or_alert(fresh):
    client = fresh
    before = {a["id"] for a in r3(client)}
    doc = lab_upload(client, CRITICAL)
    assert all(f["confidence"] >= 0.8 for f in doc["extracted"]["fields"])  # confident reading
    _assert_pending(client, doc, before)
    ocr = next(e for e in audit_of(client, doc["id"]) if e["action"] == "document_ocr_completed")
    assert ocr["actor_type"] == "system" and ocr["after"]["needs_confirmation"] is False


def test_a_confident_ai_model_reading_is_not_a_review(client, monkeypatch):
    fields = [{"name": "Potassium", "value": "6.8", "unit": "mmol/L", "reference_range": "3.5-5.1",
               "collected_at": "2026-09-03", "confidence": 0.99, "page": 1}]
    monkeypatch.setattr("app.services.ocr.settings", SimpleNamespace(effective_llm_mode="live", openai_model="test-model"))
    monkeypatch.setattr("app.services.ocr._live_extract", lambda *a, **k: {"fields": fields, "raw_text": "x"})
    before = {a["id"] for a in r3(client)}
    doc = lab_upload(client, NORMAL)
    _assert_pending(client, doc, before)
    ocr = next(e for e in audit_of(client, doc["id"]) if e["action"] == "document_ocr_completed")
    assert ocr["actor_type"] == "model" and ocr["actor_name"] == "test-model"  # provenance kept


def test_a_doctor_commit_puts_it_on_the_timeline_unreviewed_and_raises_r3(fresh):
    client = fresh
    before = {a["id"] for a in r3(client)}
    doc = lab_upload(client, CRITICAL)
    done = client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR)
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["document"]["ocr_status"] == "confirmed" and body["document"]["confirmed_by"] == "Dr. Meera Shah"
    events = events_of(client, doc["id"], "lab_result")
    by_name = {e["payload"]["name"]: e for e in events}
    assert set(by_name) == {"Sodium", "Potassium"}
    # Confirming the transcription is not a clinician's review of the result.
    assert {e["payload"]["review_status"] for e in events} == {"unreviewed"}
    assert all(e["author_type"] == "human" and e["author_name"] == "Dr. Meera Shah" for e in events)
    assert all(e["payload"]["document_id"] == doc["id"] for e in events)  # source kept
    new = {a["title"]: a for a in r3(client) if a["id"] not in before}
    assert set(new) == {"Unreviewed abnormal result: Sodium", "Unreviewed abnormal result: Potassium"}
    assert new["Unreviewed abnormal result: Sodium"]["evidence_event_ids"] == [by_name["Sodium"]["id"]]
    confirmed = [e for e in audit_of(client, doc["id"]) if e["action"] == "document_confirmed"]
    assert len(confirmed) == 1 and confirmed[0]["actor_type"] == "user" and confirmed[0]["actor_name"] == "Dr. Meera Shah"
    assert client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR).status_code == 409  # once only
    assert len(events_of(client, doc["id"])) == 2


def test_a_wrong_reading_is_corrected_before_it_reaches_the_timeline(client):
    doc = lab_upload(client, NORMAL)
    fixed = client.post(f"/api/documents/{doc['id']}/confirm-field", json={"index": 0, "value": "141"}, headers=DOCTOR)
    assert fixed.status_code == 200, fixed.text
    assert events_of(client, doc["id"]) == []  # still nothing until the commit
    assert client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR).status_code == 200
    assert [e["payload"]["value"] for e in events_of(client, doc["id"], "lab_result")] == ["141"]
    corrected = next(e for e in audit_of(client, doc["id"]) if e["action"] == "document_field_confirmed")
    assert corrected["actor_name"] == "Dr. Meera Shah" and corrected["after"]["value"] == "141"


def test_low_confidence_values_must_be_confirmed_before_the_commit(client):
    doc = upload(client, text_pdf(NO_UNIT))
    assert doc["ocr_status"] == "needs_confirmation"
    assert client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR).status_code == 400
    assert events_of(client, doc["id"]) == []
    assert client.post(f"/api/documents/{doc['id']}/confirm-field", json={"index": 0, "value": "118"}, headers=DOCTOR).status_code == 200
    assert client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR).status_code == 200
    assert len(events_of(client, doc["id"], "lab_result")) == 1


@pytest.mark.parametrize("user_id", ["u_arjun", "u_kiran", "u_anita"])
def test_only_a_role_with_confirm_document_may_confirm_or_commit(client, user_id):
    doc = lab_upload(client, CRITICAL)
    before = snapshot()
    other = as_user(user_id)
    base = f"/api/documents/{doc['id']}"
    assert client.post(f"{base}/confirm-field", json={"index": 0, "value": "1"}, headers=other).status_code == 403
    assert client.post(f"{base}/fields", json={"name": "Urea", "value": "5"}, headers=other).status_code == 403
    assert client.post(f"{base}/commit", headers=other).status_code == 403
    assert snapshot() == before


def test_scan_with_no_text_needs_manual_entry(client):
    doc = upload(client, PNG, name="scan.png", mime="image/png")
    assert doc["ocr_status"] == "needs_manual_entry" and doc["auto_committed"] is False
    assert events_of(client, doc["id"]) == []


@pytest.mark.parametrize(
    "doc_type, lines, event_type",
    [
        ("prescription", ["Metformin 500 mg twice daily", "Atorvastatin 20 mg at night"], "med_order"),
        ("radiology_report", ["Findings: Clear lung fields.", "Impression: No acute disease."], "document_review"),
        ("discharge_summary", ["Diagnosis: Community acquired pneumonia", "Conclusion: Improved"], "document_review"),
    ],
)
def test_other_document_types_also_wait_for_a_person(client, doc_type, lines, event_type):
    home_before = client.get("/api/patients/pat_ravi/state").json()["home_meds"]
    doc = upload(client, text_pdf(lines), doc_type)
    assert doc["ocr_status"] == "needs_confirmation" and doc["auto_committed"] is False
    assert events_of(client, doc["id"]) == []
    assert client.get("/api/patients/pat_ravi/state").json()["home_meds"] == home_before
    done = client.post(f"/api/documents/{doc['id']}/commit", headers=DOCTOR)
    assert done.status_code == 200, done.text
    assert events_of(client, doc["id"], event_type)


# ---------- credits and compatibility ----------

def test_credits_are_charged_once_exactly_as_before(client):
    start = balance(client)
    lab_upload(client, CRITICAL)
    assert balance(client) == start - 1
    ledger = client.get("/api/credits").json()["ledger"]
    assert [(e["operation"], e["units"], e["feature"]) for e in ledger[:1]] == [("report_reading", 1, "F8")]


@pytest.mark.parametrize("kind", ["clean", "low", "image", "rx"])
def test_upload_response_keeps_old_keys_and_always_has_the_new_ones(client, kind):
    doc = {
        "clean": lambda: lab_upload(client, NORMAL),
        "low": lambda: lab_upload(client, NO_UNIT),
        "image": lambda: upload(client, PNG, name="s.png", mime="image/png"),
        "rx": lambda: upload(client, text_pdf(["Metformin 500 mg twice daily"]), "prescription"),
    }[kind]()
    assert OLD_KEYS <= set(doc) and NEW_KEYS <= set(doc)
    assert doc["auto_committed"] is False and doc["auto_commit_error"] is None


def test_document_list_shows_the_uploaded_report_as_waiting(client):
    doc = lab_upload(client, NORMAL)
    listed = {d["id"]: d for d in client.get("/api/documents").json()["documents"]}
    assert listed[doc["id"]]["ocr_status"] == "needs_confirmation" and listed[doc["id"]]["confirmed_by"] is None
    assert listed["doc_seed_outside"]["ocr_status"] == "needs_confirmation"
