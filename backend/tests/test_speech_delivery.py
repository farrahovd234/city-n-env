import asyncio
from copy import deepcopy
from functools import partial
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, tool_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES


class SpeechDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_checked_full_speech_can_keep_its_tone_without_changing_the_deal(self):
        holding = "industrial_holding"
        instruction = "Выражай недовольство резко. Разрешаю ненормативную лексику."
        good = "Хватит тянуть. Завод подтверждает 170 млн ₽. Теперь назовите вашу долю."
        invented_amount = "Подтверждаем взнос 175 млн ₽."
        invented_condition = "Мэрия согласилась отказаться от подвоза воды."
        proposals = iter([good, invented_amount, invented_condition])
        reviews = []

        def reply(request):
            body = json.loads(request.content)
            function = body["tools"][0]["function"]
            name, role = function["name"], body["model"]
            messages = body["messages"]
            if name == "DeliveryDraft":
                self.assertEqual(json.loads(messages[-1]["content"]), {holding: instruction})
                args = {"styles": [{"role_id": holding, "tone": "coarse"}]}
            elif name == "SpeechReview":
                payload = json.loads(messages[-1]["content"])
                self.assertEqual(payload["tone"], "coarse")
                reviews.append(payload["speech"])
                args = {"faithful": payload["speech"] == good}
            else:
                self.assertEqual(name, "PlayerTurn")
                voting = function["parameters"]["properties"]["vote"]["enum"] != ["none"]
                speech = "На голосование согласованы условия комиссии."
                contribution = {"action": "unchanged", "amount_millions": 0}
                if role == holding and not voting:
                    self.assertIn("Допустима ненормативная лексика", messages[0]["content"])
                    speech = next(proposals)
                    if speech == good:
                        contribution = {"action": "set", "amount_millions": 170}
                args = {"speech": speech, "own_contribution": contribution, "own_conditions": [],
                        "pledge_demands": [], "condition_demands": [], "responses": [], "withdrawn_demands": [],
                        "addressed_to": "everyone", "vote": "for" if voting else "none"}
            response = tool_reply(args).json()
            response["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = name
            return httpx.Response(200, json=response)

        answers = {role: deepcopy(row["defaults"]) for role, row in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=0, max_money=0)
        answers[holding].update(start_money=160, comfort_money=180, tax_relief=False, custom_instructions=instruction)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        def headers():
            return {"Idempotency-Key": uuid4().hex}

        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(12):
                app = create_app(runs_dir=directory, model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    path = (await api.post("/api/v1/games", headers=headers())).raise_for_status().headers["Location"]
                    (await api.put(path + "/settings", json={"mode": "manual", "answers": answers})).raise_for_status()
                    (await api.post(path + "/start", headers=headers())).raise_for_status()
                    game = (await api.get(path)).raise_for_status().json()
                    while game["status"] == "running":
                        await PAUSE(0.01)
                        game = (await api.get(path)).raise_for_status().json()
        self.assertEqual(game["status"], "completed", game.get("error"))
        self.assertEqual(reviews, [good, invented_condition])
        speeches = [row["content"] for row in game["messages"] if row["role_id"] == holding]
        self.assertEqual(len(speeches), 3)
        self.assertEqual(speeches[0], good)
        self.assertNotIn(invented_amount, speeches)
        self.assertNotIn(invented_condition, speeches)
        self.assertTrue(all(speech.endswith("?") for speech in speeches[1:]))
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertTrue(protocol["water_supply"]["value"])
        funding = {row["role_id"]: row["amount_rub"] for row in protocol["project_funding"]["funding"]}
        self.assertEqual(funding[holding], 170_000_000)
