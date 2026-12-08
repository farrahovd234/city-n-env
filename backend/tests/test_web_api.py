"""HTTP API tests for illustrations, provider failures, cancellation, and RAG isolation."""

import asyncio
import base64
from copy import deepcopy
from functools import partial
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import zlib

import httpx
from langchain_openai import ChatOpenAI
from openai import AsyncOpenAI

from negotiation_game.engine import NegotiationEngine
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES
from web_backend.scenario import build_rag, rag_corpus


PAUSE = asyncio.sleep
CONTRIBUTIONS = {
    "city_administration": 10,
    "industrial_holding": 170,
    "regional_government": 90,
    "city_residents": 0,
    "environmental_ngo": 0,
}


def tool_reply(reply):
    return httpx.Response(200, json={"id": "fixture", "object": "chat.completion", "created": 0,
        "model": "fixture", "choices": [{"index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "fixture", "type": "function", "function": {
                    "name": "PlayerTurn", "arguments": json.dumps(reply, ensure_ascii=False)}}]}}]})


def fixture_model(provider, role_id, temperature):
    return ChatOpenAI(base_url="http://fixture.invalid/v1", api_key="fixture-only",
                      model=role_id, temperature=temperature, max_retries=0,
                      http_async_client=provider)


def is_voting_request(body) -> bool:
    tool = body["tools"][0]["function"]
    return tool["name"] == "PlayerTurn" and tool["parameters"]["properties"]["vote"]["enum"] != ["none"]


def player_turn_reply(role, *, speech=None, voting=False, vote="for", contribution=None, conditions=None):
    amount = CONTRIBUTIONS[role] if contribution is None else contribution
    if conditions is None:
        condition = {"city_administration": "water_supply", "environmental_ngo": "open_sensors",
                     "regional_government": "tax_relief"}.get(role)
        conditions = [{"lever_id": condition, "value_json": "true"}] if condition else []
    return tool_reply({
        "speech": speech or f"Подтверждаю позицию стороны {role}.",
        "own_contribution": {"action": "unchanged" if voting else "set",
                             "amount_millions": 0 if voting else amount},
        "own_conditions": [] if voting else conditions,
        "pledge_demands": [], "condition_demands": [], "responses": [], "withdrawn_demands": [],
        "addressed_to": "everyone", "vote": vote if voting else "none",
    })


def full_consensus_reply(request):
    body = json.loads(request.content)
    return player_turn_reply(body["model"], voting=is_voting_request(body))


