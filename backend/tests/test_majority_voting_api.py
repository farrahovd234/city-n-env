"""HTTP API tests for majority protocol acceptance, abstain votes, red-line enforcement, and all 8 outcomes."""

import asyncio
from copy import deepcopy
from functools import partial
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from consequences_model.catalog import OUTCOMES
from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES


ROOT = "/api/v1/games"
FULL_PLEDGES = {
    "city_administration": 10,
    "industrial_holding": 170,
    "regional_government": 90,
    "city_residents": 0,
    "environmental_ngo": 0,
}
DEFICIT_PLEDGES = {**FULL_PLEDGES, "industrial_holding": 120}
ALL_FOR = {role: "for" for role in FULL_PLEDGES}
FULL_CONDITIONS = {
    "city_administration": [
        {"lever_id": "water_supply", "value_json": "true"},
        {"lever_id": "tariffs_freeze", "value_json": "true"},
    ],
    "industrial_holding": [
        {"lever_id": "plant_mode", "value_json": "70%"},
        {"lever_id": "timeline", "value_json": "36"},
    ],
    "regional_government": [{"lever_id": "tax_relief", "value_json": "true"}],
    "environmental_ngo": [{"lever_id": "open_sensors", "value_json": "true"}],
}


def flexible_answers():
    """Questionnaire answers whose per-role red lines remain met at 10 + 120 + 90 = 220M (50M deficit)."""
    answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
    answers["city_administration"].update(
        water_supply=True,
        comfort_money=10,
        max_money=10,
        tariffs_freeze=True,
        holding_demand="не менее 120–140 млн ₽",
        region_demand="не менее 70–90 млн ₽",
    )
    answers["industrial_holding"].update(
        start_money=120,
        comfort_money=120,
        max_money=180,
        plant_mode="70%",
        timeline=36,
        tax_relief=True,
        protest_moratorium=False,
        guilt="shared",
    )
    answers["regional_government"].update(
        start_money=90,
        comfort_money=90,
        max_money=90,
        tax_relief=True,
        holding_min="не менее 120 млн ₽",
        timeline=36,
        guilt="shared",
    )
    answers["city_residents"].update(
        tariffs_freeze=True,
        water_supply=True,
        open_sensors=True,
        protest_moratorium=False,
        timeline=36,
    )
    answers["environmental_ngo"].update(
        open_sensors=True,
        plant_mode="70%",
        timeline=36,
        guilt="shared",
    )
    return answers


def vote_enum(body: dict) -> list[str]:
    return body["tools"][0]["function"]["parameters"]["properties"]["vote"]["enum"]


def make_reply(*, pledges=FULL_PLEDGES, votes=ALL_FOR, conditions=FULL_CONDITIONS, on_vote=None):
    def reply(request):
        body = json.loads(request.content)
        role = body["model"]
        voting = is_voting_request(body)
        if voting and on_vote is not None:
            on_vote(role, body)
        return player_turn_reply(
            role,
            speech=f"Реплика {role} на заседании.",
            voting=voting,
            vote=votes[role],
            contribution=pledges[role],
            conditions=conditions.get(role, []),
        )

    return reply


