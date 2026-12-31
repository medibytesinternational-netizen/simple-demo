"""Authorization AZ-04 (Phase 4, Step 3; decision D-AZ-08 option B): a Nurse's lab report stays UNCONFIRMED.

A Nurse's clean lab report is processed at once: the values stay off the timeline, marked UNCONFIRMED, the safety
rules run on them and any alert says UNCONFIRMED. Only a confirm_document holder (Senior, Junior) confirms them,
which puts them on the record and replaces the alerts, or rejects them, after which they can never be saved.
Doctors' uploads auto-commit as before.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Alert, AuditEntry, Document
from app.routes.documents import _process_unconfirmed
from app.services import identity

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, text_pdf, user

CRITICAL = ["CITY LAB REPORT", "Collected: 03 Sep 2026 07:40", "Sodium 118 mmol/L (135-145)", "Potassium 6.8 mmol/L (3.5-5.1)"]
UNCONFIRMED_TITLES = {"UNCONFIRMED result: Unreviewed abnormal result: Sodium",
                      "UNCONFIRMED result: Unreviewed abnormal result: Potassium"}
CONFIRMED_TITLES = {"Unreviewed abnormal result: Sodium", "Unreviewed abnormal result: Potassium"}
REASON = {"reason": "The reader took the reference range as the result"}


def _upload(client, who: str, lines=CRITICAL) -> dict:
    response = client.post("/api/documents/upload", files={"file": ("report.pdf", text_pdf(lines), "application/pdf")},
                           data={"doc_type": "lab_report"}, headers=user(who))
    assert response.status_code == 200, response.text
    return response.json()


def _events(client, doc_id: str) -> list[dict]:
    rows = client.get("/api/patients/pat_ravi/timeline?limit=500", headers=user(SENIOR)).json()["events"]
    return [e for e in rows if (e.get("payload") or {}).get("document_id") == doc_id]


def _alerts(doc_id: str | None = None) -> list[Alert]:
    with SessionLocal() as db:
        rows = db.scalars(select(Alert).where(Alert.patient_id == "pat_ravi")).all()
        return [a for a in rows if doc_id is None or (a.dedupe_key or "").startswith(f"unconfirmed:{doc_id}:")]


def _audit(doc_id: str, action: str) -> list[AuditEntry]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEntry).where(AuditEntry.entity_id == doc_id, AuditEntry.action == action)))


def _open_by_title() -> dict[str, int]:
    counts: dict[str, int] = {}
    for alert in _alerts():
        if alert.status == "open":
            counts[alert.title] = counts.get(alert.title, 0) + 1
    return counts


@pytest.fixture()
def nurse_doc(fresh):
    """A Nurse's clean lab report with two abnormal values, on the empty record."""
    return fresh, _upload(fresh, NURSE)


def test_a_nurse_upload_is_processed_but_stays_unconfirmed_and_off_the_record(nurse_doc):
    client, doc = nurse_doc
    assert doc["results_status"] == "unconfirmed" and doc["auto_committed"] is False and doc["labs"] == []
    assert doc["ocr_status"] == "needs_confirmation" and doc["confirmed_by"] is None
    assert doc["extracted"]["result_status"] == "unconfirmed" and len(doc["extracted"]["fields"]) == 2
    assert _events(client, doc["id"]) == []  # nothing on the timeline
    unreviewed = {lab["name"] for lab in client.get("/api/investigations", headers=user(SENIOR)).json()["unreviewed"]}
    assert not unreviewed & {"Sodium", "Potassium"}  # not in confirmed workflows
    [entry] = _audit(doc["id"], "document_processed_unconfirmed")
    assert entry.actor_type == "system" and entry.meta["uploaded_by"] == identity.DIRECTORY[NURSE].name
    assert entry.after["result_status"] == "unconfirmed" and not _audit(doc["id"], "document_auto_committed")