class WebGameAPITests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def key():
        return {"Idempotency-Key": uuid4().hex}

    async def test_illustrations_are_enabled_by_default(self):
        with patch.dict(os.environ):
            os.environ.pop("CITY_N_IMAGES", None)
            app = create_app(embedding_base_url="")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as api:
            response = await api.get("/api/v1/illustrations/open_river.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")

    async def test_completed_game_can_disable_images(self):
        answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
        with tempfile.TemporaryDirectory() as directory:
            async with httpx.AsyncClient(transport=httpx.MockTransport(full_consensus_reply)) as provider:
                app = create_app(runs_dir=Path(directory), model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as api,
                    asyncio.timeout(10),
                ):
                    scenario = (await api.get("/api/v1/scenario")).json()
                    self.assertEqual(scenario["total_cost_rub"], 270_000_000)
                    self.assertEqual(len(scenario["roles"]), 5)
                    with patch("asyncio.sleep", new=AsyncMock()):
                        created = (await api.post("/api/v1/games", headers=self.key())).raise_for_status()
                        path = created.headers["Location"]
                        (await api.put(path + "/settings", json={"mode": "manual", "answers": answers})).raise_for_status()
                        (await api.post(path + "/start", headers=self.key())).raise_for_status()
                        while (result := (await api.get(path)).json())["status"] == "running":
                            await PAUSE(0.01)
                    self.assertEqual(result["status"], "completed", result)
                    self.assertIsNone(result["result"]["image_url"])
                    image = await api.get("/api/v1/illustrations/open_river.png")
                    self.assertEqual(image.status_code, 404)
                    self.assertEqual((await api.post(path + "/cancel", headers=self.key())).status_code, 409)

    async def test_http_contract_rejects_invalid_input(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(runs_dir=Path(directory), embedding_base_url="")
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as api,
            ):
                for body in ({"strategies": {"city_residents": "План"}}, {"budget": 1}):
                    response = await api.post("/api/v1/games", json=body, headers=self.key())
                    self.assertEqual(response.status_code, 422, body)
                    self.assertEqual(response.json()["code"], "invalid_game_input")
                missing = await api.get("/api/v1/games/missing")
                self.assertEqual(missing.status_code, 404)
                self.assertEqual(missing.json()["code"], "GAME_NOT_FOUND")

    async def test_provider_503_preserves_public_progress(self):
        await self.check_interruption("503")

    async def test_request_timeout_preserves_public_progress(self):
        await self.check_interruption("timeout")

    async def test_cancel_during_request_preserves_public_progress(self):
        await self.check_interruption("cancelled")

    async def check_interruption(self, interruption):
        attempts = 0
        started = asyncio.Event()
        stopped = asyncio.Event()
        secret_error = "PROVIDER_PRIVATE_ERROR"

        async def reply(request):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                answer = {"speech": "Первый ход зафиксирован.", "own_contribution": {
                    "action": "unchanged", "amount_millions": 0}, "own_conditions": [],
                    "pledge_demands": [], "condition_demands": [], "responses": [],
                    "withdrawn_demands": [], "addressed_to": "everyone", "vote": "none"}
                return tool_reply(answer)
            started.set()
            if interruption == "503":
                return httpx.Response(503, json={"error": {"message": secret_error}})
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with tempfile.TemporaryDirectory() as directory:
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider:
                options = {"request_timeout_seconds": 0.2} if interruption == "timeout" else {}
                app = create_app(runs_dir=directory, model_factory=partial(fixture_model, provider), embedding_base_url="",
                                 images=False, game_options=options)
                async with (app.router.lifespan_context(app),
                            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as api,
                            asyncio.timeout(10)):
                    with patch("asyncio.sleep", new=AsyncMock()):
                        created = (await api.post("/api/v1/games", headers=self.key())).raise_for_status()
                        url = created.headers["Location"]
                        (await api.put(url + "/settings", json={"mode": "automatic"})).raise_for_status()
                        (await api.post(url + "/start", headers=self.key())).raise_for_status()
                        await started.wait()
                        if interruption == "cancelled":
                            pending = (await api.get(url)).json()
                            self.assertEqual(pending["status"], "running")
                            self.assertEqual(len(pending["messages"]), 1)
                            self.assertIsNone(pending["result"])
                            cancel_key = self.key()
                            cancelled = await api.post(url + "/cancel", headers=cancel_key)
                            self.assertEqual(cancelled.status_code, 200)
                            self.assertEqual((await api.post(url + "/cancel", headers=cancel_key)).json(), cancelled.json())
                        expected = "cancelled" if interruption == "cancelled" else "failed"
                        while (await api.get(url)).json()["status"] == "running":
                            await PAUSE(0.01)
                    result = (await api.get(url)).json()
                    self.assertEqual(result["status"], expected)
                    self.assertIsNone(result["result"])
                    self.assertEqual(len(result["messages"]), 1)
                    self.assertEqual(result["messages"][0]["content"], "Первый ход зафиксирован.")
                    self.assertNotIn(secret_error, json.dumps(result, ensure_ascii=False))
                    self.assertEqual(attempts, 2 if interruption == "cancelled" else 3)
                    if interruption != "503":
                        await asyncio.wait_for(stopped.wait(), timeout=2)
                    if interruption != "cancelled":
                        self.assertEqual((await api.post(url + "/cancel", headers=self.key())).status_code, 409)

    async def test_chroma_search_and_embedding_failure_preserve_role_visibility(self):
        _, raw = rag_corpus()
        template = json.loads(raw.splitlines()[0])
        embedding = template["embedding"]
        allowed = dict(template, chunk_id="migration-test-allowed", area="methodology",
                       audience=["admin"], text="Разрешённый пример для администрации.")
        hidden = dict(allowed, chunk_id="migration-test-hidden", audience=["holding"],
                      text="Частный пример холдинга.")
        excluded = dict(allowed, chunk_id="migration-test-excluded", index_policy="reference_hold_not_main_index",
                        text="Пример пока не допущен к поиску.")
        corpus = b"\n".join([raw, *(json.dumps(row).encode() for row in (allowed, hidden, excluded))])
        encoded = base64.b64encode(zlib.compress(corpus)).decode()
        with tempfile.TemporaryDirectory() as directory:
            with patch("web_backend.scenario.rag_corpus", return_value=(encoded, corpus)):
                config = build_rag(Path(directory), "http://fixture.invalid/v1", "fixture")

            engine = NegotiationEngine()
            engine.rag_config = config
            profile = {"id": "city_administration"}

            async def response(request):
                self.assertTrue(request.url.path.endswith("/embeddings"))
                return httpx.Response(200, json={"data": [{"embedding": embedding, "index": 0}]})

            for handler in (response, lambda _: httpx.Response(503, json={"error": "fixture offline"})):
                transport = httpx.MockTransport(handler)

                def mock_client(**options):
                    return AsyncOpenAI(**options, http_client=httpx.AsyncClient(transport=transport))

                with patch("openai.AsyncOpenAI", side_effect=mock_client):
                    text = await engine._rag_context("Администрация", profile, [], 1)
                audit = engine._rag_audit[-1]
                self.assertTrue(audit["core_chunk_ids"])
                self.assertNotIn(hidden["text"], text)
                self.assertNotIn(excluded["text"], text)
                if handler is response:
                    self.assertEqual(audit["retrieval_status"], "ok")
                    self.assertEqual(audit["chunk_ids"], [allowed["chunk_id"]])
                    self.assertIn(allowed["text"], text)
                else:
                    self.assertEqual(audit["retrieval_status"], "error")
                    self.assertNotIn(allowed["text"], text)
                    self.assertNotIn("fixture offline", text)

    async def test_unavailable_chroma_index_keeps_core_context(self):
        with (tempfile.TemporaryDirectory() as directory,
              patch("chromadb.PersistentClient", side_effect=OSError("private diagnostic")),
              self.assertLogs("web_backend.scenario", level="WARNING") as logs):
            engine = NegotiationEngine()
            engine.rag_config = build_rag(Path(directory), "http://fixture.invalid/v1", "fixture")
        self.assertNotIn("private diagnostic", "\n".join(logs.output))
        self.assertFalse(engine.rag_config["embedding_base_url"])
        context = await engine._rag_context("Администрация", {"id": "city_administration"}, [], 1)
        self.assertTrue(context)
        self.assertTrue(engine._rag_audit[-1]["core_chunk_ids"])
