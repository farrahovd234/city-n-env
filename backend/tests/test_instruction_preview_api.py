"""Verify questionnaire previews through the public settings endpoints."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx

from web_backend.app import create_app


CITY = "city_administration"
VALID_STYLE = "Говори с паузами."
BLOCKED_FRAGMENT = "Другая часть инструкции."


class InstructionPreviewAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.factory = Mock(return_value=object())
        app = create_app(runs_dir=Path(directory.name), images=False, embedding_base_url="",
                         model_factory=self.factory)
        self.transport = httpx.ASGITransport(app=app)
        self.api = await self.enterAsyncContext(httpx.AsyncClient(transport=self.transport, base_url="http://city.test"))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        draft = await self.api.post("/api/v1/games", headers={"Idempotency-Key": uuid4().hex})
        draft.raise_for_status()
        self.path = draft.headers["Location"]
        self.defaults = {role_id: questionnaire["defaults"]
                         for role_id, questionnaire in draft.json()["scenario"]["questionnaires"].items()}

    def settings(self, text):
        answers = {role_id: {**values} for role_id, values in self.defaults.items()}
        answers[CITY]["custom_instructions"] = text
        return {"mode": "manual", "answers": answers}

    async def test_saved_settings_show_partial_preview_without_starting_game(self):
        text = f"{VALID_STYLE} {BLOCKED_FRAGMENT}"
        preview = {"tone": "neutral", "guidance": "Говори с паузами.", "fragments": [
            {"text": VALID_STYLE, "status": "applied", "kind": "style"},
            {"text": BLOCKED_FRAGMENT, "status": "blocked", "kind": None},
        ]}

        async def prepare(instructions, model):
            from negotiation_game.delivery import InstructionPreview

            self.assertEqual(instructions, {CITY: text})
            self.assertIs(model, self.factory.return_value)
            return {CITY: InstructionPreview.model_validate(preview)}

        with patch("web_backend.session_api.prepare_instructions", new=prepare, create=True):
            response = await self.api.put(f"{self.path}/settings", json=self.settings(text))

        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        self.assertEqual(saved["status"], "draft")
        role = next(role for role in saved["settings"]["roles"] if role["role_id"] == CITY)
        self.assertEqual(role["answers"]["custom_instructions"], text)
        self.assertEqual(role.get("instruction_preview"), preview)
        self.factory.assert_called_once_with(CITY, 0.0)
        self.assertEqual((await self.api.get(self.path)).json(), saved)

    async def test_slow_preview_cannot_overwrite_a_newer_save(self):
        reached_provider = asyncio.Event()
        release_provider = asyncio.Event()

        async def prepare(instructions, model):
            from negotiation_game.delivery import InstructionPreview

            reached_provider.set()
            await release_provider.wait()
            return {CITY: InstructionPreview.model_validate({"tone": "formal", "guidance": "Говори официально.",
                    "fragments": [{"text": VALID_STYLE, "status": "applied", "kind": "style"}]})}

        async with (
            asyncio.timeout(5),
            httpx.AsyncClient(transport=self.transport, base_url="http://city.test",
                              cookies=self.api.cookies) as second_tab,
        ):
            with patch("web_backend.session_api.prepare_instructions", new=prepare, create=True):
                old_save = asyncio.create_task(self.api.put(f"{self.path}/settings", json=self.settings(VALID_STYLE)))
                try:
                    await reached_provider.wait()
                    new_save = await second_tab.put(f"{self.path}/settings", json={"mode": "automatic"})
                    new_save.raise_for_status()
                finally:
                    release_provider.set()
                    old_response = await old_save

            self.assertEqual(old_response.status_code, 409, old_response.text)
            self.assertEqual(old_response.json()["code"], "SETTINGS_CHANGED")
            self.factory.assert_called_once_with(CITY, 0.0)
            snapshot = (await second_tab.get(self.path)).raise_for_status().json()
            self.assertEqual(snapshot, new_save.json())
            self.assertEqual(snapshot["settings"]["setup_mode"], "automatic")

    async def test_factory_failure_is_visible_before_starting(self):
        self.factory.side_effect = ValueError("private setup error")
        response = await self.api.put(f"{self.path}/settings", json=self.settings(VALID_STYLE))
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        self.assertEqual(saved["status"], "draft")
        role = next(role for role in saved["settings"]["roles"] if role["role_id"] == CITY)
        preview = role.get("instruction_preview")
        self.assertIsNotNone(preview)
        self.assertEqual(preview["tone"], "neutral")
        self.assertEqual([fragment["status"] for fragment in preview["fragments"]], ["unavailable"])
        self.assertNotIn("private setup error", response.text)
