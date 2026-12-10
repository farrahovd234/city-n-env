"""Tests for RAG cleanup, unified prompt builder, no-table prompts, and LLM speech fallback."""

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from langchain_openai import ChatOpenAI

from negotiation_game.engine import NegotiationEngine, STALE_WEB_RAG_IDS
from negotiation_game.report import render_draft_treaty, render_history, render_state
from web_backend.scenario import rag_corpus


class PromptAndRagCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_web_session_rag_excludes_stale_chunks_and_skips_shared_in_amendments(self):
        corpus_b64, _ = rag_corpus()
        engine = NegotiationEngine()
        engine.session = object()
        engine.rag_config = {
            "corpus_b64": corpus_b64,
            "embedding_base_url": "",
            "embedding_api_key": "",
            "embedding_model": "",
            "dimension": 1,
            "top_k": 2,
        }
        profile = {"id": "city_administration"}

        phase2_text = await engine._rag_context("Администрация", profile, [], 2)
        phase2_ids = set(engine._rag_audit[-1]["core_chunk_ids"])
        self.assertTrue(phase2_ids)
        self.assertFalse(phase2_ids & STALE_WEB_RAG_IDS)
        self.assertNotIn("F-13.", phase2_text)
        self.assertNotIn("допуска судьи", phase2_text)

        amendments_text = await engine._rag_context(
            "Администрация", profile, [], 2, retrieve=False, include_shared=False
        )
        amendments_ids = engine._rag_audit[-1]["core_chunk_ids"]
        self.assertTrue(amendments_ids)
        self.assertTrue(all(cid.startswith("ADM-") for cid in amendments_ids))
        self.assertNotIn("F-01.", amendments_text)

    def test_render_state_and_treaty_contain_no_tables_and_hide_withdrawn(self):
        levers = [{"id": "water_supply", "title": "Вода", "type": "bool", "owner": "Администрация",
                   "cost": 20_000_000.0, "default": False}]
        state = {
            "players": {"Администрация": {"contribution": 10_000_000.0, "share": 3.7, "spent_on_levers": 20_000_000.0}},
            "levers": {"water_supply": True},
            "demands": [
                {"id": "d1", "from": "Регион", "target": "Администрация", "demand_type": "pledge",
                 "value": 10_000_000.0, "status": "agreed", "withdrawn": False},
                {"id": "d2", "from": "Промкомплекс", "target": "Администрация", "demand_type": "pledge",
                 "value": 30_000_000.0, "status": "withdrawn", "withdrawn": True},
            ],
        }
        rendered_state = render_state(state, levers, 270_000_000.0)
        rendered_treaty = render_draft_treaty(state, levers, 270_000_000.0)
        for block in (rendered_state, rendered_treaty):
            self.assertNotIn("| :---", block)
            self.assertNotIn("┌", block)
        self.assertIn("[d1]", rendered_state)
        self.assertNotIn("[d2]", rendered_state)
        self.assertNotIn("ОТОЗВАНО", rendered_state)

    def test_render_history_compacts_older_turns_when_recent_limit_set(self):
        long_speech = "А" * 200
        history = [
            {"turn": i + 1, "speaker": "Администрация", "target": None, "command": long_speech,
             "action": {"type": "ACTION", "message": long_speech, "applied": []}}
            for i in range(10)
        ]
        rendered = render_history(history, recent_limit=3)
        lines = rendered.splitlines()
        self.assertEqual(len(lines), 10)
        self.assertIn("...", lines[0])
        self.assertLess(len(lines[0]), 190)
        self.assertIn(long_speech, lines[-1])

    def test_unified_builder_places_rag_before_state_and_history_without_tables(self):
        engine = NegotiationEngine()
        state = {
            "player_ids": {"city_administration": "Администрация", "regional_government": "Регион"},
            "players": {
                "Администрация": {"contribution": 0.0, "share": 0.0, "spent_on_levers": 0.0},
                "Регион": {"contribution": 50_000_000.0, "share": 18.5, "spent_on_levers": 0.0},
            },
            "levers": {},
            "demands": [],
        }
        current = {"name": "Администрация", "prompt": "Стратегия", "profile": {"money": 30_000_000.0}}
        messages = engine._build_turn_messages(
            phase_key="negotiation",
            current=current,
            state=state,
            history=[{"turn": 1, "speaker": "Регион", "target": None, "command": "Привет",
                      "action": {"type": "ACTION", "message": "Привет", "applied": []}}],
            levers_config=[],
            total_cost=270_000_000.0,
            turn_in_phase=1,
            phase_total=5,
            rag_context="RAG_MARKER_TEXT",
        )
        self.assertEqual(len(messages), 2)
        user_text = messages[1].content
        self.assertNotIn("| :---", user_text)
        self.assertLess(user_text.index("RAG_MARKER_TEXT"), user_text.index("БЮДЖЕТ ПРОЕКТА"))
        self.assertLess(user_text.index("БЮДЖЕТ ПРОЕКТА"), user_text.index("ИСТОРИЯ ПЕРЕГОВОРОВ:"))

    async def test_validation_failure_uses_live_llm_fallback_instead_of_canned_phrase(self):
        fallback_reply = "Коллеги, мы готовы обсудить компромисс, но нам нужно понимать вашу долю в смете."

        def reply(request):
            body = json.loads(request.content)
            if not body.get("tools"):
                return httpx.Response(200, json={
                    "id": "fallback", "object": "chat.completion", "created": 0, "model": "fixture",
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": fallback_reply}}],
                })
            # Return invalid tool call args (missing required fields) on both PlayerTurn attempts.
            return httpx.Response(200, json={
                "id": "bad", "object": "chat.completion", "created": 0, "model": "fixture",
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{"id": "bad", "type": "function",
                                    "function": {"name": "PlayerTurn", "arguments": "{}"}}],
                }}],
            })

        engine = NegotiationEngine()
        engine._debug_calls = []
        engine._live_history = []
        engine._live_state = {}
        engine._live_players = []
        engine._live_cost = 270_000_000.0
        engine._live_levers = []
        state = {
            "player_ids": {"city_administration": "Администрация"},
            "players": {"Администрация": {"contribution": 0.0, "share": 0.0, "spent_on_levers": 0.0, "max_budget": 30_000_000.0}},
            "levers": {},
            "demands": [],
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            llm = ChatOpenAI(base_url="http://fixture.invalid/v1", api_key="fixture",
                             model="city_administration", http_async_client=client, max_retries=0)
            current = {"name": "Администрация", "prompt": "Стратегия",
                       "profile": {"id": "city_administration", "money": 30_000_000.0}, "llm": llm}
            with patch("negotiation_game.engine.asyncio.sleep", new_callable=AsyncMock):
                answer, action = await engine._structured_turn(
                    current, "Переговоры", 1,
                    lambda rp: engine._build_turn_messages(
                        phase_key="negotiation", current=current, state=state, history=[],
                        levers_config=[], total_cost=270_000_000.0, turn_in_phase=1, phase_total=5, role_prompt=rp,
                    ),
                    state, [], 270_000_000.0,
                )
        self.assertEqual(action["status"], "position_preserved")
        self.assertEqual(answer.speech, fallback_reply)
