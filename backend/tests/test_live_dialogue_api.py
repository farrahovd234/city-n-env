"""HTTP API tests for live dialogue quality, history visibility, repetition, and blacklist handling."""

import asyncio
from copy import deepcopy
from functools import partial
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from test_web_api import PAUSE, fixture_model, is_voting_request, player_turn_reply, tool_reply
from web_backend.app import create_app
from web_backend.questionnaires import CUSTOM_INSTRUCTION_HEADING, QUESTIONNAIRES


ROOT = "/api/v1/games"


def content_filter_reply(reason="blacklist"):
    return httpx.Response(200, json={
        "id": "fixture-filter", "object": "chat.completion", "created": 0, "model": "fixture",
        "choices": [{
            "index": 0,
            "finish_reason": reason,
            "message": {"role": "assistant", "content": "Как у нейросетевой языковой модели, я не могу ответить на этот запрос."},
        }],
    })


def role_funding(final: dict, role_id: str) -> float:
    funding_item = next(item for item in final["protocol"]["items"] if item["item_id"] == "project_funding")
    return next(row["amount_rub"] for row in funding_item["funding"] if row["role_id"] == role_id)


def role_vote(final: dict, role_id: str) -> str:
    return next(row["vote"] for row in final["vote_summary"]["votes"] if row["role_id"] == role_id)


