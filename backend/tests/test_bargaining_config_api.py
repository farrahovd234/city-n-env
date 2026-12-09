"""HTTP API tests for Round 2 bargaining turn count, turn order, and early-exit funding."""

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

from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply, tool_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES


ROOT = "/api/v1/games"
ROLE_ORDER = [
    "city_administration",
    "industrial_holding",
    "regional_government",
    "city_residents",
    "environmental_ngo",
]


def _turn_reply(role, *, speech, voting=False, vote="for", contribution=None,
                conditions=None, addressed_to="everyone"):
    if voting:
        return player_turn_reply(role, speech=speech, voting=True, vote=vote)
    return tool_reply({
        "speech": speech,
        "own_contribution": {"action": "unchanged" if contribution is None else "set",
                             "amount_millions": 0 if contribution is None else contribution},
        "own_conditions": [] if conditions is None else conditions,
        "pledge_demands": [], "condition_demands": [], "responses": [], "withdrawn_demands": [],
        "addressed_to": addressed_to, "vote": "none",
    })


class BargainingConfigAPITests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def key():
        return {"Idempotency-Key": uuid4().hex}

    async def run_game(self, reply, *, game_options=None, answers=None):
        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(15):
                app = create_app(
                    runs_dir=Path(directory),
                    model_factory=partial(fixture_model, provider),
                    images=False,
                    embedding_base_url="",
                    game_options=game_options,
                )
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    created = (await api.post(ROOT, headers=self.key())).raise_for_status()
                    path = created.headers["Location"]
                    settings = {"mode": "automatic"} if answers is None else {"mode": "manual", "answers": answers}
                    (await api.put(path + "/settings", json=settings)).raise_for_status()
                    (await api.post(path + "/start", headers=self.key())).raise_for_status()
                    while (final := (await api.get(path)).raise_for_status().json())["status"] == "running":
                        await PAUSE(0.01)
                    return final

    async def test_scenario_endpoint_and_snapshot_share_max_bargaining_turns_and_dialogue_limit(self):
        cases = [
            (None, 5, 15),
            ({"max_rounds": 8, "bargaining_order": "round_robin"}, 8, 18),
            ({"max_rounds": 12, "bargaining_order": "dynamic"}, 12, 22),
        ]
        for game_options, expected_turns, expected_messages in cases:
            with self.subTest(game_options=game_options), tempfile.TemporaryDirectory() as directory:
                app = create_app(
                    runs_dir=Path(directory),
                    images=False,
                    embedding_base_url="",
                    game_options=game_options,
                )
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    public = (await api.get("/api/v1/scenario")).raise_for_status().json()
                    draft = (await api.post(ROOT, headers=self.key())).raise_for_status().json()
                    snapshot_scenario = draft["scenario"]

                    self.assertEqual(public["max_bargaining_turns"], expected_turns)
                    self.assertEqual(snapshot_scenario["max_bargaining_turns"], expected_turns)
                    self.assertEqual(public["max_dialogue_messages"], expected_messages)
                    self.assertEqual(snapshot_scenario["max_dialogue_messages"], expected_messages)

        for bad_options in (
            {"max_rounds": 0},
            {"max_rounds": -3},
            {"max_rounds": True},
            {"bargaining_order": "random"},
            {"bargaining_order": ""},
        ):
            with self.subTest(bad_options=bad_options), self.assertRaises(ValueError):
                create_app(images=False, embedding_base_url="", game_options=bad_options)

    async def test_round_robin_with_more_than_five_bargaining_turns_wraps_without_index_error(self):
        turn = 0

        def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            # Address a non-sequential role to confirm round_robin ignores addressee jumps.
            addressed = "city_residents" if role != "city_residents" else "city_administration"
            return _turn_reply(role, speech=f"Ход {turn} стороны {role}.", voting=voting, addressed_to=addressed)

        final = await self.run_game(reply, game_options={"max_rounds": 8, "bargaining_order": "round_robin"})
        self.assertEqual(final["status"], "completed", final.get("error"))
        negotiation = [row for row in final["messages"] if row["phase"] == "negotiation"]
        self.assertEqual(len(negotiation), 8)
        self.assertEqual([row["role_id"] for row in negotiation], ROLE_ORDER + ROLE_ORDER[:3])
        self.assertEqual(len(final["messages"]), 18)
        self.assertEqual(len(final["messages"]), final["scenario"]["max_dialogue_messages"])

    async def test_dynamic_order_with_more_than_five_turns_follows_addressee_caps_pairs_and_prevents_starvation(self):
        turn = 0
        targets = {
            "city_administration": "city_residents",
            "city_residents": "city_administration",
            "industrial_holding": "city_administration",
            "regional_government": "industrial_holding",
            "environmental_ngo": "industrial_holding",
        }

        def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            return _turn_reply(role, speech=f"Ход {turn} стороны {role}.", voting=voting, addressed_to=targets[role])

        final = await self.run_game(reply, game_options={"max_rounds": 8, "bargaining_order": "dynamic"})
        self.assertEqual(final["status"], "completed", final.get("error"))
        negotiation = [row for row in final["messages"] if row["phase"] == "negotiation"]
        speakers = [row["role_id"] for row in negotiation]
        self.assertEqual(speakers, [
            "city_administration",
            "city_residents",
            "industrial_holding",
            "regional_government",
            "environmental_ngo",
            "city_administration",
            "city_residents",
            "industrial_holding",
        ])
        self.assertEqual(len(final["messages"]), 18)
        self.assertEqual(len(final["messages"]), final["scenario"]["max_dialogue_messages"])

    async def test_long_bargaining_early_exit_uses_exact_kopeck_funding(self):
        answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=140, comfort_money=180, max_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=60, comfort_money=90, max_money=90, tax_relief=False)

        cases = [
            # 50 000 ₽ deficit (was wrongly ignored by the old 100 000 ₽ tolerance) -> must not exit early.
            ("deficit_50k", {"city_administration": 10, "industrial_holding": 169.95, "regional_government": 90}, 12),
            # 1 kopeck deficit -> must not exit early.
            ("deficit_1_kopeck",
             {"city_administration": 10, "industrial_holding": 169.99999999, "regional_government": 90}, 12),
            # Exact 270M in kopecks with float-tricky fractions -> exits early after 2 * num_players = 10 turns.
            ("exact_kopecks",
             {"city_administration": 5.0000002, "industrial_holding": 175.0000064,
              "regional_government": 89.9999934}, 10),
        ]
        for label, pledges, expected_negotiation_turns in cases:
            with self.subTest(case=label):
                turn = 0

                def reply(request, current_pledges=pledges):
                    nonlocal turn
                    turn += 1
                    body = json.loads(request.content)
                    role = body["model"]
                    voting = is_voting_request(body)
                    return _turn_reply(
                        role,
                        speech=f"Ход {turn} ({label}) стороны {role}.",
                        voting=voting,
                        contribution=current_pledges.get(role),
                    )

                final = await self.run_game(
                    reply,
                    game_options={"max_rounds": 12, "bargaining_order": "round_robin"},
                    answers=answers,
                )
                self.assertEqual(final["status"], "completed", final.get("error"))
                negotiation = [row for row in final["messages"] if row["phase"] == "negotiation"]
                self.assertEqual(len(negotiation), expected_negotiation_turns)

    async def test_default_config_runs_five_round_robin_turns_ignoring_addressee_jumps(self):
        turn = 0

        def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            addressed = "city_residents" if role != "city_residents" else "city_administration"
            return _turn_reply(role, speech=f"Ход {turn} стороны {role}.", voting=voting, addressed_to=addressed)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        negotiation = [row for row in final["messages"] if row["phase"] == "negotiation"]
        self.assertEqual([row["role_id"] for row in negotiation], ROLE_ORDER)
        self.assertEqual(len(final["messages"]), 15)

    async def test_persisted_draft_syncs_scenario_metadata_after_config_change(self):
        turn = 0

        def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            return _turn_reply(role, speech=f"Ход {turn} стороны {role}.", voting=voting)

        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            app_before = create_app(runs_dir=Path(directory), images=False, embedding_base_url="")
            async with (
                app_before.router.lifespan_context(app_before),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app_before), base_url="http://city.test") as api1,
            ):
                created = (await api1.post(ROOT, headers=self.key())).raise_for_status()
                path = created.headers["Location"]
                cookies = dict(api1.cookies)
                self.assertEqual(created.json()["scenario"]["max_bargaining_turns"], 5)
                self.assertEqual(created.json()["scenario"]["max_dialogue_messages"], 15)
                (await api1.put(path + "/settings", json={"mode": "automatic"})).raise_for_status()

            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(15):
                app_after = create_app(
                    runs_dir=Path(directory),
                    model_factory=partial(fixture_model, provider),
                    images=False,
                    embedding_base_url="",
                    game_options={"max_rounds": 8, "bargaining_order": "round_robin"},
                )
                async with (
                    app_after.router.lifespan_context(app_after),
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_after),
                        base_url="http://city.test",
                        cookies=cookies,
                    ) as api2,
                ):
                    public = (await api2.get("/api/v1/scenario")).raise_for_status().json()
                    reloaded = (await api2.get(path)).raise_for_status().json()
                    self.assertEqual(public["max_bargaining_turns"], 8)
                    self.assertEqual(public["max_dialogue_messages"], 18)
                    self.assertEqual(reloaded["scenario"]["max_bargaining_turns"], 8)
                    self.assertEqual(reloaded["scenario"]["max_dialogue_messages"], 18)

                    (await api2.post(path + "/start", headers=self.key())).raise_for_status()
                    while (final := (await api2.get(path)).raise_for_status().json())["status"] == "running":
                        await PAUSE(0.01)

        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(final["scenario"]["max_bargaining_turns"], 8)
        self.assertEqual(final["scenario"]["max_dialogue_messages"], 18)
        negotiation = [row for row in final["messages"] if row["phase"] == "negotiation"]
        self.assertEqual(len(negotiation), 8)
        self.assertEqual(len(final["messages"]), 18)
