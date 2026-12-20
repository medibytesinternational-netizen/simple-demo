"""A size limit on request bodies, checked before any route reads them (AUD-14).

Without it a signed-in user could send a body of any size and the server would take all of it before a route
could say no. Two limits: one for file uploads (the largest is the 25 MB audio file, plus form overhead) and one
for everything else (notes, orders and forms are small text). The routes keep their own, tighter file checks.
"""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

MB = 1024 * 1024
UPLOAD_BODY_BYTES = 26 * MB
OTHER_BODY_BYTES = 4 * MB


class BodyLimitMiddleware:
    def __init__(self, app, upload_bytes: int = UPLOAD_BODY_BYTES, other_bytes: int = OTHER_BODY_BYTES):
        self.app = app
        self.upload_bytes = upload_bytes
        self.other_bytes = other_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        upload = headers.get("content-type", "").lower().startswith("multipart/")
        limit = self.upload_bytes if upload else self.other_bytes
        message = f"The request is too large (limit {limit // MB} MB)"
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            return await JSONResponse({"detail": message}, status_code=413)(scope, receive, send)

        seen = 0
        refused = False

        async def counted_receive():
            # A body sent in pieces has no length up front, so count it as it arrives and stop at the limit.
            nonlocal seen, refused
            if refused:
                return {"type": "http.disconnect"}
            event = await receive()
            if event["type"] == "http.request":
                seen += len(event.get("body", b""))
                if seen > limit:
                    refused = True
                    await JSONResponse({"detail": message}, status_code=413)(scope, receive, send)
                    return {"type": "http.disconnect"}
            return event

        async def guarded_send(event):
            if not refused:  # the 413 has gone out already; whatever the route says next is dropped
                await send(event)

        await self.app(scope, counted_receive, guarded_send)
