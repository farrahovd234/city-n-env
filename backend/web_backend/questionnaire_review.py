"""Advice on strategic questionnaire answers based on a finished protocol."""

from __future__ import annotations

from math import ceil

from pydantic import BaseModel

from negotiation_game.report import format_money

from .questionnaires import MILLION, RAW_TEMPLATE, questionnaires_for_scenario


class AnswerAdvice(BaseModel):
    field_id: str
    question: str
    chosen: str
    suggested: str
    reason: str


class QuestionnaireReview(BaseModel):
    context: str
    items: list[AnswerAdvice]


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else text + "."


def questionnaire_review(state: dict, role_id: str, answers: dict) -> QuestionnaireReview:
    scenario_id = (state.get("settings") or {}).get("scenario_id") or (state.get("scenario") or {}).get("scenario_id")
    questionnaires = questionnaires_for_scenario(scenario_id)
    fields = {field["id"]: field for field in questionnaires[role_id]["fields"]}

    protocol = {item["item_id"]: item for item in (state.get("protocol") or {}).get("items", [])}
    funding = {
        row["role_id"]: row["amount_rub"]
        for row in protocol.get("project_funding", {}).get("funding", [])
    }
    total = state["scenario"]["total_cost_rub"]
    collected = sum(round(value * 100) for value in funding.values()) / 100
    gap = max(0, round(total - collected, 2))
    context = ""
    if funding:
        context = _sentence(f"В проекте протокола было {format_money(collected)} из {format_money(total)}")
        context += " " + (_sentence(f"Не хватило {format_money(gap)}") if gap else "Смету закрыли.")

    items: list[AnswerAdvice] = []

    def recommend(field_id: str, value, reason: str) -> None:
        if field_id not in fields or field_id not in answers:
            return
        field = fields[field_id]

        def label(answer) -> str:
            if "number_range" in field:
                return f"{answer} {field['number_range']['unit']}"
            return next(
                (option["label"] for option in field["options"] if option["value"] == answer),
                str(answer),
            )

        items.append(
            AnswerAdvice(
                field_id=field_id,
                question=field["label"],
                chosen=label(answers[field_id]),
                suggested=label(value),
                reason=reason,
            )
        )

    ovos_status = (state.get("protocol") or {}).get("ovos_status") or {}
    ovos_risk = ovos_status.get("ovos_risk")
    review_msgs = RAW_TEMPLATE["review_messages"]

    if gap and funding and "max_money" in answers:
        max_allowed = fields["max_money"]["number_range"]["maximum"]
        suggested = min(max_allowed, ceil((funding.get(role_id, 0) + gap) / MILLION))
        if suggested > answers["max_money"]:
            recommend("max_money", suggested, review_msgs["deficit_max_money"])

    if ovos_risk == "critical" and answers.get("risk_appetite") != "conservative":
        recommend("risk_appetite", "conservative", review_msgs["critical_ovos_risk"])

    if state.get("protocol_status") == "rejected" and answers.get("negotiation_style") == "competing":
        recommend("negotiation_style", "compromising", review_msgs["rejected_style"])

    if not items and "goal_priority" in answers:
        recommend("goal_priority", answers["goal_priority"], review_msgs["keep_goal_priority"])

    return QuestionnaireReview(context=context, items=items)
