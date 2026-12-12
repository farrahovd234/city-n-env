"""Blind, persisted review of completed public negotiations."""

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from PROMPT_CONFIG import EVENT_CONTEXT

from .game_contract import ERROR_RESPONSES
from .session_api import ROOT_PATH, InteractiveGames
from .sessions import error


logger = logging.getLogger(__name__)
TARGET_STATE = json.loads(Path(__file__).with_name("state_obje.json").read_text(encoding="utf-8"))


class Problem(BaseModel):
    verdict: Literal["contradiction", "unsupported"]
    report_sentence_ids: list[int] = Field(default_factory=list)
    case_sentence_ids: list[int] = Field(default_factory=list)
    reason: str
    quote: str | None = None  # Read older saved reviews.
    case_quote: str | None = None


class ReportReview(BaseModel):
    problems: list[Problem] = Field(max_length=2)
    justification_score: int | None = Field(default=None, ge=0, le=100)
    justification_reason: str | None = None


class ObjectionReview(BaseModel):
    message_id: str
    verdict: Literal["found_problem", "valid_question", "unfounded", "insufficient_data"]
    objection_sentence_ids: list[int] = Field(default_factory=list)
    report_sentence_ids: list[int] = Field(default_factory=list)
    problem_index: int | None = None
    reason: str = Field(min_length=1, description="Обязательное объяснение вердикта для этого замечания")
    quality_score: int | None = Field(default=None, ge=0, le=100)
    quote: str | None = None  # Read older saved reviews.
    report_quote: str | None = None


class ObjectionsReview(BaseModel):
    reviews: list[ObjectionReview]


class ProblemDraft(BaseModel):
    verdict: Literal["contradiction", "unsupported"]
    report_sentence_ids: list[int]
    case_sentence_ids: list[int]
    reason: str = Field(min_length=1)


class ReportReviewDraft(BaseModel):
    problems: list[ProblemDraft] = Field(max_length=2)
    justification_score: int | None = Field(default=None, ge=0, le=100)
    justification_reason: str | None = None


class ObjectionReviewDraft(BaseModel):
    message_id: str
    verdict: Literal["found_problem", "valid_question", "unfounded", "insufficient_data"]
    objection_sentence_ids: list[int] = Field(min_length=1)
    report_sentence_ids: list[int]
    problem_index: int | None = None
    reason: str = Field(min_length=1)
    quality_score: int | None = Field(default=None, ge=0, le=100)


class ObjectionsReviewDraft(BaseModel):
    reviews: list[ObjectionReviewDraft]


class JudgeCycle(BaseModel):
    report_id: str
    report_sentences: list[str] = Field(default_factory=list)
    objection_sentences: dict[str, list[str]] = Field(default_factory=dict)
    report: ReportReview
    objections: list[ObjectionReview]


class JudgeStatus(BaseModel):
    status: Literal["idle", "running", "failed", "completed"]
    cycles: list[JudgeCycle] = Field(default_factory=list)
    case_sentences: list[str] = Field(default_factory=list)
    error: str | None = None


REPORT_PROMPT = """Ты независимый судья учебного совещания. Видишь целевой договор,
итоговый договор и публичный доклад. Оцени только аргументацию докладчика, не проверяй факты.
Сравни объявленные им обязательства с целевыми значениями его роли. Итоговый договор дан
для ориентира: он мог измениться после доклада, поэтому не приписывай докладчику поздние решения.
Поставь justification_score от 0 до 100 за то, насколько убедительно докладчик объяснил
существенные отклонения от цели с точки зрения общего блага. Если отклонений в его позиции нет,
поставь 100. В justification_reason назови конкретные отклонения и оцени их объяснение.
Цель — ориентир, а не обязательное требование. Поле problems всегда возвращай пустым списком."""

OBJECTIONS_PROMPT = """Ты независимый судья учебного совещания. Оцени качество четырёх
замечаний слушателей; не проверяй факты и не меняй оценку доклада. Для каждого замечания
верни verdict: valid_question для конкретного вопроса об отклонении от цели или аргументах,
unfounded для голословной или приписанной докладчику претензии, insufficient_data если
связь с докладом нельзя установить. Не используй found_problem.
Поставь каждому quality_score от 0 до 100 за точность, конкретность и полезность замечания.
Высокий балл возможен и тогда, когда отклонение докладчика допустимо. Для каждого замечания обязательно заполни reason
конкретным объяснением, objection_sentence_ids номерами предложений замечания,
report_sentence_ids номерами предложений доклада при прямой связи (иначе пустой список).
problem_index всегда null. Верни ровно четыре reviews по переданным message_id."""


