"""SEC-03: the frontend fallback route must never serve a file outside the built `dist` folder.

Each test builds its own temporary `dist` next to a secret file and serves it from a fresh app,
so nothing here touches the real frontend build, database or uploads.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import frontend_file, register_frontend

INDEX = b"<!doctype html><title>MediBytes index</title>"
ASSET = b"console.log('asset');"
CLAIM_PACK = b"<html>demo claim pack</html>"
NOT_CONFIGURED = b'{"detail": "api not configured"}'
SECRET = b"SECRET-OUTSIDE-DIST"


@pytest.fixture()
def site(tmp_path: Path):
    """A temporary dist folder, a secret file beside it, and a client for an app serving that dist."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "demo").mkdir()
    (dist / "index.html").write_bytes(INDEX)
    (dist / "assets" / "app.js").write_bytes(ASSET)
    (dist / "demo" / "claim-pack.html").write_bytes(CLAIM_PACK)
    (dist / "api-not-configured.json").write_bytes(NOT_CONFIGURED)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(SECRET)

    app = FastAPI()

    @app.get("/api/health")
    def health():
        return {"ok": True}

    register_frontend(app, dist)
    with TestClient(app) as client:
        yield client, dist, secret


def _symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:  # Windows without the symlink privilege
        pytest.skip(f"symbolic links not supported here: {exc}")


# --- Traversal attempts: always index.html, never the secret -------------------------------------

TRAVERSAL_URLS = [
    "/%2e%2e/secret.txt",
    "/%2E%2E/secret.txt",
    "/..%2fsecret.txt",
    "/%2e%2e%2fsecret.txt",
    "/..%2Fsecret.txt",
    "/..%5csecret.txt",
    "/%2e%2e%5csecret.txt",
    "/demo/%2e%2e/%2e%2e/secret.txt",
    "/demo/..%2f..%2fsecret.txt",
    "/demo/%2e%2e%5c%2e%2e%5csecret.txt",
    "/%2e%2e/dist/%2e%2e/secret.txt",
    "/%252e%252e/secret.txt",  # double-encoded: decoded once, so it stays a literal folder name
]


@pytest.mark.parametrize("url", TRAVERSAL_URLS)
def test_encoded_traversal_returns_index(site, url):
    client, _dist, _secret = site
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == INDEX


def test_absolute_path_returns_index(site):
    client, _dist, secret = site
    # Every "/" encoded, so the route receives the absolute path itself (e.g. "/tmp/.../secret.txt"
    # on Linux, "C:/Users/.../secret.txt" on Windows), which a plain join would let replace dist.
    response = client.get("/" + quote(secret.as_posix(), safe=""))
    assert response.status_code == 200
    assert response.content == INDEX


def test_absolute_path_with_leading_double_slash_returns_index(site):
    client, _dist, secret = site
    response = client.get("/%2F" + quote(secret.as_posix().lstrip("/"), safe="/"))
    assert response.status_code == 200
    assert response.content == INDEX


@pytest.mark.parametrize("url", ["/%00", "/secret%00.txt", "/%2e%2e%00/secret.txt", "/demo/%00/../index.html"])
def test_nul_byte_returns_index_not_error(site, url):
    client, _dist, _secret = site
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == INDEX


def test_assets_mount_does_not_traverse(site):
    client, _dist, _secret = site
    response = client.get("/assets/%2e%2e/%2e%2e/secret.txt")
    assert response.content != SECRET


# --- Symbolic links --------------------------------------------------------------------------------

def test_symlinked_file_pointing_outside_is_refused(site):
    client, dist, secret = site
    _symlink(dist / "leak.txt", secret)
    response = client.get("/leak.txt")
    assert response.status_code == 200
    assert response.content == INDEX


def test_symlinked_directory_pointing_outside_is_refused(site):
    client, dist, secret = site
    _symlink(dist / "outside", secret.parent, directory=True)
    response = client.get("/outside/secret.txt")
    assert response.status_code == 200
    assert response.content == INDEX


def test_symlink_inside_dist_is_still_served(site):
    client, dist, _secret = site
    _symlink(dist / "pack.html", dist / "demo" / "claim-pack.html")
    assert client.get("/pack.html").content == CLAIM_PACK


def test_symlink_loop_returns_index(site):
    client, dist, _secret = site
    _symlink(dist / "loop", dist / "loop")
    response = client.get("/loop/x")
    assert response.status_code == 200
    assert response.content == INDEX


# --- The resolution helper, called directly with raw (unencoded) paths ------------------------------
# The test client's HTTP library removes literal "../" segments before sending, so raw traversal
# strings are checked against the helper the route uses.

@pytest.mark.parametrize(
    "raw",
    [
        "../secret.txt",
        "./../secret.txt",
        "demo/../../secret.txt",
        "assets/../../secret.txt",
        "..\\secret.txt",
        "demo\\..\\..\\secret.txt",
        "a\x00b",
        "../" * 20 + "secret.txt",
    ],
)
def test_helper_never_resolves_outside_dist(site, raw):
    _client, dist, _secret = site
    root = dist.resolve()
    assert frontend_file(root, raw) == root / "index.html"


def test_helper_refuses_absolute_path(site):
    _client, dist, secret = site
    root = dist.resolve()
    assert frontend_file(root, str(secret)) == root / "index.html"
    assert frontend_file(root, secret.as_posix()) == root / "index.html"


def test_no_crafted_path_ever_returns_a_file_outside_dist(site):
    """Sweep of every variant above: the response is always a file from inside dist."""
    client, dist, secret = site
    inside = {INDEX, ASSET, CLAIM_PACK, NOT_CONFIGURED}
    urls = TRAVERSAL_URLS + [
        "/" + quote(secret.as_posix(), safe=""),
        "/%2F" + quote(secret.as_posix().lstrip("/"), safe="/"),
        "/%00",
        "/demo/%2e%2e/%2e%2e/%2e%2e/%2e%2e/etc/passwd",
        "/%2e%2e/%2e%2e/%2e%2e/%2e%2e/windows/win.ini",
    ]
    for url in urls:
        response = client.get(url)
        assert response.content != SECRET, url
        if response.status_code == 200:
            assert response.content in inside, url


# --- Normal frontend routes keep working -----------------------------------------------------------

@pytest.mark.parametrize("url", ["/", "/patients/pat_ravi/chart", "/revenue", "/some/deep/client/route"])
def test_client_side_routes_return_index(site, url):
    client, _dist, _secret = site
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == INDEX


def test_static_asset_is_served(site):
    client, _dist, _secret = site
    response = client.get("/assets/app.js")
    assert response.status_code == 200
    assert response.content == ASSET


@pytest.mark.parametrize(
    ("url", "body"),
    [("/demo/claim-pack.html", CLAIM_PACK), ("/api-not-configured.json", NOT_CONFIGURED), ("/index.html", INDEX)],
)
def test_files_in_dist_root_and_subfolders_are_served(site, url, body):
    client, _dist, _secret = site
    response = client.get(url)
    assert response.status_code == 200
    assert response.content == body


def test_traversal_that_stays_inside_dist_is_allowed(site):
    client, _dist, _secret = site
    assert client.get("/demo/%2e%2e/api-not-configured.json").content == NOT_CONFIGURED


def test_api_routes_are_not_shadowed(site):
    client, _dist, _secret = site
    assert client.get("/api/health").json() == {"ok": True}


def test_real_app_health_unchanged(client):
    assert client.get("/api/health").json() == {"ok": True, "product": "MediBytes ARD"}
