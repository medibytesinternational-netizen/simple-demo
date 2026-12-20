"""pytest plugin: records what every test writes to the database, for the coverage check (../coverage.sql).

Usage (from backend/): PYTHONPATH=<this folder> .venv/Scripts/python -m pytest -p capture_plugin -q
Tests use their own temporary database (tests/conftest.py); nothing here touches backend/medibytes.db.
Writes next to this file:
  final.json    each test's final database, read from the tables at teardown (what project.py --capture loads)
  capture.json  every row state each flush wrote, including statuses a row passes through (used to check status lists)
"""
import datetime
import json
import os

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

OUT = os.path.join(
    os.environ.get("MEDIBYTES_CAPTURE_DIR", os.path.dirname(os.path.abspath(__file__))),
    "capture.json",
)
_current = ["<collect>"]
_data: dict = {}


def _plain(value):
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return "\\x" + value.hex()  # PostgreSQL bytea hex input, so the JSON stays loadable
    return value


def _snapshot(obj):
    state = inspect(obj)
    mapper = state.mapper
    row = {attr.columns[0].name: _plain(getattr(obj, attr.key)) for attr in mapper.column_attrs}
    pk = "|".join(str(v) for v in state.identity or mapper.primary_key_from_instance(obj))
    return mapper.local_table.name, pk, row


@event.listens_for(Session, "after_flush")
def _after_flush(session, _ctx):
    tables = _data.setdefault(_current[0], {})
    for obj in list(session.new) + list(session.dirty):
        try:
            table, pk, row = _snapshot(obj)
        except Exception:  # noqa: BLE001 - a capture problem must never fail the test
            continue
        tables.setdefault(table, {})[pk] = row
    for obj in session.deleted:
        try:
            table, pk, _ = _snapshot(obj)
        except Exception:  # noqa: BLE001
            continue
        tables.setdefault(table, {})[pk] = None


_final: dict = {}


def pytest_runtest_setup(item):
    _current[0] = item.nodeid


def pytest_runtest_teardown(item):
    # The test's final database, read straight from the tables: exact, including bulk deletes the
    # flush hook cannot see (seed resets). Reset happens in the next test's setup, so this is test N's state.
    from sqlalchemy import select

    from app.db import Base, SessionLocal

    db = SessionLocal()
    try:
        # A test that never touches the database can run before the app has created its tables (an empty
        # database, as in CI): there is nothing to record for it.
        present = set(inspect(db.get_bind()).get_table_names())
        _final[item.nodeid] = {t.name: {str(i): {k: _plain(v) for k, v in r._mapping.items()}
                                        for i, r in enumerate(db.execute(select(t)))}
                               for t in Base.metadata.sorted_tables if t.name in present}
    finally:
        db.close()


def _jsonable(value):
    """Binary columns (the audit hash chain) as \\x hex, which project.q loads as bytea; anything else as text."""
    return "\\x" + bytes(value).hex() if isinstance(value, (bytes, bytearray, memoryview)) else str(value)


def pytest_sessionfinish(session, exitstatus):
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(_data, fh, default=_jsonable)
    with open(OUT.replace("capture.json", "final.json"), "w", encoding="utf-8") as fh:
        json.dump(_final, fh, default=_jsonable)
