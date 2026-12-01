"""Server-side client for the MediBytes transcription API (POST/GET /api/v1/transcriptions).

Upload one recording, poll the job it assigns, read the raw transcript. Every call except
/api/health carries ``Authorization: Bearer <MEDIBYTES_API_KEY>``. The key is read from the
backend environment only; it is never sent to the browser, logged or put in an error message.
"""

from __future__ import annotations

import httpx

from ..config import settings

UPLOAD_PATH = "/api/v1/transcriptions"
AUDIO_EXTENSIONS = {"wav", "mp3", "m4a", "mp4", "aac", "flac", "ogg", "webm"}
MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_AUDIO_SECONDS = 30 * 60
# MediaRecorder and file pickers type audio unevenly; the service decides by file extension.
_EXTENSION_BY_TYPE = {
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
    "audio/flac": "flac", "audio/x-flac": "flac",
    "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/m4a": "m4a", "video/mp4": "mp4",
    "audio/aac": "aac", "audio/x-aac": "aac", "audio/aacp": "aac",
    "audio/ogg": "ogg", "application/ogg": "ogg",
    "audio/webm": "webm", "video/webm": "webm",
}
# Job states MediBytes reports: queued, running, succeeded, failed (the app uses the same four).
WAITING_STATES = {"queued"}
RUNNING_STATES = {"running"}
MISSING_KEY_MESSAGE = (
    "The MediBytes API key is not configured. Set MEDIBYTES_API_KEY in backend/.env "
    "(ask your team lead for the key) and restart the backend."
)


class MediBytesRequestError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def upload_filename(filename: str | None, content_type: str | None) -> str | None:
    """A file name whose extension MediBytes accepts, or None when the file is not a supported audio type."""
    name = (filename or "").rsplit("/", 1)[-1]
    if "." in name:
        return name if name.rsplit(".", 1)[-1].lower() in AUDIO_EXTENSIONS else None
    extension = _EXTENSION_BY_TYPE.get((content_type or "").split(";")[0].strip().lower())
    return f"{name or 'recording'}.{extension}" if extension else None


def failure_message(error: str | None) -> str:
    """Plain words for a failed job's ``error`` (e.g. "AudioRejected: 422 NO_SPEECH: MedASR recognised no words")."""
    text = (error or "").strip()
    if "NO_SPEECH" in text:
        return "No speech was found in the recording."
    if text:
        return f"MediBytes could not transcribe this recording: {text}"
    return "MediBytes could not transcribe this recording."


def _headers() -> dict[str, str]:
    key = (settings.medibytes_api_key or "").strip()
    if not key:
        raise MediBytesRequestError(503, MISSING_KEY_MESSAGE)
    return {"Authorization": f"Bearer {key}"}


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    return f" ({detail})" if isinstance(detail, str) and detail else ""


async def _request(method: str, path: str, *, files=None, timeout_seconds: float | None = None) -> tuple[int, dict]:
    headers = _headers()
    try:
        async with httpx.AsyncClient(
            base_url=settings.medibytes_base_url.rstrip("/"),
            timeout=timeout_seconds or settings.medibytes_timeout_seconds,
        ) as client:
            response = await client.request(method, path, files=files, headers=headers)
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
        public_status = status
        if status == 401:
            # Our key was refused: a server-side configuration problem, not the user's session.
            message = "MediBytes rejected the API key (missing or wrong). Check MEDIBYTES_API_KEY in backend/.env."
            public_status = 502
        elif status == 404 and method == "GET":
            message = "MediBytes has no transcription job with this id."
        elif status == 404:
            message = f"MediBytes has no {path} endpoint; check MEDIBYTES_BASE_URL."
        elif status == 413:
            message = "MediBytes rejected the recording: it is larger than 64 MB."
        elif status == 415:
            message = (
                f"MediBytes rejected the recording's file type{_detail(response)}. "
                "Use wav, mp3, m4a, mp4, aac, flac, ogg or webm."
            )
        elif status == 422:
            message = f"MediBytes did not receive the audio file{_detail(response)}."
        elif status == 429:
            retry_after = response.headers.get("Retry-After") or "60"
            message = f"MediBytes' transcription queue is full. Try again in {retry_after} seconds."
        elif status == 503:
            message = "MediBytes transcription is not configured on its server or is temporarily unavailable."
        elif status == 400:
            message = f"MediBytes could not read the upload{_detail(response)}."
        else:
            message = f"MediBytes transcription request failed (HTTP {status})."
        raise MediBytesRequestError(public_status, message)
    return response.status_code, body


async def upload_audio(filename: str, content_type: str, audio: bytes) -> dict:
    """POST /api/v1/transcriptions with one multipart field, ``file``; MediBytes answers 202 with a job_id."""
    status, body = await _request("POST", UPLOAD_PATH, files={"file": (filename, audio, content_type)})
    if status != 202 or not body.get("job_id"):
        raise MediBytesRequestError(502, "MediBytes returned an invalid upload acknowledgement.")
    return body


async def get_job(job_id: str) -> dict:
    """GET /api/v1/transcriptions/{job_id}: status, queue position and, once succeeded, the transcript."""
    _, body = await _request(
        "GET", f"{UPLOAD_PATH}/{job_id}", timeout_seconds=min(30.0, settings.medibytes_timeout_seconds)
    )
    if body.get("job_id") != job_id:
        raise MediBytesRequestError(502, "MediBytes returned status for a different job.")
    return body
