"""End-to-end coverage of the browser contract in the canonical questionnaire mode."""

import asyncio
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES
from web_backend.sessions import COOKIE, SessionStore, now


class InteractiveAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runs = Path(directory.name)
        self.ai = None
        self.app = create_app(runs_dir=self.runs, images=False, embedding_base_url="", model_factory=self.model_factory)
        self.transport = httpx.ASGITransport(app=self.app)
        self.api = await self.enterAsyncContext(httpx.AsyncClient(transport=self.transport, base_url="http://city.test"))
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    def model_factory(self, *args):
        if self.ai is None:
            self.fail("Unexpected model initialization before provider fixture is attached")
        return self.ai(*args)

    async def post(self, path, body=None, key=None, client=None, headers=None):
        req_headers = {"Idempotency-Key": key or uuid4().hex, **(headers or {})}
        return await (client or self.api).post(f"/api/v1/games{path}", json=body, headers=req_headers)

    async def snapshot(self):
        response = await self.api.get(f"/api/v1/games{self.path}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def wait_for(self, condition):
        async with asyncio.timeout(10):
            while True:
                state = await self.snapshot()
                if condition(state):
                    return state
                self.assertNotIn(state["status"], ("failed", "cancelled"), state.get("error"))
                await PAUSE(0.01)

    @staticmethod
    def manual_answers():
        answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=170, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        return answers

    @staticmethod
    def make_reply(*, accepted, pause_gate=None, started_event=None, second_turn_event=None):
        turn = 0

        async def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            if started_event is not None and turn == 1:
                started_event.set()
            if pause_gate is not None and turn == 1:
                await pause_gate.wait()
            if second_turn_event is not None and turn == 2:
                second_turn_event.set()
            condition = {"city_administration": "water_supply", "environmental_ngo": "open_sensors"}.get(role)
            conditions = [{"lever_id": condition, "value_json": "true"}] if condition else []
            vote = ("against"
                    if not accepted and role in {"industrial_holding", "regional_government", "city_residents"}
                    else "for")
            return player_turn_reply(role, speech=f"Выступление {turn} стороны {role}.",
                                     voting=voting, vote=vote, conditions=conditions)

        return reply

    async def test_rejection_calculates_city_result_and_supports_retry(self):
        await self.play(accepted=False, result_failure=True)

    async def test_unanimous_vote_applies_protocol(self):
        await self.play(accepted=True, result_failure=False)

    async def test_two_tabs_creating_first_drafts_keep_access_to_both(self):
        requests = [self.api.build_request("POST", "/api/v1/games",
                                           headers={"Idempotency-Key": uuid4().hex}) for _ in range(2)]
        created = [(await self.api.send(request)).raise_for_status() for request in requests]
        self.assertNotEqual(created[0].json()["game_id"], created[1].json()["game_id"])
        for draft in created:
            restored = await self.api.get(draft.headers["Location"])
            self.assertEqual(restored.raise_for_status().json()["game_id"], draft.json()["game_id"])

    async def test_stale_settings_revision_cannot_start_or_join_another_tabs_game(self):
        started_event, finish = asyncio.Event(), asyncio.Event()
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                self.make_reply(accepted=True, pause_gate=finish, started_event=started_event))) as provider:
            self.ai = partial(fixture_model, provider)
            created = (await self.post("")).raise_for_status().json()
            self.path = "/" + created["game_id"]
            path = f"/api/v1/games{self.path}"
            first = (await self.api.put(path + "/settings", json={"mode": "automatic"})).raise_for_status().json()
            old_headers = {"Idempotency-Key": uuid4().hex, "X-Settings-Revision": str(first["last_event_id"])}

            async with httpx.AsyncClient(transport=self.transport, base_url="http://city.test",
                                         cookies={COOKIE: self.api.cookies[COOKIE]}) as other_tab:
                answers = self.manual_answers()
                answers["city_administration"]["custom_instructions"] = "Настройки второй вкладки"
                second = (await other_tab.put(
                    path + "/settings", json={"mode": "manual", "answers": answers}
                )).raise_for_status().json()
                stale = await self.api.post(path + "/start", headers=old_headers)
                self.assertEqual(stale.status_code, 409, stale.text)
                self.assertEqual(stale.json()["code"], "SETTINGS_CHANGED")
                self.assertEqual((await self.snapshot())["status"], "draft")

                headers = {"Idempotency-Key": uuid4().hex, "X-Settings-Revision": str(second["last_event_id"])}
                with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
                    started = (await other_tab.post(path + "/start", headers=headers)).raise_for_status().json()
                    self.assertIn("Настройки второй вкладки", started["settings"]["roles"][0]["strategy"])
                    await started_event.wait()

                    stale = await self.api.post(path + "/start", headers=old_headers)
                    self.assertEqual(stale.status_code, 409, stale.text)
                    self.assertEqual(stale.json()["code"], "SETTINGS_CHANGED")
                    replayed = (await other_tab.post(path + "/start", headers=headers)).raise_for_status().json()
                    self.assertEqual(replayed["game_id"], started["game_id"])
                    self.assertEqual(replayed["status"], "running")
                    self.assertEqual(replayed["settings"], started["settings"])

                    different_revision = {**old_headers, "Idempotency-Key": headers["Idempotency-Key"]}
                    conflict = await other_tab.post(path + "/start", headers=different_revision)
                    self.assertEqual(conflict.status_code, 409, conflict.text)
                    self.assertEqual(conflict.json()["code"], "IDEMPOTENCY_CONFLICT")

                    await self.post(self.path + "/cancel")
                    finish.set()

    async def test_pause_waits_for_in_flight_turn_resumes_on_continue_and_cancels(self):
        started, finish, second_turn = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(
                self.make_reply(accepted=True, pause_gate=finish, started_event=started,
                                second_turn_event=second_turn))) as provider,
            asyncio.timeout(10),
        ):
            self.ai = partial(fixture_model, provider)
            draft = (await self.post("")).raise_for_status().json()
            self.path = "/" + draft["game_id"]
            settings = await self.api.put(f"/api/v1/games{self.path}/settings", json={"mode": "automatic"})
            self.assertEqual(settings.status_code, 200, settings.text)
            with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
                await self.post(self.path + "/start")
                await started.wait()
                paused = await self.post(self.path + "/pause")
                self.assertEqual(paused.json()["pause_state"], "requested")
                finish.set()
                paused = await self.wait_for(lambda view: view["pause_state"] == "paused")
                self.assertEqual(len(paused["messages"]), 1)
                self.assertIn("continue", paused["available_actions"])
                # A second browser tab using the owner cookie sees the same paused state.
                async with httpx.AsyncClient(transport=self.transport, base_url="http://city.test",
                                             cookies={COOKIE: self.api.cookies[COOKIE]}) as reopened:
                    reopened_state = await reopened.get(f"/api/v1/games{self.path}")
                    self.assertEqual(reopened_state.json()["pause_state"], "paused")
                resumed = await self.post(self.path + "/continue")
                self.assertEqual(resumed.status_code, 200, resumed.text)
                self.assertEqual(resumed.json()["pause_state"], "none")
                self.assertIn("pause", resumed.json()["available_actions"])
                await second_turn.wait()
                cancelled = await self.post(self.path + "/cancel")
                self.assertEqual(cancelled.json()["status"], "cancelled")

    async def play(self, *, accepted, result_failure):
        key = uuid4().hex
        created = await self.post("", key=key)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertIn("HttpOnly", created.headers["set-cookie"])
        draft = created.json()
        self.path = "/" + draft["game_id"]
        self.assertEqual(draft["status"], "draft")
        self.assertEqual((await self.post(self.path + "/start")).json()["code"], "SETTINGS_REQUIRED")
        async with httpx.AsyncClient(transport=self.transport, base_url="http://city.test") as stranger:
            self.assertEqual((await stranger.get(f"/api/v1/games{self.path}")).status_code, 404)
            # The first response might have been lost before the browser got its cookie.
            repeated = await self.post("", key=key, client=stranger)
            self.assertEqual(repeated.json()["game_id"], draft["game_id"])
            self.assertEqual(stranger.cookies[COOKIE], self.api.cookies[COOKIE])

        answers = self.manual_answers()
        invalid = deepcopy(answers)
        invalid["environmental_ngo"]["water_supply"] = True
        response = await self.api.put(f"/api/v1/games{self.path}/settings", json={"mode": "manual", "answers": invalid})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["field_errors"][0]["path"], ["answers", "environmental_ngo", "water_supply"])

        response = await self.api.put(f"/api/v1/games{self.path}/settings", json={"mode": "manual", "answers": answers})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["settings"]["roles"][0]["spent_on_conditions_rub"], 20_000_000)

        from web_backend.sessions import projection

        def calculate(*args, **kwargs):
            if result_failure and kwargs["basis"] != "proposed_protocol":
                raise RuntimeError("simulated failure")
            return projection(*args, **kwargs)

        async with httpx.AsyncClient(transport=httpx.MockTransport(self.make_reply(accepted=accepted))) as provider:
            self.ai = partial(fixture_model, provider)
            log = self.assertLogs("web_backend.sessions", level="ERROR") if result_failure else nullcontext()
            with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()), \
                 patch("web_backend.sessions.projection", side_effect=calculate), log:
                start_key = uuid4().hex
                start = await self.post(self.path + "/start", key=start_key)
                self.assertEqual(start.status_code, 200, start.text)
                replayed = (await self.post(self.path + "/start", key=start_key)).raise_for_status().json()
                self.assertEqual(replayed["game_id"], start.json()["game_id"])
                self.assertEqual(replayed["status"], "running")
                self.assertEqual(replayed["settings"], start.json()["settings"])

                if result_failure:
                    failed = await self.wait_for(lambda view: view["status"] == "failed")
                    self.assertEqual(failed["error"]["code"], "RESULT_FAILED")
                    self.assertIsNone(failed["result"])
                    self.assertEqual(failed["vote_summary"]["for"], 2)
                else:
                    final = await self.wait_for(lambda view: view["status"] == "completed")

            if result_failure:
                response = await self.post(self.path + "/retry-result")
                self.assertEqual(response.status_code, 200, response.text)
                final = await self.wait_for(lambda view: view["status"] == "completed")

        self.assertEqual(len(final["messages"]), 15)
        self.assertEqual([msg["phase"] for msg in final["messages"]],
                         ["positions"] * 5 + ["negotiation"] * 5 + ["amendments"] * 5)
        self.assertEqual(final["protocol_status"], "accepted" if accepted else "rejected")
        self.assertEqual(final["vote_summary"]["for"], 5 if accepted else 2)
        self.assertEqual(final["result"]["basis"], "accepted_protocol" if accepted else "no_agreement")
        self.assertEqual(final["result"]["outcome_title"], "Открытая река" if accepted else "Каждый сам за себя")
        self.assertEqual(final["result"]["model_version"], 4)
        self.assertEqual(final["result"]["financial_load"][0]["committed_rub"], 30_000_000)
        self.assertEqual(final["result"]["executed_rub"], 270_000_000 if accepted else 0)
        self.assertEqual(len(final["result"]["indicators"]), 5)

        events = []
        cursor = 0
        while True:
            response = await self.api.get(f"/api/v1/games{self.path}/events?after={cursor}")
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            events.extend(data["events"])
            cursor = data["next_cursor"]
            if not data["has_more"]:
                break
        self.assertEqual(cursor, final["last_event_id"])
        self.assertEqual([event["event_id"] for event in events], list(range(1, cursor + 1)))
        self.assertEqual(sum(event["type"] == "vote.closed" for event in events), 1)
        self.assertEqual(events[-1]["type"], "game.completed")
        stored = SessionStore(self.runs).get(final["game_id"])
        self.assertEqual(stored["snapshot"]["result"], final["result"])
        if not accepted:
            stored["snapshot"]["result"].update(model_version=2, herald_text="Прежний формат газеты.")
            SessionStore(self.runs).save(stored)
            restored = await self.snapshot()
            self.assertEqual(restored["result"], final["result"])
            self.assertEqual(restored["vote_summary"], final["vote_summary"])
            stored["result_input"] = {"status": "completed"}
            SessionStore(self.runs).save(stored)
            with self.assertLogs("web_backend.sessions", level="WARNING"):
                fallback = await self.snapshot()
            self.assertEqual(fallback["result"]["herald_text"], "Прежний формат газеты.")
            self.assertEqual(fallback["result"]["model_version"], 2)
        stored["snapshot"]["expires_at"] = now().isoformat()
        SessionStore(self.runs).save(stored)
        self.assertEqual((await self.api.get(f"/api/v1/games{self.path}")).status_code, 404)
