"""Fixed discussion order and action permissions."""

import copy
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import asyncio
import httpx

from negotiation_game.engine import NegotiationEngine
from negotiation_game.schemas import PlayerTurn, decode_player_turn_input, normalize_player_turn, player_turn_tool_schema
from prompt_builders import build_discussion_messages, build_strategy
from langchain_core.messages import AIMessage
from web_backend.scenario import game_profiles, game_settings, max_dialogue_messages, public_scenario
from web_backend.questionnaires import QUESTIONNAIRES
from web_backend.sessions import GameSession
from web_backend.app import create_app


def speech_turn(**changes):
    values = dict(speech="Позиция стороны.", own_contribution_millions=None,
                  own_levers={},
                  addressed_to=None, vote=None)
    values.update(changes)
    return PlayerTurn(**values)


class ActionPermissions(unittest.TestCase):
    def test_boolean_condition_decodes_explicit_answers(self):
        base = {"speech": "Обеспечим воду.", "own_contribution": {"action": "unchanged", "amount_millions": 0},
                "own_conditions": [], "addressed_to": "everyone", "vote": "none"}
        levers = [{"id": "water_supply", "type": "bool"}]
        for text, expected in (("true", True), ("false", False), ("да", True), ("нет", False)):
            with self.subTest(text=text):
                base["own_conditions"] = [{"lever_id": "water_supply", "value_json": text}]
                self.assertIs(decode_player_turn_input(base, levers)["own_levers"]["water_supply"], expected)
        base["own_conditions"] = [{"lever_id": "water_supply", "value_json": "вода"}]
        with self.assertRaisesRegex(ValueError, "'вода'"):
            decode_player_turn_input(base, levers)

    def test_percent_enum_decodes_numeric_spelling(self):
        base = {"speech": "Сохраним мощность.", "own_contribution": {"action": "unchanged", "amount_millions": 0},
                "own_conditions": [], "addressed_to": "everyone", "vote": "none"}
        levers = [{"id": "plant_mode", "type": "str", "allowed": ["100%", "70%"]}]
        for text, expected in (("100%", "100%"), ("100", "100%"), ("70", "70%")):
            with self.subTest(text=text):
                base["own_conditions"] = [{"lever_id": "plant_mode", "value_json": text}]
                self.assertEqual(decode_player_turn_input(base, levers)["own_levers"]["plant_mode"], expected)

    def test_turn_tool_has_no_formal_demands(self):
        schema = player_turn_tool_schema({"city": "Администрация", "region": "Регион"})
        for field in ("pledge_demands", "condition_demands", "responses", "withdrawn_demands"):
            self.assertNotIn(field, schema["properties"])

    def test_voting_tool_requires_only_speech_and_vote(self):
        schema = player_turn_tool_schema({"city": "Администрация"}, voting=True)
        self.assertEqual(set(schema["properties"]), {"speech", "vote"})
        self.assertEqual(set(schema["required"]), {"speech", "vote"})
        self.assertEqual(schema["properties"]["vote"]["enum"], ["for", "against", "abstain"])
        normalized, _ = normalize_player_turn({"speech": "Поддерживаю.", "vote": "for"},
                                               {"city": "Администрация"}, voting=True)
        self.assertEqual(normalized["own_levers"], {})
        self.assertIsNone(normalized["own_contribution_millions"])

    def test_tool_lists_allowed_values_for_owned_conditions(self):
        schema = player_turn_tool_schema({"region": "Регион"}, levers_config=[
            {"id": "guilt", "owner": "Регион", "type": "str", "allowed": ["shared", "holding", "city"]},
            {"id": "tax_relief", "owner": "Регион", "type": "bool"}], speaker="Регион")
        description = schema["properties"]["own_conditions"]["description"]
        self.assertIn("guilt: shared, holding, city", description)
        self.assertIn("tax_relief: true, false", description)

    def test_session_records_repeated_phases_and_changes(self):
        class Store:
            def save(self, record):
                return json.dumps(record)

        state = {"game_id": "test", "phase": "positions", "last_event_id": 0,
                 "scenario": {"roles": [{"id": "role_0", "name": "Роль 0"}]}, "messages": []}
        record = {"snapshot": state, "events": []}
        session = GameSession(Store(), record, False)
        history = []
        for number, phase in enumerate(("positions", "negotiation", "positions"), 1):
            state["phase"] = phase
            history.append({"turn": number, "speaker": "Роль 0", "command": f"Реплика {number}",
                            "action": {"applied": [{"kind": "PLEDGE", "contribution": 1_000_000}]
                                       if number == 1 else []}})
            session.record_history(history)
        self.assertEqual([msg["phase"] for msg in state["messages"]],
                         ["positions", "negotiation", "positions"])
        self.assertEqual(state["messages"][0]["changes"], ["Взнос: 1 млн ₽"])
        self.assertNotIn("changes", state["messages"][1])

    def test_objection_cannot_change_protocol(self):
        for answer in (speech_turn(own_contribution_millions=1),
                       speech_turn(own_levers={"water_guarantee": True})):
            with self.subTest(answer=answer):
                with self.assertRaisesRegex(ValueError, "Замечание"):
                    NegotiationEngine._validate_discussion_turn(answer, "objection")
        NegotiationEngine._validate_discussion_turn(speech_turn(), "objection")

    def test_reporter_can_change_own_commitment(self):
        for kind in ("statement", "reply"):
            NegotiationEngine._validate_discussion_turn(
                speech_turn(own_contribution_millions=1), kind)

    def test_public_message_count(self):
        scenario = public_scenario()
        self.assertEqual(max_dialogue_messages(), 30)
        self.assertEqual(scenario["max_dialogue_messages"], 30)
        self.assertNotIn("max_bargaining_turns", scenario)

    def test_reply_prompt_names_every_objection_and_strategy(self):
        class FakeModel:
            pass

        engine = NegotiationEngine()
        engine.players = game_profiles({}, lambda role_id, temperature: FakeModel())
        engine.settings = game_settings()
        engine.use_rag = False
        players, _, state, settings = engine._init_session()
        engine._debug_initial_state = copy.deepcopy(state)
        objections = [{"speaker": player["name"], "command": f"Противоречие {index}",
                       "turn": index, "target": players[0]["name"],
                       "action": {"type": "ACTION", "message": f"Противоречие {index}", "applied": []}}
                      for index, player in enumerate(players[1:], 1)]
        messages = build_discussion_messages(
            current=players[0], history=objections, kind="reply",
            chair=players[0]["name"], state=state, levers_config=settings["levers"],
            total_cost=settings["total_cost"], objections=objections)
        self.assertIn(players[0]["prompt"], messages[0].content)
        for objection in objections:
            self.assertIn(f"{objection['speaker']}: {objection['command']}", messages[1].content)

    def test_discussion_prompt_includes_current_protocol_state(self):
        current = {"name": "Экологи", "prompt": "Нужны независимые измерения."}
        history = [{"turn": 1, "speaker": "Город", "command": "Начнём с воды."}]
        state = {"players": {"Город": {"contribution": 20_000_000}},
                 "levers": {"open_sensors": True}}
        levers = [{"id": "open_sensors", "title": "Открытые датчики"}]
        messages = build_discussion_messages(
            current=current, history=history, kind="objection", chair="Город",
            state=state, levers_config=levers, total_cost=270_000_000)
        self.assertIn("Нужны независимые измерения", messages[0].content)
        self.assertIn("Начнём с воды", messages[1].content)
        self.assertNotIn("PlayerTurn", messages[0].content)
        self.assertIn("Город: 20 млн руб.", messages[1].content)
        self.assertIn("Открытые датчики (open_sensors): True", messages[1].content)
        state["players"]["Город"]["contribution"] = 30_000_000
        state["levers"]["open_sensors"] = False
        next_messages = build_discussion_messages(
            current=current, history=history, kind="objection", chair="Город",
            state=state, levers_config=levers, total_cost=270_000_000)
        self.assertIn("Город: 30 млн руб.", next_messages[1].content)
        self.assertIn("Открытые датчики (open_sensors): False", next_messages[1].content)

    def test_phase_instructions_are_distinct(self):
        current = {"name": "Город", "prompt": "Приоритет — питьевая вода."}
        context = {"state": {"players": {"Город": {"contribution": 0}}, "levers": {}},
                   "levers_config": [], "total_cost": 270_000_000}
        statement = build_discussion_messages(current=current, history=[], kind="statement", chair="Город", **context)
        objection = build_discussion_messages(current=current, history=[], kind="objection", chair="Холдинг", **context)
        reply = build_discussion_messages(current=current, history=[], kind="reply", chair="Город",
                                          objections=[{"speaker": "Жители", "command": "Кто доставит воду?"}], **context)
        self.assertIn("собственные условия", statement[0].content)
        self.assertNotIn("четыре замечания", statement[0].content)
        self.assertIn("которое докладчик предложил", objection[0].content)
        self.assertIn("funding_by_role_millions", objection[1].content)
        self.assertIn("funding_by_role_millions", statement[1].content)
        self.assertIn("funding_by_role_millions", reply[1].content)
        self.assertIn("Назови каждого автора", reply[0].content)
        self.assertIn("Жители: Кто доставит воду?", reply[1].content)

    def test_questionnaire_strategy_uses_prompt_config(self):
        role_id = "city_administration"
        questionnaire = QUESTIONNAIRES[role_id]
        strategy = build_strategy(role_id, questionnaire["defaults"], [], 30, questionnaire)
        self.assertIn("[1. РОЛЬ И ИСХОДНЫЕ ДАННЫЕ]", strategy)
        self.assertNotIn("[4. ТАКТИКА, АРГУМЕНТЫ И ФИНАЛЬНОЕ ГОЛОСОВАНИЕ]", strategy)


