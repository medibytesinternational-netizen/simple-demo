from __future__ import annotations

import json
import re
from email import policy
from email.parser import BytesParser

from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import hashlib

import httpx

# SEC-04: the hospital system link's key for tests only (conftest configures its hash and feed name).
TEST_INTEGRATION_KEY = "test-only-hospital-link-key"
TEST_INTEGRATION_KEY_SHA256 = hashlib.sha256(TEST_INTEGRATION_KEY.encode("utf-8")).hexdigest()
TEST_INTEGRATION_SYSTEMS = "demo-hms"
SYSTEM_HEADERS = {"X-System-Id": "sys_hms", "X-System-Key": TEST_INTEGRATION_KEY}
# SEC-08: every state-changing request must carry this header (the frontend's apiFetch sends it).
CLIENT_HEADERS = {"X-MediBytes-Client": "web"}
# SEC-07: the demo reset runs only with this JSON confirmation body.
RESET_CONFIRM = {"confirm": "RESET"}
# SEC-01: test-only session tokens, one per demo staff member; conftest stores a session for each.
TEST_SESSION_TOKENS = {uid: f"test-only-session-{uid}" for uid in ("u_meera", "u_arjun", "u_kiran", "u_anita")}


def api_routes(app) -> list:
    """(full path, APIRoute) for every route of ``app``, whether FastAPI keeps included routers flat
    (0.115) or nested (later versions). Checked against the OpenAPI schema, so a change in FastAPI's
    internals fails here instead of leaving a route-walking security test with nothing to check."""
    from fastapi.routing import APIRoute

    def walk(routes, prefix):
        for route in routes:
            if isinstance(route, APIRoute):
                yield prefix + route.path, route
            elif hasattr(route, "original_router"):
                yield from walk(route.original_router.routes, prefix + route.include_context.prefix)

    found = list(walk(app.routes, ""))
    schema = {(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops}
    # OpenAPI drops path converters: the SPA fallback (present when frontend/dist is built) is /{full_path:path}.
    plain = lambda p: re.sub(r"\{(\w+):\w+\}", r"{\1}", p)
    assert {(m, plain(p)) for p, r in found for m in r.methods - {"HEAD"}} == schema, "route walk disagrees with OpenAPI"
    assert len(found) >= 100
    return found


# A request with no session cookie (overrides the test client's default sign-in).
NO_SESSION = {"Cookie": ""}


def as_user(user_id: str) -> dict:
    """Headers that make one request as ``user_id`` (a demo staff member) through its session cookie."""
    return {"Cookie": f"mb_session={TEST_SESSION_TOKENS[user_id]}"}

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


def generate_note(client, feature: str, transcript: str) -> dict:
    response = client.post("/api/notes/generate", json={"feature": feature, "transcript": transcript})
    assert response.status_code == 200, response.text
    return response.json()["draft"]


def inject_event(**kwargs) -> str:
    """Write a timeline event as an inbound feed would (the app has no ingest route yet)."""
    from app.db import SessionLocal
    from app.services.timeline import add_event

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


@contextmanager
def as_patient(patient_id: str):
    """Act on a patient through services, as the seed does.

    Clinical routes refuse non-browsable cohort patients, so tests that need a cohort record
    reach it here instead of through ``X-Patient-Id``.
    """
    from app.services import identity

    tokens = identity.set_context(None, patient_id)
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
        # production=False: the fake service is plain HTTP, which only development allows (SUS-04).
        self.settings = SimpleNamespace(medibytes_base_url=self.BASE, medibytes_timeout_seconds=90, production=False)

    def set_success(self, job_id: str, transcript: str | None = None) -> None:
        self.jobs[job_id].update(status="completed", transcript=transcript or self.TRANSCRIPT)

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
        if path == "/api/audio/jobs" and request.method == "POST":
            filename, content_type, audio = self._multipart(request)["file"]
            self.calls.append((filename or "", content_type, audio))
            job_id = f"job-{len(self.calls)}"
            self.jobs[job_id] = {"job_id": job_id, "status": "queued", "transcript": None, "error_code": None, "error_detail": None}
            return httpx.Response(202, json={"job_id": job_id, "status": "queued", "status_url": f"/api/audio/jobs/{job_id}"}, request=request)
        if path.startswith("/api/audio/jobs/") and request.method == "GET":
            payload = self.jobs.get(path.removeprefix("/api/audio/jobs/"))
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


def snapshot():
    """Every row of every table, plus the stored files: a refused request must change none of them."""
    from app.config import settings
    from app.db import Base, engine

    with engine.connect() as conn:
        # user_sessions is left out: a signed-in request may refresh its own last-seen time (SEC-01).
        tables = {t.name: sorted(repr(tuple(r)) for r in conn.execute(t.select()))
                  for t in Base.metadata.sorted_tables if t.name != "user_sessions"}
    root = settings.uploads_dir
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()) if root.exists() else []
    return tables, files
