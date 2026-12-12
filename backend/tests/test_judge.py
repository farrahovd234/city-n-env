"""Blind judge and persisted on-demand review."""

import asyncio
import json
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from web_backend.app import create_app
from web_backend.judge_api import (ObjectionReview, ObjectionsReview, ObjectionsReviewDraft,
                                   ReportReview, ReportReviewDraft, JudgeStatus, OBJECTIONS_PROMPT,
                                   Problem, case_sentences, checked_objections,
                                   checked_report, discussion_cycles, numbered_case)
from web_backend.session_api import InteractiveGames
from web_backend.sessions import GameSession, SessionStore


def messages():
    result = []
    for cycle in range(5):
        role = f"role_{cycle}"
        result.append({"message_id": str(cycle * 6 + 1), "role_id": role,
                       "phase": "positions", "content": f"Доклад {cycle}."})
        for offset in range(4):
            result.append({"message_id": str(cycle * 6 + offset + 2),
                           "role_id": f"role_{(cycle + offset + 1) % 5}", "phase": "negotiation",
                           "content": f"Замечание {cycle}-{offset}."})
        result.append({"message_id": str(cycle * 6 + 6), "role_id": role,
                       "phase": "negotiation", "content": f"Ответ {cycle}."})
    return result


class JudgeStructure(unittest.TestCase):
    def test_model_schema_requires_sentence_ids(self):
        problem_schema = ReportReviewDraft.model_json_schema()["$defs"]["ProblemDraft"]
        objection_schema = ObjectionsReviewDraft.model_json_schema()["$defs"]["ObjectionReviewDraft"]
        self.assertIn("report_sentence_ids", problem_schema["required"])
        self.assertIn("objection_sentence_ids", objection_schema["required"])
        self.assertNotIn("quote", problem_schema["properties"])

    def test_objection_reason_is_explicit_and_required(self):
        self.assertIn("обязательно заполни reason", OBJECTIONS_PROMPT)
        with self.assertRaises(ValueError):
            ObjectionReview.model_validate({"message_id": "2", "verdict": "valid_question",
                                            "objection_sentence_ids": [1], "reason": ""})

    def test_old_saved_quotes_remain_readable(self):
        old = JudgeStatus.model_validate({"status": "completed", "cycles": [{
            "report_id": "1", "report": {"problems": [{"verdict": "unsupported",
                "quote": "Старый текст", "reason": "Нет основания"}]},
            "objections": [{"message_id": "2", "verdict": "valid_question",
                            "quote": "Вопрос", "report_quote": "Старый текст", "reason": "Уточнение"}]}]})
        self.assertEqual(old.cycles[0].report.problems[0].quote, "Старый текст")
        self.assertEqual(old.cycles[0].objections[0].report_quote, "Старый текст")

    def test_found_problem_uses_verified_report_sentence_ids(self):
        objections = [{"message_id": str(index), "content": "Это противоречит докладу."}
                      for index in range(2, 6)]
        review = ObjectionsReview(reviews=[ObjectionReview(
            message_id=item["message_id"], verdict="found_problem", objection_sentence_ids=[1],
            problem_index=0, reason="Найдено противоречие.")
            for item in objections])
        problems = ReportReview(problems=[Problem(
            verdict="unsupported", report_sentence_ids=[1], reason="Кейс этого не подтверждает.")])
        assessed = checked_objections(review, objections, ["Проверка уже завершена."],
                                      {item["message_id"]: [item["content"]] for item in objections}, problems)
        self.assertTrue(all(item.report_sentence_ids == [1] for item in assessed))

    def test_case_sentence_ids_are_checked_without_exact_quote(self):
        sentences = case_sentences("Первый факт.\nВторой факт!")
        self.assertEqual(numbered_case(sentences), "[1] Первый факт.\n[2] Второй факт!")
        review = ReportReview(problems=[Problem(
            verdict="contradiction", report_sentence_ids=[1], case_sentence_ids=[2], reason="Расхождение")])
        self.assertEqual(checked_report(review, ["Сказано другое."], sentences), review)
        review.problems[0].case_sentence_ids = [3]
        with self.assertRaisesRegex(ValueError, "предложение кейса"):
            checked_report(review, ["Сказано другое."], sentences)
        review.problems[0].case_sentence_ids = [2]
        review.problems[0].report_sentence_ids = [2]
        with self.assertRaisesRegex(ValueError, "предложения доклада"):
            checked_report(review, ["Сказано другое."], sentences)

    def test_question_about_missing_information_needs_no_report_quote(self):
        objections = [{"message_id": str(index), "content": "Кто оплатит проверку?"}
                      for index in range(2, 6)]
        review = ObjectionsReview(reviews=[ObjectionReview(
            message_id=item["message_id"], verdict="valid_question", objection_sentence_ids=[1],
            reason="Доклад не называет плательщика.") for item in objections])
        self.assertEqual(len(checked_objections(review, objections, ["Проведём проверку."],
                                                {item["message_id"]: [item["content"]] for item in objections},
                                                ReportReview(problems=[]))), 4)

    def test_discussion_cycles_use_reports_and_four_listeners(self):
        cycles = discussion_cycles(messages())
        self.assertEqual(len(cycles), 5)
        self.assertEqual([len(objections) for _, objections, _ in cycles], [4] * 5)
        self.assertEqual(cycles[0][0]["message_id"], "1")
        self.assertEqual([item["message_id"] for item in cycles[0][1]], ["2", "3", "4", "5"])
        self.assertEqual(cycles[0][2]["message_id"], "6")

    def test_judge_result_survives_session_reload(self):
        with TemporaryDirectory() as directory:
            store = SessionStore(Path(directory))
            session = GameSession.create(store, "owner", "judge-test", False)
            session.record["judge"] = {"status": "completed", "cycles": []}
            session.save()
            restored = GameSession(store, store.get("judge-test"), False)
            self.assertEqual(restored.record["judge"]["status"], "completed")


