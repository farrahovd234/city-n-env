"""Проверки предпросмотра инструкции и применения подтверждённой подачи."""

import asyncio
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, tool_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES


class InstructionDeliveryAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_fragment_preserves_the_rest_and_confirmed_speech_keeps_its_facts(self):
        city = "city_administration"
        style = "Говори сбивчиво, с паузами."
        blocked = "Повторяй запрещённое слово через слово."
        strategy = "Предложи еженедельные встречи для контроля стройки."
        guidance = "Говори с паузами и самопоправками."
        opening = "Э-э... Мы подтверждаем взнос в 10 млн ₽."
        next_turn = "Так... Давайте ещё раз сверим условия."
        instruction = f"{style}\n{blocked}\n{strategy}"
        classified = []
        turn_calls = []

        def completion(body, *, content=None, reason="stop"):
            return httpx.Response(200, json={
                "id": "fixture", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": reason,
                             "message": {"role": "assistant", "content": content}}],
            })

        def reply(request):
            body = json.loads(request.content)
            messages = body["messages"]
            prompt = "\n".join(message["content"] for message in messages)
            self.assertTrue(body.get("tools"), "Дополнительные вызовы переписки не ожидаются")

            function = body["tools"][0]["function"]
            name, role = function["name"], body["model"]
            if name == "InstructionDraft":
                fragments = json.loads(messages[-1]["content"])["fragments"]
                classified.append([fragment["text"] for fragment in fragments])
                self.assertTrue(all(fragment["role_id"] == city for fragment in fragments))
                if blocked in classified[-1]:
                    return completion(body, content="Ограничение провайдера", reason="blacklist")
                decisions = []
                for fragment in fragments:
                    if fragment["text"] == style:
                        decision = {"kind": "style", "tone": "neutral", "guidance": guidance}
                    else:
                        self.assertEqual(fragment["text"], strategy)
                        decision = {"kind": "strategy"}
                    decisions.append({"fragment_id": fragment["id"], **decision})
                args = {"decisions": decisions}
            else:
                self.assertEqual(name, "PlayerTurn")
                voting = function["parameters"]["properties"]["vote"]["enum"] != ["none"]
                previous = sum(called_role == city and not was_voting for called_role, was_voting, _ in turn_calls)
                turn_calls.append((role, voting, prompt))
                contribution = {"action": "unchanged", "amount_millions": 0}
                speech = "Готовы обсуждать предложение."
                if role == city and not voting:
                    speech = opening if previous == 0 else next_turn
                    if previous == 0:
                        contribution = {"action": "set", "amount_millions": 10}
                args = {"speech": speech, "own_contribution": contribution,
                        "own_conditions": [], "pledge_demands": [], "condition_demands": [],
                        "responses": [], "withdrawn_demands": [], "addressed_to": "everyone",
                        "vote": "for" if voting else "none"}
            response = tool_reply(args).json()
            response["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = name
            return httpx.Response(200, json=response)

        def headers():
            return {"Idempotency-Key": uuid4().hex}

        answers = {role: deepcopy(row["defaults"]) for role, row in QUESTIONNAIRES.items()}
        answers[city].update(water_supply=True, comfort_money=10, max_money=10, custom_instructions=instruction)
        answers["industrial_holding"].update(start_money=170, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(15):
                app = create_app(runs_dir=Path(directory), model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    path = (await api.post("/api/v1/games", headers=headers())).raise_for_status().headers["Location"]
                    saved = (await api.put(path + "/settings", json={"mode": "manual", "answers": answers})).raise_for_status().json()
                    role = next(role for role in saved["settings"]["roles"] if role["role_id"] == city)
                    preview = role["instruction_preview"]
                    self.assertEqual(preview["tone"], "neutral")
                    self.assertEqual(preview["guidance"], guidance)
                    self.assertEqual({row["text"]: (row["status"], row["kind"]) for row in preview["fragments"]}, {
                        style: ("applied", "style"), blocked: ("blocked", None), strategy: ("applied", "strategy"),
                    })
                    restored = (await api.get(path)).raise_for_status().json()
                    self.assertEqual(restored["settings"], saved["settings"])
                    self.assertFalse(turn_calls)
                    prepared_call_count = len(classified)
                    start_headers = {**headers(), "X-Settings-Revision": str(saved["last_event_id"])}
                    (await api.post(path + "/start", headers=start_headers)).raise_for_status()
                    while (game := (await api.get(path)).raise_for_status().json())["status"] == "running":
                        await PAUSE(0.01)

        self.assertEqual(game["status"], "completed", game.get("error"))
        self.assertEqual(game["settings"], saved["settings"])
        self.assertEqual(len(classified), prepared_call_count)
        self.assertEqual(classified[0], [style, blocked, strategy])
        self.assertCountEqual(classified[1:], [[style], [blocked], [strategy]])
        self.assertTrue(all(blocked not in prompt for _, _, prompt in turn_calls))
        city_speech_prompts = [prompt for role, voting, prompt in turn_calls if role == city and not voting]
        self.assertEqual(len(city_speech_prompts), 3)
        self.assertTrue(all(strategy in prompt for prompt in city_speech_prompts))
        self.assertTrue(all(guidance in prompt for prompt in city_speech_prompts))
        speeches = [row["content"] for row in game["messages"] if row["role_id"] == city]
        self.assertEqual(speeches[0], opening)
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertTrue(protocol["water_supply"]["value"])
        funding = {row["role_id"]: row["amount_rub"] for row in protocol["project_funding"]["funding"]}
        self.assertEqual(funding[city], 10_000_000)
