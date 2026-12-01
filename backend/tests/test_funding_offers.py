from copy import deepcopy
import unittest

import test_agent_questionnaires
from web_backend.questionnaires import QUESTIONNAIRES


FUNDERS = ("city_administration", "industrial_holding", "regional_government")


class FundingOfferTests(unittest.IsolatedAsyncioTestCase):
    play_with_quiet_agents = test_agent_questionnaires.AgentQuestionnaireTests.play_with_quiet_agents

    def defaults(self):
        return {role: deepcopy(item["defaults"]) for role, item in QUESTIONNAIRES.items()}

    def assert_funded_water_package(self, game):
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        funding = {entry["role_id"]: entry["amount_rub"] for entry in protocol["project_funding"]["funding"]}
        self.assertEqual(funding["city_administration"], 10_000_000)
        self.assertEqual(funding["industrial_holding"], 180_000_000)
        self.assertEqual(funding["regional_government"], 80_000_000)
        self.assertIs(protocol["water_supply"]["value"], True)
        self.assertIs(protocol["tax_relief"]["value"], True)
        self.assertEqual(game["vote_summary"]["for"], 5)
        self.assertEqual(game["protocol_status"], "accepted")

    async def test_city_can_confirm_lower_pledge_to_cover_the_cost_of_water(self):
        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["own_contribution"] = {"action": "set", "amount_millions": 20}
            if role in FUNDERS and position == 2:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(self.defaults(), decide)
        self.assertIn("20 млн ₽", game["messages"][0]["content"])
        self.assertIn("Администрация — 10 млн ₽, Промкомплекс — 180 млн ₽, Регион — 80 млн ₽",
                      game["messages"][5]["content"])
        self.assert_funded_water_package(game)

    async def test_fully_funded_project_can_address_a_remaining_water_objection(self):
        answers = self.defaults()
        answers["industrial_holding"].update(start_money=170, comfort_money=170)
        answers["regional_government"].update(start_money=80)

        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["own_contribution"] = {"action": "set", "amount_millions": 20}
            if role in FUNDERS and position == 2:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(answers, decide)
        self.assert_funded_water_package(game)

    async def test_city_discusses_tariffs_against_the_funded_draft(self):
        def decide(role, position, reply):
            if role == "city_administration" and position == 3:
                reply["discussion"] = "tariffs"

        for frozen, expected in (
            (True, "Заморозка тарифов на воду уже в проекте."),
            (False, "В проекте пока нет заморозки тарифов на воду."),
        ):
            with self.subTest(frozen=frozen):
                answers = self.defaults()
                answers["city_administration"].update(water_supply=True, comfort_money=0, max_money=0,
                                                     tariffs_freeze=frozen)
                answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
                answers["regional_government"].update(start_money=90, comfort_money=90, tax_relief=False)
                answers["city_residents"]["tariffs_freeze"] = frozen

                game = await self.play_with_quiet_agents(answers, decide)
                protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
                self.assertEqual(sum(row["amount_rub"] for row in protocol["project_funding"]["funding"]), 270_000_000)
                self.assertIs(protocol["tariffs_freeze"]["value"], frozen)
                speech = game["messages"][10]["content"]
                self.assertIn(expected, speech)
                self.assertNotIn("кто оплатит стройку", speech)

    async def test_citys_explicit_refusal_preserves_its_previous_pledge(self):
        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["own_contribution"] = {"action": "set", "amount_millions": 20}
            if role == "city_administration" and position == 2:
                reply["responses"] = [{"demand_id": "d2", "decision": "reject"}]
            if role in FUNDERS and position == 3:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(self.defaults(), decide)
        self.assertIn("Отклоняем требование стороны «Жители»", game["messages"][5]["content"])
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        funding = {entry["role_id"]: entry["amount_rub"] for entry in protocol["project_funding"]["funding"]}
        self.assertEqual(funding["city_administration"], 20_000_000)
        self.assertIs(protocol["water_supply"]["value"], False)

    async def test_other_roles_duplicate_request_does_not_override_an_explicit_refusal(self):
        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["own_contribution"] = {"action": "set", "amount_millions": 20}
            if role == "environmental_ngo" and position == 1:
                reply["condition_demands"] = [{"target": "city_administration", "lever_id": "water_supply",
                                               "value_json": "true", "counter_to": ""}]
            if role == "city_administration" and position == 2:
                reply["responses"] = [{"demand_id": "d2", "decision": "reject"}]
            if role in FUNDERS and position == 3:
                reply["discussion"] = "confirm_funding_offer"

        game = await self.play_with_quiet_agents(self.defaults(), decide)
        city_replies = [row["content"] for row in game["messages"] if row["role_id"] == "city_administration"]
        self.assertIn("Отклоняем требование стороны «Жители»", city_replies[1])
        self.assertNotIn("Условия этого варианта: подвоз воды", city_replies[1])
        protocol = {item["item_id"]: item for item in game["protocol"]["items"]}
        funding = {entry["role_id"]: entry["amount_rub"] for entry in protocol["project_funding"]["funding"]}
        self.assertIs(protocol["water_supply"]["value"], False)
        self.assertEqual(funding["city_administration"], 20_000_000)

    async def test_funded_project_reopens_a_refused_condition_only_with_an_explicit_change(self):
        answers = self.defaults()
        answers["city_administration"].update(water_supply=False, comfort_money=10, max_money=10)
        answers["industrial_holding"].update(start_money=180, comfort_money=180, tax_relief=False)
        answers["regional_government"].update(start_money=80, comfort_money=80, tax_relief=False)

        for reopens in (False, True):
            with self.subTest(reopens=reopens):
                def decide(role, position, reply):
                    if role == "city_administration" and position == 1:
                        reply["own_contribution"] = {"action": "set", "amount_millions": 10}
                    if role == "environmental_ngo" and position == 1:
                        reply["condition_demands"] = [{"target": "city_administration", "lever_id": "water_supply",
                                                       "value_json": "true", "counter_to": ""}]
                    if role == "city_administration" and position == 2:
                        reply["responses"] = [{"demand_id": "d1", "decision": "reject"}]
                    if role == "city_administration" and position == 3 and reopens:
                        reply["own_conditions"] = [{"lever_id": "water_supply", "value_json": "true"}]

                game = await self.play_with_quiet_agents(answers, decide)
                self.assertIn("Отклоняем требование стороны «Жители»", game["messages"][5]["content"])
                protocol = {item["item_id"]: item["value"] for item in game["protocol"]["items"]}
                self.assertIs(protocol["water_supply"], reopens)
                self.assertEqual(game["protocol_status"], "accepted" if reopens else "rejected")

    async def test_rejecting_requested_amount_does_not_describe_a_new_pledge_as_unchanged(self):
        def decide(role, position, reply):
            if role == "city_administration" and position == 1:
                reply["pledge_demands"] = [{"target": "industrial_holding", "amount_millions": 170,
                                           "counter_to": ""}]
            if role == "industrial_holding" and position == 2:
                reply["own_contribution"] = {"action": "set", "amount_millions": 170}
                reply["responses"] = [{"demand_id": "d1", "decision": "reject"}]

        game = await self.play_with_quiet_agents(self.defaults(), decide)
        speech = game["messages"][6]["content"]
        self.assertIn("Отклоняем требование стороны «Администрация»", speech)
        self.assertIn("Фиксируем свой взнос в проект в размере 170 млн ₽", speech)
        self.assertNotIn("сохраняем взнос", speech)
