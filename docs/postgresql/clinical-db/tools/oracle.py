"""Seeds a throwaway SQLite database and records what today's code returns (the oracle) plus the raw rows.

Run from backend/: .venv/Scripts/python ../docs/postgresql/clinical-db/tools/oracle.py <out_dir>
It never opens backend/medibytes.db: it seeds a new database in a temporary folder.
"""
import json
import os
import secrets
import sys
import tempfile

out = sys.argv[1]
tmp = tempfile.mkdtemp(prefix="mb-oracle-")
os.environ.update(
    DATABASE_URL=f"sqlite:///{tmp}/oracle.db", UPLOADS_DIR=f"{tmp}/uploads", LLM_MODE="cached",
    OPENAI_API_KEY="", MEDIBYTES_BACKGROUND="0", MEDIBYTES_CLOCK="demo",
    MEDIBYTES_ENV="",  # not "test": that is refused outside pytest, so this tool signs in like the browser
)
sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.db import Base, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Encounter, InvestigationRequest, Patient, StaffUser, TimelineEvent, UserSession  # noqa: E402
from app.services import auth  # noqa: E402
from app.services.cached.f09_discharge import f9_discharge  # noqa: E402
from app.services.context import build_context  # noqa: E402
from app.services.timeline import get_state  # noqa: E402


def row(obj):
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


with TestClient(app) as client:
    # The API has no default user: sign in as the Admin, who the app used to fall back to, with a
    # one-off random password in this throwaway database. Its users and user_sessions rows are removed
    # before the dump, so the recorded rows are exactly what they were before sign-in existed.
    password = secrets.token_urlsafe(24)
    with SessionLocal() as db:
        auth.set_password(db, "u_meera", password)
    client.headers["X-Requested-With"] = "MediBytes"
    assert client.post("/api/auth/login", json={"username": "u_meera", "password": password}).status_code == 200
    # The reset is a high-risk Admin action: it needs the password re-entered in this session (Phase 2 rule).
    assert client.post("/api/auth/reauth", json={"password": password}).status_code == 200
    assert client.post("/api/demo/reset?mode=rehearsal").status_code == 200
    claim = client.get("/api/revenue/claim-prep").json()
    meds = client.get("/api/medications").json()
    alerts = client.get("/api/alerts").json()
    db = SessionLocal()
    patient = db.get(Patient, "pat_ravi")
    encounter = db.get(Encounter, "enc_ipd_1")
    state = get_state(db, patient, encounter)
    discharge = f9_discharge(build_context(db, patient, encounter, state, "F9"))
    oracle = {
        "contradictions": [{"id": c["id"], "evidence_event_ids": c["evidence_event_ids"]} for c in claim["contradictions"]],
        "active_meds": sorted(m["drug"] for m in state["active_meds"]),
        "home_meds": sorted(m["drug"] for m in state["home_meds"]),
        "pending_results": discharge.get("pending_results"),
        "open_investigation_requests": [
            {"id": r.id, "study": r.study, "status": r.status}
            for r in db.query(InvestigationRequest).filter_by(patient_id="pat_ravi").all()
        ],
        "medications_route_keys": sorted(meds),
        "alerts": alerts,
    }
    db.query(UserSession).delete()
    db.delete(db.get(StaffUser, "u_meera"))
    db.commit()
    # Every table, so the projector loads the workflow tables (open requests) as well as the record.
    dump = {table.name: [dict(r._mapping) for r in db.execute(select(table))] for table in Base.metadata.sorted_tables}
    dump["events"] = dump.pop("timeline_events")
    db.close()

def _jsonable(value):
    """JSON for everything the tables hold; binary columns (the audit hash chain) as \\x hex, which project.q loads as bytea."""
    return "\\x" + bytes(value).hex() if isinstance(value, (bytes, bytearray, memoryview)) else str(value)


os.makedirs(out, exist_ok=True)
json.dump(oracle, open(f"{out}/oracle.json", "w"), indent=1, default=str)
json.dump(dump, open(f"{out}/rows.json", "w"), indent=1, default=_jsonable)
print(json.dumps(oracle, indent=1, default=str))
print("rows:", {t: len(r) for t, r in dump.items()})