def test_safety_rules_run_at_once_and_the_alerts_say_unconfirmed(nurse_doc):
    _, doc = nurse_doc
    alerts = _alerts(doc["id"])
    assert {a.title for a in alerts} == UNCONFIRMED_TITLES == {a["title"] for a in doc["new_alerts"]}
    assert all(a.status == "open" and a.evidence_event_ids == [] for a in alerts)  # no record event behind them
    assert all("Read from report.pdf and not confirmed by a doctor" in a.explanation for a in alerts)
    assert not CONFIRMED_TITLES & set(_open_by_title())  # no confirmed-looking alert


@pytest.mark.parametrize("doctor", [JUNIOR, SENIOR])
def test_a_doctor_confirms_and_the_confirmed_alerts_replace_the_unconfirmed_ones(nurse_doc, doctor):
    client, doc = nurse_doc
    done = client.post(f"/api/documents/{doc['id']}/commit", headers=user(doctor))
    assert done.status_code == 200, done.text
    assert {e["payload"]["name"] for e in _events(client, doc["id"])} == {"Sodium", "Potassium"}
    assert done.json()["document"]["extracted"]["result_status"] == "confirmed"
    assert {a.status for a in _alerts(doc["id"])} == {"resolved"}
    open_now = _open_by_title()
    assert {title: open_now.get(title) for title in CONFIRMED_TITLES} == dict.fromkeys(CONFIRMED_TITLES, 1)  # one each
    assert not UNCONFIRMED_TITLES & set(open_now)
    resolved = [e for e in _all_alert_audits(doc["id"]) if e.action == "alert_resolved"]
    assert len(resolved) == 2 and {e.actor_name for e in resolved} == {identity.DIRECTORY[doctor].name}
    assert _audit(doc["id"], "document_confirmed")[0].actor_name == identity.DIRECTORY[doctor].name


def _all_alert_audits(doc_id: str) -> list[AuditEntry]:
    ids = [a.id for a in _alerts(doc_id)]
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEntry).where(AuditEntry.entity_id.in_(ids))))


def test_a_doctor_rejects_wrong_values_and_they_can_never_be_saved(nurse_doc):
    client, doc = nurse_doc
    url = f"/api/documents/{doc['id']}/reject-values"
    short = client.post(url, json={"reason": "wrong"}, headers=user(JUNIOR))
    assert short.status_code == 400 and len(client.get(f"/api/documents/{doc['id']}").json()["extracted"]["fields"]) == 2
    rejected = client.post(url, json=REASON, headers=user(JUNIOR))
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()
    assert body["extracted"]["fields"] == [] and body["extracted"]["result_status"] == "rejected"
    assert body["ocr_status"] == "needs_manual_entry"
    kept = body["extracted"]["rejected_fields"][0]
    assert kept["reason"] == REASON["reason"] and {f["name"] for f in kept["fields"]} == {"Sodium", "Potassium"}
    assert {a.status for a in _alerts(doc["id"])} == {"resolved"}
    assert all(REASON["reason"] in a.resolution for a in _alerts(doc["id"]))
    # The rejected values cannot be committed by accident.
    refused = client.post(f"/api/documents/{doc['id']}/commit", headers=user(SENIOR))
    assert refused.status_code == 400 and "Nothing to commit" in refused.json()["detail"]
    assert _events(client, doc["id"]) == []
    [entry] = _audit(doc["id"], "document_values_rejected")
    assert entry.after["reason"] == REASON["reason"] and len(entry.before["fields"]) == 2
    assert entry.meta["uploaded_by"] == identity.DIRECTORY[NURSE].name


@pytest.mark.parametrize("doctor", [JUNIOR, SENIOR])
def test_doctors_uploads_keep_auto_committing(fresh, doctor):
    doc = _upload(fresh, doctor)
    assert doc["auto_committed"] is True and doc["results_status"] is None
    assert doc["ocr_status"] == "confirmed" and len(_events(fresh, doc["id"])) == 2
    assert _alerts(doc["id"]) == [] and not _audit(doc["id"], "document_processed_unconfirmed")


