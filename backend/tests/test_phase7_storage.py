"""Phase 7: file bytes may live outside the database, encrypted, with the same behaviour for every screen.

The database backend stays the default (the whole existing suite runs on it). These tests turn on the filesystem
backend (and, when TEST_S3_ENDPOINT is set, an S3-compatible server) with a small inline threshold so ordinary test
files take the object path. Keys here are generated per run: no key is ever written to the repository.
"""

from __future__ import annotations

import os
import threading
from dataclasses import replace

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app import migrate_files
from app.config import settings, startup_problems
from app.db import SessionLocal
from app.models import StoredFile
from app.services import file_crypto, file_store, object_store
from app.services.file_crypto import StorageError

from .helpers import user
from .test_patient_registration import LAB, NEW, RX, _as, _intake_doc, _register  # noqa: F401  (shared upload helpers)
from .helpers import text_pdf

BIG = os.urandom(5000)  # over the 100-byte test threshold: takes the object path
SMALL = b"tiny"


@pytest.fixture(autouse=True)
def _app_started(_client):
    """The app's start-up creates the tables; tests here that do not need a client still need them."""


def _cfg(tmp_path, **over):
    return replace(settings, storage_backend="filesystem", filesystem_root=tmp_path / "objects", file_inline_max_bytes=100,
                   file_encryption_key=file_crypto.generate_key(), file_encryption_key_id="k1", **over)


@pytest.fixture()
def objects(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(file_store, "settings", cfg)
    return cfg


def _meta(key: str) -> dict:
    with SessionLocal() as db:
        row = db.get(StoredFile, key)
        return {"storage": row.storage, "object_key": row.object_key, "enc_key_id": row.enc_key_id, "verified_at": row.verified_at,
                "has_content": db.scalar(select(StoredFile.content).where(StoredFile.key == key)) is not None}


def _put(key: str, data: bytes) -> None:
    with SessionLocal() as db:
        file_store.put(db, key, data, "application/octet-stream")
        db.commit()


def _get(key: str):
    with SessionLocal() as db:
        return file_store.get(db, key)


def _object_files(cfg) -> list[str]:
    return object_store.FilesystemStore(cfg.filesystem_root).keys() if cfg.filesystem_root.exists() else []


def _flip_last_bit(path) -> None:
    """Damage an object for certain. Writing 0x00 over the last byte changed nothing when the random GCM tag already
    ended in 0x00 (1 run in 256), so the download rightly succeeded and the test failed."""
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 0x01]))


def _forget(*keys: str) -> None:
    with SessionLocal() as db:
        file_store.delete(db, *keys)
        db.commit()


# --- database backend: unchanged, and the default -------------------------------------------------

def test_database_backend_is_the_default_and_keeps_bytes_in_the_row():
    assert settings.storage_backend == "database"
    _put("p7/db.bin", BIG)
    try:
        assert _meta("p7/db.bin") == {"storage": "db", "object_key": None, "enc_key_id": None, "verified_at": None, "has_content": True}
        assert _get("p7/db.bin") == BIG
    finally:
        _forget("p7/db.bin")


# --- filesystem backend ---------------------------------------------------------------------------

def test_large_file_goes_to_an_encrypted_object_and_reads_back(objects):
    _put("p7/scan.bin", BIG)
    try:
        meta = _meta("p7/scan.bin")
        assert meta["storage"] == "object" and not meta["has_content"] and meta["enc_key_id"] == "k1"
        assert meta["object_key"].startswith(objects.tenant_id + "/")
        (stored,) = _object_files(objects)
        assert stored == meta["object_key"]
        raw = (objects.filesystem_root / stored).read_bytes()
        assert BIG not in raw and raw.startswith(file_crypto.MAGIC)  # ciphertext only
        assert _get("p7/scan.bin") == BIG
    finally:
        _forget("p7/scan.bin")
    assert _object_files(objects) == []  # delete removes the object once committed


def test_small_files_and_intake_metadata_stay_in_the_database(objects):
    _put("p7/small.bin", SMALL)
    _put("intake/itk_0123456789ab/meta.json", BIG)  # metadata is inline whatever its size
    try:
        assert _meta("p7/small.bin")["storage"] == "db" and _meta("intake/itk_0123456789ab/meta.json")["storage"] == "db"
        assert _object_files(objects) == []
        assert _get("p7/small.bin") == SMALL
    finally:
        _forget("p7/small.bin", "intake/itk_0123456789ab/meta.json")


