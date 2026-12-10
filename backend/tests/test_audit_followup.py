"""Follow-up to the 2026-12-07 whole-repo audit (audit/report/ponytail-audit-cc8b29c.md) and review G1-G6.
Each section names the finding it pins down. Every test runs on the temporary database conftest sets up
and contacts no external service (HTTP calls are replaced or refused before any socket opens)."""

from __future__ import annotations

import urllib.request

import pytest

from app.db import SessionLocal
from app.integrations import pull


# ---------- G1 / F-21: the FHIR pull never downgrades to http or leaks its token ----------

def _patient():
    return {"resourceType": "Patient", "id": "p1", "identifier": [{"value": "MB-1001"}]}


@pytest.mark.parametrize("next_url", [
    "http://hms.example/fhir/Observation?page=2",      # same host, plain http
    "http://hms.example:443/fhir/Observation?page=2",  # same host and port, plain http
    "https://hms.example:8443/fhir/Observation?page=2",  # same host, another port
])
def test_a_next_page_on_another_scheme_or_port_is_not_followed(client, next_url):
    asked = []

    def fetch(url):
        asked.append(url)
        if "Patient?" in url:
            return {"entry": [{"resource": _patient()}]}
        return {"entry": [], "link": [{"relation": "next", "url": next_url}]}

    with SessionLocal() as db:
        result = pull.pull(db, "https://hms.example/fhir", "MB-1001", "hms", fetch=fetch)
        db.rollback()
    assert result["errors"] == 1 and "different server" in result["details"][0]["reason"]
    assert next_url not in asked


def test_same_server_https_paging_is_still_followed(client):
    pages = {
        "https://hms.example/fhir/Observation?patient=p1": "https://hms.example:443/fhir/Observation?page=2",
        "https://hms.example:443/fhir/Observation?page=2": None,
    }
    asked = []

    def fetch(url):
        asked.append(url)
        if "Patient?" in url:
            return {"entry": [{"resource": _patient()}]}
        nxt = pages.get(url)
        return {"entry": [], "link": [{"relation": "next", "url": nxt}] if nxt else []}

    with SessionLocal() as db:
        result = pull.pull(db, "https://hms.example/fhir", "MB-1001", "hms", fetch=fetch)
        db.rollback()
    assert result["errors"] == 0
    assert "https://hms.example:443/fhir/Observation?page=2" in asked


def test_the_token_is_never_sent_over_plain_http(monkeypatch):
    monkeypatch.setenv("FHIR_AUTH_TOKEN", "tok-secret")
    opened = []
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", lambda self, req, **kw: opened.append(req))
    with pytest.raises(pull.PullError, match="plain http"):
        pull.http_get_json("http://hms.example/fhir/Patient?identifier=MB-1001")
    assert opened == []  # refused before any request was built or sent


# ---------- G4: only the hospital link's own routes skip the session check ----------

@pytest.mark.parametrize("path", [
    "/api/integrations/outbox/retry/extra",
    "/api/integrations/outbox/retryall",
    "/api/integrations/outbox",
    "/api/integrations/status",
])
def test_paths_that_only_look_like_the_retry_route_still_need_a_session(path):
    from fastapi.testclient import TestClient

    from app.main import app, system_key_path

    from .helpers import CLIENT_HEADERS

    assert not system_key_path(path)
    anonymous = TestClient(app, headers=CLIENT_HEADERS)
    for method in ("GET", "POST"):
        assert anonymous.request(method, path).status_code == 401  # refused before routing, even for 404s


def test_the_link_routes_are_exact():
    from app.main import system_key_path

    assert system_key_path("/api/integrations/outbox/retry")
    assert system_key_path("/api/ingest/fhir")
    assert not system_key_path("/api/ingest")  # the bare prefix is not a link route


# ---------- G3: a shared hospital address cannot lock out staff who already sign in from it ----------

def _throttle(monkeypatch):
    from app.services import auth

    now = {"t": 1000.0}
    monkeypatch.setattr(auth.LoginThrottle, "_now", staticmethod(lambda: now["t"]))
    return auth.LoginThrottle(), now


def test_staff_who_signed_in_from_the_address_are_not_paused_by_its_cap(monkeypatch):
    throttle, _now = _throttle(monkeypatch)
    nat = "203.0.113.7"  # one public address for the whole hospital
    throttle.succeeded(nat, "Dr.Meera")  # signed in earlier today
    for i in range(throttle.PER_ADDRESS):  # someone behind the same address guesses many usernames
        throttle.failed(nat, f"guess{i}")
    assert throttle.retry_after(nat, "dr.meera") == 0  # trusted, case-insensitively
    assert throttle.retry_after(nat, "new.registrar") > 0  # never signed in from here: the cap still applies
    assert throttle.retry_after(nat, "guess0") > 0