class LiveDialogueAPITests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def key():
        return {"Idempotency-Key": uuid4().hex}

    async def run_game(self, reply, *, settings=None):
        with tempfile.TemporaryDirectory() as directory, patch("negotiation_game.engine.asyncio.sleep", new=AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as provider, asyncio.timeout(10):
                app = create_app(runs_dir=directory, model_factory=partial(fixture_model, provider),
                                 images=False, embedding_base_url="")
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as api,
                ):
                    created = (await api.post(ROOT, headers=self.key())).raise_for_status()
                    path = created.headers["Location"]
                    payload = settings if settings is not None else {"mode": "automatic"}
                    (await api.put(path + "/settings", json=payload)).raise_for_status()
                    (await api.post(path + "/start", headers=self.key())).raise_for_status()
                    while (snapshot := (await api.get(path)).raise_for_status().json())["status"] == "running":
                        await PAUSE(0.01)
                    return snapshot

    async def test_speech_turns_use_elevated_temperature_and_voting_uses_low_temperature(self):
        speech_temps = []
        voting_temps = []
        turn = 0

        def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            tools = body.get("tools") or []
            self.assertEqual([tool["function"]["name"] for tool in tools], ["PlayerTurn"])
            voting = is_voting_request(body)
            if voting:
                voting_temps.append((body["model"], body["temperature"]))
            else:
                speech_temps.append((body["model"], body["temperature"]))
            return player_turn_reply(body["model"], speech=f"Уникальная реплика хода {turn}.", voting=voting)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(len(speech_temps), 15)
        self.assertEqual(len(voting_temps), 5)
        for role, temp in speech_temps:
            self.assertAlmostEqual(temp, 0.4, msg=f"Речевой ход роли {role} должен идти на ~0.4")
        for role, temp in voting_temps:
            self.assertAlmostEqual(temp, 0.1, msg=f"Голосование роли {role} должно идти на 0.1")

    async def test_opening_round_shares_earlier_statements_with_subsequent_roles(self):
        opening_speeches = {
            "city_administration": "Город открывает заседание и резервирует подвоз питьевой воды.",
            "industrial_holding": "Промкомплекс предлагает поэтапный график реконструкции очистных.",
            "regional_government": "Регион ждёт подтверждения вклада от холдинга и открытого контроля.",
            "city_residents": "Жители требуют заморозить тарифы на весь период работ.",
            "environmental_ngo": "Экологи настаивают на установке независимых датчиков контроля.",
        }
        opening_prompts = []
        turn = 0

        def reply(request):
            nonlocal turn
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            if turn <= 5:
                opening_prompts.append((role, "\n".join(msg["content"] for msg in body["messages"])))
                speech = opening_speeches[role]
            else:
                speech = f"Уникальная реплика хода {turn}."
            return player_turn_reply(role, speech=speech, voting=voting)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(len(opening_prompts), 5)
        ordered = list(opening_speeches.items())
        for index, (role, prompt_text) in enumerate(opening_prompts):
            self.assertEqual(role, ordered[index][0])
            for prev_role, prev_speech in ordered[:index]:
                self.assertIn(prev_speech, prompt_text,
                              f"Роль {role} в Раунде 1 не увидела вступительную реплику {prev_role}")
            for later_role, later_speech in ordered[index:]:
                self.assertNotIn(later_speech, prompt_text)

    async def test_history_includes_demand_responses_and_withdrawals(self):
        captured_history = None
        turn = 0

        def reply(request):
            nonlocal turn, captured_history
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            if turn == 7:
                user_prompt = body["messages"][-1]["content"]
                marker = "ИСТОРИЯ ПЕРЕГОВОРОВ:\n"
                self.assertIn(marker, user_prompt)
                captured_history = user_prompt.split(marker, 1)[1]
            if voting:
                return player_turn_reply(role, speech=f"Голос стороны {role}.", voting=True)

            payload = {
                "speech": f"Ход {turn} стороны {role}.",
                "own_contribution": {"action": "unchanged", "amount_millions": 0},
                "own_conditions": [],
                "pledge_demands": [],
                "condition_demands": [],
                "responses": [],
                "withdrawn_demands": [],
                "addressed_to": "everyone",
                "vote": "none",
            }
            if turn == 1:
                payload["pledge_demands"] = [{
                    "target": "industrial_holding",
                    "amount_millions": 170,
                    "text": "Просим холдинг подтвердить взнос 170 млн.",
                    "counter_to": "",
                }]
                payload["condition_demands"] = [{
                    "target": "regional_government",
                    "lever_id": "tax_relief",
                    "value_json": "true",
                    "text": "Просим регион поддержать налоговые льготы.",
                    "counter_to": "",
                }]
            elif turn == 2:
                payload["own_contribution"] = {"action": "set", "amount_millions": 170}
                payload["responses"] = [{"demand_id": "d1", "decision": "accept"}]
                payload["condition_demands"] = [{
                    "target": "city_residents",
                    "lever_id": "protest_moratorium",
                    "value_json": "true",
                    "text": "Просим жителей подтвердить мораторий на протесты.",
                    "counter_to": "",
                }]
            elif turn == 3:
                payload["responses"] = [{"demand_id": "d2", "decision": "reject"}]
            elif turn == 4:
                payload["responses"] = [{"demand_id": "d3", "decision": "counter"}]
                payload["condition_demands"] = [{
                    "target": "industrial_holding",
                    "lever_id": "plant_mode",
                    "value_json": "70%",
                    "text": "Согласимся на мораторий только при мощности 70%.",
                    "counter_to": "d3",
                }]
            elif turn == 6:
                payload["withdrawn_demands"] = ["d2"]
            return tool_reply(payload)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertIsNotNone(captured_history)
        lines = {line.split("]", 1)[0].lstrip("["): line for line in captured_history.splitlines() if line.startswith("[")}
        self.assertIn("d1", lines["2"])
        self.assertIn("accept", lines["2"])
        self.assertIn("d2", lines["3"])
        self.assertIn("reject", lines["3"])
        self.assertIn("d3", lines["4"])
        self.assertIn("counter", lines["4"])
        self.assertIn("d2", lines["6"])
        self.assertIn("Отозвано", lines["6"])

    async def test_repetition_check_rejects_both_own_and_other_verbatim_speeches(self):
        city_opening = "Город берёт на себя подвоз чистой питьевой воды для жителей."  # 10 слов (дословный повтор < 12 слов)
        holding_opening = (
            "Промкомплекс готов выделить сто семьдесят миллионов рублей при условии "
            "сохранения полной мощности предприятия на весь срок."
        )
        city_revised = (
            "Холдинг, подтвердите график реконструкции за тридцать шесть месяцев, "
            "тогда город закрепит подвоз воды в протоколе."
        )
        region_revised = (
            "Регион поддержит софинансирование девяносто миллионов рублей, "
            "если стороны закрепят открытые датчики мониторинга."
        )
        retries_by_role = {"city_administration": 0, "regional_government": 0}
        calls = 0

        def reply(request):
            nonlocal calls
            calls += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            joined = "\n".join(msg["content"] for msg in body["messages"])
            phase1 = "ЭТАП 1 ИЗ 3" in joined
            phase2 = "ЭТАП 2 ИЗ 3" in joined
            correction = "Ответ не применён." in joined
            if correction and role in retries_by_role:
                retries_by_role[role] += 1

            if voting:
                speech = f"Голос стороны {role}."
            elif phase1 and role == "city_administration":
                speech = city_opening
            elif phase1 and role == "industrial_holding":
                speech = holding_opening
            elif phase2 and role == "city_administration":
                speech = city_revised if correction else city_opening
            elif phase2 and role == "regional_government":
                speech = region_revised if correction else holding_opening
            else:
                speech = f"Уникальная реплика вызова {calls} стороны {role}."
            return player_turn_reply(role, speech=speech, voting=voting)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(retries_by_role, {"city_administration": 1, "regional_government": 1})
        self.assertEqual(calls, 22)
        phase2_by_role = {row["role_id"]: row["content"] for row in final["messages"] if row["phase"] == "negotiation"}
        self.assertEqual(phase2_by_role["city_administration"], city_revised)
        self.assertEqual(phase2_by_role["regional_government"], region_revised)

    async def test_own_speech_with_shared_stance_clause_is_allowed_while_near_duplicate_is_rejected(self):
        ngo_opening = (
            "Мы настаиваем на открытых датчиках круглосуточного контроля и снижении мощности завода "
            "до семидесяти процентов на весь срок реконструкции городских очистных сооружений."
        )
        # Reuses a 12-word phrase containing "мы", yet contributes a genuinely new response to other roles.
        ngo_phase2_new = (
            "Холдинг и область, видим ваш шаг по финансированию и готовы поддержать график на тридцать шесть месяцев, "
            "если администрация подтвердит подвоз питьевой воды, но мы настаиваем на открытых датчиках круглосуточного контроля "
            "и снижении мощности завода до семидесяти процентов ради безопасности реки."
        )
        # Nearly identical rewrite of ngo_opening (>85% similarity) must still be rejected as self-repetition.
        ngo_phase3_near_dup = (
            "Мы настаиваем на открытых датчиках круглосуточного контроля и снижении мощности завода "
            "до семидесяти процентов на весь период реконструкции городских очистных сооружений."
        )
        ngo_phase3_fresh = (
            "С учётом подтверждённых условий протокола экологи готовы поддержать документ на голосовании, "
            "если открытая публикация данных замеров останется в итоговой редакции."
        )
        # Near-verbatim cross-role copy (>85% similarity without first-person overlap in the longest run) must also be rejected.
        city_opening = (
            "Резерв бюджета составляет десять миллионов рублей при включённом подвозе воды. "
            "Требую закрепить заморозку тарифов и вклад холдинга сто шестьдесят миллионов, срок тридцать шесть месяцев, вина обоюдная."
        )
        region_near_copy = (
            "Резерв области составляет девяносто миллионов рублей при включённом подвозе воды. "
            "Требую закрепить заморозку тарифов и вклад холдинга сто семьдесят миллионов, срок тридцать шесть месяцев, вина обоюдная."
        )
        region_fresh = (
            "Область готова выделить семьдесят миллионов при подтверждении налоговых льгот и графика на три года."
        )
        ngo_retries = 0
        region_retries = 0
        voting_prompts = []
        calls = 0

        def reply(request):
            nonlocal calls, ngo_retries, region_retries
            calls += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            joined = "\n".join(msg["content"] for msg in body["messages"])
            phase1 = "ЭТАП 1 ИЗ 3" in joined
            phase2 = "ЭТАП 2 ИЗ 3" in joined
            phase3 = "РАУНД 3: ПОПРАВКИ" in joined
            correction = "Ответ не применён." in joined
            if voting:
                voting_prompts.append(joined)
                speech = f"Голос стороны {role}."
            elif phase1 and role == "city_administration":
                speech = city_opening
            elif phase1 and role == "regional_government":
                if correction:
                    region_retries += 1
                speech = region_fresh if correction else region_near_copy
            elif role == "environmental_ngo":
                if correction:
                    ngo_retries += 1
                if phase1:
                    speech = ngo_opening
                elif phase2:
                    speech = ngo_phase2_new
                elif phase3:
                    speech = ngo_phase3_fresh if correction else ngo_phase3_near_dup
                else:
                    speech = f"Уникальная реплика экологов {calls}."
            else:
                speech = f"Уникальная реплика вызова {calls} стороны {role}."
            return player_turn_reply(role, speech=speech, voting=voting)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(ngo_retries, 1)
        self.assertEqual(region_retries, 1)
        ngo_msgs = [row["content"] for row in final["messages"] if row["role_id"] == "environmental_ngo"]
        self.assertEqual(ngo_msgs, [ngo_opening, ngo_phase2_new, ngo_phase3_fresh])
        region_opening = next(
            row["content"] for row in final["messages"]
            if row["phase"] == "positions" and row["role_id"] == "regional_government"
        )
        self.assertEqual(region_opening, region_fresh)
        for prompt in voting_prompts:
            self.assertNotIn("НЕ ПРИНЯТО ❌", prompt)
            self.assertNotIn("❌ **[НЕ ВКЛЮЧЕНО]", prompt)

    async def test_turn_system_prompt_is_single_concise_and_free_of_legacy_noise(self):
        captured = []
        voting_repair_prompts = []
        residents_voting_attempts = 0
        turn = 0

        def reply(request):
            nonlocal turn, residents_voting_attempts
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            captured.append((voting, role, body["messages"]))
            if voting and role == "city_residents":
                residents_voting_attempts += 1
                if residents_voting_attempts == 1:
                    return tool_reply({
                        "speech": "Невалидный голос без выбора.",
                        "own_contribution": {"action": "unchanged", "amount_millions": 0},
                        "own_conditions": [], "pledge_demands": [], "condition_demands": [],
                        "responses": [], "withdrawn_demands": [], "addressed_to": "everyone", "vote": "none",
                    })
                voting_repair_prompts.append(body["messages"][-1]["content"])
            return player_turn_reply(role, speech=f"Реплика хода {turn}.", voting=voting)

        final = await self.run_game(reply)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(len(captured), 21)
        self.assertEqual(len(voting_repair_prompts), 1)
        for negotiation_only in ("counter_to", "value_json", "own_conditions: только"):
            self.assertNotIn(negotiation_only, voting_repair_prompts[0])

        forbidden_system = ("внутреннего STATE", "от Python", "ультиматум", "@Имя", "Last Call")
        forbidden_user = ("КРУТИЛОК", "проект соглашения", "спецобязательства")
        for voting, role, messages in captured:
            system_messages = [msg["content"] for msg in messages if msg["role"] == "system"]
            user_messages = [msg["content"] for msg in messages if msg["role"] == "user"]
            self.assertEqual(len(system_messages), 1, f"Ожидался один системный промпт для {role}")
            sys_prompt = system_messages[0]
            user_prompt = "\n".join(user_messages)
            for stale in forbidden_system:
                self.assertNotIn(stale, sys_prompt, f"Устаревший фрагмент {stale!r} в системном промпте {role}")
            for stale in forbidden_user:
                self.assertNotIn(stale, user_prompt, f"Устаревший фрагмент {stale!r} в промпте состояния {role}")
            if voting:
                for negotiation_only in ("counter_to", "value_json", "ТРЕБОВАНИЯ (суммы в рублях)", "УСЛОВИЯ (id, тип"):
                    self.assertNotIn(negotiation_only, sys_prompt,
                                     f"Лишнее правило переговоров {negotiation_only!r} на голосовании {role}")
                self.assertIn("for", sys_prompt)
                self.assertIn("against", sys_prompt)
                self.assertIn("abstain", sys_prompt)
            else:
                self.assertNotIn("На голосовании только речь", sys_prompt)
                self.assertIn("own_conditions", sys_prompt)
                self.assertIn("vote=none", sys_prompt)

    async def test_blacklist_retries_once_without_custom_instruction_and_preserves_questionnaire(self):
        holding = "industrial_holding"
        custom_text = "Провокационная инструкция, на которой срабатывает фильтр-лист провайдера."
        answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
        answers[holding].update(
            start_money=145, comfort_money=165, max_money=175,
            plant_mode="100%", custom_instructions=custom_text,
        )
        answers["city_administration"].update(water_supply=True, comfort_money=10, max_money=10)
        answers["regional_government"].update(start_money=90, comfort_money=90)

        retried_prompts = []
        holding_calls = 0
        turn = 0

        def reply(request):
            nonlocal turn, holding_calls
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            sys_prompt = body["messages"][0]["content"]
            if role == holding:
                holding_calls += 1
                if custom_text in sys_prompt:
                    if voting:
                        return content_filter_reply("content_filter")
                    if "РАУНД 3: ПОПРАВКИ" in sys_prompt:
                        return httpx.Response(400, json={"error": {"code": "content_filter", "message": "blocked"}})
                    return content_filter_reply("blacklist")
                retried_prompts.append(sys_prompt)
                return player_turn_reply(
                    role,
                    speech=f"Промкомплекс после повтора без свободной инструкции на шаге {holding_calls}.",
                    voting=voting,
                    vote="for",
                    contribution=170,
                )
            return player_turn_reply(role, speech=f"Реплика {turn} стороны {role}.", voting=voting)

        final = await self.run_game(reply, settings={"mode": "manual", "answers": answers})
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(holding_calls, 8)
        self.assertEqual(len(retried_prompts), 4)
        heading = CUSTOM_INSTRUCTION_HEADING.strip()
        for prompt in retried_prompts:
            self.assertNotIn(custom_text, prompt)
            self.assertNotIn(heading, prompt)
            self.assertIn("145 млн ₽", prompt)
            self.assertIn("165 млн ₽", prompt)
            self.assertIn("175 млн ₽", prompt)
            self.assertIn("[3. ПОЗИЦИЯ ПО УСЛОВИЯМ ПРОТОКОЛА И ТРЕБОВАНИЯ]", prompt)
        holding_msgs = [row["content"] for row in final["messages"] if row["role_id"] == holding]
        self.assertEqual(len(holding_msgs), 3)
        self.assertTrue(all("после повтора без свободной инструкции" in msg for msg in holding_msgs))
        self.assertEqual(role_funding(final, holding), 170_000_000)
        self.assertEqual(role_vote(final, holding), "for")

    async def test_repeated_content_filter_preserves_commitments_and_uses_reserve_speech(self):
        holding = "industrial_holding"
        custom_text = "Инструкция, вызывающая повторный отказ фильтр-листа."
        answers = {role_id: deepcopy(row["defaults"]) for role_id, row in QUESTIONNAIRES.items()}
        answers[holding].update(start_money=160, comfort_money=170, max_money=180, custom_instructions=custom_text)

        phase2_holding_calls = 0
        voting_holding_calls = 0
        turn = 0

        def reply(request):
            nonlocal turn, phase2_holding_calls, voting_holding_calls
            turn += 1
            body = json.loads(request.content)
            role = body["model"]
            voting = is_voting_request(body)
            joined = "\n".join(msg["content"] for msg in body["messages"])
            if role == holding:
                if voting:
                    voting_holding_calls += 1
                    return content_filter_reply("blacklist")
                if "ЭТАП 2 ИЗ 3" in joined:
                    phase2_holding_calls += 1
                    return content_filter_reply("content_filter")
                if "РАУНД 3: ПОПРАВКИ" in joined:
                    # В раунде поправок взнос НЕ переназначается: итоговые 170 млн доказывают,
                    # что повторный отказ фильтр-листа в Раунде 2 сохранил ранее взятые обязательства.
                    return tool_reply({
                        "speech": "Холдинг подтверждает ранее согласованные параметры протокола.",
                        "own_contribution": {"action": "unchanged", "amount_millions": 0},
                        "own_conditions": [], "pledge_demands": [], "condition_demands": [],
                        "responses": [], "withdrawn_demands": [], "addressed_to": "everyone", "vote": "none",
                    })
                return player_turn_reply(
                    role,
                    speech=f"Холдинг фиксирует обязательства на шаге {turn}.",
                    voting=False,
                    contribution=170,
                )
            return player_turn_reply(role, speech=f"Реплика {turn} стороны {role}.", voting=voting)

        final = await self.run_game(reply, settings={"mode": "manual", "answers": answers})
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertEqual(phase2_holding_calls, 2)
        self.assertEqual(voting_holding_calls, 2)
        phase2_holding_msg = next(
            row for row in final["messages"] if row["phase"] == "negotiation" and row["role_id"] == holding
        )
        self.assertEqual(
            phase2_holding_msg["content"],
            "Регион, какие условия нужны для согласования налоговых льгот?",
        )
        self.assertFalse(phase2_holding_msg.get("skipped"))
        self.assertEqual(role_funding(final, holding), 170_000_000)
        self.assertEqual(role_vote(final, holding), "abstain")