def test_resave_replaces_the_object_and_removes_the_old_one_only_after_commit(objects):
    _put("p7/re.bin", BIG)
    first = _meta("p7/re.bin")["object_key"]
    other = os.urandom(6000)
    try:
        with SessionLocal() as db:
            file_store.put(db, "p7/re.bin", other)
            assert first in _object_files(objects)  # not yet: the old file is still what the committed row says
            db.commit()
        assert _object_files(objects) == [_meta("p7/re.bin")["object_key"]] and first not in _object_files(objects)
        assert _get("p7/re.bin") == other
        _put("p7/re.bin", SMALL)  # shrinking below the threshold moves it back to the database
        assert _meta("p7/re.bin")["storage"] == "db" and _object_files(objects) == [] and _get("p7/re.bin") == SMALL
    finally:
        _forget("p7/re.bin")


def test_rollback_leaves_no_row_and_no_object(objects):
    with SessionLocal() as db:
        file_store.put(db, "p7/rolled.bin", BIG)
        assert len(_object_files(objects)) == 1  # written first
        db.rollback()
    assert _object_files(objects) == [] and _get("p7/rolled.bin") is None
    with SessionLocal() as db:  # closing without commit counts as a rollback too
        file_store.put(db, "p7/closed.bin", BIG)
    assert _object_files(objects) == [] and _get("p7/closed.bin") is None


def test_delete_prefix_removes_objects(objects):
    _put("p7/dir/a.bin", BIG)
    _put("p7/dir/b.bin", BIG)
    assert len(_object_files(objects)) == 2
    with SessionLocal() as db:
        file_store.delete_prefix(db, "p7/dir/")
        db.commit()
    assert _object_files(objects) == [] and _get("p7/dir/a.bin") is None


def test_files_saved_before_the_switch_still_download(tmp_path, monkeypatch):
    _put("p7/old.bin", BIG)  # database backend
    try:
        monkeypatch.setattr(file_store, "settings", _cfg(tmp_path))
        assert _get("p7/old.bin") == BIG
    finally:
        _forget("p7/old.bin")


def test_object_row_without_a_configured_store_fails_closed(objects, monkeypatch):
    _put("p7/orphan.bin", BIG)
    try:
        monkeypatch.setattr(file_store, "settings", replace(objects, storage_backend="database"))
        with pytest.raises(StorageError):
            _get("p7/orphan.bin")
    finally:
        monkeypatch.setattr(file_store, "settings", objects)
        _forget("p7/orphan.bin")


# --- AES-GCM and integrity ------------------------------------------------------------------------

def test_encryption_round_trip_with_a_fresh_nonce_every_time(objects):
    one, key_id = file_crypto.encrypt(objects, "demo_hospital", "demo_hospital/" + "a" * 32, b"patient record")
    two, _ = file_crypto.encrypt(objects, "demo_hospital", "demo_hospital/" + "a" * 32, b"patient record")
    assert one != two and one[4:16] != two[4:16]
    assert file_crypto.decrypt(objects, "demo_hospital", "demo_hospital/" + "a" * 32, key_id, one) == b"patient record"


def test_invalid_authentication_tag_or_altered_object_is_refused(objects):
    key = "demo_hospital/" + "b" * 32
    blob, key_id = file_crypto.encrypt(objects, "demo_hospital", key, b"x" * 500)
    for bad in (blob[:-1] + bytes([blob[-1] ^ 1]), blob[:30] + bytes([blob[30] ^ 1]) + blob[31:], blob[:-8], b"", b"MBF1short", b"XXXX" + blob[4:]):
        with pytest.raises(StorageError):
            file_crypto.decrypt(objects, "demo_hospital", key, key_id, bad)


def test_object_copied_to_another_file_or_hospital_is_refused(objects):
    a, b = "demo_hospital/" + "a" * 32, "demo_hospital/" + "b" * 32
    blob, key_id = file_crypto.encrypt(objects, "demo_hospital", a, b"secret")
    with pytest.raises(StorageError):
        file_crypto.decrypt(objects, "demo_hospital", b, key_id, blob)  # another file's key
    with pytest.raises(StorageError):
        file_crypto.decrypt(objects, "other_hospital", a, key_id, blob)  # another hospital
    with pytest.raises(StorageError):
        file_store.read_object({"object_key": "other_hospital/" + "c" * 32, "enc_key_id": key_id, "size_bytes": 1, "sha256": "0" * 64})


