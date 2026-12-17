"""AUD-23 (the small, approved part): the tariff read does not commit the caller's work, and orphaned
encrypted objects can be listed (read only)."""

from __future__ import annotations

import os

from sqlalchemy import delete, select

from app import migrate_files
from app.db import SessionLocal
from app.models import StoredFile
from app.models_ext.f13_tariff import TariffItem
from app.services import file_store, object_store
from app.services.leakage import _tariff

from .test_phase7_storage import BIG, _cfg, _forget, _put  # noqa: F401
from .test_phase7_storage import objects  # noqa: F401  (fixture)


def test_reading_the_tariff_does_not_commit_pending_work(client):
    with SessionLocal() as db:
        db.execute(delete(TariffItem))
        db.commit()
    try:
        with SessionLocal() as db:
            file_store.put(db, "aud23/pending.txt", b"not yet saved")  # the caller's own work, not committed
            assert len(_tariff(db)) > 0  # an empty tariff is filled in for this read
            db.rollback()
        with SessionLocal() as db:
            assert db.get(StoredFile, "aud23/pending.txt") is None
    finally:
        with SessionLocal() as db:
            from app.seeds.f13_tariff import upsert_tariff

            upsert_tariff(db)
            db.commit()


def test_orphan_report_lists_unreferenced_objects_and_deletes_nothing(objects):
    _put("aud23/kept.bin", BIG)
    try:
        store = object_store.store_for(objects)
        stray = object_store.new_object_key(objects.tenant_id)
        store.put(stray, b"left behind by a crashed write")
        other_hospital = object_store.new_object_key("other_hospital")
        store.put(other_hospital, b"someone else's")

        report = migrate_files.orphans()

        assert report["orphans"] == [stray]
        assert report["rows_with_no_object"] == []
        assert report["objects_in_store"] == 2  # kept + stray; the other hospital's object is not counted or listed
        assert stray in store.keys() and other_hospital in store.keys()  # nothing was deleted
    finally:
        _forget("aud23/kept.bin")


def test_orphan_report_flags_a_row_whose_object_is_gone(objects):
    _put("aud23/lost.bin", BIG)
    try:
        with SessionLocal() as db:
            object_key = db.scalar(select(StoredFile.object_key).where(StoredFile.key == "aud23/lost.bin"))
        object_store.store_for(objects).delete(object_key)
        report = migrate_files.orphans()
        assert report["rows_with_no_object"] == [object_key] and report["orphans"] == []
        assert migrate_files.main(["--orphans"]) == 1
    finally:
        _forget("aud23/lost.bin")