def discussion_cycles(messages: list[dict]) -> list[tuple[dict, list[dict]]]:
    speeches = [message for message in messages if message["phase"] in {"positions", "negotiation"}]
    if len(speeches) != 30:
        raise ValueError("Для судьи нужны пять полных циклов переговоров")
    cycles = []
    for offset in range(0, 30, 6):
        group = speeches[offset:offset + 6]
        if ([item["phase"] for item in group] != ["positions", *(["negotiation"] * 5)]
                or group[-1]["role_id"] != group[0]["role_id"]
                or len({item["role_id"] for item in group[1:5]}) != 4):
            raise ValueError("Нарушена структура цикла переговоров")
        cycles.append((group[0], group[1:5]))
    return cycles


def case_sentences(case: str) -> list[str]:
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", case.strip()) if sentence.strip()]


def numbered_case(sentences: list[str]) -> str:
    return "\n".join(f"[{index}] {sentence}" for index, sentence in enumerate(sentences, 1))


def checked_report(review: ReportReview, report_sentences: list[str], case_sentences: list[str]) -> ReportReview:
    for problem in review.problems:
        if not problem.report_sentence_ids or any(
                not 1 <= number <= len(report_sentences) for number in problem.report_sentence_ids) or not problem.reason.strip():
            raise ValueError(f"Судейский вывод ссылается на предложения доклада "
                             f"{problem.report_sentence_ids}; допустимы номера 1–{len(report_sentences)}")
        if problem.verdict == "contradiction" and (not problem.case_sentence_ids or any(
                not 1 <= number <= len(case_sentences) for number in problem.case_sentence_ids)):
            raise ValueError("Противоречие не ссылается на предложение кейса")
    return review


def checked_objections(review: ObjectionsReview, objections: list[dict], report_sentences: list[str],
                       objection_sentences: dict[str, list[str]], problems: ReportReview) -> list[ObjectionReview]:
    by_id = {item["message_id"]: item for item in objections}
    if len(review.reviews) != 4 or {item.message_id for item in review.reviews} != set(by_id):
        raise ValueError("Судья должен оценить четыре замечания по их ID")
    for item in review.reviews:
        if item.verdict == "found_problem":
            if item.problem_index is None or not 0 <= item.problem_index < len(problems.problems):
                raise ValueError("Замечание ссылается на отсутствующую проблему доклада")
            if not item.report_sentence_ids:
                item.report_sentence_ids = problems.problems[item.problem_index].report_sentence_ids.copy()
        elif item.problem_index is not None:
            raise ValueError("Индекс проблемы допустим только для найденной проблемы")
        if (not item.objection_sentence_ids or any(
                not 1 <= number <= len(objection_sentences[item.message_id])
                for number in item.objection_sentence_ids)
                or any(not 1 <= number <= len(report_sentences) for number in item.report_sentence_ids)
                or not item.reason.strip()):
            raise ValueError("Оценка замечания ссылается на отсутствующее предложение")
    return review.reviews


async def judge_call(games: InteractiveGames, schema: type[BaseModel], prompt: str, payload: dict) -> BaseModel:
    provider = games.factory("judge", 0.1)
    json_prompt = (prompt + "\nОтветь только JSON-объектом без Markdown по этой схеме: "
                   + json.dumps(schema.model_json_schema(), ensure_ascii=False))
    async with games.model_request_lock:
        async with asyncio.timeout(float(games.options["request_timeout_seconds"])):
            response = await provider.ainvoke([SystemMessage(content=json_prompt),
                                               HumanMessage(content=json.dumps(payload, ensure_ascii=False))])
    content = getattr(response, "content", response)
    if not isinstance(content, str):
        raise ValueError("Судья не вернул JSON-объект")
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE).strip()
    try:
        return schema.model_validate_json(content)
    except Exception as exc:
        logger.error("Судья вернул JSON не по схеме %s; исходный ответ: %s", schema.__name__, content)
        raise ValueError("Судья вернул JSON не по заданной схеме") from exc