def test_key_rotation_keeps_old_files_readable_and_unknown_or_bad_keys_fail(objects):
    key = "demo_hospital/" + "c" * 32
    blob, old_id = file_crypto.encrypt(objects, "demo_hospital", key, b"before rotation")
    rotated = replace(objects, file_encryption_previous_keys=f"{old_id}:{objects.file_encryption_key}",
                      file_encryption_key=file_crypto.generate_key(), file_encryption_key_id="k2")
    assert file_crypto.decrypt(rotated, "demo_hospital", key, old_id, blob) == b"before rotation"
    assert file_crypto.encrypt(rotated, "demo_hospital", key, b"after")[1] == "k2"
    with pytest.raises(StorageError):  # the old key was dropped from the configuration
        file_crypto.decrypt(replace(rotated, file_encryption_previous_keys=""), "demo_hospital", key, old_id, blob)
    for broken in ("", "not base64!!", file_crypto.generate_key()[:20]):
        with pytest.raises(StorageError):
            file_crypto.encrypt(replace(objects, file_encryption_key=broken), "demo_hospital", key, b"x")


def test_sha256_or_size_mismatch_is_never_served(objects):
    _put("p7/sum.bin", BIG)
    try:
        with SessionLocal() as db:
            db.execute(update(StoredFile).where(StoredFile.key == "p7/sum.bin").values(sha256="0" * 64))
            db.commit()
        with pytest.raises(StorageError):
            _get("p7/sum.bin")
        _put("p7/size.bin", BIG)
        with SessionLocal() as db:
            db.execute(update(StoredFile).where(StoredFile.key == "p7/size.bin").values(size_bytes=len(BIG) + 1))
            db.commit()
        with pytest.raises(StorageError):
            _get("p7/size.bin")
    finally:
        _forget("p7/sum.bin", "p7/size.bin")


def test_missing_object_and_store_failures_are_errors_not_empty_files(objects, monkeypatch):
    _put("p7/gone.bin", BIG)
    try:
        for stored in _object_files(objects):
            (objects.filesystem_root / stored).unlink()
        with pytest.raises(StorageError):
            _get("p7/gone.bin")

        def broken(self, key, data):
            raise StorageError("The file store could not write the file")

        monkeypatch.setattr(object_store.FilesystemStore, "put", broken)
        with SessionLocal() as db:
            with pytest.raises(StorageError):
                file_store.put(db, "p7/never.bin", BIG)
            db.rollback()
        assert _get("p7/never.bin") is None  # no row was left pointing at nothing
    finally:
        _forget("p7/gone.bin")


