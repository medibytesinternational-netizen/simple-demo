"""AUD-09: two requests at the same moment must not both act on the same record.

Each state change used to read the status, check it, then write, with nothing stopping a second request from
passing the same check. A double-click or a retry therefore made two events, two orders or two audit entries.

The races are forced, not hoped for: a gate holds both requests just after the check, so both have passed it
before either writes. A fixed route makes the second request wait for the first (it takes the record's lock
first), so the gate times out there and the second request sees the finished work and is refused.
"""

from __future__ import annotations

import importlib
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditEntry

from .helpers import ADMIN, NURSE, SENIOR, FakeMediBytesHTTP, user
from .test_f11_referral import _sent_referral
from .test_f15_tasks import _make
from .test_progress_notes import _draft

DOCTOR = user(SENIOR)
GATE_SECONDS = 1.5


def gate(monkeypatch, target: str, *, after_call: bool = False) -> None:
    """Hold the first two callers of ``target`` (dotted path) until both have arrived, or 1.5 s."""
    module_path, name = target.rsplit(".", 1)
    real = getattr(importlib.import_module(module_path), name)
    barrier = threading.Barrier(2)
    waited: set[int] = set()

    def wait() -> None:
        if threading.get_ident() in waited:
            return
        waited.add(threading.get_ident())
        try:
            barrier.wait(timeout=GATE_SECONDS)
        except threading.BrokenBarrierError:
            pass  # the other request is queued behind this one's lock: carry on

    def wrapped(*args, **kwargs):
        if not after_call:
            wait()
        result = real(*args, **kwargs)
        if after_call:
            wait()
        return result

    monkeypatch.setattr(target, wrapped)


def race(*calls):
    """Run the calls at the same time; returns their responses in order."""
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [future.result() for future in [pool.submit(call) for call in calls]]


def audit_entries(entity_id: str, action: str) -> list[AuditEntry]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditEntry).where(AuditEntry.entity_id == entity_id, AuditEntry.action == action)))


def timeline(client, **match) -> list[dict]:
    rows = client.get("/api/patients/pat_ravi/timeline?limit=500", headers=DOCTOR).json()["events"]
    return [e for e in rows if all((e.get("payload") or {}).get(k) == v or e.get(k) == v for k, v in match.items())]


def one_wins(responses) -> None:
    codes = sorted(r.status_code for r in responses)
    assert codes[0] == 200 and codes[1] in (200, 400, 409), [(r.status_code, r.text[:120]) for r in responses]


# --- a draft is signed once -------------------------------------------------------------------------------

def test_two_simultaneous_approvals_sign_the_draft_once(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake)
    gate(monkeypatch, "app.services.drafts.acting_name")
    url = f"/api/drafts/{draft['id']}/approve"
    one_wins(race(lambda: client.post(url, json={}, headers=DOCTOR), lambda: client.post(url, json={}, headers=DOCTOR)))
    assert len(timeline(client, draft_id=draft["id"])) == 1, "the note was signed into the record twice"
    assert len(audit_entries(draft["id"], "draft_approved")) == 1


# --- a medicine is started once -------------------------------------------------------------------------------

def test_two_simultaneous_starts_make_one_active_order(fresh, monkeypatch):
    gate(monkeypatch, "app.services.medicines.get_state", after_call=True)
    body = {"action": "start", "drug": "Paracetamol", "dose": "500 mg", "route": "PO", "reason": "Pain control for the patient"}
    first, second = race(
        lambda: fresh.post("/api/medications/orders", json=body, headers=DOCTOR),
        lambda: fresh.post("/api/medications/orders", json=body, headers=DOCTOR),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 400], (first.text, second.text)
    assert len(timeline(fresh, type="med_order", drug="Paracetamol")) == 1, "two active orders for one medicine"


# --- a task is completed once ---------------------------------------------------------------------------------

