import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, HTTPException

from platelog.http_limits import RequestAdmission, read_limited_body
from platelog.receiver import add_camera_intake
from platelog.simulator import payload
from platelog.store import Store


class Body:
    def __init__(self, chunks=(), *, headers=None, gate=None, entered=None):
        self.chunks = chunks
        self.headers = headers or {"content-type": "application/json"}
        self.gate = gate
        self.entered = entered

    async def stream(self):
        if self.entered is not None:
            self.entered()
        if self.gate is not None:
            await self.gate.wait()
        for chunk in self.chunks:
            yield chunk


class RequestBoundsTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_upload_expires_and_does_not_consume_later_capacity(self):
        admission = RequestAdmission(1)
        with self.assertRaises(HTTPException) as caught:
            async with admission.slot():
                await read_limited_body(Body(gate=asyncio.Event()), 100, timeout=0.05)
        self.assertEqual(caught.exception.status_code, 408)
        async with admission.slot():
            self.assertEqual(await read_limited_body(Body([b"ok"]), 100), b"ok")
        self.assertEqual(admission.active, 0)

    async def test_chunked_upload_cannot_exceed_size_without_content_length(self):
        with self.assertRaises(HTTPException) as caught:
            await read_limited_body(Body([b"123", b"456"]), 5)
        self.assertEqual(caught.exception.status_code, 413)

    async def test_invalid_or_oversized_declared_length_rejected_before_read(self):
        for length, status in (("-1", 400), ("+5", 400), ("5.0", 400), ("９", 400), ("99999999999", 413)):
            touched = []
            with self.subTest(length=length), self.assertRaises(HTTPException) as caught:
                await read_limited_body(Body(headers={"content-length": length}, entered=lambda: touched.append(1)), 5)
            self.assertEqual(caught.exception.status_code, status)
            self.assertEqual(touched, [])

    async def test_disconnect_cancellation_releases_admission(self):
        admission = RequestAdmission(1)
        entered = asyncio.Event()

        async def hold():
            async with admission.slot():
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(hold())
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(admission.active, 0)

    async def test_eight_incomplete_camera_uploads_reject_ninth_and_release_after_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            app = FastAPI()
            add_camera_intake(app, store, lambda camera, header: True)
            endpoint = next(route.endpoint for route in app.routes if route.path == "/api/axis/{camera}/events")
            gate, all_entered = asyncio.Event(), asyncio.Event()
            entries = 0

            def entered():
                nonlocal entries
                entries += 1
                if entries == 8:
                    all_entered.set()

            body = json.dumps(payload(1_800_000_000_000, 1, "BOUND01", "new")).encode()
            tasks = [asyncio.create_task(endpoint("entry", Body([body], gate=gate, entered=entered))) for _ in range(8)]
            try:
                await asyncio.wait_for(all_entered.wait(), 3)
                with self.assertRaises(HTTPException) as caught:
                    await endpoint("entry", Body([body]))
                self.assertEqual(caught.exception.status_code, 503)
                self.assertEqual(caught.exception.headers["Retry-After"], "1")
                self.assertEqual(store.passages("", "", 10), [])
            finally:
                gate.set()
                results = await asyncio.gather(*tasks, return_exceptions=True)
            self.assertTrue(all(isinstance(result, dict) for result in results), results)
            self.assertEqual(sum(not result["duplicate"] for result in results), 1)
            result = await endpoint("entry", Body([body]))
            self.assertTrue(result["duplicate"])


if __name__ == "__main__":
    unittest.main()
