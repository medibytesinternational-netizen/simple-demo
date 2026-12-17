"""AUD-01: the page-serving route must never reach a file outside the frontend folder.

The route is public (it sits outside /api/), so the check is the only thing between a request and the server's
disk. Only harmless files made in a temporary folder are used here, never a real project or system file.
"""

from __future__ import annotations

import asyncio
import os

import pytest
from fastapi import FastAPI

from app.main import FRONTEND_DIST, app, frontend_file, mount_frontend

INDEX = "INDEX-PAGE"
OUTSIDE = "HARMLESS-OUTSIDE-FILE"


@pytest.fixture
def site(tmp_path):
    """tmp/site/dist (the served folder) with a sibling and a parent file that must stay unreachable."""
    dist = tmp_path / "site" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX)
    (dist / "logo.txt").write_text("LOGO")
    (dist / "assets" / "app.js").write_text("ASSET")
    (tmp_path / "site" / "sibling.txt").write_text(OUTSIDE)
    (tmp_path / "outside.txt").write_text(OUTSIDE)
    (tmp_path / ".env").write_text(OUTSIDE)  # a stand-in with the same name as a real secret file
    (tmp_path / "medibytes.db").write_text(OUTSIDE)
    return dist


def _read(path) -> str:
    return path.read_text()


# --- the path check itself ---------------------------------------------------------------------------

def test_a_real_file_and_an_asset_are_served(site):
    assert _read(frontend_file(site, "logo.txt")) == "LOGO"
    assert _read(frontend_file(site, "assets/app.js")) == "ASSET"


@pytest.mark.parametrize("requested", ["", "/", "dashboard", "patients/123/notes", "assets", "assets/missing.js", "nothing.txt"])
def test_other_paths_get_the_app_index_page(site, requested):
    assert _read(frontend_file(site, requested)) == INDEX  # React Router owns these paths


@pytest.mark.parametrize("requested", [
    "../outside.txt",
    "../sibling.txt",
    "../../outside.txt",
    "../../../../../../../../outside.txt",
    "assets/../../sibling.txt",
    "assets/../../../outside.txt",
    "./../outside.txt",
    "..\\sibling.txt",
    "..\\..\\outside.txt",
    "assets\\..\\..\\sibling.txt",
    "../.env",
    "../../.env",
    "../../medibytes.db",
    "logo.txt/../../sibling.txt",
])
def test_dot_dot_paths_never_leave_the_folder(site, requested):
    assert _read(frontend_file(site, requested)) == INDEX


def test_an_absolute_path_never_replaces_the_folder(site):
    # Path("dist") / "/abs/file" is "/abs/file": a leading slash would otherwise discard the folder entirely.
    outside = site.parent.parent / "outside.txt"
    for requested in (outside.as_posix(), "/" + outside.as_posix().lstrip("/"), str(outside)):
        assert _read(frontend_file(site, requested)) == INDEX


@pytest.mark.parametrize("requested", ["logo.txt\x00.png", "\x00", "..\x00/outside.txt", "a" * 5000, "%2e%2e/outside.txt", "..%2foutside.txt"])
def test_odd_input_is_answered_with_the_index_page_not_an_error(site, requested):
    # A NUL byte or an over-long name raises inside the file system calls; an encoded dot-dot is just a name here
    # (the server decodes the URL before routing), so it names no file.
    assert _read(frontend_file(site, requested)) == INDEX


def test_a_symlink_out_of_the_folder_is_not_followed(site):
    link = site / "escape.txt"
    try:
        link.symlink_to(site.parent / "sibling.txt")
        (site / "escape_dir").symlink_to(site.parent.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating symbolic links")
    assert _read(frontend_file(site, "escape.txt")) == INDEX
    assert _read(frontend_file(site, "escape_dir/outside.txt")) == INDEX


def test_a_symlink_that_stays_inside_the_folder_still_works(site):
    link = site / "alias.txt"
    try:
        link.symlink_to(site / "logo.txt")
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating symbolic links")
    assert _read(frontend_file(site, "alias.txt")) == "LOGO"


def test_a_symlinked_frontend_folder_still_serves_its_files(tmp_path, site):
    alias = tmp_path / "dist_alias"
    try:
        alias.symlink_to(site, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow creating symbolic links")
    assert _read(frontend_file(alias, "logo.txt")) == "LOGO"
    assert _read(frontend_file(alias, "../outside.txt")) == INDEX


# --- through a real request, without sign-in ---------------------------------------------------------

async def _get(application, path: str) -> tuple[int, bytes]:
    """A request with the path exactly as sent: a client library would tidy '..' away before it left."""
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "path": path,
        "raw_path": path.encode(), "query_string": b"", "headers": [(b"host", b"testserver")],
        "server": ("testserver", 80), "client": ("203.0.113.9", 1), "scheme": "http", "root_path": "",
    }
    await application(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def get(application, path: str) -> tuple[int, bytes]:
    return asyncio.run(_get(application, path))


@pytest.fixture
def mounted(site):
    application = FastAPI()
    mount_frontend(application, site)
    return application


def test_requests_get_the_page_assets_and_the_index_as_before(mounted):
    assert get(mounted, "/logo.txt") == (200, b"LOGO")
    assert get(mounted, "/assets/app.js") == (200, b"ASSET")
    assert get(mounted, "/") == (200, INDEX.encode())
    assert get(mounted, "/dashboard") == (200, INDEX.encode())
    assert get(mounted, "/patients/pat_1/notes") == (200, INDEX.encode())


@pytest.mark.parametrize("path", [
    "/../sibling.txt", "/../../outside.txt", "/..\\sibling.txt", "/%2e%2e/sibling.txt", "/..%2fsibling.txt",
    "/assets/../../sibling.txt", "/../.env", "/../../.env", "/../../medibytes.db", "//etc/passwd",
    "/assets/../../outside.txt", "/assets/..%2f..%2fsibling.txt", "/assets/../../.env",
])
def test_a_request_cannot_read_a_file_outside_the_folder(mounted, path):
    status, body = get(mounted, path)
    assert OUTSIDE.encode() not in body
    assert status in (200, 400, 404)  # the index page, or a refusal: never the file
    if status == 200:
        assert body in (INDEX.encode(), b"")  # /assets answers 404 or the index, never the neighbouring file


@pytest.mark.skipif(not FRONTEND_DIST.exists(), reason="the frontend is not built here (frontend/dist)")
def test_the_real_app_does_not_serve_project_files(tmp_path):
    index_status, index_body = get(app, "/no-such-page")
    assert index_status == 200 and b"<html" in index_body.lower()
    for path in ("/../../README.md", "/../../../README.md", "/../../backend/app/config.py", "/..\\..\\README.md",
                 "/../../backend/requirements.txt", "/../../Dockerfile", "/assets/../../README.md"):
        status, body = get(app, path)
        assert status in (200, 400, 404), path
        assert b"MediBytes ARD \xe2\x80\x94 working demo" not in body, path  # the README's first line
        assert b"class Settings" not in body and b"fastapi==" not in body and b"FROM python" not in body, path
        if status == 200:
            assert body == index_body, path  # only ever the app's own index page
    # a legitimate page still works, and the API still wants a sign-in
    assert get(app, "/")[0] == 200
    assert get(app, "/api/patients")[0] == 401