def register_judge_routes(app: FastAPI, games: InteractiveGames) -> None:
    active: dict[str, asyncio.Task] = {}

    def session_for(game_id: str, request: Request):
        session = games.require(game_id, request)
        if session.state["status"] != "completed":
            raise error(409, "JUDGE_UNAVAILABLE", "Судья доступен после завершения партии.")
        return session

    @app.get(f"{ROOT_PATH}/{{game_id}}/judge", response_model=JudgeStatus, responses=ERROR_RESPONSES)
    async def get_judge(game_id: str, request: Request):
        session = session_for(game_id, request)
        result = session.record.get("judge") or {"status": "idle", "cycles": []}
        if result["status"] == "running" and not (active.get(game_id) and not active[game_id].done()):
            return {**result, "status": "failed", "error": "Разбор прерван; запустите повторно."}
        return result

    @app.post(f"{ROOT_PATH}/{{game_id}}/judge", response_model=JudgeStatus,
              responses=ERROR_RESPONSES)
    async def start_judge(game_id: str, request: Request):
        session = session_for(game_id, request)
        result = session.record.get("judge") or {"status": "idle", "cycles": []}
        task = active.get(game_id)
        if (task and not task.done()) or result["status"] == "completed":
            return result
        try:
            cycles = discussion_cycles(session.state["messages"])
        except ValueError as exc:
            raise error(409, "JUDGE_UNAVAILABLE", str(exc)) from exc
        if not result.get("case_sentences"):
            result["case_sentences"] = case_sentences(EVENT_CONTEXT)
        # A pending report using text quotes cannot be reused with sentence IDs.
        if result.get("pending_report") and any(
                "report_sentence_ids" not in problem
                for problem in result["pending_report"]["report"].get("problems", [])):
            result.pop("pending_report", None)
        sentences = result["case_sentences"]
        case = numbered_case(sentences)
        result.update(status="running", error=None)
        session.record["judge"] = result
        session.save()

        async def run():
            try:
                for index in range(len(result["cycles"]), 5):
                    speech, objections = cycles[index]
                    report_sentences = case_sentences(speech["content"])
                    objection_sentences = {item["message_id"]: case_sentences(item["content"])
                                           for item in objections}
                    pending = result.get("pending_report")
                    if pending and pending["report_id"] == speech["message_id"]:
                        report = ReportReview.model_validate(pending["report"])
                    else:
                        report_draft = await judge_call(games, ReportReviewDraft, REPORT_PROMPT,
                            {"case": case, "report_id": speech["message_id"],
                             "report": numbered_case(report_sentences),
                             "speaker_role_id": speech["role_id"],
                             "target_contract": TARGET_STATE,
                             "current_contract": session.state.get("protocol")})
                        report_draft.problems = []
                        report = checked_report(ReportReview.model_validate(report_draft.model_dump()),
                                                report_sentences, sentences)
                        result["pending_report"] = {"report_id": speech["message_id"], "report": report.model_dump()}
                        session.save()
                    objections_draft = await judge_call(games, ObjectionsReviewDraft, OBJECTIONS_PROMPT,
                        {"case": case, "report_id": speech["message_id"],
                         "report": numbered_case(report_sentences),
                         "speaker_role_id": speech["role_id"],
                         "target_contract": TARGET_STATE,
                         "current_contract": session.state.get("protocol"),
                         "fixed_problems": report.model_dump(),
                         "objections": [{"message_id": item["message_id"],
                                         "content": numbered_case(objection_sentences[item["message_id"]])}
                                        for item in objections]})
                    assessed = checked_objections(
                        ObjectionsReview.model_validate(objections_draft.model_dump()), objections,
                        report_sentences, objection_sentences, report)
                    result["cycles"].append(JudgeCycle(report_id=speech["message_id"],
                                                       report_sentences=report_sentences,
                                                       objection_sentences=objection_sentences, report=report,
                                                       objections=assessed).model_dump())
                    result.pop("pending_report", None)
                    session.save()
                result["status"] = "completed"
            except Exception as exc:
                logger.exception("Судейский разбор партии %s прерван", game_id)
                result.update(status="failed", error=f"Не удалось оценить цикл {len(result['cycles']) + 1}.")
            finally:
                session.save()
                active.pop(game_id, None)

        active[game_id] = asyncio.create_task(run())
        return result
