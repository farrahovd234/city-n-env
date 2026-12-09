"""Checks for the owner-only role analysis of a completed game."""

import asyncio
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES
from web_backend.sessions import SessionStore


MOVE_QUOTE = "Готовы выделить 30 млн ₽ на реконструкцию"
REACTION_QUOTE = "Готовы обсуждать ваш взнос при условии подвоза воды"
MOVE_TEXT = f"{MOVE_QUOTE}. Предлагаем это для начала обсуждения."
REACTION_TEXT = f"{REACTION_QUOTE}."
POSITION_TEXT = "Подтверждаю позицию своей стороны."
OBSERVATION = "Город обозначил свой взнос, а обсуждение этой суммы связалось с подвозом воды."
EXCERPT = "Сначала назови предельный взнос города."
STRATEGY = f"{EXCERPT} Затем обсуди условия реконструкции."
SUGGESTION = "Назови свой взнос вместе с предложением о подвозе воды и попроси ответить на оба условия."


class AnalysisAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runs = Path(directory.name)
        provider = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(self.reply)))
        app = create_app(runs_dir=self.runs, images=False, embedding_base_url="",
                         model_factory=partial(fixture_model, provider), game_options={"request_timeout_seconds": 6})
        self.transport = httpx.ASGITransport(app=app)
        self.api = await self.enterAsyncContext(httpx.AsyncClient(transport=self.transport, base_url="http://city.test"))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        created = await self.api.post("/api/v1/games", headers=self.key())
        self.assertEqual(created.status_code, 201, created.text)
        self.draft = created.json()
        self.path = f"/api/v1/games/{self.draft['game_id']}"
        self.role_id = self.draft["scenario"]["role_order"][0]
        self.speeches = []
        self.provider_payloads = []
        self.provider_requests = []
        self.provider_handler = None
        self.replies_by_move = {}
        self.slow_moves = set()
        self.model_reply = {
            "move_id": "1", "reply_id": "2",
            "observation": OBSERVATION,
            "verdict": "improve",
            "next_reply": "Готовы выделить 30 млн ₽. Какую гарантию по подвозу воды вы предлагаете?",
            "strategy_excerpt": EXCERPT,
            "suggested_strategy": SUGGESTION,
        }

    @staticmethod
    def key():
        return {"Idempotency-Key": uuid4().hex}

    @staticmethod
    def _tool_response(tool_name: str, arguments: dict, *, finish_reason: str = "tool_calls") -> httpx.Response:
        return httpx.Response(200, json={"id": "fixture", "object": "chat.completion", "created": 0,
            "model": "fixture", "choices": [{"index": 0, "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "fixture", "type": "function", "function": {
                        "name": tool_name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}}]})

    async def create_automatic_game(self, api=None, *, start: bool = False, wait: bool = False) -> str:
        client = api or self.api
        path = (await client.post("/api/v1/games", headers=self.key())).raise_for_status().headers["Location"]
        (await client.put(path + "/settings", json={"mode": "automatic"})).raise_for_status()
        if start:
            (await client.post(path + "/start", headers=self.key())).raise_for_status()
        if wait:
            while (await client.get(path)).raise_for_status().json()["status"] == "running":
                await PAUSE(0.01)
        return path

    async def reply(self, request):
        if self.provider_handler is not None:
            return await self.provider_handler(request)
        return await self.default_reply(request)

    async def default_reply(self, request):
        body = json.loads(request.content)
        function = body["tools"][0]["function"]
        name = function["name"]
        if name == "PlayerTurn":
            role = body["model"]
            voting = is_voting_request(body)
            speech = "Голосую за." if voting else (self.speeches.pop(0) if self.speeches else POSITION_TEXT)
            return player_turn_reply(role, speech=speech, voting=voting)

        payload = json.loads(body["messages"][-1]["content"])
        self.provider_payloads.append(payload)
        self.provider_requests.append({"tool": name, "parameters": function["parameters"],
                                       "system": body["messages"][0]["content"], "payload": payload})
        target = payload["target_move_id"]
        if target in self.slow_moves:
            await asyncio.Event().wait()
        replies = self.replies_by_move.get(target)
        if replies:
            model_reply = replies.pop(0)
        elif target == "1":
            model_reply = self.model_reply
        else:
            model_reply = {"move_id": target, "reply_id": "", "observation": "Сторона подтвердила свою позицию.",
                           "verdict": "keep", "next_reply": "", "strategy_excerpt": "", "suggested_strategy": ""}
        if model_reply is None:
            return httpx.Response(503, json={"error": {"message": "fixture outage"}})
        if isinstance(model_reply, httpx.Response):
            return model_reply
        return self._tool_response(name, model_reply)

    async def wait_for(self, condition):
        async with asyncio.timeout(10):
            while True:
                response = await self.api.get(self.path)
                self.assertEqual(response.status_code, 200, response.text)
                game = response.json()
                if condition(game):
                    return game
                self.assertNotIn(game["status"], {"failed", "cancelled"}, game["error"])
                await PAUSE(0.01)

    async def complete_game(self, speeches=None):
        answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
        answers[self.role_id]["custom_instructions"] = STRATEGY
        self.speeches = list(speeches if speeches is not None else [MOVE_TEXT, REACTION_TEXT, *([POSITION_TEXT] * 13)])
        saved = await self.api.put(self.path + "/settings", json={"mode": "manual", "answers": answers})
        self.assertEqual(saved.status_code, 200, saved.text)
        with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            started = await self.api.post(self.path + "/start", headers=self.key())
            self.assertEqual(started.status_code, 200, started.text)
            return await self.wait_for(lambda game: game["status"] == "completed")

    async def analyze(self, *, role_id=None, client=None, message_ids=None, complete_from_journal=False):
        body = {"role_id": role_id or self.role_id}
        if message_ids is not None:
            body["message_ids"] = message_ids
        if complete_from_journal:
            body["complete_from_journal"] = True
        return await (client or self.api).post(self.path + "/analysis", json=body)

    async def test_completed_game_analysis_cites_actual_messages_and_strategy(self):
        completed = await self.complete_game()
        response = await self.analyze()
        self.assertEqual(response.status_code, 200, response.text)
        analysis = response.json()
        self.assertEqual(analysis["message_ids"], ["1", "6", "11"])
        self.assertEqual(analysis["missing_message_ids"], [])
        self.assertEqual([finding["references"][0]["message_id"] for finding in analysis["findings"]],
                         analysis["message_ids"])
        self.assertEqual({payload["target_move_id"] for payload in self.provider_payloads}, {"1", "6", "11"})
        for payload in self.provider_payloads:
            self.assertIn(STRATEGY, payload["strategy"])
            self.assertEqual(payload["messages"], completed["messages"])
        self.assertEqual(analysis["role_id"], self.role_id)
        self.assertEqual(analysis["references"], [{"message_id": "1", "quote": MOVE_TEXT},
                                                  {"message_id": "2", "quote": REACTION_TEXT}])
        self.assertIn(MOVE_QUOTE, analysis["paragraph"])
        self.assertIn(REACTION_QUOTE, analysis["paragraph"])
        self.assertEqual(analysis["observation"], OBSERVATION)
        self.assertEqual(analysis["strategy_excerpt"], EXCERPT)
        self.assertEqual(analysis["suggested_strategy"], SUGGESTION)
        self.assertEqual(analysis["findings"][0]["next_reply"], self.model_reply["next_reply"])

    async def test_residents_keep_verified_moves_when_one_repeatedly_fails_numeric_validation(self):
        completed = await self.complete_game()
        residents = "city_residents"
        moves = [message["message_id"] for message in completed["messages"] if message["role_id"] == residents]
        broken = {"move_id": moves[1], "reply_id": "", "observation": "Предложено внести 90 млн ₽.",
                  "verdict": "keep", "next_reply": "", "strategy_excerpt": "", "suggested_strategy": ""}
        broken_retry = {"move_id": moves[1], "observation": "Предложено внести 90 млн ₽.", "verdict": "keep"}
        self.replies_by_move[moves[1]] = [broken, broken_retry]
        with self.assertLogs("web_backend.analysis_api", level="WARNING"):
            response = await self.analyze(role_id=residents)
        self.assertEqual(response.status_code, 200)
        analysis = response.json()
        self.assertEqual(analysis["message_ids"], moves)
        self.assertEqual(analysis["missing_message_ids"], moves[1:2])
        self.assertEqual([finding["references"][0]["message_id"] for finding in analysis["findings"]],
                         [moves[0], moves[2]])
        self.provider_payloads.clear()
        retry = await self.analyze(role_id=residents, message_ids=analysis["missing_message_ids"])
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["missing_message_ids"], [])
        self.assertEqual([payload["target_move_id"] for payload in self.provider_payloads], moves[1:2])
        self.assertEqual((await self.api.get(self.path)).json(), completed)

    async def test_retry_uses_verified_second_answer_for_same_move(self):
        await self.complete_game()
        retry = {"move_id": "1", "observation": "Город назвал свой взнос.",
                 "verdict": "keep", "next_reply": ""}
        self.replies_by_move["1"] = [dict(self.model_reply, move_id="99"), retry]
        answer = await self.analyze(message_ids=["1"])
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(answer.json()["references"], [{"message_id": "1", "quote": MOVE_TEXT}])
        self.assertEqual([payload["target_move_id"] for payload in self.provider_payloads], ["1", "1"])
        self.assertEqual([req["tool"] for req in self.provider_requests], ["AnalysisDraft", "MoveDraft"])

    async def test_retry_uses_move_draft_schema_with_isolated_target_move_context(self):
        await self.complete_game()
        observation = "Город назвал свой взнос и обозначил, с чего начать обсуждение."

        async def contaminated_by_context(request):
            body = json.loads(request.content)
            if body["tools"][0]["function"]["name"] == "PlayerTurn":
                return await self.default_reply(request)
            payload = json.loads(body["messages"][-1]["content"])
            if payload.get("target_move") == MOVE_TEXT and not ({"strategy", "budget_rub", "messages"} & payload.keys()):
                candidate = {"move_id": "1", "observation": observation, "verdict": "keep"}
            else:
                candidate = dict(self.model_reply, reply_id="", verdict="keep", next_reply="",
                                 observation="Город назвал взнос в 30 млн ₽ и предложил льготу в 2%.")
            self.replies_by_move["1"] = [candidate]
            return await self.default_reply(request)

        self.provider_handler = contaminated_by_context
        response = await self.analyze(message_ids=["1"], complete_from_journal=True)
        result = response.raise_for_status().json()
        finding, = result["findings"]
        self.assertEqual(finding["observation"], observation)
        self.assertEqual(finding["references"], [{"message_id": "1", "quote": MOVE_TEXT}])
        self.assertEqual(result["missing_message_ids"], [])
        self.assertEqual([req["tool"] for req in self.provider_requests], ["AnalysisDraft", "MoveDraft"])
        first_req, second_req = self.provider_requests
        self.assertIn("Стратегия поясняет цели роли.", first_req["system"])
        self.assertIn("Не переноси в эти поля цифры из стратегии, бюджета и других реплик.", first_req["system"])
        self.assertIn("MoveDraft", second_req["system"])
        self.assertEqual(set(second_req["parameters"]["properties"]), {"move_id", "observation", "verdict", "next_reply"})
        self.assertEqual(second_req["payload"]["target_move"], MOVE_TEXT)
        self.assertTrue({"strategy", "budget_rub", "messages"}.isdisjoint(second_req["payload"]))

    async def test_retry_keeps_grounded_observation_if_no_safe_replacement_is_available(self):
        await self.complete_game()
        self.replies_by_move["1"] = [dict(self.model_reply, next_reply="Готовы вложить 30 млрд ₽."),
                                     {"move_id": "1", "observation": "Город предложил 90 млн ₽.",
                                      "verdict": "keep"}]
        response = await self.analyze(message_ids=["1"], complete_from_journal=True)
        result = response.raise_for_status().json()
        finding, = result["findings"]
        self.assertEqual(finding["observation"], OBSERVATION)
        self.assertEqual(finding["verdict"], "improve")
        self.assertEqual(finding["next_reply"], "")
        self.assertEqual([reference["message_id"] for reference in finding["references"]], ["1", "2"])
        self.assertEqual(result["missing_message_ids"], [])
        self.assertEqual(len(self.provider_payloads), 2)

    async def test_journal_fallback_covers_copied_question_and_statement_moves_without_numbers_or_vote_claims(self):
        copied = ("Заморозить тарифы и разделить ответственность — это основа доверия. "
                  "Наш вклад — не более 30 млн, остальное за счёт региона и холдинга.")
        completed = await self.complete_game([
            copied,
            "Готовы ли стороны зафиксировать график мониторинга?",
            *([POSITION_TEXT] * 13),
        ])
        # Inject a copied speech into the stored journal to exercise analysis fallback directly.
        store = SessionStore(self.runs)
        record = store.get(completed["game_id"])
        record["snapshot"]["messages"][-1]["content"] = f"{copied} Открытые датчики 24/7 — обязательно."
        store.save(record)
        valid_move2 = {"move_id": "2", "observation": "Холдинг задал уточняющий вопрос.", "verdict": "keep"}
        self.replies_by_move["15"] = [None]
        self.replies_by_move["2"] = [
            self._tool_response("AnalysisDraft", valid_move2, finish_reason="blacklist"),
            self._tool_response("MoveDraft", valid_move2, finish_reason="blacklist"),
        ]
        self.replies_by_move["6"] = [None]

        # 1. Copied speech branch
        copied_resp = await self.analyze(role_id="environmental_ngo", message_ids=["15"], complete_from_journal=True)
        self.assertEqual([data["target_move_id"] for data in self.provider_payloads], ["15"])

        # 2. Question branch (valid MoveDraft/AnalysisDraft payloads rejected strictly due to finish_reason="blacklist")
        self.provider_payloads.clear()
        question_resp = await self.analyze(role_id="industrial_holding", message_ids=["2"], complete_from_journal=True)
        self.assertEqual([data["target_move_id"] for data in self.provider_payloads], ["2", "2"])

        # 3. Plain statement branch
        statement_resp = await self.analyze(role_id="city_administration", message_ids=["6"], complete_from_journal=True)

        for resp, expected_fragment, expected_refs in (
            (copied_resp, "дословно повторяет", ["15", "1"]),
            (question_resp, "есть вопрос", ["2"]),
            (statement_resp, "обозначила позицию", ["6"]),
        ):
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["missing_message_ids"], [])
            finding, = resp.json()["findings"]
            self.assertIn("Наблюдение по журналу. Оценка модели недоступна.", finding["observation"])
            self.assertIn(expected_fragment, finding["observation"])
            self.assertEqual([reference["message_id"] for reference in finding["references"]], expected_refs)
            for field in (finding["observation"], finding["next_reply"]):
                self.assertIsNone(re.search(r"\d", field))
                self.assertIsNone(re.search(r"\b(?:принят|отклон[её]н)\b", field, re.IGNORECASE))

    async def test_slow_move_does_not_consume_the_other_moves_time(self):
        await self.complete_game()
        self.slow_moves.add("1")
        response = await self.analyze()
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["missing_message_ids"], ["1"])
        self.assertEqual([finding["references"][0]["message_id"] for finding in report["findings"]], ["6", "11"])

    async def test_analysis_requires_owner_completed_game_and_owned_target(self):
        draft = await self.analyze()
        self.assertEqual(draft.status_code, 409, draft.text)
        self.assertEqual(draft.json()["code"], "ANALYSIS_UNAVAILABLE")
        review_path = f"{self.path}/analysis/questionnaire/{self.role_id}"
        self.assertEqual((await self.api.get(review_path)).status_code, 409)
        await self.complete_game()
        review = await self.api.get(review_path)
        self.assertEqual(review.status_code, 200, review.text)
        self.assertTrue(review.json()["items"])
        async with httpx.AsyncClient(transport=self.transport, base_url="http://city.test") as stranger:
            denied = await self.analyze(client=stranger)
            self.assertEqual(denied.status_code, 404, denied.text)
            self.assertEqual(denied.json()["code"], "GAME_NOT_FOUND")
            self.assertEqual((await stranger.get(review_path)).status_code, 404)
        unknown_role = await self.analyze(role_id="unknown_role")
        self.assertEqual(unknown_role.status_code, 404, unknown_role.text)
        wrong_target = await self.analyze(message_ids=["2"])
        self.assertEqual(wrong_target.status_code, 422, wrong_target.text)
        self.assertEqual(wrong_target.json()["code"], "INVALID_ANALYSIS_TARGET")
        self.assertEqual(self.provider_payloads, [])

    async def test_unavailable_or_invalid_move_is_reported_as_missing(self):
        await self.complete_game()
        bad_vote = {"move_id": "1", "observation": "Протокол был принят.", "verdict": "keep"}
        for attempts in ([None], [dict(self.model_reply, reply_id="6"), dict(bad_vote, move_id="99")],
                         [bad_vote, bad_vote]):
            with self.subTest(attempts=attempts):
                self.replies_by_move["1"] = list(attempts)
                with self.assertLogs("web_backend.analysis_api", level="WARNING"):
                    response = await self.analyze(message_ids=["1"])
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["missing_message_ids"], ["1"])
                self.assertEqual(response.json()["findings"], [])

    async def test_unverified_strategy_edit_does_not_hide_the_observation(self):
        await self.complete_game()
        for invalid in (dict(self.model_reply, strategy_excerpt="Неизвестная стратегия."),
                        dict(self.model_reply, suggested_strategy="Город внесёт 90 млн ₽.")):
            with self.subTest(invalid=invalid):
                self.replies_by_move["1"] = [invalid]
                response = await self.analyze(message_ids=["1"])
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["observation"], OBSERVATION)
                self.assertEqual(result["missing_message_ids"], [])
                self.assertIsNone(result["strategy_excerpt"])
                self.assertIsNone(result["suggested_strategy"])

    async def test_shared_gateway_lock_serializes_active_game_and_assistant_requests(self):
        await self.complete_game()
        game_b_path = await self.create_automatic_game()

        in_flight = 0
        max_in_flight = 0
        first_game_turn = True
        game_turn_entered = asyncio.Event()
        release_game_turn = asyncio.Event()
        analysis_entered = asyncio.Event()

        async def serialized_provider(request):
            nonlocal in_flight, max_in_flight, first_game_turn
            body = json.loads(request.content)
            tool_name = body["tools"][0]["function"]["name"]
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            try:
                if tool_name == "PlayerTurn" and first_game_turn:
                    first_game_turn = False
                    game_turn_entered.set()
                    await release_game_turn.wait()
                else:
                    if tool_name != "PlayerTurn":
                        analysis_entered.set()
                    await PAUSE(0.01)
                return await self.default_reply(request)
            finally:
                in_flight -= 1

        self.provider_handler = serialized_provider
        with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            (await self.api.post(game_b_path + "/start", headers=self.key())).raise_for_status()
            await asyncio.wait_for(game_turn_entered.wait(), timeout=5)
            analysis_task = asyncio.create_task(self.analyze())
            await PAUSE(0.05)
            self.assertFalse(analysis_entered.is_set(), "Помощник не должен обращаться к шлюзу во время хода партии")
            self.assertEqual(max_in_flight, 1)
            release_game_turn.set()

            analysis_resp = await asyncio.wait_for(analysis_task, timeout=15)
            self.assertEqual(analysis_resp.status_code, 200, analysis_resp.text)
            self.assertEqual(analysis_resp.json()["missing_message_ids"], [])
            while (game_b := (await self.api.get(game_b_path)).raise_for_status().json())["status"] == "running":
                await PAUSE(0.01)

        self.assertEqual(game_b["status"], "completed", game_b.get("error"))
        self.assertTrue(analysis_entered.is_set())
        self.assertEqual(max_in_flight, 1)

    async def test_assistant_reports_missing_when_gateway_lock_queue_times_out(self):
        with tempfile.TemporaryDirectory() as directory:
            game_turn_entered = asyncio.Event()
            release_game_turn = asyncio.Event()
            hold_next_turn = False

            async def handler(request):
                body = json.loads(request.content)
                tool_name = body["tools"][0]["function"]["name"]
                if tool_name == "PlayerTurn" and hold_next_turn and not release_game_turn.is_set():
                    game_turn_entered.set()
                    await release_game_turn.wait()
                return await self.default_reply(request)

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as provider, asyncio.timeout(15):
                app = create_app(
                    runs_dir=Path(directory),
                    images=False,
                    embedding_base_url="",
                    model_factory=partial(fixture_model, provider),
                    game_options={"request_timeout_seconds": 0.3},
                )
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    with patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
                        game_a = await self.create_automatic_game(api, start=True, wait=True)
                        hold_next_turn = True
                        game_b = await self.create_automatic_game(api, start=True)
                        await asyncio.wait_for(game_turn_entered.wait(), timeout=5)

                        with self.assertLogs("web_backend.analysis_api", level="WARNING"):
                            resp = await api.post(
                                game_a + "/analysis",
                                json={"role_id": self.role_id, "message_ids": ["1"]},
                            )
                        release_game_turn.set()
                        await api.post(game_b + "/cancel", headers=self.key())

                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual(resp.json()["missing_message_ids"], ["1"])