@pytest.mark.parametrize("who", [NURSE, ADMIN])
def test_only_confirm_document_holders_confirm_or_reject(nurse_doc, who):
    client, doc = nurse_doc
    for method, path, body in (("commit", "commit", None), ("reject", "reject-values", REASON),
                               ("field", "confirm-field", {"index": 0})):
        refused = client.post(f"/api/documents/{doc['id']}/{path}", json=body, headers=user(who))
        assert refused.status_code == 403, (method, refused.text)
    after = client.get(f"/api/documents/{doc['id']}", headers=user(SENIOR)).json()
    assert after["extracted"]["result_status"] == "unconfirmed" and after["ocr_status"] == "needs_confirmation"
    assert _events(client, doc["id"]) == [] and {a.status for a in _alerts(doc["id"])} == {"open"}


def test_repeat_processing_raises_no_duplicate_alerts_or_events(nurse_doc):
    client, doc = nurse_doc
    before = sorted(a.id for a in _alerts())
    tokens = identity.set_context(NURSE, "pat_ravi")
    try:
        with SessionLocal() as db:
            assert _process_unconfirmed(db, db.get(Document, doc["id"])) == []
            db.commit()
    finally:
        identity.reset_context(tokens)
    assert sorted(a.id for a in _alerts()) == before and _events(client, doc["id"]) == []
    assert len(_audit(doc["id"], "document_processed_unconfirmed")) == 1
    # A second Nurse upload of the same report is a new document with its own alerts, never a merge into the first.
    second = _upload(client, NURSE)
    assert {a.title for a in _alerts(second["id"])} == UNCONFIRMED_TITLES
    assert all(_open_by_title()[title] == 2 for title in UNCONFIRMED_TITLES)


def test_another_patients_document_cannot_be_rejected(nurse_doc):
    client, doc = nurse_doc
    other = client.post("/api/patients", headers=user(ADMIN),
                        json={"name": "Priya Nair", "age": 34, "sex": "Female", "allergies": ["Penicillin - rash"]}).json()["patient"]["id"]
    refused = client.post(f"/api/documents/{doc['id']}/reject-values", json=REASON,
                          headers={**user(JUNIOR), "X-Patient-Id": other})
    assert refused.status_code == 404  # the same answer as an unknown document
    assert client.get(f"/api/documents/{doc['id']}").json()["extracted"]["result_status"] == "unconfirmed"


# --- the critical rule (R1: metformin at eGFR below 30), on the rehearsal record where metformin is active -------

EGFR = ["Collected: 03 Sep 2026 07:40", "eGFR 22 mL/min/1.73m2 (> 90)"]


def _r1(client) -> list[dict]:
    return [a for a in client.get("/api/alerts", headers=user(SENIOR)).json()["alerts"] if a["rule_id"] == "R1"]


def test_an_open_confirmed_critical_alert_is_not_raised_again_as_unconfirmed(client):
    assert [a["status"] for a in _r1(client)] == ["open"]
    doc = _upload(client, NURSE, EGFR)
    assert not [a for a in _alerts(doc["id"]) if a.rule_id == "R1"]  # no duplicate of the open confirmed R1
    assert len(_r1(client)) == 1


def test_an_unconfirmed_value_raises_the_critical_rule_at_once(client):
    [confirmed] = _r1(client)
    assert client.post(f"/api/alerts/{confirmed['id']}/acknowledge", json={}, headers=user(SENIOR)).status_code == 200
    doc = _upload(client, NURSE, EGFR)
    [alert] = [a for a in _alerts(doc["id"]) if a.rule_id == "R1"]
    assert alert.severity == "critical" and alert.status == "open"
    assert alert.title == "UNCONFIRMED result: Metformin contraindicated at eGFR below 30"
    assert "unconfirmed result from report.pdf" in alert.explanation
    assert all(item.startswith("evt_") for item in alert.evidence_event_ids)  # only the real metformin order


# --- final-review corrections: review queue, reject scope, alert-quality figures -------------------------------

LOW_CONFIDENCE = ["Sodium 118 (135-145)"]  # no unit: read at 0.7, so a doctor's upload waits for confirmation


def _doc(client, doc_id: str) -> dict:
    return client.get(f"/api/documents/{doc_id}", headers=user(SENIOR)).json()