def test_duplicate_and_concurrent_writes_never_leave_a_partial_object(tmp_path):
    store = object_store.FilesystemStore(tmp_path / "objs")
    same = object_store.new_object_key("demo_hospital")
    payloads = [bytes([i]) * 200_000 for i in range(8)]
    threads = [threading.Thread(target=store.put, args=(same, p)) for p in payloads]
    own = [object_store.new_object_key("demo_hospital") for _ in payloads]
    threads += [threading.Thread(target=store.put, args=(k, p)) for k, p in zip(own, payloads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert store.get(same) in payloads  # whole, from one writer
    assert [store.get(k) for k in own] == payloads
    assert len(store.keys()) == 9 and not list((tmp_path / "objs").rglob("*.tmp"))
    assert len({object_store.new_object_key("t") for _ in range(2000)}) == 2000


def test_storage_keys_are_never_taken_from_the_client(tmp_path):
    store = object_store.FilesystemStore(tmp_path / "objs")
    for bad in ("../x", "demo_hospital/../../etc", "/abs/path", "demo_hospital/NOTHEX", "demo_hospital/" + "a" * 31, "a/b/c", "", "demo_hospital\\" + "a" * 32):
        with pytest.raises(StorageError):
            store.put(bad, b"x")
        with pytest.raises(StorageError):
            store.get(bad)
    _put_key = "../escape.bin"
    with SessionLocal() as db, pytest.raises(ValueError):
        file_store.put(db, _put_key, b"x")  # the logical key is validated as before


# --- through the real routes: patient-level access and existing responses ------------------------

def test_upload_and_download_through_the_routes_with_object_storage(client, objects):
    pid = _register(client)["patient"]["id"]
    pdf = text_pdf(LAB)
    up = client.post("/api/documents/upload", files={"file": ("lab.pdf", pdf, "application/pdf")},
                     data={"doc_type": "lab_report"}, headers=_as(pid))
    assert up.status_code == 200, up.text
    doc_id = up.json()["id"]
    assert _object_files(objects), "the upload should be an encrypted object"
    got = client.get(f"/api/documents/{doc_id}/image", headers=_as(pid))
    assert got.status_code == 200 and got.content == pdf and got.headers["content-type"] == "application/pdf"
    assert client.get(f"/api/documents/{doc_id}/file", headers=_as(pid)).content == pdf

    other = _register(client, {**NEW, "name": "Second Patient", "age": 61})["patient"]["id"]  # patient-level access still decides, not the storage key
    assert client.get(f"/api/documents/{doc_id}/image", headers=_as(other)).status_code == 404

    stored = _object_files(objects)[0]  # a tampered object is a server error, never the file
    path = objects.filesystem_root / stored
    _flip_last_bit(path)
    assert client.get(f"/api/documents/{doc_id}/image", headers=_as(pid)).status_code == 500


def test_intake_document_attaches_and_reads_through_object_storage(client, objects):
    sent = _intake_doc(client, RX)
    assert sent.status_code == 200, sent.text
    intake_id = sent.json()["intake_id"]
    reg = client.post("/api/patients", json={"name": "Lakshmi Iyer", "age": 52, "sex": "Female", "no_known_allergies": True,
                                             "intake_ids": [intake_id]}, headers=user("u_meera"))
    assert reg.status_code == 200, reg.text
    assert _meta(f"intake/{intake_id}/meta.json")["storage"] == "db"  # metadata stays in the database
    assert _object_files(objects), "the intake file itself is an object"


# --- start-up refusals ----------------------------------------------------------------------------

def test_production_refuses_filesystem_storage_and_bad_object_configuration(tmp_path):
    prod = replace(settings, medibytes_env="production")
    fs = startup_problems(replace(_cfg(tmp_path), medibytes_env="production"), under_pytest=False)
    assert any("STORAGE_BACKEND=filesystem" in p for p in fs)
    assert not any("STORAGE_BACKEND" in p for p in startup_problems(prod, under_pytest=False))  # database backend is fine
    assert any("not one of" in p for p in startup_problems(replace(settings, storage_backend="ftp"), under_pytest=True))
    s3 = startup_problems(replace(settings, storage_backend="s3"), under_pytest=True)
    for name in ("S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "FILE_ENCRYPTION_KEY"):
        assert any(name in p for p in s3), name
    assert any("FILE_ENCRYPTION_KEY" in p for p in startup_problems(replace(settings, storage_backend="filesystem"), under_pytest=True))
    assert not startup_problems(_cfg(tmp_path), under_pytest=True)
    assert all(file_crypto.generate_key() not in p for p in s3)  # messages never carry key values


# --- migration utility ----------------------------------------------------------------------------

def _seed_db_files(n: int = 3) -> list[str]:
    keys = [f"p7/mig{i}.bin" for i in range(n)]
    for i, key in enumerate(keys):
        _put(key, bytes([i + 1]) * 3000)
    _put("p7/migsmall.bin", SMALL)
    return keys


def _db_bytes(key: str) -> bytes:
    with SessionLocal() as db:
        return bytes(db.scalar(select(StoredFile.content).where(StoredFile.key == key)))


def test_migration_dry_run_writes_nothing(tmp_path, monkeypatch):
    keys = _seed_db_files()
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(file_store, "settings", replace(cfg, storage_backend="database"))
    try:
        monkeypatch.setattr(file_store, "settings", cfg)
        before = [_meta(k) for k in keys]
        report = migrate_files.run(prefix="p7/")
        assert report["mode"] == "dry-run" and report["states"] == {"to_copy": 3, "stays_in_database": 1}
        assert report["bytes_to_copy"] == 9000 and not report["failed"]
        assert [_meta(k) for k in keys] == before and _object_files(cfg) == []
        assert not cfg.filesystem_root.exists()  # not even the folder
    finally:
        _forget(*keys, "p7/migsmall.bin")


def test_migration_copy_verifies_keeps_the_database_bytes_and_does_not_switch(tmp_path, monkeypatch):
    keys = _seed_db_files()
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(file_store, "settings", cfg)
    try:
        report = migrate_files.run("copy", prefix="p7/")
        assert report["done"] == {"copied": 3} and not report["failed"]
        assert len(_object_files(cfg)) == 3
        for i, key in enumerate(keys):
            meta = _meta(key)
            assert meta["storage"] == "db" and meta["has_content"] and meta["verified_at"] and meta["object_key"] in _object_files(cfg)
            assert _db_bytes(key) == bytes([i + 1]) * 3000 and _get(key) == bytes([i + 1]) * 3000
        assert migrate_files.run("copy", prefix="p7/")["done"] == {} and len(_object_files(cfg)) == 3  # a second run copies nothing

        switched = migrate_files.run("switch", prefix="p7/")
        assert switched["done"] == {"switched": 3}
        for i, key in enumerate(keys):
            assert _meta(key)["storage"] == "object" and _meta(key)["has_content"]  # database copy still there
            assert _get(key) == bytes([i + 1]) * 3000
        assert migrate_files.run("revert", prefix="p7/")["done"] == {"reverted": 3}
        assert all(_meta(k)["storage"] == "db" for k in keys)
    finally:
        _forget(*keys, "p7/migsmall.bin")


def test_migration_resumes_after_an_interruption_without_duplicate_objects(tmp_path, monkeypatch):
    keys = _seed_db_files()
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(file_store, "settings", cfg)
    real_put = object_store.FilesystemStore.put
    calls = {"n": 0}

    def flaky(self, key, data):
        calls["n"] += 1
        if calls["n"] == 2:
            raise StorageError("The file store could not write the file")
        return real_put(self, key, data)

    try:
        monkeypatch.setattr(object_store.FilesystemStore, "put", flaky)
        first = migrate_files.run("copy", prefix="p7/")
        assert first["done"] == {"copied": 2} and len(first["failed"]) == 1 and first["failed"][0]["key"] in keys
        pending = first["failed"][0]["key"]
        assert _meta(pending)["object_key"] and not _meta(pending)["verified_at"]  # the key was recorded before the write
        recorded = _meta(pending)["object_key"]

        monkeypatch.setattr(object_store.FilesystemStore, "put", real_put)
        second = migrate_files.run("copy", prefix="p7/")
        assert second["done"] == {"copied": 1} and not second["failed"]
        assert _meta(pending)["object_key"] == recorded  # reused, so no duplicate
        assert sorted(_object_files(cfg)) == sorted(_meta(k)["object_key"] for k in keys)
        assert all(_meta(k)["verified_at"] for k in keys)
    finally:
        _forget(*keys, "p7/migsmall.bin")


def test_migration_refuses_a_database_copy_that_fails_its_checksum_and_a_corrupt_object(tmp_path, monkeypatch):
    keys = _seed_db_files(2)
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(file_store, "settings", cfg)
    try:
        with SessionLocal() as db:
            db.execute(update(StoredFile).where(StoredFile.key == keys[0]).values(sha256="f" * 64))
            db.commit()
        report = migrate_files.run("copy", prefix="p7/")
        assert report["done"] == {"copied": 1} and [f["key"] for f in report["failed"]] == [keys[0]]
        assert "SHA-256" in report["failed"][0]["reason"] and not _meta(keys[0])["verified_at"]

        (stored,) = [_meta(keys[1])["object_key"]]  # corrupt the verified copy: switching must refuse it
        path = cfg.filesystem_root / stored
        _flip_last_bit(path)
        switched = migrate_files.run("switch", prefix="p7/")
        assert switched["done"] == {} and [f["key"] for f in switched["failed"]] == [keys[1]]
        assert _meta(keys[1])["storage"] == "db" and _get(keys[1]) == bytes([2]) * 3000  # still read from the database
    finally:
        _forget(*keys, "p7/migsmall.bin")


def test_migration_needs_an_object_backend_and_confirmation_in_production(tmp_path, monkeypatch):
    with pytest.raises(StorageError):
        migrate_files.run()  # database backend: nothing to migrate to
    cfg = replace(_cfg(tmp_path), medibytes_env="production")
    monkeypatch.setattr(file_store, "settings", cfg)
    with pytest.raises(StorageError):
        migrate_files.run("copy", prefix="p7/")
    assert migrate_files.run()["mode"] == "dry-run"  # a dry run is always allowed


@pytest.mark.skipif(not settings.clinical_pg_schema, reason="the table rules live in the clinical PostgreSQL schema")
@pytest.mark.parametrize("storage, object_key, enc_key", [
    ("object", "other_hospital/" + "a" * 32, "k1"),  # another hospital's key prefix
    ("object", None, "k1"),                          # an object row must say where its object is
    ("object", "demo_hospital/NOT-HEX", "k1"),       # not a server-made key
    ("db", None, None),                              # a database row must hold its bytes
])
def test_database_refuses_inconsistent_file_rows(storage, object_key, enc_key):
    with SessionLocal() as db:
        with pytest.raises(IntegrityError):
            db.execute(text("INSERT INTO stored_files (tenant_id, key, size_bytes, sha256, storage, object_key, enc_key_id) "
                            "VALUES (:t, 'p7/bad', 1, :h, :s, :o, :k)"),
                       {"t": settings.tenant_id, "h": "0" * 64, "s": storage, "o": object_key, "k": enc_key})
        db.rollback()


def test_migration_command_line_defaults_to_a_dry_run(tmp_path, monkeypatch, capsys):
    assert migrate_files.main([]) == 1 and "Nothing was changed" in capsys.readouterr().err  # database backend
    monkeypatch.setattr(file_store, "settings", _cfg(tmp_path))
    assert migrate_files.main([]) == 0 and '"mode": "dry-run"' in capsys.readouterr().out
    assert migrate_files.main(["--copy", "--switch"]) == 2


# --- S3-compatible server (only when one is provided) ---------------------------------------------

S3_ENDPOINT = os.environ.get("TEST_S3_ENDPOINT")
needs_s3 = pytest.mark.skipif(not S3_ENDPOINT, reason="set TEST_S3_ENDPOINT (and TEST_S3_ACCESS_KEY / TEST_S3_SECRET_KEY) to test an S3-compatible server")


@pytest.fixture()
def s3(monkeypatch):
    import boto3

    bucket = "mb-phase7-" + os.urandom(4).hex()
    access, secret = os.environ["TEST_S3_ACCESS_KEY"], os.environ["TEST_S3_SECRET_KEY"]
    boto3.client("s3", endpoint_url=S3_ENDPOINT, region_name="us-east-1", aws_access_key_id=access, aws_secret_access_key=secret).create_bucket(Bucket=bucket)
    cfg = replace(settings, storage_backend="s3", s3_endpoint_url=S3_ENDPOINT, s3_bucket=bucket, s3_access_key_id=access,
                  s3_secret_access_key=secret, file_inline_max_bytes=100, file_encryption_key=file_crypto.generate_key(), file_encryption_key_id="k1")
    monkeypatch.setattr(file_store, "settings", cfg)
    return cfg


@needs_s3
def test_s3_store_contract(s3):
    store = object_store.store_for(s3)
    key = object_store.new_object_key("demo_hospital")
    store.put(key, b"hello")
    assert store.get(key) == b"hello" and key in store.keys()
    store.put(key, b"world")
    assert store.get(key) == b"world"
    store.delete(key)
    store.delete(key)  # deleting what is not there is not an error
    with pytest.raises(StorageError):
        store.get(key)
    with pytest.raises(StorageError):
        store.get("../x")


@needs_s3
def test_s3_put_get_delete_rollback_and_migration(s3):
    store = object_store.store_for(s3)
    _put("p7/s3.bin", BIG)
    try:
        assert _meta("p7/s3.bin")["storage"] == "object" and _get("p7/s3.bin") == BIG
        raw = store.get(_meta("p7/s3.bin")["object_key"])
        assert BIG not in raw and raw.startswith(file_crypto.MAGIC)
        with SessionLocal() as db:
            file_store.put(db, "p7/s3rolled.bin", BIG)
            db.rollback()
        assert len(store.keys()) == 1
        # a database file migrated into the bucket, verified, then switched
        with replace_backend_to_db():
            _put("p7/s3mig.bin", os.urandom(4000))
        report = migrate_files.run("copy", prefix="p7/")
        assert report["done"] == {"copied": 1} and not report["failed"] and len(store.keys()) == 2
        assert migrate_files.run("switch", prefix="p7/")["done"] == {"switched": 1}
    finally:
        _forget("p7/s3.bin", "p7/s3mig.bin")
    assert store.keys() == []


class replace_backend_to_db:
    """Write a file as the database backend would have, inside an S3 test."""

    def __enter__(self):
        self.saved = file_store.settings
        file_store.settings = replace(self.saved, storage_backend="database")

    def __exit__(self, *exc):
        file_store.settings = self.saved
