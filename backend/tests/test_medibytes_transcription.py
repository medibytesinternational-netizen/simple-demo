"""The MediBytes HTTP client against the documented /api/v1/transcriptions contract (Bearer key)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import medibytes_transcription as client

BASE = "https://product-production-b091.up.railway.app"
KEY = "secret-test-key-123"


def _mock(monkeypatch, handler, *, api_key=KEY):
    monkeypatch.setattr(
        client,
        "settings",
        SimpleNamespace(medibytes_base_url=BASE, medibytes_timeout_seconds=90, medibytes_api_key=api_key),
    )
    real_client = httpx.AsyncClient
    monkeypatch.setattr(client.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))


def test_upload_posts_one_file_field_with_the_bearer_key(monkeypatch):
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(
            202,
            json={"job_id": "job-aee85ddc70a33a87", "status": "queued", "jobs_ahead": 0,
                  "status_url": "/api/v1/transcriptions/job-aee85ddc70a33a87"},
        )

    _mock(monkeypatch, handler)
    response = asyncio.run(client.upload_audio("visit.m4a", "audio/mp4", b"audio-bytes"))

    request = captured[0]
    body = request.content.decode("latin-1")
    assert response["job_id"] == "job-aee85ddc70a33a87"
    assert request.method == "POST" and str(request.url) == f"{BASE}/api/v1/transcriptions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert body.count("Content-Disposition") == 1 and 'name="file"; filename="visit.m4a"' in body
    assert "audio-bytes" in body


def test_status_polls_the_documented_job_path_with_the_bearer_key(monkeypatch):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.headers.get("authorization")))
        return httpx.Response(200, json={"job_id": "job-2", "status": "succeeded", "jobs_ahead": None,
                                         "error": None, "transcript": "recognized words"})

    _mock(monkeypatch, handler)
    status = asyncio.run(client.get_job("job-2"))
    assert status["status"] == "succeeded" and status["transcript"] == "recognized words"
    assert calls == [("GET", "/api/v1/transcriptions/job-2", f"Bearer {KEY}")]


@pytest.mark.parametrize("api_key", ["", "   "])
def test_a_missing_api_key_stops_before_any_request(monkeypatch, api_key):
    calls = []
    _mock(monkeypatch, lambda request: calls.append(request) or httpx.Response(202, json={"job_id": "x"}), api_key=api_key)
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == 503
    assert "MEDIBYTES_API_KEY" in str(failure.value) and "team lead" in str(failure.value)
    assert calls == []


def test_a_rejected_api_key_is_a_gateway_error_that_never_shows_the_key(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(401, json={"detail": "Missing or invalid API key"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == 502
    assert "MEDIBYTES_API_KEY" in str(failure.value)
    assert KEY not in str(failure.value)


def test_status_for_a_different_job_is_refused(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(200, json={"job_id": "other", "status": "queued"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.get_job("job-3"))
    assert failure.value.status_code == 502


@pytest.mark.parametrize("status", [200, 201])
def test_an_upload_must_be_accepted_with_202(monkeypatch, status):
    _mock(monkeypatch, lambda _r: httpx.Response(status, json={"job_id": "job-1"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == 502


def test_an_upload_that_returns_no_job_id_is_refused(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(202, json={"status": "queued"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == 502


@pytest.mark.parametrize(
    "status,expected",
    [
        (400, "could not read the upload"),
        (413, "64 MB"),
        (415, "file type"),
        (422, "did not receive the audio file"),
        (429, "queue is full"),
        (503, "not configured"),
    ],
)
def test_documented_upload_errors_have_plain_messages(monkeypatch, status, expected):
    _mock(monkeypatch, lambda _r: httpx.Response(status, json={"detail": "simulated detail"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert failure.value.status_code == status and expected in str(failure.value)


def test_queue_full_reports_the_retry_after_delay(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(429, headers={"Retry-After": "60"}, json={"detail": "Queue full"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert "60 seconds" in str(failure.value)


def test_a_missing_upload_endpoint_points_at_the_base_url(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(404, json={"detail": "Not Found"}))
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.upload_audio("a.wav", "audio/wav", b"x"))
    assert "MEDIBYTES_BASE_URL" in str(failure.value) and "/api/v1/transcriptions" in str(failure.value)


def test_an_unknown_job_is_reported_as_a_missing_job(monkeypatch):
    _mock(monkeypatch, lambda _r: httpx.Response(404, json={"detail": "Unknown job_id"}))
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


def test_connection_failure_names_the_host_and_the_cause_but_not_the_key(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    _mock(monkeypatch, refuse)
    with pytest.raises(client.MediBytesRequestError) as failure:
        asyncio.run(client.get_job("job-5"))
    assert failure.value.status_code == 502
    assert BASE in str(failure.value) and "ConnectError" in str(failure.value)
    assert KEY not in str(failure.value)


@pytest.mark.parametrize(
    "error,expected",
    [
        ("AudioRejected: 422 NO_SPEECH: MedASR recognised no words", "No speech was found in the recording."),
        ("Decoder crashed", "MediBytes could not transcribe this recording: Decoder crashed"),
        (None, "MediBytes could not transcribe this recording."),
    ],
)
def test_failed_job_errors_read_as_plain_words(error, expected):
    assert client.failure_message(error) == expected


@pytest.mark.parametrize(
    "filename,content_type,expected",
    [
        ("visit.WAV", "audio/wav", "visit.WAV"),
        ("visit.mp4", "audio/mp4", "visit.mp4"),
        ("clip.aac", "audio/aac", "clip.aac"),
        ("visit.txt", "audio/wav", None),
        ("consultation", "audio/webm;codecs=opus", "consultation.webm"),
        ("consultation", "video/webm", "consultation.webm"),
        ("consultation", "audio/aac", "consultation.aac"),
        ("", "audio/mpeg", "recording.mp3"),
        ("consultation", "application/octet-stream", None),
    ],
)
def test_upload_filename_gets_an_extension_mediybytes_accepts(filename, content_type, expected):
    assert client.upload_filename(filename, content_type) == expected