def test_a_trusted_username_is_still_limited_on_its_own_failures(monkeypatch):
    throttle, _now = _throttle(monkeypatch)
    throttle.succeeded("10.0.0.9", "kiran")
    for _ in range(throttle.PER_USER_AND_ADDRESS):
        throttle.failed("10.0.0.9", "kiran")  # password guessing on a trusted account
    assert throttle.retry_after("10.0.0.9", "kiran") > 0


def test_trust_is_per_address_and_expires(monkeypatch):
    throttle, now = _throttle(monkeypatch)
    throttle.succeeded("10.0.0.1", "kiran")
    for i in range(throttle.PER_ADDRESS):
        throttle.failed("10.0.0.2", f"guess{i}")
    assert throttle.retry_after("10.0.0.2", "kiran") > 0  # trust earned at 10.0.0.1 does not travel
    now["t"] += throttle.TRUST_FOR
    for i in range(throttle.PER_ADDRESS):
        throttle.failed("10.0.0.1", f"guess{i}")
    assert throttle.retry_after("10.0.0.1", "kiran") > 0  # a week later, trust has lapsed


def _trusted_staff(throttle, address, count):
    names = [f"staff{i}" for i in range(count)]
    for name in names:
        throttle.succeeded(address, name)
    return names


def test_failures_across_trusted_usernames_are_capped_per_address(monkeypatch, caplog):
    throttle, now = _throttle(monkeypatch)
    nat = "203.0.113.7"
    names = _trusted_staff(throttle, nat, 21)
    with caplog.at_level("WARNING", logger="medibytes.auth"):
        throttle.failed(nat, names[0])  # the oldest failure, 100 s before the check
        now["t"] += 60
        for name in names[:20]:  # 20 trusted names x 3 = 60 failures, each name under its own limit of 5
            for _ in range(3 if name != names[0] else 2):
                throttle.failed(nat, name)
    now["t"] += 40
    wait = throttle.retry_after(nat, names[20])  # a trusted name with no failures of its own
    assert wait == throttle.WINDOW - 100 + 1  # until the oldest of those failures leaves the 15-minute window
    alerts = [r.getMessage() for r in caplog.records if "trusted" in r.getMessage()]
    assert alerts == [f"Sign-in failures for trusted usernames from {nat} reached {throttle.PER_ADDRESS_TRUSTED} "
                      "in 15 minutes; further attempts from this address are paused"]  # once, no username, no password


def test_unknown_usernames_do_not_use_up_the_trusted_allowance(monkeypatch):
    throttle, _now = _throttle(monkeypatch)
    nat = "203.0.113.7"
    throttle.succeeded(nat, "dr.meera")
    for i in range(throttle.PER_ADDRESS_TRUSTED + 20):
        throttle.failed(nat, f"ghost{i}")
    assert throttle.retry_after(nat, "dr.meera") == 0
    assert throttle.retry_after(nat, "ghost.next") > 0  # the ordinary address cap still holds for them


def test_the_trusted_cap_is_per_address(monkeypatch):
    throttle, _now = _throttle(monkeypatch)
    names = _trusted_staff(throttle, "10.0.0.1", 25)
    for name in names:
        for _ in range(2):
            throttle.failed("10.0.0.1", name)  # 50 trusted failures at 10.0.0.1
    throttle.succeeded("10.0.0.2", "staff0")
    assert throttle.retry_after("10.0.0.1", "staff0") > 0
    assert throttle.retry_after("10.0.0.2", "staff0") == 0


def test_the_per_username_limit_is_unchanged_by_the_trusted_cap(monkeypatch):
    throttle, _now = _throttle(monkeypatch)
    throttle.succeeded("10.0.0.9", "kiran")
    for _ in range(throttle.PER_USER_AND_ADDRESS - 1):
        throttle.failed("10.0.0.9", "kiran")
        throttle.failed("10.0.0.9", "new.registrar")
    assert throttle.retry_after("10.0.0.9", "kiran") == 0  # 4 of 5
    assert throttle.retry_after("10.0.0.9", "new.registrar") == 0
    throttle.failed("10.0.0.9", "kiran")
    throttle.failed("10.0.0.9", "new.registrar")
    assert throttle.retry_after("10.0.0.9", "kiran") == throttle.WINDOW + 1  # the fifth pauses, trusted or not
    assert throttle.retry_after("10.0.0.9", "new.registrar") == throttle.WINDOW + 1


def test_trusted_failures_older_than_the_window_stop_counting(monkeypatch):
    throttle, now = _throttle(monkeypatch)
    names = _trusted_staff(throttle, "10.0.0.1", 26)
    for name in names[:25]:
        for _ in range(2):
            throttle.failed("10.0.0.1", name)
    assert throttle.retry_after("10.0.0.1", names[25]) == throttle.WINDOW + 1
    now["t"] += throttle.WINDOW - 1
    assert throttle.retry_after("10.0.0.1", names[25]) == 2  # still inside the window
    now["t"] += 1
    assert throttle.retry_after("10.0.0.1", names[25]) == 0  # all 50 have expired


