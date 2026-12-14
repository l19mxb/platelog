"""Bound request admission and upload time without cancelling database writes."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request

BODY_TIMEOUT_SECONDS = 30.0
CAMERA_MAX_REQUESTS = 8
CAMERA_AUTH_WAIT_SECONDS = 2.0


async def read_limited_body(request: Request, limit: int, *, timeout: float = BODY_TIMEOUT_SECONDS) -> bytes:
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise HTTPException(400, "Invalid Content-Length")
        if len(length) > 10 or int(length) > limit:
            raise HTTPException(413, "Request exceeds the size limit")
    body = bytearray()
    try:
        async with asyncio.timeout(timeout):
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise HTTPException(413, "Request exceeds the size limit")
                body.extend(chunk)
    except TimeoutError as error:
        raise HTTPException(408, "Request body was not received within the upload time limit") from error
    return bytes(body)


class RequestAdmission:
    """Event-loop-local capacity; reject excess work instead of queueing bodies."""

    def __init__(self, limit: int = CAMERA_MAX_REQUESTS):
        if limit < 1:
            raise ValueError("Request capacity must be positive")
        self.limit = limit
        self.active = 0

    @asynccontextmanager
    async def slot(self):
        # No await between the comparison and increment: one event-loop turn.
        if self.active >= self.limit:
            raise HTTPException(503, "Camera receiver is busy; retry later", headers={"Retry-After": "1"})
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1
