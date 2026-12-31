from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
from email import policy
from email.parser import BytesParser

from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx

# D-AZ-05 / D-AZ-07: what a production configuration needs for MFA and notices, as Settings fields and as environment
# variables. Test values only: the MFA key is generated per run.
_TEST_MFA_KEY = base64.b64encode(os.urandom(32)).decode()


def write_password_list(path: str, passwords) -> str:
    """A list file in the production format (sorted upper-case SHA-1, ":count"), made of the given test passwords."""
    digests = sorted(hashlib.sha1(p.encode()).hexdigest().upper() for p in passwords)
    with open(path, "w", encoding="ascii", newline="\n") as handle:
        handle.writelines(f"{d}:1\n" for d in digests)
    return path


# ASVS 6.2.4: production needs an approved list of at least 3,000 entries. Synthetic test entries only, never a real list.
COMMON_TEST_PASSWORD = "an obviously common test passphrase"
TEST_PASSWORD_LIST = write_password_list(
    os.path.join(tempfile.mkdtemp(prefix="medibytes-pwlist-"), "list.txt"),
    [COMMON_TEST_PASSWORD, *(f"synthetic test password {i}" for i in range(3000))])
PRODUCTION_SECURITY = {"mfa_mode": "enforce", "mfa_required_roles": frozenset({"doctor", "senior_doctor", "junior_doctor", "nurse"}),
                       "mfa_encryption_key": _TEST_MFA_KEY, "mfa_encryption_key_id": "test1", "user_notices": "on",
                       "breached_passwords_mode": "enforce", "breached_passwords_file": TEST_PASSWORD_LIST,
                       "local_demo_login": False}  # refused in production; a developer's .env may turn it on
PRODUCTION_SECURITY_ENV = {"MFA_MODE": "enforce", "MFA_REQUIRED_ROLES": "doctor,senior_doctor,junior_doctor,nurse",
                           "MFA_ENCRYPTION_KEY": _TEST_MFA_KEY, "MFA_ENCRYPTION_KEY_ID": "test1", "USER_NOTICES": "on",
                           "BREACHED_PASSWORDS_MODE": "enforce", "BREACHED_PASSWORDS_FILE": TEST_PASSWORD_LIST,
                           "LOCAL_DEMO_LOGIN": "0"}

ASTHMA = (
    "Doctor: Good morning, what brings you in today?\n"
    "Patient: I have had a dry cough and wheeze at night for two weeks, worse after cycling.\n"
    "Doctor: Any fever or chest pain?\n"
    "Patient: No fever. No chest pain. I use no regular medicines.\n"
    "Doctor: Your chest has scattered expiratory wheeze and peak flow is 62 percent of predicted.\n"
    "Doctor: This looks like mild persistent asthma. I will start salbutamol inhaler two puffs as needed "
    "and beclometasone 100 micrograms twice daily.\n"
    "Doctor: Review in four weeks with a peak flow diary."
)

SHORT_VISIT = "Doctor: progress review.\nPatient: feeling better today."
# The hospital system link: its id and the test-only secret conftest sets (never a real one).
SYSTEM = {"X-System-Id": "sys_hms", "X-System-Secret": os.environ["SYSTEM_LINK_SECRET"]}


def texts(value: Any, out: list[str] | None = None) -> list[str]:
    """Every claim text and plain string inside a draft."""
    out = [] if out is None else out
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            out.append(value["text"])
        for key, item in value.items():
            if key != "text":
                texts(item, out)
    elif isinstance(value, list):
        for item in value:
            texts(item, out)
    elif isinstance(value, str) and len(value) > 3:
        out.append(value)
    return out


def joined(value: Any) -> str:
    return " ".join(texts(value)).lower()


def text_pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with a real text layer."""
    stream = "BT /F1 12 Tf 50 750 Td 16 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


# Stand-in recording for upload tests: the bytes start like a real webm file, because uploads are
# checked by content as well as by name. The transcription service itself is faked.
WEBM_AUDIO = b"\x1aE\xdf\xa3" + b"\x00" * 32


def generate_note(client, feature: str, transcript: str) -> dict:
    response = client.post("/api/notes/generate", json={"feature": feature, "transcript": transcript})
    assert response.status_code == 200, response.text
    return response.json()["draft"]


@contextmanager
def owner_session():
    """A session on the owner login (MIGRATION_DATABASE_URL, else the only login), for setting up or removing
    another hospital's rows. The application login cannot do that: row-level security (app/db_roles.py)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    from app.config import settings

    engine = create_engine(settings.migration_database_url or settings.database_url, poolclass=NullPool)
    try:
        with Session(engine) as db:
            yield db
    finally:
        engine.dispose()


def inject_event(**kwargs) -> str:
    """Write a timeline event as an inbound feed would (the app has no ingest route yet)."""
    from app.db import SessionLocal
    from app.services.timeline import add_event

    from app.services import identity

    # Outside a request nobody is acting; name the author the seed uses, as these events always had.
    tokens = identity.set_context(ADMIN, None)
    db = SessionLocal()
    try:
        event = add_event(
            db,
            patient_id=kwargs.pop("patient_id", "pat_ravi"),
            encounter_id=kwargs.pop("encounter_id", "enc_ipd_1"),
            **kwargs,
        )
        db.commit()
        return event.id
    finally:
        db.close()
        identity.reset_context(tokens)