def test_unknown_usernames_never_earn_trust_over_http(client, monkeypatch):
    from app.services import auth

    from .test_sec01_auth import PASSWORD, _browser, _login

    auth.LOGIN_THROTTLE.reset()
    _throttle(monkeypatch)  # freeze the shared throttle's clock
    try:
        browser = _browser()
        answers = [_login(browser, f"ghost{i}", PASSWORD).status_code for i in range(auth.LoginThrottle.PER_ADDRESS)]
        assert set(answers) == {401}  # unknown names answer exactly like wrong passwords
        assert _login(browser, "ghost.next", PASSWORD).status_code == 429  # the address cap holds for them
    finally:
        auth.LOGIN_THROTTLE.reset()


# ---------- F-03: corrected lab results from the hospital system are accepted ----------

def _potassium(version, value):
    from .test_s17_integration import lab

    return lab("o9", "Potassium", value, "mmol/L", "HH" if value > 5.5 else None, version=version)


@pytest.mark.parametrize("first, correction", [
    (None, "2"),          # the first copy carried no version
    ("v-a1", "v-b7"),     # opaque, non-numeric version ids (FHIR allows any string)
    ("1", "2"),           # numeric, as before
])
def test_a_correction_supersedes_the_first_copy(client, first, correction):
    from .test_s17_integration import fhir_events, ingest

    assert ingest(client, _potassium(first, 2.1)).json()["created"] == 1
    result = ingest(client, _potassium(correction, 6.8)).json()
    assert (result["created"], result["skipped"]) == (1, 0)
    events = [e for e in fhir_events() if e.payload.get("external_id", "").endswith("Observation/o9")]
    current = [e for e in events if e.status == "approved"]
    assert [e.payload["value"] for e in current] == [6.8]
    assert current[0].supersedes_event_id in {e.id for e in events if e.status == "superseded"}


@pytest.mark.parametrize("first, again", [(None, None), ("v-a1", "v-a1"), ("3", "2"), ("3", "3")])
def test_a_resend_or_an_older_copy_is_skipped(client, first, again):
    from .test_s17_integration import ingest

    ingest(client, _potassium(first, 2.1))
    result = ingest(client, _potassium(again, 6.8)).json()
    assert (result["created"], result["skipped"]) == (0, 1)


T = "2026-10-20T"


@pytest.mark.parametrize("first, second, kept", [
    # Each copy is (versionId, meta.lastUpdated, value); kept is the value current afterwards.
    (("v-b7", T + "10:05:00+05:30", 6.8), ("v-a1", T + "10:00:00+05:30", 2.1), 6.8),  # older opaque copy: skipped
    (("v-b7", T + "04:40:00Z", 6.8), ("v-a1", T + "10:05:00+05:30", 2.1), 6.8),  # 04:40Z is 10:10 here: skipped
    (("v-a1", T + "10:00:00+05:30", 2.1), ("v-b7", T + "10:05:00+05:30", 6.8), 6.8),  # newer opaque copy: kept
    (("v-b7", T + "10:05:00+05:30", 6.8), ("v-a1", T + "04:40:00Z", 2.1), 2.1),  # 04:40Z is 10:10 here: newer
    (("v-b7", T + "10:05:00+05:30", 6.8), ("v-a1", T + "10:05:00+05:30", 2.1), 2.1),  # same time is not older
    (("v-b7", None, 6.8), ("v-a1", T + "10:00:00+05:30", 2.1), 2.1),  # stored copy has no time: accepted
    (("v-b7", T + "10:05:00+05:30", 6.8), ("v-a1", None, 2.1), 2.1),  # incoming copy has no time: accepted
    (("v-b7", T + "10:05:00+05:30", 6.8), ("v-a1", "not a time", 2.1), 2.1),  # unreadable time counts as none
    (("1", T + "10:05:00+05:30", 2.1), ("2", T + "10:00:00+05:30", 6.8), 6.8),  # numeric ids: the number decides
])
def test_an_opaque_version_older_than_the_stored_copy_is_skipped(client, first, second, kept):
    from .test_s17_integration import fhir_events, ingest

    def copy(version, updated, value):
        resource = _potassium(version, value)
        if updated is not None:
            resource["meta"]["lastUpdated"] = updated
        return resource

    assert ingest(client, copy(*first)).json()["created"] == 1
    result = ingest(client, copy(*second)).json()
    stale = kept == first[2]
    assert (result["created"], result["skipped"]) == ((0, 1) if stale else (1, 0))
    current = [e for e in fhir_events() if e.payload.get("external_id", "").endswith("Observation/o9")
               and e.status == "approved"]
    assert [e.payload["value"] for e in current] == [kept]


# ---------- F-05: the real clock is the hospital's wall clock, whatever zone the server runs in ----------