def test_confirming_single_fields_keeps_the_document_in_the_doctors_queue(nurse_doc):
    client, doc = nurse_doc
    for index in range(2):
        confirmed = client.post(f"/api/documents/{doc['id']}/confirm-field", json={"index": index}, headers=user(JUNIOR))
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["ocr_status"] == "needs_confirmation"  # still pending, even with every field checked
    typed = client.post(f"/api/documents/{doc['id']}/fields", headers=user(JUNIOR),
                        json={"name": "Chloride", "value": "98", "unit": "mmol/L", "reference_range": "98-107"})
    assert typed.status_code == 200 and typed.json()["ocr_status"] == "needs_confirmation"
    assert _events(client, doc["id"]) == [] and {a.status for a in _alerts(doc["id"])} == {"open"}
    saved = client.post(f"/api/documents/{doc['id']}/commit", headers=user(JUNIOR))
    assert saved.status_code == 200 and saved.json()["document"]["ocr_status"] == "confirmed"  # leaves the queue now


def test_a_doctors_own_low_confidence_document_still_becomes_reviewed(fresh):
    doc = _upload(fresh, SENIOR, LOW_CONFIDENCE)
    assert doc["ocr_status"] == "needs_confirmation" and doc["results_status"] is None
    confirmed = fresh.post(f"/api/documents/{doc['id']}/confirm-field", json={"index": 0}, headers=user(SENIOR))
    assert confirmed.json()["ocr_status"] == "reviewed"  # unchanged behaviour outside AZ-04


def test_reject_is_refused_for_documents_that_are_not_unconfirmed_results(fresh):
    doc = _upload(fresh, SENIOR, LOW_CONFIDENCE)  # an ordinary OCR document awaiting a doctor
    refused = fresh.post(f"/api/documents/{doc['id']}/reject-values", json=REASON, headers=user(SENIOR))
    assert refused.status_code == 409 and "UNCONFIRMED" in refused.json()["detail"]
    after = _doc(fresh, doc["id"])
    assert len(after["extracted"]["fields"]) == 1 and "rejected_fields" not in after["extracted"]
    assert not _audit(doc["id"], "document_values_rejected")
    nurse = _upload(fresh, NURSE)
    assert fresh.post(f"/api/documents/{nurse['id']}/reject-values", json=REASON, headers=user(JUNIOR)).status_code == 200
    again = fresh.post(f"/api/documents/{nurse['id']}/reject-values", json=REASON, headers=user(JUNIOR))
    assert again.status_code == 409  # already rejected: no longer UNCONFIRMED


def _quality(client) -> dict:
    response = client.get("/api/alerts/quality", headers=user(ADMIN))
    assert response.status_code == 200, response.text
    return response.json()


def test_unconfirmed_alerts_are_kept_out_of_the_rule_figures_and_counted_on_their_own(fresh):
    before = _quality(fresh)
    first, second = _upload(fresh, NURSE), _upload(fresh, NURSE)
    raised = _quality(fresh)
    assert raised["rules"] == before["rules"]  # the confirmed-result figures do not move
    assert raised["unconfirmed"] == {"raised": 4, "open": 4, "confirmed": 0, "rejected": 0, "dismissed": 0}
    assert fresh.post(f"/api/documents/{first['id']}/commit", headers=user(JUNIOR)).status_code == 200
    assert fresh.post(f"/api/documents/{second['id']}/reject-values", json=REASON, headers=user(JUNIOR)).status_code == 200
    after = _quality(fresh)
    assert after["unconfirmed"] == {"raised": 4, "open": 0, "confirmed": 2, "rejected": 2, "dismissed": 0}
    r3_before = next(rule for rule in before["rules"] if rule["rule_id"] == "R3")
    r3_after = next(rule for rule in after["rules"] if rule["rule_id"] == "R3")
    assert r3_after["opened"] == r3_before["opened"] + 2  # only the two confirmed-result alerts
    assert r3_after["auto_resolved"] == r3_before["auto_resolved"]  # a doctor's decision is not auto-resolution
    assert set(after) >= {"rules", "sample_size", "note"}  # the existing response is unchanged
