"""HTTP API contract tests for the single questionnaire mode (ADR-0006, ADR-0007)."""

from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply
from web_backend.app import create_app


class SingleModeContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.factory = Mock(return_value=object())
        self.app = create_app(
            runs_dir=Path(self.directory.name),
            images=False,
            embedding_base_url="",
            model_factory=self.factory,
        )
        self.api = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://city.test")
        )
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    @staticmethod
    def key():
        return {"Idempotency-Key": uuid4().hex}

    async def test_legacy_strategies_roles_inputs_and_instructions_are_rejected(self):
        # Legacy 202 strategies / empty-object launch (with or without Idempotency-Key) is rejected.
        for body in ({"strategies": {"city_residents": "Отдельная стратегия"}}, {}):
            for headers in ({}, self.key()):
                legacy_start = await self.api.post("/api/v1/games", json=body, headers=headers)
                self.assertEqual(legacy_start.status_code, 422, legacy_start.text)

        # Creating a draft without Idempotency-Key fails with 422 instead of starting a 202 run.
        missing_key = await self.api.post("/api/v1/games")
        self.assertEqual(missing_key.status_code, 422, missing_key.text)
        self.assertEqual(missing_key.json()["code"], "IDEMPOTENCY_KEY_REQUIRED")

        # Valid empty-body draft creation succeeds with 201 and exposes no legacy fields.
        created = await self.api.post("/api/v1/games", headers=self.key())
        self.assertEqual(created.status_code, 201, created.text)
        draft = created.json()
        path = created.headers["Location"]
        self.assertNotIn("pending_input", draft)
        for role in draft["settings"]["roles"]:
            self.assertNotIn("control_mode", role)
            self.assertNotIn("instruction_preview", role)

        # Legacy roles/human payload is rejected by PUT /settings.
        legacy_roles = [
            {
                "role_id": role["role_id"],
                "control_mode": "human",
                "pledged_rub": 0,
                "conditions": {},
                "strategy": None,
            }
            for role in draft["settings"]["roles"]
        ]
        rejected_roles = await self.api.put(f"{path}/settings", json={"roles": legacy_roles})
        self.assertEqual(rejected_roles.status_code, 422, rejected_roles.text)

        # Removed endpoints for manual inputs and mid-game instructions are gone.
        manual_input = await self.api.post(
            f"{path}/inputs/fake-id",
            json={"type": "speech", "content": "Реплика"},
            headers=self.key(),
        )
        self.assertIn(manual_input.status_code, (404, 405), manual_input.text)

        mid_game_instruction = await self.api.post(
            f"{path}/roles/city_administration/instructions",
            json={"content": "Инструкция по ходу партии"},
            headers=self.key(),
        )
        self.assertIn(mid_game_instruction.status_code, (404, 405), mid_game_instruction.text)

        paths = self.app.openapi()["paths"]
        self.assertNotIn("/api/v1/games/{game_id}/inputs/{input_id}", paths)
        self.assertNotIn("/api/v1/games/{game_id}/roles/{role_id}/instructions", paths)

    async def test_custom_instructions_bypass_preview_and_go_directly_to_player_turn(self):
        city = "city_administration"
        instruction = "Говори с паузами и самопоправками. Предложи еженедельные встречи для контроля стройки."
        seen_tools = []
        prompts_by_role = {}

        def reply(request):
            body = json.loads(request.content)
            role = body["model"]
            seen_tools.append(body["tools"][0]["function"]["name"])
            voting = is_voting_request(body)
            if not voting:
                prompts_by_role.setdefault(role, []).append(body["messages"][0]["content"])
            return player_turn_reply(role, speech=f"Позиция стороны {role}.", voting=voting, conditions=[])

        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider:
            factory = Mock(side_effect=partial(fixture_model, provider))
            with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
                app = create_app(
                    runs_dir=Path(directory),
                    images=False,
                    embedding_base_url="",
                    model_factory=factory,
                )
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    created = (await api.post("/api/v1/games", headers=self.key())).raise_for_status()
                    path = created.headers["Location"]
                    answers = {
                        role_id: deepcopy(data["defaults"])
                        for role_id, data in created.json()["scenario"]["questionnaires"].items()
                    }
                    answers[city].update(water_supply=True, comfort_money=10, max_money=10, custom_instructions=instruction)
                    answers["industrial_holding"].update(start_money=170, comfort_money=180, tax_relief=False)
                    answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)

                    saved = (await api.put(f"{path}/settings", json={"mode": "manual", "answers": answers})).raise_for_status().json()
                    self.assertEqual(factory.call_count, 0, "PUT /settings must not call the LLM")
                    city_role = next(role for role in saved["settings"]["roles"] if role["role_id"] == city)
                    self.assertNotIn("instruction_preview", city_role)
                    self.assertIn(instruction, city_role["strategy"])

                    start_headers = {**self.key(), "X-Settings-Revision": str(saved["last_event_id"])}
                    (await api.post(f"{path}/start", headers=start_headers)).raise_for_status()
                    while (game := (await api.get(path)).raise_for_status().json())["status"] == "running":
                        await PAUSE(0.01)

        self.assertEqual(game["status"], "completed", game.get("error"))
        self.assertTrue(seen_tools)
        self.assertEqual(set(seen_tools), {"PlayerTurn"})
        self.assertEqual(len(prompts_by_role[city]), 3)
        self.assertTrue(all(instruction in prompt for prompt in prompts_by_role[city]))
        for role_id, prompts in prompts_by_role.items():
            if role_id != city:
                self.assertTrue(all(instruction not in prompt for prompt in prompts))

    async def test_committed_openapi_matches_single_mode_app_without_legacy_schemas(self):
        openapi_path = Path(__file__).resolve().parents[1] / "web_backend" / "openapi.json"
        committed = json.loads(openapi_path.read_text(encoding="utf-8"))
        self.assertEqual(committed, self.app.openapi())
        self.assertNotIn("202", committed["paths"]["/api/v1/games"]["post"]["responses"])
        schemas = set(committed["components"]["schemas"])
        self.assertTrue(schemas.isdisjoint({
            "StartGame", "Settings", "RoleSettings", "Speech", "Ballot",
            "SpeechRequest", "VoteRequest", "Instruction", "InstructionAccepted",
            "InstructionPreview", "InstructionFragment",
        }))