def inject_lab(name: str, value: str, unit: str, ref: str, flag: str, at: datetime) -> str:
    return inject_event(
        type="lab_result",
        title=f"{name} — {value} {unit}",
        payload={
            "name": name, "value": value, "unit": unit, "reference_range": ref, "flag": flag,
            "review_status": "unreviewed", "collected_at": at.isoformat(),
        },
        source="test_feed",
        author_type="system",
        author_name="Test lab feed",
        occurred_at=at,
    )


def discharge(client, **approve_body) -> dict:
    draft = client.post("/api/discharge/generate").json()["draft"]
    return client.post(f"/api/drafts/{draft['id']}/approve", json=approve_body)


# Staff ids for the X-User-Id header (role ids: doctor = Admin, senior_doctor, junior_doctor, nurse).
ADMIN, SENIOR, JUNIOR, NURSE = "u_meera", "u_arjun", "u_kiran", "u_anita"


def user(user_id: str) -> dict[str, str]:
    """Headers acting as one staff member for a single request."""
    return {"X-User-Id": user_id}


@contextmanager
def acting_as(client, user_id: str):
    """Act as another staff member for several requests, then go back to the previous one."""
    before = client.headers.get("X-User-Id")
    client.headers["X-User-Id"] = user_id
    try:
        yield client
    finally:
        if before is None:
            client.headers.pop("X-User-Id", None)
        else:
            client.headers["X-User-Id"] = before


@contextmanager
def as_patient(patient_id: str):
    """Act on a patient through services, as the seed does (authored by the Admin, named explicitly:
    outside a request nobody acts by default).

    Clinical routes refuse non-browsable cohort patients, so tests that need a cohort record
    reach it here instead of through ``X-Patient-Id``.
    """
    from app.services import identity

    tokens = identity.set_context(ADMIN, patient_id)
    try:
        yield
    finally:
        identity.reset_context(tokens)


class FakeMediBytesHTTP:
    """Fake the MediBytes audio job API while exercising the real client adapter and routes."""

    BASE = "https://product-production-b091.up.railway.app"
    TRANSCRIPT = "Fifty two year old male, three days of fever and cough. Denies vomiting. No known drug allergy."

    def __init__(self):
        self.calls: list[tuple[str, str, bytes]] = []
        self.jobs: dict[str, dict[str, Any]] = {}
        self.failure_status: int | None = None
        self.network_error = False
        self.settings = SimpleNamespace(
            medibytes_base_url=self.BASE,
            medibytes_timeout_seconds=90,
            medibytes_api_key="test-bearer-key",
        )

    def set_success(self, job_id: str, transcript: str | None = None) -> None:
        self.jobs[job_id].update(status="succeeded", transcript=transcript or self.TRANSCRIPT)

    def set_status(self, job_id: str, status: str, **fields: Any) -> None:
        self.jobs[job_id].update(status=status, **fields)

    def _multipart(self, request: httpx.Request) -> dict[str, tuple[str | None, str, bytes]]:
        headers = f"Content-Type: {request.headers['content-type']}\r\nMIME-Version: 1.0\r\n\r\n".encode()
        message = BytesParser(policy=policy.default).parsebytes(headers + request.content)
        fields = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name:
                fields[name] = (part.get_filename(), part.get_content_type(), part.get_payload(decode=True) or b"")
        return fields

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.network_error:
            raise httpx.ConnectError("simulated connection failure", request=request)
        if self.failure_status:
            return httpx.Response(self.failure_status, json={"detail": "simulated"}, request=request)
        path = request.url.path
        if path == "/api/v1/transcriptions" and request.method == "POST":
            filename, content_type, audio = self._multipart(request)["file"]
            self.calls.append((filename or "", content_type, audio))
            job_id = f"job-{len(self.calls)}"
            self.jobs[job_id] = {"status": "queued", "jobs_ahead": 0, "transcript": None, "error": None}
            return httpx.Response(
                202,
                json={
                    "job_id": job_id,
                    "status": "queued",
                    "jobs_ahead": 0,
                    "status_url": f"/api/v1/transcriptions/{job_id}",
                },
                request=request,
            )
        if path.startswith("/api/v1/transcriptions/") and request.method == "GET":
            payload = self.jobs.get(path.removeprefix("/api/v1/transcriptions/"))
            if payload is not None:
                return httpx.Response(200, json=payload, request=request)
            return httpx.Response(404, json={"detail": "job not found"}, request=request)
        return httpx.Response(404, json={"detail": "Not Found"}, request=request)

    def install(self, monkeypatch):
        monkeypatch.setattr("app.integrations.medibytes_transcription.settings", self.settings)
        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(self._handle)
        monkeypatch.setattr(
            "app.integrations.medibytes_transcription.httpx.AsyncClient",
            lambda **kwargs: real_client(transport=transport, **kwargs),
        )
        return self
