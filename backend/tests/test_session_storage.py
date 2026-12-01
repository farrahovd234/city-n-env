"""Exercise the browser's session and result recovery after a failed SQLite write."""

import asyncio
from contextlib import AsyncExitStack, contextmanager
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from web_backend.app import create_app


@contextmanager
def fail_writes_when(predicate):
    connect = sqlite3.connect

    class FaultyConnection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            if sql.startswith("INSERT OR REPLACE INTO sessions") and predicate(json.loads(parameters[-1])):
                raise sqlite3.OperationalError("private disk diagnostic")
            return super().execute(sql, parameters)

    def connect_with_fault(*args, **kwargs):
        return connect(*args, factory=FaultyConnection, **kwargs)

    with patch("web_backend.sessions.sqlite3.connect", side_effect=connect_with_fault):
        yield


class SessionStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runs = self.enterContext(tempfile.TemporaryDirectory())
        self.app_context = await self.enterAsyncContext(AsyncExitStack())
        self.cookies = None
        await self.open_app()
        draft = (await self.post("/api/v1/games")).raise_for_status().json()
        self.path = f"/api/v1/games/{draft['game_id']}"
        roles = [{**role, "control_mode": "human"} for role in draft["settings"]["roles"]]
        for role in roles:
            role.pop("spent_on_conditions_rub")
        (await self.api.put(f"{self.path}/settings", json={"roles": roles})).raise_for_status()

    async def open_app(self):
        def no_model(*_):
            self.fail("Human roles must not request a model")

        self.app = create_app(runs_dir=self.runs, images=False, embedding_base_url="", model_factory=no_model)
        self.transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        self.api = await self.app_context.enter_async_context(httpx.AsyncClient(
            transport=self.transport, base_url="http://city.test", cookies=self.cookies,
        ))
        await self.app_context.enter_async_context(self.app.router.lifespan_context(self.app))

    async def post(self, path, body=None):
        return await self.api.post(path, json=body, headers={"Idempotency-Key": uuid4().hex})

    async def snapshot(self):
        return (await self.api.get(self.path)).raise_for_status().json()

    async def wait_for(self, condition):
        for _ in range(100):
            state = await self.snapshot()
            if condition(state):
                return state
            await asyncio.sleep(0.01)
        self.fail(f"Last status: {state['status']}, phase: {state['phase']}, error: {state['error']}")

    async def play_to_vote_close(self):
        (await self.post(f"{self.path}/start")).raise_for_status()
        previous = None
        for index in range(20):
            state = await self.wait_for(lambda view: view["pending_input"] and view["pending_input"]["input_id"] != previous)
            previous = state["pending_input"]["input_id"]
            if index < 15:
                body = {"type": "speech", "content": f"Выступление {index + 1}"}
            else:
                body = {"type": "vote", "vote": "against" if index == 16 else "for"}
            (await self.post(f"{self.path}/inputs/{previous}", body)).raise_for_status()

    async def test_polling_stops_at_failure_when_background_progress_cannot_be_saved(self):
        def no_progress(record):
            return record["events"][-1]["type"] != "phase.changed"

        with fail_writes_when(no_progress), self.assertLogs("web_backend.sessions", level="ERROR"):
            started = (await self.post(f"{self.path}/start")).raise_for_status().json()
            failed = await self.wait_for(lambda state: state["status"] == "failed")
            self.assertEqual(failed["error"]["code"], "GAME_FAILED")
            self.assertNotIn("private disk diagnostic", failed["error"]["message"])
            self.assertEqual(failed["available_actions"], [])
            events = (await self.api.get(f"{self.path}/events", params={"after": started["last_event_id"]}))
            self.assertEqual([event["type"] for event in events.raise_for_status().json()["events"]], ["game.failed"])
            async with httpx.AsyncClient(transport=self.transport, base_url="http://city.test") as stranger:
                self.assertEqual((await stranger.get(self.path)).status_code, 404)

        self.assertEqual(await self.snapshot(), failed)
        self.cookies = self.api.cookies
        await self.app_context.aclose()
        await self.open_app()
        self.assertEqual(await self.snapshot(), failed)

    async def test_cancel_can_be_retried_after_a_failed_write(self):
        (await self.post(f"{self.path}/start")).raise_for_status()
        before = await self.wait_for(lambda state: state["pending_input"])
        headers = {"Idempotency-Key": uuid4().hex}
        with fail_writes_when(lambda record: record["snapshot"]["status"] == "cancelled"):
            failed = await self.api.post(f"{self.path}/cancel", headers=headers)
        self.assertGreaterEqual(failed.status_code, 500)
        self.assertEqual(await self.snapshot(), before)

        retried = await self.api.post(f"{self.path}/cancel", headers=headers)
        cancelled = retried.raise_for_status().json()
        self.assertEqual(cancelled["status"], "cancelled")
        self.cookies = self.api.cookies
        await self.app_context.aclose()
        await self.open_app()
        self.assertEqual(await self.snapshot(), cancelled)

    async def lose_storage_after_votes_are_saved(self):
        offline = False

        def lose_storage_when_saving_result(record):
            nonlocal offline
            if record["snapshot"]["status"] == "completed":
                offline = True
            return offline

        with fail_writes_when(lose_storage_when_saving_result), self.assertLogs("web_backend.sessions", level="ERROR"):
            await self.play_to_vote_close()
            failed = await self.wait_for(lambda state: state["status"] == "failed")
            self.assertEqual(failed["error"]["code"], "RESULT_FAILED")
            self.assertEqual(failed["vote_summary"]["for"], 4)
            self.assertIsNone(failed["result"])
            self.assertEqual(failed["available_actions"], ["retry_result"])
            too_early = await self.post(f"{self.path}/retry-result")
            self.assertEqual(too_early.status_code, 503, too_early.text)
            self.assertEqual(too_early.json()["code"], "STORAGE_UNAVAILABLE")
            self.assertEqual(await self.snapshot(), failed)
        return failed

    async def test_saved_votes_support_result_retry_on_storage_recovery(self):
        failed = await self.lose_storage_after_votes_are_saved()
        self.assertEqual(await self.snapshot(), failed)
        await self.assert_result_retries(failed)

    async def test_saved_votes_support_result_retry_after_server_restart(self):
        failed = await self.lose_storage_after_votes_are_saved()
        self.cookies = self.api.cookies
        await self.app_context.aclose()
        await self.open_app()
        recovered = await self.snapshot()
        self.assertEqual(recovered["error"]["code"], "RESULT_FAILED")
        self.assertEqual(recovered["vote_summary"], failed["vote_summary"])
        await self.assert_result_retries(failed)

    async def assert_result_retries(self, failed):
        (await self.post(f"{self.path}/retry-result")).raise_for_status()
        completed = await self.wait_for(lambda state: state["status"] == "completed")
        self.assertEqual(completed["result"]["basis"], "no_agreement")
        self.assertEqual(completed["vote_summary"], failed["vote_summary"])
        self.assertEqual(completed["messages"], failed["messages"])
        events = (await self.api.get(f"{self.path}/events", params={"after": failed["last_event_id"]}))
        self.assertEqual([event["type"] for event in events.raise_for_status().json()["events"]],
                         ["phase.changed", "game.completed"])

    async def test_result_retry_requires_a_saved_vote_summary(self):
        def lose_vote_summary(record):
            return record["snapshot"]["phase"] == "calculating_result"

        with fail_writes_when(lose_vote_summary), self.assertLogs("web_backend.sessions", level="ERROR"):
            await self.play_to_vote_close()
            failed = await self.wait_for(lambda state: state["status"] == "failed")
        self.assertEqual(failed["error"]["code"], "GAME_FAILED")
        self.assertIsNone(failed["vote_summary"])
        self.assertEqual(failed["available_actions"], [])
        self.assertEqual((await self.post(f"{self.path}/retry-result")).status_code, 409)
