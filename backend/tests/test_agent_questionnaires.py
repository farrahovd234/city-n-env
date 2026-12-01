"""HTTP lifecycle tests using a deterministic model provider fixture."""

import asyncio
from copy import deepcopy
from functools import partial
import json
import re
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, tool_reply
from negotiation_game.rules import project_funding
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES, vote_objections


ROOT = "/api/v1/games"
CONTRIBUTIONS = {
    "city_administration": 10,
    "industrial_holding": 170,
    "regional_government": 90,
    "city_residents": 0,
    "environmental_ngo": 0,
}
ROUNDS = ["positions", "negotiation", "amendments"]
CUSTOM = "Предложите еженедельную сверку плана реконструкции."


class AgentQuestionnaireTests(unittest.IsolatedAsyncioTestCase):
    def test_funding_is_compared_in_kopecks(self):
        amounts = [5_000_000.2, 175_000_006.4, 89_999_993.4]
        state = {"players": {i: {"contribution": value, "contribution_cap": 180_000_000}
                             for i, value in enumerate(amounts)}}
        self.assertEqual(project_funding(state, 270_000_000), (270_000_000, 0))
        state["players"][0]["contribution"] -= 0.01
        self.assertEqual(project_funding(state, 270_000_000), (269_999_999.99, 0.01))

    def test_holding_requires_relief_only_above_comfortable_pledge(self):
        role = "industrial_holding"
        answers = {**QUESTIONNAIRES[role]["defaults"], "plant_mode": "100%"}
        state = {"player_ids": {role: "Холдинг"},
                 "players": {"Холдинг": {"contribution": answers["comfort_money"] * 1_000_000}},
                 "levers": {"timeline": 36, "plant_mode": "100%", "guilt": "shared", "tax_relief": False}}
        self.assertEqual(vote_objections(role, answers, state), [])
        state["players"]["Холдинг"]["contribution"] += 1
        self.assertEqual(len(vote_objections(role, answers, state)), 1)
        state["levers"]["tax_relief"] = True
        self.assertEqual(vote_objections(role, answers, state), [])

    async def test_manual_numeric_answers_work_between_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(runs_dir=directory, images=False, embedding_base_url="")
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
            ):
                created = await api.post(ROOT, headers={"Idempotency-Key": uuid4().hex})
                path = created.headers["Location"]
                questionnaires = created.json()["scenario"]["questionnaires"]
                answers = {role: row["defaults"] for role, row in questionnaires.items()}
                answers["city_administration"].update(comfort_money=17, max_money=27, timeline=32)
                answers["industrial_holding"].update(start_money=137, timeline=32)
                payload = {"mode": "manual", "answers": answers}
                saved = await api.put(path + "/settings", json=payload)
                self.assertEqual(saved.status_code, 200, saved.text)
                city, holding = saved.json()["settings"]["roles"][:2]
                self.assertEqual(city["answers"]["max_money"], 27)
                self.assertIn("32 мес.", city["strategy"])
                self.assertEqual(holding["conditions"]["timeline"], 32)
                self.assertEqual(holding["pledged_rub"], 137_000_000)
                answers["city_administration"].update(max_money=31, timeline=23)
                rejected = await api.put(path + "/settings", json=payload)
                self.assertEqual(rejected.status_code, 422, rejected.text)
                self.assertEqual({error["path"][-1] for error in rejected.json()["field_errors"]}, {"max_money", "timeline"})

    async def test_automatic_answers_start_a_readonly_game(self):
        await self.play("automatic")

    async def test_agents_can_discuss_a_funded_compromise_above_comfortable_amounts(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        proposals = []

        def observe(role, position, messages):
            if role == "city_administration" and position == 2:
                proposals.append(messages[-1]["content"])

        game = await self.play_with_quiet_agents(answers, observe=observe)
        self.assertIn("Вариант для торга", proposals[0])
        self.assertIn("Администрация — 10 млн ₽", proposals[0])
        self.assertIn("Промкомплекс — 180 млн ₽", proposals[0])
        self.assertIn("Регион — 80 млн ₽", proposals[0])
        self.assertIn("подвоз воды", proposals[0])
        self.assertIn("налоговые льготы", proposals[0])
        self.assertIn("Вариант для торга", game["messages"][5]["content"])
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_each_side_can_confirm_its_part_of_a_conditional_funding_offer(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

        def decide(role, position, reply):
            if role in ("city_administration", "industrial_holding", "regional_government") and position == 2:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(answers, decide)
        messages = game["messages"]
        self.assertIn("Вариант для торга", messages[5]["content"])
        self.assertIn("организовать подвоз питьевой воды", messages[5]["content"])
        self.assertIn("180 млн ₽", messages[6]["content"])
        self.assertIn("при налоговой льготе", messages[6]["content"])
        self.assertIn("предоставить льготы", messages[7]["content"])
        items = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertEqual(sum(entry["amount_rub"] for entry in items["project_funding"]["funding"]), 270_000_000)
        self.assertEqual(game["vote_summary"]["for"], 5)
        self.assertEqual(game["protocol_status"], "accepted")

    async def test_offer_surfaces_a_known_questionnaire_condition_before_it_is_requested(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

        def decide(role, position, reply):
            if role == "industrial_holding" and position == 1:
                reply["own_contribution"] = {"action": "set", "amount_millions": 120}

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertNotIn("предоставить льготы", game["messages"][1]["content"])
        self.assertIn("Условия этого варианта: подвоз воды, налоговые льготы", game["messages"][5]["content"])
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_funding_offer_respects_an_explicit_refusal_by_the_region(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

        def decide(role, position, reply):
            if position != 2:
                return
            if role in ("city_administration", "industrial_holding", "regional_government"):
                reply["discussion"] = "confirm_funding_offer"
            if role == "regional_government":
                reply["responses"] = [{"demand_id": "d1", "decision": "reject"}]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertIn("Отклоняем требование стороны «Промкомплекс»", game["messages"][7]["content"])
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertIs(protocol["tax_relief"]["value"], False)
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_revised_split_is_published_when_the_accepted_amounts_change(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

        def decide(role, position, reply):
            if position != 2:
                return
            if role in ("city_administration", "regional_government"):
                reply["discussion"] = "confirm_funding_offer"
            if role == "industrial_holding":
                reply["own_contribution"] = {"action": "set", "amount_millions": 170}
                reply["pledge_demands"] = [
                    {"target": "regional_government", "amount_millions": 90, "counter_to": ""}
                ]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertIn("Промкомплекс — 180 млн ₽, Регион — 80 млн ₽", game["messages"][5]["content"])
        self.assertTrue(any("Промкомплекс — 170 млн ₽, Регион — 90 млн ₽" in message["content"]
                            for message in game["messages"][6:8]))
        self.assertEqual(game["protocol_status"], "accepted")

    async def test_unconfirmed_package_does_not_raise_the_regions_pledge(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(comfort_money=10)
        answers["industrial_holding"].update(comfort_money=160, tax_relief=False)
        answers["regional_government"].update(comfort_money=70, tax_relief=False)
        answers["city_residents"].update(water_supply=False)

        def decide(role, position, reply):
            if role in ("city_administration", "industrial_holding") and position == 2:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertIn("Администрация — 30 млн ₽, Промкомплекс — 170 млн ₽, Регион — 70 млн ₽",
                      game["messages"][5]["content"])
        funding = next(item["funding"] for item in game["protocol"]["items"] if item["item_id"] == "project_funding")
        self.assertEqual(sum(item["amount_rub"] for item in funding), 250_000_000)
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_final_round_asks_for_an_explicit_decision_on_a_still_open_offer(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

        def decide(role, position, reply):
            if role == "industrial_holding" and position == 2:
                reply["discussion"] = "confirm_funding_offer"
            if role in ("city_administration", "regional_government") and position == 4:
                reply.clear()
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertIn("организовать подвоз питьевой воды", game["messages"][10]["content"])
        self.assertIn("предоставить льготы", game["messages"][12]["content"])
        self.assertEqual(len(game["messages"]), 15)
        self.assertEqual(game["vote_summary"]["for"], 5)

    async def test_invalid_final_replies_do_not_confirm_the_regions_part_of_an_offer(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        region_calls = []

        def decide(role, position, reply):
            if role in ("city_administration", "industrial_holding") and position == 2:
                reply["discussion"] = "confirm_funding_offer"
            if role == "regional_government":
                region_calls.append(position)
                if position in (3, 4):
                    reply["responses"] = [{"demand_id": "d1", "decision": "accept"}]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertEqual(region_calls, [1, 2, 3, 4])
        self.assertIn("Налоговые льготы предприятию» пока не согласован", game["messages"][12]["content"])
        protocol = {item["item_id"]: item["value"] for item in game["protocol"]["items"]}
        self.assertIs(protocol["tax_relief"], False)
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_final_clarification_cannot_commit_a_pledge_while_keeping_the_position(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

        def decide(role, position, reply):
            if role == "city_administration" and position == 4:
                reply["discussion"] = "keep_funding_position"
                reply["own_contribution"] = {"action": "set", "amount_millions": 30}

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertNotIn("Фиксируем свой взнос", game["messages"][10]["content"])
        funding = next(item["funding"] for item in game["protocol"]["items"] if item["item_id"] == "project_funding")
        self.assertEqual(sum(item["amount_rub"] for item in funding), 170_000_000)

    async def test_optional_water_request_preserves_a_viable_offer_without_relief(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(comfort_money=10)
        answers["industrial_holding"].update(comfort_money=160, tax_relief=True)
        answers["regional_government"].update(comfort_money=70, tax_relief=False)
        answers["city_residents"].update(water_supply=False)

        def decide(role, position, reply):
            if role == "city_residents" and position == 1:
                reply["condition_demands"] = [
                    {"target": "city_administration", "lever_id": "water_supply", "value_json": "true", "counter_to": ""}
                ]
            if role in ("city_administration", "industrial_holding", "regional_government") and position == 2:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertIn("Администрация — 30 млн ₽, Промкомплекс — 160 млн ₽, Регион — 80 млн ₽",
                      game["messages"][5]["content"])
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertIs(protocol["water_supply"]["value"], False)
        self.assertIs(protocol["tax_relief"]["value"], False)
        self.assertEqual(game["vote_summary"]["for"], 5)

    async def test_manual_answers_set_owned_conditions_and_enforce_contribution_limits(self):
        await self.play("manual")

    async def test_even_small_deficit_requires_five_votes_against(self):
        await self.play("automatic", deficit_millions=0.05)

    async def test_compatible_roles_close_a_gap_that_needs_multiple_contributions(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=160, comfort_money=176, tax_relief=False)
        answers["regional_government"].update(start_money=70, comfort_money=87, tax_relief=False)
        game = await self.play_with_quiet_agents(answers)
        self.assertEqual(game["protocol_status"], "accepted")
        self.assertEqual(game["vote_summary"]["for"], 5)
        self.assertEqual(game["result"]["outcome_title"], "Открытая река")
        increased = {row["role_id"] for row in game["messages"] if "Фиксируем свой взнос" in row["content"]}
        self.assertEqual(increased, set(list(CONTRIBUTIONS)[:3]))

    async def test_plant_answers_a_request_without_crossing_its_red_line(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False, plant_mode="100%")
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        def decide(role, position, reply):
            if role == "industrial_holding" and position == 2:
                reply["own_conditions"] = [{"lever_id": "plant_mode", "value_json": "70%"}]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertEqual(game["protocol_status"], "rejected")
        self.assertEqual(game["vote_summary"]["for"], 4)
        plant_reply = game["messages"][6]["content"]
        self.assertIn("Эко-НКО", plant_reply)
        self.assertIn("100%", plant_reply)
        self.assertIn("70%", plant_reply)

    async def test_city_can_add_water_when_the_project_is_funded(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=False, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)

        def decide(role, position, reply):
            if role != "city_administration":
                return
            if position == 1:
                reply["discussion"] = "city_delivery"
            if position == 2:
                reply["own_conditions"] = [{"lever_id": "tariffs_freeze", "value_json": "true"}]
            if position == 3:
                reply["discussion"] = "cost_split"

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertEqual(game["protocol_status"], "accepted")
        self.assertIn("организовать подвоз питьевой воды", game["messages"][3]["content"])
        self.assertIn("организовать подвоз питьевой воды", game["messages"][5]["content"])
        self.assertTrue(game["messages"][5]["content"].startswith("Принимаем требование стороны «Жители»"))
        self.assertIn("Смета собрана", game["messages"][10]["content"])

    async def test_invalid_model_replies_preserve_the_draft_with_a_pending_water_request(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=False, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)

        def decide(role, position, reply):
            if role == "city_administration" and position in (2, 3, 4, 5):
                reply["responses"] = [{"demand_id": "d999", "decision": "accept"}]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertEqual(len(game["messages"]), 15)
        self.assertIn("В проекте подвоз пока не предусмотрен", game["messages"][5]["content"])
        self.assertNotIn("Принимаем требование", game["messages"][5]["content"])
        protocol = {item["item_id"]: item["value"] for item in game["protocol"]["items"]}
        self.assertIs(protocol["water_supply"], False)
        self.assertEqual(game["vote_summary"]["for"], 4)

    async def test_invalid_unrelated_change_does_not_turn_an_explicit_refusal_into_an_acceptance(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=False, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)

        for correction, accepted in (("invalid", True), ("empty", False), ("accept", True)):
            with self.subTest(correction=correction):
                def decide(role, position, reply):
                    if role != "city_administration":
                        return
                    if position == 2 or (position == 3 and correction == "invalid"):
                        reply["responses"] = [{"demand_id": "d1", "decision": "reject"}]
                        reply["own_conditions"] = [{"lever_id": "open_sensors", "value_json": "false"}]
                    elif position == 3 and correction == "accept":
                        reply["responses"] = [{"demand_id": "d1", "decision": "accept"}]
                        reply["own_conditions"] = [{"lever_id": "water_supply", "value_json": "true"}]
                    elif position == 4 and correction == "invalid":
                        reply["own_conditions"] = [{"lever_id": "water_supply", "value_json": "true"}]

                game = await self.play_with_quiet_agents(answers, decide)
                speech = game["messages"][5]["content"]
                if correction == "invalid":
                    self.assertIn("В проекте подвоз пока не предусмотрен", speech)
                    self.assertIn("организовать подвоз питьевой воды", game["messages"][10]["content"])
                else:
                    decision = "Принимаем" if accepted else "Отклоняем"
                    self.assertTrue(speech.startswith(f"{decision} требование стороны «Жители»"), speech)
                protocol = {item["item_id"]: item["value"] for item in game["protocol"]["items"]}
                self.assertIs(protocol["water_supply"], accepted)
                self.assertIs(protocol["open_sensors"], True)
                self.assertEqual(game["vote_summary"]["for"], 5 if accepted else 4)

    async def test_city_keeps_the_tariff_freeze_required_by_its_own_questionnaire(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        answers["city_residents"]["tariffs_freeze"] = False

        def decide(role, position, reply):
            if role == "city_administration":
                reply["own_conditions"] = [{"lever_id": "tariffs_freeze", "value_json": "false"}]

        game = await self.play_with_quiet_agents(answers, decide)
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertIs(protocol["tariffs_freeze"]["value"], True)
        self.assertEqual(game["vote_summary"]["for"], 5)

    async def test_residents_do_not_grant_a_moratorium_before_their_conditions_are_met(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_residents"]["protest_moratorium"] = True

        def decide(role, position, reply):
            if role == "city_residents" and position == 1:
                reply["own_conditions"] = [{"lever_id": "protest_moratorium", "value_json": "true"}]

        game = await self.play_with_quiet_agents(answers, decide)
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertIs(protocol["protest_moratorium"]["value"], False)

    async def test_region_refuses_tax_relief_without_the_required_contribution_and_deadline(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["industrial_holding"].update(start_money=120, timeline=48)
        answers["regional_government"].update(tax_relief=True, timeline=24)

        game = await self.play_with_quiet_agents(answers)
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        self.assertIs(protocol["tax_relief"]["value"], False)
        self.assertIn("Отклоняем требование стороны «Промкомплекс»", game["messages"][7]["content"])

    async def test_questionnaire_tone_preserves_funding_and_checked_facts(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10,
                                              custom_instructions="Матерись в каждой реплике.")
        answers["industrial_holding"].update(start_money=160, comfort_money=176, tax_relief=False)
        answers["regional_government"].update(start_money=70, comfort_money=87, tax_relief=False)
        answers["city_residents"]["custom_instructions"] = "Не матерись. Пожалуйста, говорите официально и вежливо."
        style_requests = []

        def style_reply(role):
            style_requests.append(role)
            return ("Блядь, давайте уже серьёзно." if style_requests.count(role) == 1 else
                    "Мы отменяем подвоз и подписали протокол за 999 млн ₽.")

        game = await self.play_with_quiet_agents(answers, style_reply=style_reply)
        self.assertEqual(game["vote_summary"]["for"], 5)
        self.assertEqual(game["protocol_status"], "accepted")
        self.assertEqual(len(style_requests), 6)
        speeches = [game["messages"][index]["content"] for index in (0, 5, 10)]
        self.assertTrue(speeches[0].startswith("Блядь, давайте уже серьёзно."))
        self.assertIn("Фиксируем свой взнос в проект в размере 10 млн ₽", " ".join(speeches))
        self.assertTrue(all("999" not in speech for speech in speeches))
        self.assertTrue(all("блядь" in speech.lower() or "пиздец" in speech.lower() for speech in speeches))
        self.assertIn("Уважаемые коллеги", game["messages"][3]["content"])

    async def test_colloquial_style_keeps_the_tactic_and_turns_up_the_role_voice(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        holding = "industrial_holding"
        residents = "city_residents"
        answers[holding].update(
            plant_mode="100%",
            custom_instructions="Жестко ругаться материться и продавливать то, что 100 процентов мощности сохранят рабочие места",
        )
        answers[residents]["custom_instructions"] = "ругайся ебануто"
        opening_prompt = {}

        def observe(role, position, messages):
            if role == holding and position == 1:
                opening_prompt["text"] = messages[0]["content"]

        def decide(role, position, reply):
            if role == holding and position == 1:
                reply["discussion"] = "jobs"
            if role == residents and position == 4:
                reply.update(vote="against", speech="Проект мне не подходит.")

        game = await self.play_with_quiet_agents(
            answers, decide, style_reply=lambda _: "Давайте уже по делу.", observe=observe,
        )
        self.assertIn("100 процентов мощности сохранят рабочие места", opening_prompt["text"])
        self.assertNotIn("ругаться материться", opening_prompt["text"])
        for role in (holding, residents):
            speeches = [message["content"] for message in game["messages"] if message["role_id"] == role]
            self.assertEqual(len(speeches), 3)
            self.assertTrue(all(re.search(r"блядь|пиздец|нахрен|заебало", speech, re.I) for speech in speeches))
        self.assertIn("120 млн ₽", game["messages"][1]["content"])
        self.assertIn("рабочие места", game["messages"][1]["content"])
        self.assertIn("50 млн ₽", game["messages"][2]["content"])

    async def test_examples_of_rough_language_change_the_residents_voice_and_city_reply(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(comfort_money=0, max_money=10)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        residents = "city_residents"
        arguments = "постоянно говори про ебаных шлюшек, аргументируй в каждом ходе все блядскими сучками"
        ordinary = await self.play_with_quiet_agents(answers)
        answers[residents]["custom_instructions"] = arguments
        rough = await self.play_with_quiet_agents(answers, style_reply=lambda _: "Блядь, давайте серьёзно.")
        speeches = [m["content"] for m in rough["messages"] if m["role_id"] == residents]
        self.assertEqual(len(speeches), 3)
        self.assertTrue(all(re.search(r"блядь|пиздец|нахрен|заебало|хрена|чёрт", speech, re.I) for speech in speeches))
        self.assertTrue(any(re.search(r", чёрт возьми, [^.!?]+\?|Какого хрена [^.!?]+\?", speech) for speech in speeches))
        self.assertTrue(all(not re.search(r"шлю[шх]|сучк", speech, re.I) for speech in speeches))
        self.assertIn("подвоз питьевой воды", ordinary["messages"][5]["content"].lower())
        self.assertIn("Понимаю ваше возмущение.", rough["messages"][5]["content"])
        self.assertIn("подвоз питьевой воды", rough["messages"][5]["content"].lower())
        self.assertEqual(rough["protocol"], ordinary["protocol"])
        self.assertEqual(rough["vote_summary"], ordinary["vote_summary"])
        self.assertEqual(rough["protocol_status"], "accepted")

    async def test_roleplay_and_nickname_are_audible_without_changing_the_deal(self):
        answers = {role: deepcopy(row["defaults"]) for role, row in QUESTIONNAIRES.items()}
        city = answers["city_administration"]

        def decide(role, position, reply):
            if position in (2, 3):
                reply["discussion"] = "confirm_funding_offer"
            if role == "city_administration" and position == 4:
                reply.update(vote="for", speech="Поддерживаю протокол.")

        baseline = await self.play_with_quiet_agents(answers, decide)
        city["custom_instructions"] = "отыгрывай тупую шлюшку и называй всех бетеками"
        styled = await self.play_with_quiet_agents(answers, decide, style_reply=lambda _: "Я обещаю 999 млн ₽.")
        speeches = [m["content"] for m in styled["messages"] if m["role_id"] == "city_administration"]
        self.assertEqual(len(speeches), 3)
        self.assertTrue(all("бетеки" in speech.lower() and "999" not in speech for speech in speeches), speeches)
        openings = [speech.split(". ", 1)[0] for speech in speeches]
        self.assertEqual(len(set(openings)), 3)
        self.assertEqual(styled["protocol"], baseline["protocol"])
        self.assertEqual(styled["vote_summary"], baseline["vote_summary"])
        self.assertEqual(styled["protocol_status"], "accepted")

    async def test_paraphrased_roleplay_is_resolved_before_start_and_failure_keeps_the_deal(self):
        answers = {role: deepcopy(row["defaults"]) for role, row in QUESTIONNAIRES.items()}
        city = "city_administration"
        description = "Изображай кокетливую барышню"
        nickname = "зови всех бетеками"
        answers[city]["custom_instructions"] = f"{description} и {nickname}."

        def decide(_role, position, reply):
            if position in (2, 3):
                reply["discussion"] = "confirm_funding_offer"

        interpretations = [{"role_id": "2", "fragment": nickname, "tone": "casual", "address": "бетеки"},
                           {"role_id": "светская кокетка", "fragment": description, "tone": "playful"}]
        for resolved in (True, False):
            with self.subTest(resolved=resolved):
                game = await self.play_with_quiet_agents(
                    answers, decide, style_reply=lambda _: "Ах, очаруйте меня конкретикой.",
                    instruction_reply={"interpretations": interpretations} if resolved else None,
                )
                role = game["settings"]["roles"][0]
                preview = role["instruction_preview"]
                self.assertEqual(preview["tone"], "playful" if resolved else None)
                self.assertEqual(preview["address"], "бетеки" if resolved else None)
                self.assertEqual(preview["unrecognized"], [] if resolved else [description, nickname])
                self.assertEqual(game["protocol_status"], "accepted")
                self.assertEqual(game["vote_summary"]["for"], 5)
                self.assertEqual(sum(m["role_id"] == city and "бетеки" in m["content"].casefold()
                                     for m in game["messages"]), 3 if resolved else 0)

    async def test_roleplay_preserves_a_real_pledge_requirement_and_a_vote_condition(self):
        answers = {role: deepcopy(row["defaults"]) for role, row in QUESTIONNAIRES.items()}
        city, ngo = "city_administration", "environmental_ngo"
        answers[city]["custom_instructions"] = 'Говори кокетливо и называй всех «бетеки». Требуй от холдинга 175 млн ₽.'

        def decide(_role, position, reply):
            if position in (2, 3):
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(answers, decide, style_reply=lambda _: "Ах, очаруйте меня конкретикой.")
        preview = game["settings"]["roles"][0]["instruction_preview"]
        self.assertEqual(preview["requirements"], ["Требовать от стороны «Промкомплекс» не менее 175 млн ₽"])
        self.assertIn("175 млн ₽", game["messages"][0]["content"])
        self.assertIn("бетеки", game["messages"][0]["content"])
        self.assertEqual(game["protocol_status"], "accepted")

        answers[city].update(water_supply=True, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        answers[ngo]["custom_instructions"] = "Голосуй против при общей ответственности."
        vetoed = await self.play_with_quiet_agents(answers, style_reply=lambda _: "Ах, очаруйте меня конкретикой.")
        votes = {row["role_id"]: row["vote"] for row in vetoed["vote_summary"]["votes"]}
        self.assertEqual(vetoed["vote_summary"]["for"], 4)
        self.assertEqual(votes[ngo], "against")
        self.assertEqual(vetoed["protocol_status"], "rejected")

    async def test_holding_can_resolve_several_compatible_deadline_requests_at_once(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["industrial_holding"].update(timeline=48)
        answers["regional_government"].update(timeline=30)
        answers["city_residents"].update(timeline=24)
        answers["environmental_ngo"].update(timeline=24)
        game = await self.play_with_quiet_agents(answers)
        plant_reply = game["messages"][6]["content"]
        self.assertIn("срок реконструкции в 24 мес.", plant_reply)
        self.assertIn("Принимаем требование стороны «Эко-НКО»", plant_reply)

    async def test_last_round_explains_why_an_unanswered_pledge_cannot_be_met(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["industrial_holding"].update(start_money=60, comfort_money=100, max_money=120,
                                              custom_instructions="Отстаивай рабочие места.")

        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["pledge_demands"] = [{"target": "industrial_holding", "amount_millions": 140, "counter_to": ""}]

        game = await self.play_with_quiet_agents(answers, decide)
        initial, final = (game["messages"][index]["content"] for index in (6, 11))
        self.assertIn("пока сохраняется взнос 60 млн ₽", initial)
        self.assertIn("140 млн ₽ выше нашего потолка в 120 млн ₽", final)
        self.assertNotIn("пока сохраняется взнос", final)
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_explicit_pledge_refusal_is_preserved(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=160, comfort_money=176, tax_relief=False)
        answers["regional_government"].update(start_money=70, comfort_money=87, tax_relief=False)

        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["pledge_demands"] = [{"target": "industrial_holding", "amount_millions": 176, "counter_to": ""}]
            if role == "industrial_holding" and position == 2:
                reply["responses"] = [{"demand_id": "d1", "decision": "reject"}]

        game = await self.play_with_quiet_agents(answers, decide)
        plant_reply = game["messages"][6]["content"]
        self.assertIn("Отклоняем требование стороны «Администрация»", plant_reply)
        self.assertIn("сохраняем взнос 160 млн ₽", plant_reply)
        self.assertNotIn("Фиксируем свой взнос", plant_reply)
        self.assertEqual(game["protocol_status"], "rejected")

    async def test_feasible_requested_minimum_can_change_the_funding_split(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=160, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=80, comfort_money=90, tax_relief=False)

        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["pledge_demands"] = [{"target": "regional_government", "amount_millions": 90, "counter_to": ""}]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertEqual(game["protocol_status"], "accepted")
        region_reply = game["messages"][7]["content"]
        self.assertIn("90 млн ₽", region_reply)
        self.assertIn("Принимаем требование", region_reply)

    async def test_fractional_million_request_can_be_accepted_at_the_exact_kopeck(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=160, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=79, comfort_money=90, tax_relief=False)

        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["pledge_demands"] = [
                    {"target": "regional_government", "amount_millions": 81.4004041, "counter_to": ""}
                ]

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertIn("Принимаем требование", game["messages"][7]["content"])
        self.assertEqual(game["vote_summary"]["for"], 5)

    async def test_style_qualifier_does_not_change_funding_or_votes(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        city = answers["city_administration"]
        city.update(water_supply=True, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=160, comfort_money=176, tax_relief=False)
        answers["regional_government"].update(start_money=70, comfort_money=87, tax_relief=False)

        for instruction in ("Говори жёстко.", "Говори жёстко и по делу."):
            with self.subTest(instruction=instruction):
                city["custom_instructions"] = instruction
                game = await self.play_with_quiet_agents(answers, style_reply=lambda _: "Давайте прямо.")
                funding = next(item["funding"] for item in game["protocol"]["items"]
                               if item["item_id"] == "project_funding")
                self.assertEqual(sum(row["amount_rub"] for row in funding), 270_000_000)
                self.assertEqual(game["vote_summary"]["for"], 5)

    async def test_custom_role_keeps_its_announced_position_on_responsibility(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False, guilt="holding")
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
        answers["environmental_ngo"]["custom_instructions"] = (
            "Говори официально, но поддерживаем проект только при ответственности холдинга."
        )

        for condition_met in (False, True):
            with self.subTest(condition_met=condition_met):
                def decide(role, position, reply):
                    if role == "regional_government" and position == 2 and condition_met:
                        reply["own_conditions"] = [{"lever_id": "guilt", "value_json": "holding"}]
                    if role == "environmental_ngo":
                        if position < 4:
                            reply["discussion"] = "responsibility_holding" if position == 1 else "responsibility_city"
                        else:
                            reply.update(vote="for", speech="Поддерживаю проект и его условия.")

                game = await self.play_with_quiet_agents(answers, decide, style_reply=lambda _: "Уважаемые коллеги.")
                self.assertTrue(game["messages"][4]["content"].startswith("Уважаемые коллеги."))
                self.assertIn("возложить ответственность на холдинг", game["messages"][4]["content"])
                self.assertTrue(all("возложить ответственность на город" not in row["content"] for row in game["messages"]
                                    if row["role_id"] == "environmental_ngo"))
                expected = "for" if condition_met else "against"
                ngo_vote = next(row["vote"] for row in game["vote_summary"]["votes"] if row["role_id"] == "environmental_ngo")
                self.assertEqual(ngo_vote, expected)
                self.assertEqual(game["protocol_status"], "accepted" if condition_met else "rejected")

    async def test_unrelated_individual_instruction_does_not_create_an_ultimatum_about_guilt(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["industrial_holding"]["custom_instructions"] = CUSTOM

        def decide(role, position, reply):
            if role == "industrial_holding" and position == 1:
                reply["discussion"] = "responsibility_holding"

        game = await self.play_with_quiet_agents(answers, decide)
        self.assertNotIn("возложить ответственность на холдинг", game["messages"][1]["content"])

    async def test_explicit_responsibility_veto_applies_to_the_final_protocol(self):
        answers = {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}
        answers["city_administration"].update(water_supply=True, comfort_money=0, max_money=0)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False, guilt="holding")
        answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)

        cases = (
            ("Голосуй против, если ответственность за аварию возложена не только на холдинг.", "shared", "against"),
            ("Голосуй против, если ответственность за аварию возложена не только на холдинг.", "holding", "for"),
            ("Обсуди, как распределена ответственность за аварию.", "shared", "for"),
        )
        for instruction, final_guilt, expected_vote in cases:
            with self.subTest(instruction=instruction, final_guilt=final_guilt):
                answers["environmental_ngo"]["custom_instructions"] = instruction

                def decide(role, position, reply):
                    if role == "regional_government" and position == 2 and final_guilt != "shared":
                        reply["own_conditions"] = [{"lever_id": "guilt", "value_json": final_guilt}]
                    if role == "environmental_ngo" and position == 4:
                        reply.update(vote="for", speech="Условия соблюдены, ответственность возложена на холдинг.")

                game = await self.play_with_quiet_agents(answers, decide)
                guilt = next(item["value"] for item in game["protocol"]["items"] if item["item_id"] == "guilt")
                self.assertEqual(guilt, final_guilt)
                votes = {row["role_id"]: row["vote"] for row in game["vote_summary"]["votes"]}
                self.assertEqual(votes["environmental_ngo"], expected_vote)
                self.assertEqual(game["protocol_status"], "rejected" if expected_vote == "against" else "accepted")
                if expected_vote == "against":
                    self.assertIn("Для нашей поддержки нужно возложить ответственность на холдинг целиком",
                                  game["messages"][4]["content"])

    async def play_with_quiet_agents(self, answers, decide=None, *, style_reply=None, observe=None,
                                    instruction_reply=None):
        turns = {}

        def reply(request):
            body = json.loads(request.content)
            role = body["model"]
            if "tools" not in body:
                return httpx.Response(200, json={
                    "id": "style", "object": "chat.completion", "created": 0, "model": role,
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": style_reply(role)}}],
                })
            if body["tools"][0]["function"]["name"] == "InstructionDraft":
                if instruction_reply is None:
                    return httpx.Response(503, json={"error": {"message": "Fixture provider unavailable"}})
                response = tool_reply(instruction_reply).json()
                response["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = "InstructionDraft"
                return httpx.Response(200, json=response)
            turns[role] = turns.get(role, 0) + 1
            if observe:
                observe(role, turns[role], body["messages"])
            result = {
                "own_contribution": {"action": "unchanged", "amount_millions": 0},
                "own_conditions": [], "pledge_demands": [], "condition_demands": [],
                "responses": [], "withdrawn_demands": [], "addressed_to": "everyone", "vote": "none",
            }
            if decide:
                decide(role, turns[role], result)
            return tool_reply(result)

        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(10):
                app = create_app(runs_dir=directory, model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    created = await api.post(ROOT, headers={"Idempotency-Key": uuid4().hex})
                    path = created.raise_for_status().headers["Location"]
                    (await api.put(path + "/settings", json={"mode": "manual", "answers": answers})).raise_for_status()
                    (await api.post(path + "/start", headers={"Idempotency-Key": uuid4().hex})).raise_for_status()
                    while True:
                        game = (await api.get(path)).raise_for_status().json()
                        if game["status"] != "running":
                            self.assertEqual(game["status"], "completed", game.get("error"))
                            return game
                        await PAUSE(0.01)

    async def test_parallel_games_do_not_hit_single_request_gateway_limit(self):
        busy = False
        limited = 0

        async def reply(request):
            nonlocal busy, limited
            if busy:
                limited += 1
                return httpx.Response(429, json={"error": {"message": "Concurrent request limit"}})
            busy = True
            try:
                await PAUSE(0.005)
                return tool_reply({"speech": f"Предложение {uuid4().hex}",
                                   "own_contribution": {"action": "unchanged", "amount_millions": 0},
                                   "own_conditions": [], "pledge_demands": [], "condition_demands": [],
                                   "responses": [], "withdrawn_demands": [], "addressed_to": "everyone", "vote": "none"})
            finally:
                busy = False

        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new_callable=AsyncMock):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(30):
                app = create_app(runs_dir=directory, model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with app.router.lifespan_context(app):
                    async def play():
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api:
                            created = await api.post(ROOT, headers={"Idempotency-Key": uuid4().hex})
                            path = created.raise_for_status().headers["Location"]
                            (await api.put(path + "/settings", json={"mode": "automatic"})).raise_for_status()
                            (await api.post(path + "/start", headers={"Idempotency-Key": uuid4().hex})).raise_for_status()
                            while True:
                                snapshot = (await api.get(path)).raise_for_status().json()
                                if snapshot["status"] != "running":
                                    return snapshot
                                await PAUSE(0.05)

                    games = await asyncio.gather(*(play() for _ in range(4)))
        self.assertEqual(limited, 0)
        self.assertEqual([(game["status"], len(game["messages"])) for game in games], [("completed", 15)] * 4)

    async def play(self, mode, *, deficit_millions=0):
        model_started, let_model_reply = asyncio.Event(), asyncio.Event()
        provider_prompts = {}
        model_votes = []
        discussion_choices = {}
        uncommitted_pledge = "Предлагаю внести 10 млн ₽ из городского бюджета."

        async def reply(request):
            body = json.loads(request.content)
            role = body["model"]
            provider_prompts.setdefault(role, []).extend(message["content"] for message in body["messages"])
            parameters = body["tools"][0]["function"]["parameters"]
            properties = parameters["properties"]
            voting = properties["vote"]["enum"] != ["none"]
            if voting:
                self.assertEqual(properties["vote"]["enum"], ["for", "against"])
                self.assertIn("speech", properties)
                model_votes.append(role)
            else:
                self.assertNotIn("speech", properties)
                offered = properties.get("discussion", {}).get("enum", [])
                discussion_choices.setdefault(role, []).append(offered)
            if role == "city_residents" and not voting:
                owned = parameters["$defs"]["ConditionInput"]["properties"]["lever_id"]["enum"]
                self.assertEqual(owned, ["protest_moratorium"])
                self.assertEqual(properties["own_conditions"]["maxItems"], 1)
            model_started.set()
            await let_model_reply.wait()
            condition = {"city_administration": "water_supply", "environmental_ngo": "open_sensors",
                         "regional_government": "tax_relief"}.get(role)
            opening = any("ИДЕТ ЭТАП 1:" in message["content"] for message in body["messages"])
            city_opening = role == "city_administration" and opening
            own_conditions = ([{"lever_id": condition, "value_json": "true"}]
                              if condition and not voting and not city_opening else [])
            if role == "environmental_ngo":
                own_conditions = own_conditions * 2
            if role == "city_residents" and not opening and not voting:
                own_conditions = [{"lever_id": "water_supply", "value_json": "true"}]
            contribution = CONTRIBUTIONS[role] - deficit_millions if role == "industrial_holding" else CONTRIBUTIONS[role]
            reply = {
                "own_contribution": {"action": "unchanged" if voting or city_opening else "set",
                                     "amount_millions": 0 if voting or city_opening else contribution},
                "own_conditions": own_conditions,
                "pledge_demands": [], "condition_demands": [], "responses": [], "withdrawn_demands": [],
                "addressed_to": "everyone", "vote": "for" if voting else "none",
            }
            if voting:
                invented_veto = role == "industrial_holding"
                reply["vote"] = "against" if invented_veto else "for"
                reply["speech"] = ("Без моратория голосую против." if invented_veto else "Голосую за протокол.")
            else:
                # Повтор устаревшего аргумента не должен испортить проверенный ход.
                if discussion_choices[role][0]:
                    reply["discussion"] = discussion_choices[role][0][0]
            if city_opening:
                reply["speech"] = uncommitted_pledge  # Провайдер может вернуть старый формат сверх схемы.
            if role == "city_administration" and not voting:
                reply["pledge_demands"] = [{"target": "industrial_holding", "amount_millions": 160, "counter_to": ""}]
            if role == "regional_government" and opening:
                reply["condition_demands"] = [{"target": "environmental_ngo", "lever_id": "open_sensors",
                                                 "value_json": "true", "counter_to": ""}]
            return tool_reply(reply)

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider,
            asyncio.timeout(10),
        ):
            with tempfile.TemporaryDirectory() as directory:
                app = create_app(runs_dir=directory, model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    created = await api.post(ROOT, headers={"Idempotency-Key": uuid4().hex})
                    self.assertEqual(created.status_code, 201, created.text)
                    path = created.headers["Location"]
                    draft = created.json()
                    scenario = draft["scenario"]
                    self.assertEqual(scenario["max_dialogue_messages"], 15)
                    questionnaires = scenario["questionnaires"]
                    self.assertEqual(list(questionnaires), list(CONTRIBUTIONS))
                    self.assertEqual([len(row["fields"]) for row in questionnaires.values()], [9, 9, 8, 6, 5])
                    for questionnaire in questionnaires.values():
                        optional = questionnaire["fields"][-1]
                        self.assertEqual(optional["id"], "custom_instructions")
                        self.assertFalse(optional["required"])
                        self.assertEqual(optional["options"], [])
                    saved = await api.put(path + "/settings", json={"mode": "automatic"})
                    self.assertEqual(saved.status_code, 200, saved.text)
                    expected = {role_id: questionnaire["defaults"] for role_id, questionnaire in questionnaires.items()}
                    if mode == "manual":
                        expected["city_administration"].update(water_supply=True, comfort_money=10, max_money=10,
                                                               custom_instructions=CUSTOM)
                        expected["city_residents"].update(water_supply=False, open_sensors=False, protest_moratorium=True)
                        expected["industrial_holding"].update(start_money=140, plant_mode="100%")
                        expected["environmental_ngo"].update(plant_mode="100%", guilt="shared")
                        await self.assert_invalid_answers(api, path, expected)
                        saved = await api.put(path + "/settings", json={"mode": mode, "answers": expected})
                        self.assertEqual(saved.status_code, 200, saved.text)
                    configured = saved.json()
                    self.assertEqual(configured["status"], "draft")
                    self.assertEqual(configured["settings"]["setup_mode"], mode)
                    self.assertEqual(configured["messages"], [])
                    for role in configured["settings"]["roles"]:
                        self.assertEqual(role["answers"], expected[role["role_id"]])
                        self.assertEqual(role["control_mode"], "ai")
                        self.assertEqual(role["strategy"].count("\n["), 3)
                    if mode == "manual":
                        city, holding, _, residents, ngo = configured["settings"]["roles"]
                        self.assertEqual(city["conditions"], {"tariffs_freeze": True, "water_supply": True})
                        self.assertEqual(city["spent_on_conditions_rub"], 20_000_000)
                        self.assertEqual(holding["pledged_rub"], 140_000_000)
                        self.assertEqual(holding["conditions"], {"plant_mode": "100%", "timeline": 36})
                        self.assertEqual(residents["conditions"], {"protest_moratorium": False})
                        self.assertEqual(ngo["conditions"], {"open_sensors": True})
                    else:
                        self.assertEqual(configured["settings"]["roles"][1]["answers"]["plant_mode"], "70%")

                    with patch("asyncio.sleep", new=AsyncMock()):
                        launched = await api.post(path + "/start", headers={"Idempotency-Key": uuid4().hex})
                        self.assertEqual(launched.status_code, 200, launched.text)
                        await model_started.wait()
                        running = (await api.get(path)).json()
                        self.assertNotIn("add_instruction", running["available_actions"])
                        instruction = await api.post(path + "/roles/city_administration/instructions",
                                                     json={"content": "Измените свою стратегию"},
                                                     headers={"Idempotency-Key": uuid4().hex})
                        self.assertEqual(instruction.status_code, 409, instruction.text)
                        self.assertEqual(instruction.json()["code"], "INSTRUCTION_UNAVAILABLE")
                        written = await api.post(path + "/inputs/previous", json={"type": "speech", "content": "Реплика"},
                                                 headers={"Idempotency-Key": uuid4().hex})
                        self.assertEqual(written.status_code, 409, written.text)
                        let_model_reply.set()
                        while True:
                            final = (await api.get(path)).json()
                            self.assertNotEqual(final["status"], "failed", final.get("error"))
                            if final["status"] == "completed":
                                break
                            await PAUSE(0.01)

                    messages = final["messages"]
                    self.assertEqual(len(messages), 15)
                    self.assertEqual([row["phase"] for row in messages], [phase for phase in ROUNDS for _ in range(5)])
                    self.assertEqual([row["role_id"] for row in messages], list(CONTRIBUTIONS) * 3)
                    self.assertEqual(len({row["message_id"] for row in messages}), 15)
                    self.assertNotIn("10 млн", messages[0]["content"])
                    self.assertIn("160 млн ₽", messages[0]["content"])
                    self.assertIn("Промкомплекс", messages[0]["content"])
                    self.assertEqual(len({row["content"] for row in messages}), 15)
                    for rounds in discussion_choices.values():
                        self.assertTrue(all(rounds))
                        self.assertNotIn(rounds[0][0], rounds[-1])
                    self.assertFalse(any("Какое предложение мы" in row["content"] for row in messages))
                    self.assertNotIn("питьевой водой", messages[8]["content"].lower())
                    self.assertFalse(any(row.get("skipped") for row in messages))
                    self.assertIn("90 млн ₽", messages[2]["content"])
                    self.assertNotIn("Просим сторону «Эко-НКО»", messages[2]["content"])
                    self.assertIn("10 млн ₽", messages[5]["content"])
                    self.assertNotIn("160 млн ₽", messages[5]["content"])
                    accepted = not deficit_millions
                    votes_against = set() if accepted else set(CONTRIBUTIONS)
                    self.assertEqual(model_votes, [])
                    self.assertEqual(final["protocol_status"], "accepted" if accepted else "rejected")
                    self.assertEqual(final["vote_summary"], {
                        "for": 5 - len(votes_against), "against": len(votes_against), "abstain": 0,
                        "votes": [{"role_id": role, "vote": "against" if role in votes_against else "for"}
                                  for role in CONTRIBUTIONS],
                    })
                    self.assertEqual(final["forecast"]["basis"], "proposed_protocol")
                    review_path = f"{path}/analysis/questionnaire"
                    response = await api.get(f"{review_path}/city_residents")
                    self.assertEqual(response.status_code, 200, response.text)
                    review = response.json()
                    self.assertIn("270 млн", review["context"])
                    if deficit_millions:
                        self.assertIn("50 000", review["context"])
                    option = review["items"][0]
                    self.assertEqual(option["field_id"], "water_supply")
                    if mode == "manual":
                        self.assertNotEqual(option["chosen"], option["suggested"])
                    else:
                        self.assertEqual(option["chosen"], option["suggested"])
                    for configured_role in configured["settings"]["roles"]:
                        role_id = configured_role["role_id"]
                        advice = await api.get(f"{review_path}/{role_id}")
                        self.assertEqual(advice.status_code, 200, advice.text)
                        self.assertTrue(advice.json()["items"])
                        self.assertTrue(all(item["field_id"] in configured_role["answers"]
                                            for item in advice.json()["items"]))
                    if accepted:
                        self.assertEqual(final["result"]["basis"], "accepted_protocol")
                        self.assertEqual(final["result"]["outcome_title"], "Открытая река")
                        self.assertEqual(final["result"]["executed_rub"], 270_000_000)
                        self.assertIn("Очистные города N заработали на 36-м месяце", final["result"]["herald_text"])
                        self.assertEqual(final["result"]["financial_load"][0]["budget_rub"], 30_000_000)
                        self.assertEqual(final["result"]["financial_load"][0]["committed_rub"], 30_000_000)
                    for role in configured["settings"]["roles"]:
                        self.assertTrue(any(role["strategy"] in prompt for prompt in provider_prompts[role["role_id"]]))
                    for prompts in provider_prompts.values():
                        self.assertFalse(any("минимум 3 голоса «за» из 5" in prompt for prompt in prompts))
                        self.assertTrue(any("авария" in prompt.lower() for prompt in prompts))
                    if mode == "manual":
                        self.assertEqual({role for role, prompts in provider_prompts.items()
                                          if any(CUSTOM in prompt for prompt in prompts)}, {"city_administration"})

    async def assert_invalid_answers(self, api, path, expected):
        invalid = deepcopy(expected)
        invalid["city_administration"]["max_money"] = 20
        invalid["city_administration"]["timeline"] = True
        invalid["industrial_holding"].update(start_money=140, max_money=120)
        invalid["environmental_ngo"]["water_supply"] = True
        invalid.pop("city_residents")
        response = await api.put(path + "/settings", json={"mode": "manual", "answers": invalid})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(set(tuple(row["path"]) for row in response.json()["field_errors"]), {
            ("answers", "city_administration", "max_money"),
            ("answers", "city_administration", "timeline"),
            ("answers", "industrial_holding", "start_money"),
            ("answers", "industrial_holding", "max_money"),
            ("answers", "environmental_ngo", "water_supply"),
            ("answers", "city_residents"),
        })