class DiscussionOrder(unittest.IsolatedAsyncioTestCase):
    async def test_http_party_preserves_session_contract(self):
        class FakeModel:
            def with_structured_output(self, *args, **kwargs):
                return self

        counter = 0

        async def rag(*args, **kwargs):
            return ""

        async def invoke(engine, current, phase, turn, messages):
            nonlocal counter
            counter += 1
            engine._debug_calls.append({"phase": phase, "turn": turn, "player": current["name"]})
            if phase == "Замечание":
                return AIMessage(content=f"Замечание {counter} стороны {current['name']}.")
            if phase == "Голосование":
                return {"parsed": {"speech": f"Голос {counter}.", "vote": "for"}}
            return {"parsed": {
                "speech": f"Реплика {counter} стороны {current['name']}.",
                "own_contribution": {"action": "unchanged", "amount_millions": 0},
                "own_conditions": [], "addressed_to": "everyone",
                "vote": "none",
            }}

        with TemporaryDirectory() as directory:
            app = create_app(runs_dir=directory, images=False, embedding_base_url="",
                             model_factory=lambda role_id, temperature: FakeModel())
            with patch.object(NegotiationEngine, "_invoke_model", invoke):
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://city.test") as client:
                    created = await client.post("/api/v1/games", headers={"Idempotency-Key": uuid4().hex})
                    self.assertEqual(created.status_code, 201)
                    path = created.headers["Location"]
                    saved = await client.put(f"{path}/settings", json={"mode": "automatic"})
                    self.assertEqual(saved.status_code, 200)
                    started = await client.post(f"{path}/start", headers={
                        "Idempotency-Key": uuid4().hex,
                        "X-Settings-Revision": str(saved.json()["last_event_id"]),
                    })
                    self.assertEqual(started.status_code, 200)
                    for _ in range(100):
                        snapshot = (await client.get(path)).json()
                        if snapshot["status"] != "running":
                            break
                        await asyncio.sleep(0.05)
                    self.assertEqual(snapshot["status"], "completed", snapshot.get("error"))
                    self.assertEqual(len(snapshot["messages"]), 30)
                    self.assertIn(snapshot["protocol_status"], {"accepted", "rejected"})
                    self.assertEqual(sum(snapshot["vote_summary"][key] for key in
                                         ("for", "against", "abstain")), 5)
                    self.assertEqual(len(snapshot["vote_summary"]["votes"]), 5)
                    self.assertEqual([vote["comment"] for vote in snapshot["vote_summary"]["votes"]],
                                     [f"Голос {turn}." for turn in range(31, 36)])
                    self.assertEqual([vote["role_id"] for vote in snapshot["vote_summary"]["votes"]],
                                     snapshot["scenario"]["role_order"])
                    self.assertIsNotNone(snapshot["result"])

    async def test_complete_party_keeps_voting_result(self):
        class FakeModel:
            def with_structured_output(self, *args, **kwargs):
                return self

        engine = NegotiationEngine()
        engine.players = game_profiles({}, lambda role_id, temperature: FakeModel())
        engine.settings = game_settings()
        engine.use_rag = False
        calls = 0

        async def rag(*args, **kwargs):
            return ""

        async def invoke(current, phase, turn, messages):
            nonlocal calls
            calls += 1
            engine._debug_calls.append({"phase": phase, "turn": turn, "player": current["name"]})
            if phase == "Замечание":
                return AIMessage(content=f"Замечание {calls} от {current['name']}.")
            if phase == "Голосование":
                return {"parsed": {"speech": f"Голос {calls}.", "vote": "for"}}
            return {"parsed": {
                "speech": f"Уникальная реплика {calls} от {current['name']}.",
                "own_contribution": {"action": "unchanged", "amount_millions": 0},
                "own_conditions": [], "addressed_to": "everyone",
                "vote": "none",
            }}

        engine._invoke_model = invoke
        result = await engine.run_game()
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(len(result["history"]), 35)
        self.assertEqual(result["voting_summary"]["votes_for"], 5)
        self.assertTrue(result["consensus_reached"])

    async def test_invalid_objection_fails_without_fallback(self):
        class FakeModel:
            def with_structured_output(self, *args, **kwargs):
                return self

        engine = NegotiationEngine()
        engine._debug_calls = []
        engine._live_history = []
        calls = 0

        async def invoke(current, phase, turn, messages):
            nonlocal calls
            calls += 1
            engine._debug_calls.append({"phase": phase, "turn": turn, "player": current["name"]})
            return {"parsed": {
                "speech": f"Замечание {calls}",
                "own_contribution": {"action": "set" if calls == 1 else "unchanged",
                                     "amount_millions": 1 if calls == 1 else 0},
                "own_conditions": [], "addressed_to": "everyone", "vote": "none",
            }}

        engine._invoke_model = invoke
        current = {"name": "Администрация", "profile": {"id": "city_administration"},
                   "prompt": "Представляй администрацию", "llm": FakeModel()}
        state = {"player_ids": {"city_administration": "Администрация"},
                 "players": {"Администрация": {"contribution": None, "share": 0,
                                                 "max_budget": 10_000_000, "spent_on_levers": 0}},
                 "levers": {}}
        before = copy.deepcopy(state)
        with self.assertRaisesRegex(ValueError, "Некорректный ответ модели"):
            await engine._structured_turn(
                current, "Замечание", 1, [], state, [], 10_000_000,
                history=[], turn_kind="objection")
        self.assertEqual(calls, 1)
        self.assertEqual(state, before)

    async def test_repeated_statement_is_not_rejected(self):
        class FakeModel:
            def with_structured_output(self, *args, **kwargs):
                return self

        engine = NegotiationEngine()
        engine._debug_calls = []
        engine._live_history = [{"speaker": "Администрация", "command": "Нужна чистая вода.",
                                 "action": {"status": "ok"}}]

        async def invoke(current, phase, turn, messages):
            engine._debug_calls.append({"phase": phase, "turn": turn, "player": current["name"]})
            return {"parsed": {"speech": "Нужна чистая вода.",
                               "own_contribution": {"action": "unchanged", "amount_millions": 0},
                               "own_conditions": [], "addressed_to": "everyone",
                               "vote": "none"}}

        engine._invoke_model = invoke
        current = {"name": "Администрация", "profile": {"id": "city_administration"},
                   "prompt": "Представляй администрацию", "llm": FakeModel()}
        state = {"player_ids": {"city_administration": "Администрация"},
                 "players": {"Администрация": {"contribution": None, "share": 0,
                                                  "max_budget": 10_000_000, "spent_on_levers": 0}},
                 "levers": {}}
        answer, _ = await engine._structured_turn(
            current, "Доклад", 1, [], state, [], 10_000_000, turn_kind="statement")
        self.assertEqual(answer.speech, "Нужна чистая вода.")

    async def test_five_cycles_and_session_phases(self):
        engine = NegotiationEngine()
        players = [{"name": f"Роль {index}", "prompt": f"Стратегия роли {index}",
                    "profile": {"id": f"role_{index}"}}
                   for index in range(5)]
        state = {"player_ids": {p["profile"]["id"]: p["name"] for p in players},
                 "players": {}, "levers": {}}
        engine._debug_initial_state = copy.deepcopy(state)
        engine._live_history = []

        class Session:
            def __init__(self):
                self.phases = []

            async def begin_phase(self, phase):
                self.phases.append(phase)

        session = Session()
        engine.session = session

        async def rag(*args, **kwargs):
            return ""

        async def turn(current, phase, number, messages, state, levers, cost, **kwargs):
            return speech_turn(speech=f"{number}: {current['name']}"), {"status": "ok", "applied": []}

        async def listener(current, number, messages):
            return f"{number}: {current['name']}", {"status": "spoken", "applied": []}

        engine._structured_turn = turn
        engine._listener_turn = listener
        engine._save_progress = lambda: None
        history = []
        count = await engine._run_discussion(players, state, history, [], 1)
        self.assertEqual(count, 30)
        self.assertEqual([row["turn"] for row in history], list(range(1, 31)))
        self.assertEqual(session.phases, [phase for _ in players for phase in ("positions", "negotiation")])
        for index, chair in enumerate(players):
            cycle = history[index * 6:(index + 1) * 6]
            self.assertEqual([row["speaker"] for row in cycle],
                             [chair["name"], *[p["name"] for p in players if p != chair], chair["name"]])
            self.assertEqual([row["phase"] for row in cycle], [1, 2, 2, 2, 2, 2])
