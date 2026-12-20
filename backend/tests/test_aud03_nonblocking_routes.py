"""AUD-03: a slow live-AI call must never run on the server's event loop.

The server has one worker. If a route calls the OpenAI client on the event loop, every other request
(including /api/health) waits until it returns, up to the 60 s client timeout. Each test swaps the live
call for a fake that records whether it ran on the event loop, then drives the real route.
"""

from __future__ import annotations

import asyncio

import pytest

from app.config import settings

from .helpers import ADMIN, SENIOR, WEBM_AUDIO, FakeMediBytesHTTP, text_pdf, user

DOCTOR = user(SENIOR)
FRONT_DESK = user(ADMIN)  # registering a patient (intake) is an Admin action
TRANSCRIPT = "My name is Arjun Menon. I am 45 years old. Cough for two weeks."


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.fixture()
def live(monkeypatch):
    """Live mode, with every model call replaced by a recorder. Returns {call name: [on the loop?, ...]}."""
    seen: dict[str, list[bool]] = {"ocr": [], "intake": [], "report": []}
    monkeypatch.setattr(type(settings), "effective_llm_mode", property(lambda _self: "live"))

    def ocr(*_a, **_k):
        seen["ocr"].append(_on_event_loop())
        return None  # no model result: the route falls back to the PDF text layer

    def intake(*_a, **_k):
        seen["intake"].append(_on_event_loop())
        return None  # the rule reader takes over

    def report(*_a, **_k):
        seen["report"].append(_on_event_loop())
        raise RuntimeError("model unavailable")  # the template falls back to the cached sections

    monkeypatch.setattr("app.services.ocr._live_extract", ocr)
    monkeypatch.setattr("app.services.intake._live", intake)
    monkeypatch.setattr("app.services.llm._live_call", report)
    return seen


def _never_on_loop(calls: list[bool]) -> None:
    assert calls, "the live call was never reached, so this test proves nothing"
    assert not any(calls), "the live call ran on the event loop and would freeze every other request"


def test_document_upload_reads_the_report_off_the_event_loop(client, live):
    pdf = text_pdf(["CITY LAB REPORT", "Collected: 03 Sep 2026 07:40", "Creatinine 1.0 mg/dL (0.7-1.3)"])
    response = client.post(
        "/api/documents/upload",
        files={"file": ("lab.pdf", pdf, "application/pdf")},
        data={"doc_type": "lab_report"},
        headers=DOCTOR,
    )
    assert response.status_code == 200, response.text
    _never_on_loop(live["ocr"])


def test_intake_document_reads_the_prescription_off_the_event_loop(client, live):
    pdf = text_pdf(["Rx", "Name: Arjun Menon", "Age: 45 years", "Tab Paracetamol 500 mg twice daily"])
    response = client.post(
        "/api/intake/document", files={"file": ("rx.pdf", pdf, "application/pdf")}, headers=FRONT_DESK
    )
    assert response.status_code == 200, response.text
    _never_on_loop(live["intake"])


def test_intake_audio_status_runs_the_model_calls_off_the_event_loop(client, live, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    sent = client.post(
        "/api/intake/audio",
        files={"file": ("visit.webm", WEBM_AUDIO, "audio/webm")},
        data={"consent": "true"},
        headers=FRONT_DESK,
    )
    assert sent.status_code == 200, sent.text
    fake.set_success(next(iter(fake.jobs)), TRANSCRIPT)
    status = client.get(f"/api/intake/{sent.json()['intake_id']}", headers=FRONT_DESK)
    assert status.status_code == 200, status.text
    assert status.json()["status"] == "ready"
    _never_on_loop(live["intake"])
    _never_on_loop(live["report"])


def _recorded_job(client, monkeypatch):
    """Consent, upload a recording, finish it upstream; returns (audio_id, encounter_id)."""
    fake = FakeMediBytesHTTP().install(monkeypatch)
    encounter_id = client.get("/api/meta", headers=DOCTOR).json()["encounter"]["id"]
    consent = client.post(
        "/api/patients/pat_ravi/consents",
        json={"consent_type": "consultation_capture", "granted": True, "note": "test"},
        headers=DOCTOR,
    )
    assert consent.status_code == 200, consent.text
    sent = client.post(
        f"/api/notes/transcribe?encounter_id={encounter_id}",
        files={"file": ("visit.webm", WEBM_AUDIO, "audio/webm")},
        data={"feature": "F1"},
        headers=DOCTOR,
    )
    assert sent.status_code == 200, sent.text
    fake.set_success(next(iter(fake.jobs)), FakeMediBytesHTTP.TRANSCRIPT)
    return sent.json()["audio_id"], encounter_id


@pytest.mark.parametrize("path", ["/api/notes/transcriptions/{a}", "/api/notes/transcribe/{a}"])
def test_transcription_status_drafts_the_report_off_the_event_loop(fresh, live, monkeypatch, path):
    audio_id, encounter_id = _recorded_job(fresh, monkeypatch)
    response = fresh.get(path.format(a=audio_id) + f"?encounter_id={encounter_id}", headers=DOCTOR)
    assert response.status_code == 200, response.text
    assert response.json()["draft"], "the report draft should have been made"
    _never_on_loop(live["report"])
