"""Task 2: startup reports why the unique medical record number index (P-03) could not be added, and carries on.
Each test uses its own database or a failing engine; the shared test database is never touched."""

from __future__ import annotations

import sqlite3

from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from app import db


def test_duplicate_mrns_are_reported_and_left_alone(monkeypatch, caplog):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE patients (id TEXT, mrn TEXT)"))
        connection.execute(text("INSERT INTO patients VALUES ('a', 'MB-1'), ('b', 'MB-1')"))
    monkeypatch.setattr(db, "engine", engine)
    with caplog.at_level("WARNING", logger="medibytes.db"):
        db._ensure_unique_mrn()  # startup continues: nothing raised
    assert "not unique" in caplog.text and "IntegrityError" in caplog.text
    assert "MB-1" not in caplog.text  # no patient identifier in the log
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT id, mrn FROM patients ORDER BY id")).fetchall()
        indexes = connection.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'")).fetchall()
    assert [tuple(row) for row in rows] == [("a", "MB-1"), ("b", "MB-1")]  # duplicates untouched
    assert indexes == []


def test_a_locked_database_is_reported_as_locked_not_as_duplicates(monkeypatch, caplog):
    def locked():
        raise OperationalError("CREATE UNIQUE INDEX", {}, sqlite3.OperationalError("database is locked"))

    monkeypatch.setattr(db.engine, "begin", locked)
    with caplog.at_level("WARNING", logger="medibytes.db"):
        db._ensure_unique_mrn()  # startup continues: nothing raised
    assert "could not be created" in caplog.text
    assert "OperationalError: database is locked" in caplog.text
    assert "not unique" not in caplog.text
