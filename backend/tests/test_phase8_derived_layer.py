"""Phase 8: the derived layer (concepts, the eight *_facts tables and the 16 views) is a retained, verified shadow.

Decision (see the Phase 8 report): the running app neither reads nor writes it. The timeline events stay the
only source of truth; facts are rebuilt from them by the reference projector (docs/postgresql/clinical-db/tools/project.py),
which the one-time SQLite import uses and CI verifies (verify.sql, coverage.sql). These tests keep that true:
nothing in the app may start depending on the derived rows without a decision, and the projector stays a pure,
repeatable function of the events.
"""

from __future__ import annotations

import random
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.config import settings
from app.db import Base, SessionLocal, engine

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT.parent / "docs" / "postgresql" / "clinical-db" / "tools"

CONCEPT_TABLES = ("concepts", "concept_aliases", "concept_relations")
FACT_TABLES = ("allergy_facts", "medication_facts", "condition_facts", "observation_facts", "procedure_facts",
               "order_facts", "instruction_facts", "consent_facts")
VIEWS = ("current_allergies", "current_consents", "current_medication_orders", "open_medication_plan_actions", "latest_observations",
         "rule_allergy_vs_nka", "rule_allergy_vs_order", "rule_hold_vs_active_order", "rule_interaction", "rule_renal_limit",
         "rule_unreviewed_abnormal", "rule_results", "discharge_diagnoses", "discharge_medication_changes", "open_requests",
         "discharge_pending")


def test_the_app_does_not_read_or_write_the_derived_layer():
    """If this fails, someone made the app depend on tables nothing keeps current: decide that on purpose (Phase 8)."""
    names = re.compile(r"\b(" + "|".join(CONCEPT_TABLES + FACT_TABLES + VIEWS) + r")\b")
    hits = [f"{path.relative_to(ROOT)}:{n}: {line.strip()[:80]}"
            for path in sorted((ROOT / "app").rglob("*.py"))
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if names.search(line)]
    assert hits == []


def test_the_orm_has_no_model_for_the_derived_layer():
    assert not {t for t in Base.metadata.tables} & set(CONCEPT_TABLES + FACT_TABLES + VIEWS)


def _world() -> dict[str, list[dict]]:
    """Every ORM table's rows as dicts, the shape the importer hands the projector (events under `events`)."""
    with SessionLocal() as db:
        world = {t.name: [dict(r) for r in db.execute(select(t)).mappings()] for t in Base.metadata.sorted_tables}
    world["events"] = world.pop("timeline_events")
    return world


@pytest.fixture()
def project():
    sys.path.insert(0, str(TOOLS))
    try:
        sys.modules.pop("project", None)
        import project as module  # the reference projector, a script that lives with the schema
        yield module
    finally:
        sys.path.remove(str(TOOLS))
        sys.modules.pop("project", None)


def test_projector_output_is_repeatable_and_does_not_depend_on_row_order(client, project):
    world = _world()
    assert len(world["events"]) > 20
    first_stats, second_stats = {}, {}
    first = project.project_world(world, "t_rebuild", first_stats)
    assert project.project_world(world, "t_rebuild", second_stats) == first and first_stats == second_stats  # same events, same rows, same ids

    shuffled = {name: random.Random(8).sample(rows, len(rows)) for name, rows in world.items()}
    assert sorted(project.project_world(shuffled, "t_rebuild", {})) == sorted(first)  # a rebuild in any order gives identical facts

    facts = [s for s in first if re.match(r"INSERT INTO \w+_facts", s)]
    assert facts, "the seeded patient should produce facts"
    event_ids = {e["id"] for e in world["events"]}
    sources = {m for s in facts for m in re.findall(r"'(evt_[A-Za-z0-9_]+)'", s)}
    # Every fact points at an event that exists (nothing stands alone); the only invented source is the one
    # migration event per patient that carries the old allergy and problem lists.
    assert sources and {s for s in sources - event_ids if not s.startswith("evt_mig_lists_")} == set()


def test_a_changed_event_changes_the_derived_rows_and_nothing_else(client, project):
    world = _world()
    before = project.project_world(world, "t_rebuild", {})
    victim = next(e for e in world["events"] if e["type"] == "lab_result" and (e.get("payload") or {}).get("name"))
    altered = {**world, "events": [{**e, "payload": {**e["payload"], "value": "999"}} if e["id"] == victim["id"] else e for e in world["events"]]}
    after = project.project_world(altered, "t_rebuild", {})
    changed = [s for s in after if s not in before]
    tables = {re.match(r"INSERT INTO (\w+)", s).group(1) for s in changed}
    assert tables == {"timeline_events", "observation_facts"}  # the event itself and the facts derived from it, nothing else


needs_clinical_pg = pytest.mark.skipif(not (settings.clinical_pg_schema and engine.dialect.name == "postgresql"),
                                       reason="the derived layer exists only in the clinical PostgreSQL schema")


@needs_clinical_pg
def test_every_view_runs_as_the_caller_so_row_security_applies(client):
    with engine.connect() as conn:
        found = {n: (o or []) for n, o in conn.execute(text(
            "SELECT relname, reloptions FROM pg_class WHERE relkind = 'v' AND relnamespace = 'public'::regnamespace"))}
    assert set(found) == set(VIEWS)  # a new view must be decided on, here
    assert [n for n, o in found.items() if "security_invoker=true" not in o] == []


@needs_clinical_pg
def test_derived_tables_hold_no_rows_the_app_wrote_and_views_read_them_without_error(client):
    """The live app writes events only: the fact and concept tables stay empty until an import or rebuild fills them."""
    with SessionLocal() as db:
        assert db.scalar(text("SELECT count(*) FROM timeline_events")) > 0
        for table in CONCEPT_TABLES + FACT_TABLES:
            assert db.scalar(text(f'SELECT count(*) FROM "{table}"')) == 0, table
        for view in VIEWS:
            assert db.scalar(text(f'SELECT count(*) FROM "{view}"')) >= 0
