"""Exercise the browser's session and result recovery after a failed SQLite write."""

import asyncio
from contextlib import AsyncExitStack, contextmanager
from functools import partial
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply
from web_backend.app import create_app
from web_backend.sessions import COMMAND_LIMIT, SessionStore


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


def rejected_vote_reply(request):
    body = json.loads(request.content)
    role = body["model"]
    return player_turn_reply(
        role,
        speech=f"Позиция стороны {role}.",
        voting=is_voting_request(body),
        vote="against" if role in {"industrial_holding", "regional_government", "city_residents"} else "for",
    )


class SessionStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runs = self.enterContext(tempfile.TemporaryDirectory())
        self.app_context = await self.enterAsyncContext(AsyncExitStack())
        self.provider = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(rejected_vote_reply)))
        self.cookies = None
        await self.open_app()
        draft = (await self.post("/api/v1/games")).raise_for_status().json()
        self.path = f"/api/v1/games/{draft['game_id']}"
        (await self.api.put(f"{self.path}/settings", json={"mode": "automatic"})).raise_for_status()

    async def open_app(self):
        self.app = create_app(
            runs_dir=self.runs,
            images=False,
            embedding_base_url="",
            model_factory=partial(fixture_model, self.provider),
        )
        self.transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        self.api = await self.app_context.enter_async_context(httpx.AsyncClient(
            transport=self.transport, base_url="http://city.test", cookies=self.cookies,
        ))
        await self.app_context.enter_async_context(self.app.router.lifespan_context(self.app))

    async def post(self, path, body=None, key=None):
        return await self.api.post(path, json=body, headers={"Idempotency-Key": key or uuid4().hex})

    async def snapshot(self):
        return (await self.api.get(self.path)).raise_for_status().json()

    async def wait_for(self, condition):
        for _ in range(300):
            state = await self.snapshot()
            if condition(state):
                return state
            await PAUSE(0.01)
        self.fail(f"Last status: {state['status']}, phase: {state['phase']}, error: {state['error']}")

    async def play_to_vote_close(self):
        with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            (await self.post(f"{self.path}/start")).raise_for_status()
            await self.wait_for(lambda state: state["status"] in {"failed", "completed"})

    async def test_polling_stops_at_failure_when_background_progress_cannot_be_saved(self):
        def no_progress(record):
            return record["events"][-1]["type"] != "phase.changed"

        with fail_writes_when(no_progress), self.assertLogs("web_backend.sessions", level="ERROR"), \
             patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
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
            self.assertEqual(failed["vote_summary"]["for"], 2)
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
        retry_key = uuid4().hex
        first = (await self.post(f"{self.path}/retry-result", key=retry_key)).raise_for_status().json()
        completed = await self.wait_for(lambda state: state["status"] == "completed")
        # Replaying retry-result with the same key returns consistent snapshot without error or re-run.
        replayed = (await self.post(f"{self.path}/retry-result", key=retry_key)).raise_for_status().json()
        self.assertEqual(replayed["game_id"], first["game_id"])
        self.assertEqual(replayed["status"], "completed")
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

    async def test_idempotent_commands_store_compact_bounded_cache_without_snapshot_copies(self):
        started_turn, release_turn = asyncio.Event(), asyncio.Event()

        async def gated_reply(request):
            started_turn.set()
            await release_turn.wait()
            return rejected_vote_reply(request)

        gated_provider = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(gated_reply)))
        self.provider = gated_provider
        self.cookies = self.api.cookies
        await self.app_context.aclose()
        await self.open_app()
        game_id = self.path.rsplit("/", 1)[-1]

        with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            start_key = uuid4().hex
            started = (await self.post(f"{self.path}/start", key=start_key)).raise_for_status().json()
            await started_turn.wait()

            # Replay start -> consistent running snapshot; reuse start key on pause -> 409 conflict.
            replayed_start = (await self.post(f"{self.path}/start", key=start_key)).raise_for_status().json()
            self.assertEqual(replayed_start["game_id"], started["game_id"])
            self.assertEqual(replayed_start["status"], "running")
            conflict = await self.post(f"{self.path}/pause", key=start_key)
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.assertEqual(conflict.json()["code"], "IDEMPOTENCY_CONFLICT")

            # Replay pause and continue idempotently.
            pause_key = uuid4().hex
            paused = (await self.post(f"{self.path}/pause", key=pause_key)).raise_for_status().json()
            replayed_pause = (await self.post(f"{self.path}/pause", key=pause_key)).raise_for_status().json()
            self.assertEqual(paused["pause_state"], "requested")
            self.assertEqual(replayed_pause["pause_state"], "requested")
            self.assertEqual(replayed_pause["last_event_id"], paused["last_event_id"])

            continue_key = uuid4().hex
            resumed = (await self.post(f"{self.path}/continue", key=continue_key)).raise_for_status().json()
            replayed_continue = (await self.post(f"{self.path}/continue", key=continue_key)).raise_for_status().json()
            self.assertEqual(resumed["pause_state"], "none")
            self.assertEqual(replayed_continue["pause_state"], "none")
            self.assertEqual(replayed_continue["last_event_id"], resumed["last_event_id"])

            # Replay cancel idempotently.
            cancel_key = uuid4().hex
            cancelled = (await self.post(f"{self.path}/cancel", key=cancel_key)).raise_for_status().json()
            replayed_cancel = (await self.post(f"{self.path}/cancel", key=cancel_key)).raise_for_status().json()
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertEqual(replayed_cancel, cancelled)
            release_turn.set()

        stored = SessionStore(Path(self.runs)).get(game_id)
        self.assertEqual(len(stored["commands"]), 4)
        for entry in stored["commands"].values():
            self.assertNotIn("response", entry)
        serialized = json.dumps(stored["commands"], ensure_ascii=False)
        self.assertNotIn("questionnaires", serialized)
        self.assertNotIn("scenario", serialized)
        self.assertLess(len(serialized), 1024)

        # Bounded command history under > COMMAND_LIMIT distinct keys.
        for _ in range(COMMAND_LIMIT + 10):
            (await self.post(f"{self.path}/cancel")).raise_for_status()
        bounded = SessionStore(Path(self.runs)).get(game_id)
        self.assertEqual(len(bounded["commands"]), COMMAND_LIMIT)
        for entry in bounded["commands"].values():
            self.assertNotIn("response", entry)