class MajorityVotingAPITests(unittest.IsolatedAsyncioTestCase):
    async def run_game(self, answers, reply):
        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(10):
                app = create_app(
                    runs_dir=directory,
                    model_factory=partial(fixture_model, provider),
                    images=False,
                    embedding_base_url="",
                )
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    created = (await api.post(ROOT, headers={"Idempotency-Key": uuid4().hex})).raise_for_status()
                    path = created.headers["Location"]
                    saved = (await api.put(
                        f"{path}/settings", json={"mode": "manual", "answers": answers}
                    )).raise_for_status().json()
                    (await api.post(f"{path}/start", headers={"Idempotency-Key": uuid4().hex})).raise_for_status()
                    while (final := (await api.get(path)).raise_for_status().json())["status"] == "running":
                        await PAUSE(0.01)
                    return saved, final

    async def test_majority_accepts_deficit_protocol_with_abstain_and_model_choice(self):
        votes_by_role = {
            "city_administration": "abstain",
            "industrial_holding": "for",
            "regional_government": "for",
            "city_residents": "for",
            "environmental_ngo": "against",
        }
        llm_voters, vote_enums, voting_prompts = [], [], []

        def record_vote(role, body):
            llm_voters.append(role)
            vote_enums.append(vote_enum(body))
            voting_prompts.append("\n".join(msg["content"] for msg in body["messages"]))

        saved, final = await self.run_game(
            flexible_answers(),
            make_reply(pledges=DEFICIT_PLEDGES, votes=votes_by_role, on_vote=record_vote),
        )
        self.assertEqual(final["status"], "completed", final.get("error"))

        # Strategy describes majority voting and does not force 'against' on budget deficit.
        for role in saved["settings"]["roles"]:
            self.assertIn("3 из 5", role["strategy"])
            self.assertIn("abstain", role["strategy"])
            self.assertNotIn("Если смета не закрыта", role["strategy"])

        # All 5 roles kept their LLM vote call despite the 50M budget deficit.
        self.assertEqual(llm_voters, list(DEFICIT_PLEDGES))
        self.assertTrue(all(enum == ["for", "against", "abstain"] for enum in vote_enums), vote_enums)
        for prompt in voting_prompts:
            self.assertIn("3 из 5", prompt)
            self.assertNotIn("единогласно", prompt.casefold())
            self.assertNotIn("При дефиците или нарушении", prompt)

        # 3 for + 1 abstain + 1 against => accepted despite 50M deficit; deficit + abstain propagate to consequences v4.
        self.assertEqual(final["protocol_status"], "accepted")
        self.assertEqual(final["vote_summary"], {
            "for": 3,
            "against": 1,
            "abstain": 1,
            "votes": [{"role_id": role, "vote": vote} for role, vote in votes_by_role.items()],
        })
        self.assertEqual(final["result"]["basis"], "accepted_protocol")
        self.assertEqual(final["result"]["model_version"], 4)
        self.assertEqual(final["result"]["executed_rub"], 215_000_000)
        self.assertEqual(final["result"]["commissioning_month"], 60)
        self.assertEqual(final["result"]["outcome_title"], "Долгострой")

    async def test_forced_against_triggers_only_on_violated_role_red_lines_not_deficit(self):
        answers = flexible_answers()
        answers["environmental_ngo"]["open_sensors"] = False
        # city_residents still requires open_sensors=True; NGO keeps open_sensors=False in the protocol.
        conditions = {**FULL_CONDITIONS, "environmental_ngo": [{"lever_id": "open_sensors", "value_json": "false"}]}
        llm_voters = []

        _, final = await self.run_game(
            answers,
            make_reply(pledges=DEFICIT_PLEDGES, conditions=conditions, on_vote=lambda role, _: llm_voters.append(role)),
        )
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(
            llm_voters,
            ["city_administration", "industrial_holding", "regional_government", "environmental_ngo"],
        )
        self.assertEqual(final["protocol_status"], "accepted")
        self.assertEqual(final["vote_summary"]["for"], 4)
        self.assertEqual(final["vote_summary"]["against"], 1)
        self.assertEqual(final["vote_summary"]["abstain"], 0)
        votes_map = {row["role_id"]: row["vote"] for row in final["vote_summary"]["votes"]}
        self.assertEqual(votes_map["city_residents"], "against")
        self.assertEqual(final["result"]["basis"], "accepted_protocol")
        self.assertEqual(final["result"]["executed_rub"], 220_000_000)
        self.assertEqual(final["result"]["commissioning_month"], 60)

    async def test_two_for_and_abstentions_reject_protocol(self):
        votes_by_role = {
            "city_administration": "for",
            "industrial_holding": "for",
            "regional_government": "abstain",
            "city_residents": "abstain",
            "environmental_ngo": "against",
        }
        _, final = await self.run_game(flexible_answers(), make_reply(votes=votes_by_role))
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(final["protocol_status"], "rejected")
        self.assertEqual(final["vote_summary"]["for"], 2)
        self.assertEqual(final["vote_summary"]["against"], 1)
        self.assertEqual(final["vote_summary"]["abstain"], 2)
        self.assertEqual(final["result"]["basis"], "no_agreement")
        self.assertEqual(final["result"]["outcome_title"], "Каждый сам за себя")

    async def test_all_eight_consequences_outcomes_are_reachable_through_http_api(self):
        cases = [
            ("Открытая река", FULL_PLEDGES, ALL_FOR, "accepted", "accepted_protocol", 36),
            ("Чистая вода, закрытые данные", FULL_PLEDGES, {**ALL_FOR, "environmental_ngo": "abstain"},
             "accepted", "accepted_protocol", 36),
            ("Компромисс", FULL_PLEDGES, {**ALL_FOR, "city_residents": "abstain"},
             "accepted", "accepted_protocol", 36),
            ("Долгострой", DEFICIT_PLEDGES, ALL_FOR, "accepted", "accepted_protocol", 60),
            ("Недострой", FULL_PLEDGES, {**ALL_FOR, "industrial_holding": "against"},
             "accepted", "accepted_protocol", None),
            ("Решили без жителей", FULL_PLEDGES,
             {**ALL_FOR, "city_residents": "against", "environmental_ngo": "abstain"},
             "accepted", "accepted_protocol", 36),
            ("Каждый сам за себя", FULL_PLEDGES,
             {"city_administration": "for", "industrial_holding": "for",
              "regional_government": "against", "city_residents": "against", "environmental_ngo": "against"},
             "rejected", "no_agreement", None),
            ("Застой", FULL_PLEDGES,
             {"city_administration": "against", "industrial_holding": "against",
              "regional_government": "for", "city_residents": "for", "environmental_ngo": "abstain"},
             "rejected", "no_agreement", None),
        ]
        self.assertEqual({row[0] for row in cases}, {item["name"] for item in OUTCOMES.values()})

        seen = set()
        for expected_title, pledges, votes_by_role, expected_status, expected_basis, expected_month in cases:
            with self.subTest(outcome=expected_title):
                _, final = await self.run_game(
                    flexible_answers(),
                    make_reply(pledges=pledges, votes=votes_by_role),
                )
                self.assertEqual(final["status"], "completed", final.get("error"))
                self.assertEqual(final["protocol_status"], expected_status)
                self.assertEqual(final["result"]["basis"], expected_basis)
                self.assertEqual(final["result"]["model_version"], 4)
                self.assertEqual(final["result"]["outcome_title"], expected_title)
                self.assertEqual(final["result"]["commissioning_month"], expected_month)
                seen.add(final["result"]["outcome_title"])
                if expected_title == "Открытая река":
                    herald = final["result"]["herald_text"]
                    self.assertIn("Жители и экологи поддержали протокол на голосовании.", herald)
                    self.assertIn("Доверие к администрации восстановлено.", herald)
                    self.assertIn("Негатив к холдингу снижен до 60% и ниже.", herald)
                    self.assertIn("Рабочие места сохранены.", herald)
        self.assertEqual(len(seen), 8)
