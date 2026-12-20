"""Server-side client for the authenticated MediBytes transcription API.

Upload one file to ``/api/v1/transcriptions``, then poll its job until it succeeds or fails.
"""

from __future__ import annotations

import httpx

from .. import config as app_config
from ..config import settings

AUDIO_EXTENSIONS = {"wav", "flac", "mp3", "m4a", "ogg", "webm"}
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_AUDIO_SECONDS = 120
# MediaRecorder and file pickers type audio unevenly; the service decides by file extension.
_EXTENSION_BY_TYPE = {
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
    "audio/flac": "flac", "audio/x-flac": "flac",
    "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/m4a": "m4a",
    "audio/ogg": "ogg", "application/ogg": "ogg",
    "audio/webm": "webm", "video/webm": "webm",
}
# Job states MediBytes reports; the app keeps its own four (queued, running, succeeded, failed).
RUNNING_STATES = {"running", "validating", "diagnosing", "routing", "transcribing"}
ERROR_MESSAGES = {
    "decode_failed": "The recording is damaged or is not audio. Record or export it again.",
    "duration_too_short": "The recording is shorter than 0.25 seconds.",
    "duration_exceeded": "The recording is longer than 2 minutes. Record it in parts under 2 minutes.",
    "model_unavailable": "MediBytes could not transcribe this recording. Try again.",
    "resource_unavailable": "MediBytes was too busy to finish this recording. Try again shortly.",
    "processing_timeout": "MediBytes took over 3 minutes and stopped. Try a shorter recording.",
    "worker_restarted": "MediBytes restarted while processing this recording. Upload it again.",
}


class MediBytesRequestError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class NotApproved(MediBytesRequestError):
    """Production without OUTSIDE_AI_APPROVED: nothing was sent."""

    def __init__(self):
        super().__init__(
            503,
            "Outside AI services are not approved for this deployment (OUTSIDE_AI_APPROVED is not set). The recording was not sent.",
        )


def upload_filename(filename: str | None, content_type: str | None) -> str | None:
    """A file name whose extension MediBytes accepts, or None when the file is not a supported audio type."""
    name = (filename or "").rsplit("/", 1)[-1]
    if "." in name:
        return name if name.rsplit(".", 1)[-1].lower() in AUDIO_EXTENSIONS else None
    extension = _EXTENSION_BY_TYPE.get((content_type or "").split(";")[0].strip().lower())
    return f"{name or 'recording'}.{extension}" if extension else None


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    return f" ({detail})" if isinstance(detail, str) else ""


async def _request(method: str, path: str, *, files=None, timeout_seconds: float | None = None) -> tuple[int, dict]:
    if not app_config.settings.outside_ai_allowed:  # read from the app settings, not the (patchable) names below
        raise NotApproved()
    api_key = settings.medibytes_api_key
    if not api_key:
        # A key problem is server configuration, not the user's login: never pass 401 to the browser.
        raise MediBytesRequestError(503, "MediBytes transcription is not configured. Set MEDIBYTES_API_KEY.")

    try:
        async with httpx.AsyncClient(
            base_url=settings.medibytes_base_url.rstrip("/"),
            timeout=timeout_seconds or settings.medibytes_timeout_seconds,
        ) as client:
            response = await client.request(
                method,
                path,
                files=files,
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except httpx.TimeoutException as exc:
        raise MediBytesRequestError(504, "MediBytes transcription request timed out; check its status before retrying.") from exc
    except httpx.RequestError as exc:
        raise MediBytesRequestError(
            502, f"Could not reach the MediBytes Transcription API at {settings.medibytes_base_url} ({type(exc).__name__})."
        ) from exc

    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if not response.is_success:
        status = response.status_code
        if status == 404 and method == "GET":
            message = "MediBytes has no transcription job with this id."
        elif status == 404:
            message = f"MediBytes has no {path} endpoint; check MEDIBYTES_BASE_URL."
        elif status == 401:
            status, message = 503, "MediBytes rejected the API key. Check MEDIBYTES_API_KEY."
        elif status == 413:
            message = "MediBytes rejected the recording: it is larger than 25 MB."
        elif status == 415:
            message = f"MediBytes rejected the recording's file type{_detail(response)}. Use wav, flac, mp3, m4a, ogg or webm."
        elif status == 429:
            message = "MediBytes transcription queue is full. Try again shortly."
        elif status == 503:
            message = "MediBytes transcription is switched off or temporarily unavailable."
        elif status == 400:
            message = f"MediBytes could not read the upload{_detail(response)}."
        else:
            message = f"MediBytes transcription request failed (HTTP {status})."
        raise MediBytesRequestError(status, message)
    return response.status_code, body


async def upload_audio(filename: str, content_type: str, audio: bytes) -> dict:
    status, body = await _request(
        "POST", "/api/v1/transcriptions", files={"file": (filename, audio, content_type)}
    )
    if status != 202 or not body.get("job_id"):
        raise MediBytesRequestError(502, "MediBytes returned an invalid upload acknowledgement.")
    return body


async def get_job(job_id: str) -> dict:
    _, body = await _request(
        "GET",
        f"/api/v1/transcriptions/{job_id}",
        timeout_seconds=min(30.0, settings.medibytes_timeout_seconds),
    )
    if body.get("status") not in {"queued", "running", "succeeded", "failed"}:
        raise MediBytesRequestError(502, "MediBytes returned an invalid transcription status.")
    return body
