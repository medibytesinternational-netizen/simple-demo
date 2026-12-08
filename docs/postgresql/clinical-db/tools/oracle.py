"""Seeds a throwaway SQLite database and records what today's code returns (the oracle) plus the raw rows.

Run from backend/: .venv/Scripts/python ../docs/postgresql/clinical-db/tools/oracle.py <out_dir>
It never opens backend/medibytes.db: it seeds a new database in a temporary folder.
"""
import json
import os
import sys
import tempfile

out = sys.argv[1]
tmp = tempfile.mkdtemp(prefix="mb-oracle-")
os.environ.update(
    DATABASE_URL=f"sqlite:///{tmp}/oracle.db", UPLOADS_DIR=f"{tmp}/uploads", LLM_MODE="cached",
    OPENAI_API_KEY="", MEDIBYTES_BACKGROUND="0", MEDIBYTES_CLOCK="demo",
    MEDIBYTES_DEMO="1",  # the reset below answers only in demo mode (SEC-07); this database is throwaway
)
sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.db import Base, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Encounter, InvestigationRequest, Patient, TimelineEvent  # noqa: E402
from app.services.cached.f09_discharge import f9_discharge  # noqa: E402
from app.services.context import build_context  # noqa: E402
from app.services.timeline import get_state  # noqa: E402


def row(obj):
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


with TestClient(app, headers={"X-MediBytes-Client": "web"}) as client:  # SEC-08
    assert client.post("/api/demo/reset?mode=rehearsal", json={"confirm": "RESET"}).status_code == 200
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
    # Every table, so the projector loads the workflow tables (open requests) as well as the record.
    dump = {table.name: [dict(r._mapping) for r in db.execute(select(table))] for table in Base.metadata.sorted_tables}
    dump["events"] = dump.pop("timeline_events")
    db.close()

os.makedirs(out, exist_ok=True)
json.dump(oracle, open(f"{out}/oracle.json", "w"), indent=1, default=str)
json.dump(dump, open(f"{out}/rows.json", "w"), indent=1, default=str)
print(json.dumps(oracle, indent=1, default=str))
print("rows:", {t: len(r) for t, r in dump.items()})