def test_two_simultaneous_completions_complete_the_task_once(client, monkeypatch):
    task = _make(client)
    assert client.patch(f"/api/tasks/{task['id']}", json={"status": "acknowledged"}, headers=user(NURSE)).status_code == 200
    gate(monkeypatch, "app.services.tasks.check_transition", after_call=True)
    url = f"/api/tasks/{task['id']}"
    first, second = race(
        lambda: client.patch(url, json={"status": "completed"}, headers=user(NURSE)),
        lambda: client.patch(url, json={"status": "completed"}, headers=user(NURSE)),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
    done = [a for a in audit_entries(task["id"], "task_status_changed") if (a.after or {}).get("status") == "completed"]
    assert len(done) == 1, "the task was completed, and charted, twice"


# --- a referral moves on once -------------------------------------------------------------------------------

def test_two_simultaneous_acknowledgements_acknowledge_the_referral_once(client, monkeypatch):
    referral = _sent_referral(client)
    gate(monkeypatch, "app.routes.referrals.utcnow")
    url = f"/api/referrals/{referral['id']}/acknowledge"
    first, second = race(lambda: client.post(url, json={}, headers=DOCTOR), lambda: client.post(url, json={}, headers=DOCTOR))
    assert sorted([first.status_code, second.status_code]) == [200, 400], (first.text, second.text)
    assert len(timeline(client, type="referral_update", referral_id=referral["id"])) == 1
    assert len(audit_entries(referral["id"], "referral_acknowledged")) == 1


def test_two_simultaneous_completions_complete_the_referral_once(client, monkeypatch):
    referral = _sent_referral(client)
    gate(monkeypatch, "app.routes.referrals.utcnow")
    url = f"/api/referrals/{referral['id']}/complete"
    body = {"response_summary": "Seen, no change."}
    first, second = race(lambda: client.post(url, json=body, headers=DOCTOR), lambda: client.post(url, json=body, headers=DOCTOR))
    assert sorted([first.status_code, second.status_code]) == [200, 400], (first.text, second.text)
    assert len(timeline(client, type="referral_consult", referral_id=referral["id"])) == 1
    assert len(audit_entries(referral["id"], "referral_completed")) == 1


# --- a finished recording is saved once, and charged once -----------------------------------------------------------

def test_two_overlapping_status_polls_save_one_transcript_and_one_charge(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    from .test_progress_notes import _consent

    _consent(client, DOCTOR)
    meta = client.get("/api/meta", headers=DOCTOR).json()
    encounter = meta["encounter"]["id"]
    from .helpers import WEBM_AUDIO

    sent = client.post(
        f"/api/notes/transcribe?encounter_id={encounter}",
        files={"file": ("p.webm", WEBM_AUDIO, "audio/webm")}, data={"feature": "F1"}, headers=DOCTOR,
    )
    assert sent.status_code == 200, sent.text
    audio_id = sent.json()["audio_id"]
    fake.set_success(sent.json()["job_id"], FakeMediBytesHTTP.TRANSCRIPT)
    transcripts_before = len(timeline(client, type="transcript"))
    charges_before = len([row for row in client.get("/api/credits", headers=user(ADMIN)).json()["ledger"] if row.get("operation") == "voice_note"])
    gate(monkeypatch, "app.services.transcription.apply_api_status")
    url = f"/api/notes/transcriptions/{audio_id}?encounter_id={encounter}"
    first, second = race(lambda: client.get(url, headers=DOCTOR), lambda: client.get(url, headers=DOCTOR))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert len(timeline(client, type="transcript")) == transcripts_before + 1, "the recording was saved twice"
    charges = [row for row in client.get("/api/credits", headers=user(ADMIN)).json()["ledger"] if row.get("operation") == "voice_note"]
    assert len(charges) == charges_before, "the polls charged again (the recording is charged once, when it is accepted)"


# --- an inbound result is stored once -----------------------------------------------------------------------

def test_two_simultaneous_deliveries_of_one_result_store_it_once(client, monkeypatch):
    from .test_s17_integration import fhir_events, ingest, lab

    before = len(fhir_events())
    gate(monkeypatch, "app.integrations.ingest._encounter_for")
    resource = lab("o_race", "Potassium", 5.9, "mmol/L", "HH")
    first, second = race(lambda: ingest(client, resource), lambda: ingest(client, resource))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert sorted([first.json()["created"], second.json()["created"]]) == [0, 1]
    assert len(fhir_events()) == before + 1, "the same result was stored twice"