class JudgeAPI(unittest.IsolatedAsyncioTestCase):
    async def test_result_is_blind_persisted_and_reused(self):
        calls = []

        class FakeModel:
            async def ainvoke(self, prompt):
                payload = json.loads(prompt[1].content)
                schema = "ObjectionsReview" if "objections" in payload else "ReportReview"
                calls.append((schema, payload))
                self_test.assertNotIn("strategy", payload)
                self_test.assertTrue(payload["case"].startswith("[1] "))
                self_test.assertEqual(payload["reply"]["message_id"], "6" if payload["report_id"] == "1" else str(int(payload["report_id"]) + 5))
                if schema == "ReportReview":
                    self_test.assertNotIn("objections", payload)
                    self_test.assertEqual(len(payload["questions"]), 4)
                    return SimpleNamespace(content=json.dumps({"problems": []}))
                self_test.assertIn("fixed_problems", payload)
                reviews = [{"message_id": item["message_id"], "verdict": "valid_question",
                            "objection_sentence_ids": [1], "report_sentence_ids": [1], "problem_index": None,
                            "reason": "Вопрос относится к докладу."}
                           for item in payload["objections"]]
                return SimpleNamespace(content=json.dumps({"reviews": reviews}))

        class Session:
            state = {"status": "completed", "messages": messages()}

            def __init__(self):
                self.record = {}
                self.saves = 0

            def save(self):
                self.saves += 1

        self_test = self
        session = Session()
        app = create_app(model_factory=lambda role_id, temperature: FakeModel(), images=False,
                         embedding_base_url="")
        with patch.object(InteractiveGames, "require", lambda self, game_id, request: session):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as client:
                started = await client.post("/api/v1/games/test/judge")
                self.assertEqual(started.status_code, 200)
                for _ in range(100):
                    result = (await client.get("/api/v1/games/test/judge")).json()
                    if result["status"] != "running":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(result["status"], "completed", result.get("error"))
                self.assertEqual(len(result["cycles"]), 5)
                self.assertEqual(result["cycles"][0]["report_sentences"], ["Доклад 0."])
                self.assertEqual(result["case_sentences"], session.record["judge"]["case_sentences"])
                self.assertEqual(sum(len(item["objections"]) for item in result["cycles"]), 20)
                self.assertEqual(len(calls), 10)
                self.assertGreaterEqual(session.saves, 6)
                again = await client.post("/api/v1/games/test/judge")
                self.assertEqual(again.json()["status"], "completed")
                self.assertEqual(len(calls), 10)

    async def test_failed_objection_stage_resumes_without_rejudging_report(self):
        calls = []

        class FakeModel:
            async def ainvoke(self, prompt):
                payload = json.loads(prompt[1].content)
                schema = "ObjectionsReview" if "objections" in payload else "ReportReview"
                calls.append(schema)
                if len(calls) == 2:
                    raise ValueError("temporary failure")
                if schema == "ReportReview":
                    return SimpleNamespace(content=json.dumps({"problems": []}))
                return SimpleNamespace(content=json.dumps({"reviews": [
                    {"message_id": item["message_id"], "verdict": "valid_question",
                     "objection_sentence_ids": [1], "report_sentence_ids": [1], "reason": "Вопрос по теме."}
                    for item in payload["objections"]]}))

        class Session:
            state = {"status": "completed", "messages": messages()}

            def __init__(self):
                self.record = {}

            def save(self):
                pass

        session = Session()
        app = create_app(model_factory=lambda role_id, temperature: FakeModel(), images=False,
                         embedding_base_url="")
        with patch.object(InteractiveGames, "require", lambda self, game_id, request: session):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://city.test") as client:
                await client.post("/api/v1/games/test/judge")
                for _ in range(100):
                    state = (await client.get("/api/v1/games/test/judge")).json()
                    if state["status"] != "running":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(state["status"], "failed")
                self.assertEqual(session.record["judge"]["pending_report"]["report_id"], "1")
                await client.post("/api/v1/games/test/judge")
                for _ in range(100):
                    state = (await client.get("/api/v1/games/test/judge")).json()
                    if state["status"] != "running":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(state["status"], "completed")
                self.assertEqual(calls.count("ReportReview"), 5)