def test_the_real_clock_is_hospital_time_not_server_time(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app import clock
    from app.dates import HOSPITAL_TIMEZONE

    from dataclasses import replace

    monkeypatch.setattr(clock, "settings", replace(clock.settings, clock_mode="real"))
    expected = datetime.now(timezone.utc).astimezone(HOSPITAL_TIMEZONE).replace(tzinfo=None)
    assert abs(clock.now() - expected) < timedelta(seconds=5)
    # The container runs on UTC; the old code returned the server's local time, 5.5 hours behind.
    assert abs(clock.now() - datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=5, minutes=30)) < timedelta(seconds=5)


def test_messages_to_the_hospital_carry_the_hospital_offset():
    from app.integrations import outbox

    stamp = outbox._stamp()
    assert stamp.endswith("+05:30") and not stamp.endswith("Z")


# ---------- F-07: a slow model call during an upload does not stall other requests ----------

def test_a_slow_ocr_call_does_not_block_the_server(monkeypatch):
    import threading
    import time

    from fastapi.testclient import TestClient

    from app.main import app
    from app.routes import documents

    from .helpers import CLIENT_HEADERS, as_user

    started = threading.Event()

    def slow_ocr(db, document):
        started.set()
        time.sleep(1.5)  # a model call that takes a while
        document.ocr_status = "needs_manual_entry"
        return {"fields": []}

    monkeypatch.setattr(documents, "run_ocr", slow_ocr)
    with TestClient(app, headers={**CLIENT_HEADERS, **as_user("u_meera")}) as shared:  # one event loop
        upload = threading.Thread(target=lambda: shared.post(
            "/api/documents/upload", files={"file": ("scan.png", b"\x89PNG\r\n\x1a\n", "image/png")}))
        upload.start()
        assert started.wait(5)
        t0 = time.monotonic()
        assert shared.get("/api/health").status_code == 200
        assert time.monotonic() - t0 < 1.0  # answered while the upload is still in its model call
        upload.join()


def test_model_drafting_in_poll_routes_runs_off_the_event_loop():
    import inspect

    from app.routes import documents, notes, platform

    assert not inspect.iscoroutinefunction(documents.document_upload)
    assert not inspect.iscoroutinefunction(platform.intake_document)
    for route in (notes.consultation_transcription_status, notes.legacy_transcription_status, platform.intake_status):
        source = inspect.getsource(route)
        assert "asyncio.to_thread(" in source and "= create_report_draft(" not in source


# ---------- F-02 (filename) / F-25: uploads with odd names or odd model output ----------

def test_a_very_long_file_name_is_shortened_not_a_500(client):
    from app.models import Document

    response = client.post("/api/documents/upload",
                           files={"file": ("r" * 300 + ".pdf", b"%PDF-1.4\n%%EOF", "application/pdf")})
    assert response.status_code == 200
    with SessionLocal() as db:
        stored = db.get(Document, response.json()["id"])
        assert len(stored.filename) <= 100 and stored.filename.endswith(".pdf")


