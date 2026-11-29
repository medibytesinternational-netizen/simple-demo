from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import medibytes_transcription as client

BASE = "https://product-production-b091.up.railway.app"


def _mock(monkeypatch, handler):
    monkeypatch.setattr(client, "settings", SimpleNamespace(medibytes_base_url=BASE, medibytes_timeout_seconds=90))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(client.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))


def test_upload_sends_only_the_file_field_with_no_credentials(monkeypatch):
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(202, json={"job_id": "job-1", "status": "queued", "status_url": "/api/audio/jobs/job-1"})

    _mock(monkeypatch, handler)
    response = asyncio.run(client.upload_audio("consultation.wav", "audio/wav", b"audio-bytes"))

    request = captured[0]
    body = request.content.decode("latin-1")
    assert response["job_id"] == "job-1"
    assert request.method == "POST" and str(request.url) == f"{BASE}/api/audio/jobs"
    assert "authorization" not in request.headers
    assert body.count("Content-Disposition") == 1 and 'name="file"; filename="consultation.wav"' in body
    assert "audio-bytes" in body


def test_status_reads_the_documented_job_path(monkeypatch):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"job_id": "job-2", "status": "completed", "transcript": "recognized words"})

    _mock(monkeypatch, handler)
    status = asyncio.run(client.get_job("job-2"))
    assert status["transcript"] == "recognized words"
    assert calls == [("GET", "/api/audio/jobs/job-2")]


def test_status_for_a_different_job_is_refused(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(200, json={"job_id": "other", "status": "queued"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.get_job("job-3"))
    assert failure.value.status_code == 502


def test_an_upload_that_returns_no_job_id_is_refused(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(202, json={"status": "queued"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == 502


@pytest.mark.parametrize(
    "status,expected",
    [(415, "file type"), (413, "25 MB"), (429, "busy"), (503, "switched off"), (400, "could not read the upload")],
)
def test_documented_upload_errors_have_plain_messages(monkeypatch, status, expected):
    _mock(monkeypatch, lambda _r: httpx.Response(status, json={"detail": "unsupported format: .mp4"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == status and expected in str(failure.value)


def test_a_missing_upload_endpoint_points_at_the_base_url(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(404, json={"detail": "Not Found"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert "MEDIBYTES_BASE_URL" in str(failure.value) and "/api/audio/jobs" in str(failure.value)


def test_an_unknown_job_is_reported_as_a_missing_job(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(404, json={"detail": "job not found"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.get_job("gone"))
    assert failure.value.status_code == 404 and "no transcription job" in str(failure.value)


def test_network_timeout_has_a_retryable_timeout_status(monkeypatch):
    def timeout(_request):
        raise httpx.ReadTimeout("timed out")

    _mock(monkeypatch, timeout)
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.get_job("job-4"))
    assert failure.value.status_code == 504
    assert "check its status" in str(failure.value)


def test_connection_failure_names_the_host_and_the_cause(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    _mock(monkeypatch, refuse)
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.get_job("job-5"))
    assert failure.value.status_code == 502
    assert BASE in str(failure.value) and "ConnectError" in str(failure.value)


@pytest.mark.parametrize(
    "filename,content_type,expected",
    [
        ("visit.WAV", "audio/wav", "visit.WAV"),
        ("visit.mp4", "audio/mp4", None),  # not accepted by MediBytes even though the type is audio
        ("clip.aac", "audio/aac", None),
        ("visit.txt", "audio/wav", None),
        ("consultation", "audio/webm;codecs=opus", "consultation.webm"),
        ("consultation", "video/webm", "consultation.webm"),
        ("", "audio/mpeg", "recording.mp3"),
        ("consultation", "application/octet-stream", None),
    ],
)
def test_upload_filename_gets_an_extension_mediybytes_accepts(filename, content_type, expected):
    assert client.upload_filename(filename, content_type) == expected
