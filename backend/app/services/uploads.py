"""Which uploaded files the app accepts, judged by file name and by the bytes themselves.

The browser's declared type is not trusted. Documents (reports, prescriptions, scans) may be PDF,
JPEG, PNG or WEBP; recordings may be wav, flac, mp3, m4a, ogg or webm. SVG, HTML and anything
else is refused, because a file served back to the browser as a page could run script.
"""

from __future__ import annotations

from fastapi import HTTPException

DOCUMENT_EXTENSIONS = {"pdf", "jpg", "jpeg", "png", "webp"}
DOCUMENT_TYPES = {"application/pdf", "image/jpeg", "image/png", "image/webp"}
DOCUMENT_REFUSED = "Upload a PDF, JPEG, PNG or WEBP file."
AUDIO_REFUSED = "That file is not audio. Upload wav, flac, mp3, m4a, ogg or webm."


def _extension(filename: str | None) -> str:
    name = (filename or "").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def sniff_document(data: bytes) -> str | None:
    """The document type the content really is, or None."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_audio_content(data: bytes) -> bool:
    """True when the bytes start like one of the accepted recording formats."""
    return (
        (data[:4] == b"RIFF" and data[8:12] == b"WAVE")  # wav
        or data.startswith(b"fLaC")  # flac
        or data.startswith(b"ID3")  # mp3 (or flac) with an ID3 tag
        or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)  # mp3 frame sync
        or data[4:8] == b"ftyp"  # m4a / mp4 audio
        or data.startswith(b"OggS")  # ogg
        or data.startswith(b"\x1a\x45\xdf\xa3")  # webm (Matroska)
    )


def document_type(filename: str | None, data: bytes) -> str:
    """The content type to store for an uploaded document, or 415.

    A file name with an extension must use an allowed one, and the content must be PDF, JPEG,
    PNG or WEBP. The type stored (and later served) is the one read from the content.
    """
    extension = _extension(filename)
    if extension and extension not in DOCUMENT_EXTENSIONS:
        raise HTTPException(415, DOCUMENT_REFUSED)
    detected = sniff_document(data)
    if detected is None:
        raise HTTPException(415, DOCUMENT_REFUSED)
    return detected


def require_audio_content(data: bytes) -> None:
    """415 unless the bytes are a recording; the file name is checked separately (_looks_like_audio)."""
    if not is_audio_content(data):
        raise HTTPException(415, AUDIO_REFUSED)