def test_non_numeric_model_confidence_counts_as_uncertain(client, monkeypatch):
    from dataclasses import replace

    from app.services import ocr

    monkeypatch.setattr(ocr, "settings", replace(ocr.settings, openai_api_key="test-only", llm_mode="live"))
    monkeypatch.setattr(ocr, "_live_extract", lambda *a: {"fields": [
        {"name": "Potassium", "value": "5.9", "confidence": "high"},
        {"name": "Sodium", "value": "139", "confidence": None},
        {"name": "Urea", "value": "40", "confidence": 0.95},
        "not a field",
    ], "raw_text": ["not", "text"]})
    response = client.post("/api/documents/upload", files={"file": ("scan.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    assert response.status_code == 200, response.text
    fields = response.json()["extracted"]["fields"]
    assert [f["confidence"] for f in fields] == [0.0, 0.0, 0.95]


def test_a_failed_upload_leaves_no_file_no_row_and_no_charge(client, monkeypatch):
    from app import config
    from app.models import Document
    from app.routes import documents
    from app.services import credits

    def broken(db, document):
        raise RuntimeError("model answered something unusable")

    monkeypatch.setattr(documents, "run_ocr", broken)
    uploads = config.settings.uploads_dir
    before_files = set(uploads.iterdir())
    with SessionLocal() as db:
        before_docs = db.query(Document).count()
        before_balance = credits.status(db)["balance"]
    with pytest.raises(RuntimeError):
        client.post("/api/documents/upload", files={"file": ("scan.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    assert set(uploads.iterdir()) == before_files
    with SessionLocal() as db:
        assert db.query(Document).count() == before_docs
        assert credits.status(db)["balance"] == before_balance


# ---------- F-08 / P-01: a committed document is closed, and only one commit ever writes ----------

def _reviewed_document(patient_id="pat_ravi", encounter_id="enc_ipd_1") -> str:
    from app.services.ocr import new_document

    with SessionLocal() as db:
        document = new_document(db, patient_id=patient_id, encounter_id=encounter_id, filename="k.pdf",
                                path="", mime="application/pdf", image_kind="file", doc_type="lab_report")
        document.extracted = {"fields": [{"name": "Potassium", "value": "5.9", "unit": "mmol/L",
                                          "reference_range": "3.5-5.1", "confidence": 1.0, "confirmed": True}]}
        document.ocr_status = "reviewed"
        db.commit()
        return document.id


def _lab_events(document_id) -> int:
    from app.models import TimelineEvent

    with SessionLocal() as db:
        return db.query(TimelineEvent).filter(TimelineEvent.document_id == document_id).count()


def test_confirming_a_field_after_commit_is_refused(client):
    from app.models import Document

    doc_id = _reviewed_document()
    assert client.post(f"/api/documents/{doc_id}/commit").status_code == 200
    events = _lab_events(doc_id)
    response = client.post(f"/api/documents/{doc_id}/confirm-field", json={"index": 0, "value": "999"})
    assert response.status_code == 409
    with SessionLocal() as db:
        document = db.get(Document, doc_id)
        assert document.ocr_status == "confirmed" and document.extracted["fields"][0]["value"] == "5.9"
    assert client.post(f"/api/documents/{doc_id}/commit").status_code == 409
    assert _lab_events(doc_id) == events


def test_a_commit_working_from_a_stale_copy_writes_nothing(client):
    from fastapi import HTTPException

    from app.models import Document
    from app.routes.documents import _commit_document

    doc_id = _reviewed_document()
    with SessionLocal() as slow:
        stale = slow.get(Document, doc_id)  # read while still "reviewed"
        assert stale.ocr_status == "reviewed"
        assert client.post(f"/api/documents/{doc_id}/commit").status_code == 200  # the other request wins
        written = _lab_events(doc_id)
        with pytest.raises(HTTPException) as refused:
            _commit_document(slow, stale, "Dr. Meera Shah")
        assert refused.value.status_code == 409
        slow.rollback()
    assert _lab_events(doc_id) == written == 1


@pytest.mark.parametrize("edit, start", [
    ("confirm-field", "reviewed"),
    ("add-field", "reviewed"),
    # The stale copy still needs a field confirmed, so the edit flips the status and would reopen the document.
    ("confirm-field", "needs_confirmation"),
])
def test_a_field_edit_from_a_stale_copy_cannot_reopen_a_committed_document(client, edit, start):
    from fastapi import HTTPException

    from app.models import Document
    from app.routes import documents
    from app.services import identity

    doc_id = _reviewed_document()
    if start == "needs_confirmation":
        with SessionLocal() as db:
            document = db.get(Document, doc_id)
            field = {**document.extracted["fields"][0], "confidence": 0.5, "confirmed": False}
            document.extracted = {"fields": [field]}
            document.ocr_status = "needs_confirmation"
            db.commit()
    tokens = identity.set_context(identity.DIRECTORY["u_meera"], "pat_ravi")  # _get_document checks the open patient
    try:
        with SessionLocal() as slow:
            stale = slow.get(Document, doc_id)  # held, or the identity map drops it and the route reads afresh
            assert stale.ocr_status == start
            if start == "needs_confirmation":  # the other request confirms the field first, so it can commit
                assert client.post(f"/api/documents/{doc_id}/confirm-field", json={"index": 0}).status_code == 200
            assert client.post(f"/api/documents/{doc_id}/commit").status_code == 200  # the other request wins
            written = _lab_events(doc_id)
            with SessionLocal() as db:
                committed = db.get(Document, doc_id).extracted
            try:
                if edit == "confirm-field":
                    documents.document_confirm_field(doc_id, documents.ConfirmFieldRequest(index=0, value="999"), db=slow)
                else:
                    documents.document_add_field(doc_id, documents.ManualFieldRequest(name="Urea", value="9.1"), db=slow)
                outcome = 200
            except HTTPException as exc:
                outcome = exc.status_code
            slow.rollback()
    finally:
        identity.reset_context(tokens)
    with SessionLocal() as db:
        document = db.get(Document, doc_id)
        state = (outcome, document.ocr_status, document.extracted)
    assert state == (409, "confirmed", committed)  # refused, still closed, fields as committed
    assert client.post(f"/api/documents/{doc_id}/commit").status_code == 409
    assert _lab_events(doc_id) == written == 1


# ---------- P-02: a second approval of the same draft returns the first event, never a duplicate ----------

def test_a_second_approval_from_a_stale_copy_does_not_duplicate_the_note(client):
    from app.models import Draft, TimelineEvent
    from app.services.drafts import approve_draft

    from .test_f01_consult import ASTHMA, _consent, _generate

    _consent(client)
    draft_id = _generate(client, ASTHMA)["draft"]["id"]
    with SessionLocal() as slow:
        stale = slow.get(Draft, draft_id)  # read while still pending, as a second tab would
        first = client.post(f"/api/drafts/{draft_id}/approve", json={})
        assert first.status_code == 200
        event = approve_draft(slow, stale, None)
        slow.commit()
        assert event.id == first.json()["event"]["id"]
    with SessionLocal() as db:
        assert db.query(TimelineEvent).filter(TimelineEvent.payload["draft_id"].as_string() == draft_id).count() == 1


# ---------- F-12: one malformed resource is reported alone; the valid ones still go in ----------

def test_malformed_resources_do_not_reject_the_bundle(client):
    from app.models_ext.s17_integration import IntegrationSync

    from .test_s17_integration import HMS, SYSTEM, fhir_events, lab, patient_resource

    bad_category = {**lab("o7", "Sodium", 139, "mmol/L"), "category": "laboratory"}
    bad_subject = {**lab("o8", "Urea", 40, "mg/dL"), "subject": "Patient/hp1"}
    bundle = {"resourceType": "Bundle", "type": "collection", "entry": [
        {"resource": patient_resource()}, "x", {"resource": bad_category}, {"resource": bad_subject},
        {"resource": lab("o6", "Potassium", 4.2, "mmol/L")},
    ]}
    with SessionLocal() as db:
        syncs = db.query(IntegrationSync).count()
    response = client.post("/api/ingest/fhir", json={"system": SYSTEM, "bundle": bundle}, headers=HMS)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["created"] >= 1 and result["errors"] >= 1
    assert any(e.payload.get("external_id", "").endswith("Observation/o6") for e in fhir_events())
    with SessionLocal() as db:
        assert db.query(IntegrationSync).count() == syncs + 1  # the status banner sees this ingest


def test_a_bundle_whose_entry_is_not_a_list_is_an_error_not_a_crash(client):
    from .test_s17_integration import HMS, SYSTEM

    response = client.post("/api/ingest/fhir", json={"system": SYSTEM, "bundle": {"resourceType": "Bundle", "entry": "x"}},
                           headers=HMS)
    assert response.status_code == 200 and response.json()["errors"] == 1


# ---------- F-11: a long outage is retried, not abandoned; a refusal is still final ----------

def _queued_message(db):
    from app.models_ext.s17_integration import OutboundMessage

    message = OutboundMessage(id="out_f11", resource_type="ServiceRequest", payload={"resourceType": "ServiceRequest"},
                              status="queued", attempts=0, patient_id="pat_ravi")
    db.add(message)
    db.commit()
    return message


def test_an_overnight_outage_keeps_the_message_queued(client, monkeypatch):
    from datetime import timedelta

    from app.db import utcnow
    from app.integrations import outbox
    from app.models_ext.s17_integration import OutboundMessage

    monkeypatch.setenv("FHIR_BASE_URL", "https://hms.example/fhir")
    calls = []

    def down(url, body, headers, timeout):
        calls.append(url)
        raise OSError("link down")

    with SessionLocal() as db:
        _queued_message(db)
        now = utcnow()
        for _ in range(30):  # far more than the old limit of 10 (~3 hours)
            outbox.deliver(db, transport=down, now=now)
            now += timedelta(hours=1, seconds=1)
        message = db.get(OutboundMessage, "out_f11")
        assert message.status == "queued" and message.attempts == 30
        assert outbox.deliver(db, transport=lambda *a: (201, ""), now=now)["sent"] == 1
        assert db.get(OutboundMessage, "out_f11").status == "sent"


@pytest.mark.parametrize("status, final", [(400, True), (404, True), (422, True), (500, False), (503, False), (429, False)])
def test_only_a_refusal_is_final(client, monkeypatch, status, final):
    from app.db import utcnow
    from app.integrations import outbox
    from app.models_ext.s17_integration import OutboundMessage

    monkeypatch.setenv("FHIR_BASE_URL", "https://hms.example/fhir")
    with SessionLocal() as db:
        _queued_message(db)
        outbox.deliver(db, transport=lambda *a: (status, ""), now=utcnow())
        assert db.get(OutboundMessage, "out_f11").status == ("failed" if final else "queued")


def _fail_once_after(db, attempts_before):
    """One failed delivery (503) of out_f11 after attempts_before earlier failures; returns the result counts."""
    from app.db import utcnow
    from app.integrations import outbox

    message = _queued_message(db)
    message.attempts = attempts_before
    db.commit()
    return outbox.deliver(db, transport=lambda *a: (503, ""), now=utcnow())


@pytest.mark.parametrize("attempts_before, gives_up", [(178, False), (179, True)])
def test_the_outbox_gives_up_on_the_180th_failed_attempt(client, monkeypatch, attempts_before, gives_up):
    from app.models import AuditEntry
    from app.models_ext.s17_integration import OutboundMessage

    monkeypatch.setenv("FHIR_BASE_URL", "https://hms.example/fhir")
    with SessionLocal() as db:
        result = _fail_once_after(db, attempts_before)
        message = db.get(OutboundMessage, "out_f11")
        audits = [entry.after for entry in db.query(AuditEntry).filter_by(action="fhir_message_failed", entity_id="out_f11")]
        if gives_up:  # attempt 180 of 180: stop, about seven days after the first try
            assert (message.status, message.attempts, message.next_attempt_at) == ("failed", 180, None)
            assert (result["failed"], result["requeued"]) == (1, 0)
            assert audits == [{"error": "HTTP 503", "attempts": 180, "gave_up": True}]
        else:  # attempt 179: still inside the limit, so it backs off and stays queued
            assert (message.status, message.attempts, message.next_attempt_at is not None) == ("queued", 179, True)
            assert (result["failed"], result["requeued"]) == (0, 1)
            assert audits == []


def test_a_manual_retry_restarts_a_message_that_gave_up(client, monkeypatch):
    from app.db import utcnow
    from app.integrations import outbox
    from app.models_ext.s17_integration import OutboundMessage

    monkeypatch.setenv("FHIR_BASE_URL", "https://hms.example/fhir")
    with SessionLocal() as db:
        _fail_once_after(db, 179)
        assert db.get(OutboundMessage, "out_f11").status == "failed"
        assert outbox.retry(db) == {"requeued": 1}
        db.commit()
        message = db.get(OutboundMessage, "out_f11")
        assert (message.status, message.attempts, message.last_error) == ("queued", 0, None)
        assert outbox.deliver(db, transport=lambda *a: (201, ""), now=utcnow())["sent"] == 1  # due again at once
        assert db.get(OutboundMessage, "out_f11").status == "sent"


@pytest.mark.parametrize("url, token", [
    ("http://hms.example/fhir", "tok-secret"),
    ("http://nurse:pw@hms.example/fhir", ""),
])
def test_the_outbox_never_sends_credentials_over_plain_http(client, monkeypatch, url, token):
    from app.db import utcnow
    from app.integrations import outbox
    from app.models_ext.s17_integration import OutboundMessage

    monkeypatch.setenv("FHIR_BASE_URL", url)
    monkeypatch.setenv("FHIR_AUTH_TOKEN", token)
    sent = []
    with SessionLocal() as db:
        _queued_message(db)
        outbox.deliver(db, transport=lambda *a: sent.append(a) or (201, ""), now=utcnow())
        message = db.get(OutboundMessage, "out_f11")
        assert sent == [] and message.status == "not_configured" and "not https" in message.last_error


def test_a_resend_asks_the_hospital_system_to_create_the_order_only_once(client, monkeypatch):
    """P-06: every send carries FHIR's If-None-Exist for our event identifier, so a re-send after a lost
    commit matches the order already created instead of making a second one."""
    from app.db import utcnow
    from app.integrations import outbox
    from app.models_ext.s17_integration import OutboundMessage

    monkeypatch.setenv("FHIR_BASE_URL", "https://hms.example/fhir")
    sent = []
    with SessionLocal() as db:
        db.add(OutboundMessage(id="out_p06", resource_type="ServiceRequest", status="queued", attempts=0,
                               patient_id="pat_ravi", payload={"resourceType": "ServiceRequest", "identifier": [
                                   {"system": "urn:medibytes:event", "value": "evt_123"}]}))
        _queued_message(db)  # an older payload with no identifier: sent without the header
        db.commit()
        outbox.deliver(db, transport=lambda url, body, headers, timeout: sent.append(headers) or (201, ""), now=utcnow())
    assert sorted(h.get("If-None-Exist", "") for h in sent) == ["", "identifier=urn:medibytes:event|evt_123"]


# ---------- F-24: a dose cannot be recorded as given in the future or before its order ----------

def test_dose_times_must_be_between_the_order_and_now(client):
    from .test_f06_medicines import give, start_paracetamol

    order_id = start_paracetamol(client)
    future = give(client, order_id, given_at="2030-01-01T09:00:00")
    assert future.status_code == 400 and "future" in future.json()["detail"]
    before = give(client, order_id, given_at="2026-10-19T09:00:00")
    assert before.status_code == 400 and "before" in before.json()["detail"]
    assert give(client, order_id).status_code == 200  # "now" is always accepted


# ---------- F-19: a closed task cannot be escalated ----------

@pytest.mark.parametrize("closing", ["cancelled", "completed"])
def test_a_closed_task_cannot_be_escalated(client, closing):
    from .test_f15_tasks import _insert, _row

    task_id = _insert(closing, tid=f"tsk_followup_{closing}")
    response = client.post(f"/api/tasks/{task_id}/escalate", json={"reason": "Chasing a closed task"})
    assert response.status_code == 409
    assert _row(task_id)["level"] == 0


# ---------- F-20: every interacting pair is flagged, not only the first ----------

def test_warfarin_with_two_nsaids_is_two_interactions(fresh):
    from app.models import Encounter, Patient
    from app.services.rules import evaluate_rules
    from app.services.timeline import get_state

    from .test_f05_alerts import _rows
    from .test_f06_medicines import by_id, med, recon

    client = fresh

    med("inpatient", "Warfarin", dose="5 mg", frequency="OD")
    med("inpatient", "Ibuprofen", dose="400 mg", frequency="TDS", minute=5)
    med("inpatient", "Aspirin", dose="75 mg", frequency="OD", minute=6)
    items = by_id(recon(client))
    assert {"disc_warfarin_ibuprofen", "disc_warfarin_aspirin"} <= set(items)
    with SessionLocal() as db:
        patient, encounter = db.get(Patient, "pat_ravi"), db.get(Encounter, "enc_ipd_1")
        evaluate_rules(db, patient, encounter, get_state(db, patient, encounter))
        db.commit()
    assert {"rule:R4:warfarin+ibuprofen", "rule:R4:warfarin+aspirin"} <= set(_rows())


# ---------- P-04: two charges at the same moment both count ----------

def test_a_charge_from_a_stale_session_is_not_lost(client):
    from app.services import credits

    with SessionLocal() as first, SessionLocal() as second:
        start = credits.status(first)["balance"]  # both sessions have read the balance
        credits.status(second)
        credits.charge(first, "report_reading", feature="F8", patient_id="pat_ravi", actor="test")
        first.commit()
        credits.charge(second, "report_reading", feature="F8", patient_id="pat_ravi", actor="test")
        second.commit()
        units = credits.SCHEDULE["report_reading"]
    with SessionLocal() as db:
        assert credits.status(db)["balance"] == start - 2 * units


def test_a_charge_never_takes_the_balance_below_zero(client):
    from app.services import credits

    with SessionLocal() as db:
        account = credits._account(db)
        account.balance = credits.SCHEDULE["report_reading"] - 1
        db.commit()
        with pytest.raises(credits.CreditsExhausted):
            credits.charge(db, "report_reading", feature="F8", patient_id="pat_ravi", actor="test")
        db.rollback()
        assert credits._account(db).balance == credits.SCHEDULE["report_reading"] - 1


# ---------- P-03: medical record numbers are unique in the database ----------

def test_two_patients_cannot_share_a_medical_record_number(client):
    from sqlalchemy.exc import IntegrityError

    from app.models import Patient

    with SessionLocal() as db:
        taken = db.get(Patient, "pat_ravi").mrn
        db.add(Patient(id="pat_dup_mrn", mrn=taken, name="Duplicate Number", age=40, sex="Female"))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_a_registration_that_loses_the_number_race_is_a_409(client, monkeypatch):
    from app.models import Patient
    from app.routes import platform

    with SessionLocal() as db:
        taken = db.get(Patient, "pat_ravi").mrn
    monkeypatch.setattr(platform, "_next_mrn", lambda db: taken)  # another request just took this number
    response = client.post("/api/patients", json={"name": "Race Condition", "age": 33, "sex": "Male",
                                                  "no_known_allergies": True})
    assert response.status_code == 409 and "same moment" in response.json()["detail"]
    with SessionLocal() as db:
        assert db.query(Patient).filter(Patient.mrn == taken).count() == 1


# ---------- P-05: the same bundle posted twice at once is written once ----------

def test_a_bundle_resent_at_the_same_moment_is_written_once(client, monkeypatch):
    import threading
    import time

    from app.integrations import ingest as ingest_module
    from app.routes import integration

    from .test_s17_integration import HMS, SYSTEM, bundle, fhir_events, lab

    real = ingest_module.bundle_to_events

    def slow_mapping(*args, **kwargs):  # widen the window between "already received?" and the insert
        mapped = real(*args, **kwargs)
        time.sleep(0.3)
        return mapped

    monkeypatch.setattr(ingest_module, "bundle_to_events", slow_mapping)
    body = {"system": SYSTEM, "bundle": bundle(lab("o5", "Chloride", 101, "mmol/L"))}
    results = []
    threads = [threading.Thread(target=lambda: results.append(client.post("/api/ingest/fhir", json=body, headers=HMS)))
               for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.json()["created"] for r in results) == [0, 1]
    assert sum(e.payload.get("external_id", "").endswith("Observation/o5") for e in fhir_events()) == 1
    assert isinstance(integration.INGEST_LOCK, type(threading.Lock()))


def test_two_registrations_of_the_same_person_at_once_make_one_patient(client, monkeypatch):
    """P-03: the duplicate-name check and the insert cannot interleave between two requests."""
    import threading
    import time

    from app.models import Patient
    from app.routes import platform

    real = platform._next_mrn

    def slow_number(db):  # widen the window between "already registered?" and the insert
        number = real(db)
        time.sleep(0.3)
        return number

    monkeypatch.setattr(platform, "_next_mrn", slow_number)
    body = {"name": "Same Moment", "age": 51, "sex": "Female", "no_known_allergies": True}
    results = []
    threads = [threading.Thread(target=lambda: results.append(client.post("/api/patients", json=body)))
               for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.status_code for r in results) == [200, 409]
    assert "already registered" in next(r for r in results if r.status_code == 409).json()["detail"]
    with SessionLocal() as db:
        assert db.query(Patient).filter(Patient.name == "Same Moment").count() == 1
