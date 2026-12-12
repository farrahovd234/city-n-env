"""Advice on individual questionnaire answers based on a finished protocol."""

from math import ceil

from pydantic import BaseModel

from negotiation_game.report import format_money

from .questionnaires import MILLION, QUESTIONNAIRES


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
    protocol = {item["item_id"]: item for item in (state.get("protocol") or {}).get("items", [])}
    funding = {row["role_id"]: row["amount_rub"]
               for row in protocol.get("project_funding", {}).get("funding", [])}
    total = state["scenario"]["total_cost_rub"]
    collected = sum(round(value * 100) for value in funding.values()) / 100
    gap = max(0, round(total - collected, 2))
    context = ""
    if funding:
        context = _sentence(f"В проекте протокола было {format_money(collected)} из {format_money(total)}")
        context += " " + (_sentence(f"Не хватило {format_money(gap)}") if gap else "Смету закрыли.")

    fields = {field["id"]: field for field in QUESTIONNAIRES[role_id]["fields"]}
    items = []

    def recommend(field_id, value, reason):
        field = fields[field_id]

        def label(answer):
            if "number_range" in field:
                return f"{answer} {field['number_range']['unit']}"
            return next(option["label"] for option in field["options"] if option["value"] == answer)

        items.append(AnswerAdvice(field_id=field_id, question=field["label"], chosen=label(answers[field_id]),
                                  suggested=label(value), reason=reason))

    def agreed(key):
        return protocol.get(key, {}).get("value")

    all_answers = {role["role_id"]: role.get("answers") or {} for role in state["settings"]["roles"]}
    if role_id == "industrial_holding":
        if (all_answers.get("environmental_ngo") or {}).get("plant_mode") == "70%":
            recommend("plant_mode", "70%", "НКО выбрала требование о снижении мощности до 70%. "
                      "Выберите этот режим, если готовы к уступке по мощности.")
        else:
            recommend("tax_relief", answers["tax_relief"], "Увяжите требование о льготах с комфортным взносом. "
                      "Если льготы обязательны, они нужны при взносе выше комфортного уровня.")
    elif role_id == "regional_government":
        holding = funding.get("industrial_holding")
        reason = _sentence(f"В проекте взнос холдинга составил {format_money(holding)}") + " " if holding is not None else ""
        recommend("holding_min", answers["holding_min"],
                  reason + "Сохраните этот минимум, если область готова выделять средства только при таком участии холдинга.")
    elif role_id == "city_residents":
        reason = ("В проекте закрепили заморозку тарифов. Сохраните этот приоритет."
                  if agreed("tariffs_freeze") else
                  "В проекте не закрепили заморозку тарифов. Укажите её как приоритет, если хотите защитить жителей от повышения.")
        recommend("tariffs_freeze", True, reason)
    elif role_id == "environmental_ngo":
        reason = ("В проекте уже были открытые датчики. Сохраните публичный доступ к замерам как требование."
                  if agreed("open_sensors") else
                  "В проекте отсутствовали открытые датчики. Отметьте их обязательными, если нужен публичный контроль.")
        recommend("open_sensors", True, reason)
        if agreed("plant_mode") == "100%":
            recommend("plant_mode", "70%", "В проекте сохранили полную мощность. "
                      "Выберите 70%, если для НКО важно ограничить производство до запуска очистных.")

    if gap and funding and "max_money" in answers:
        field_id = "comfort_money"
        cap = answers["max_money"]
        amount = min(cap, ceil((funding.get(role_id, 0) + gap) / MILLION))
        if amount > answers[field_id] and not (role_id == "city_administration" and items):
            recommend(field_id, amount, "В проекте остался дефицит. Выберите этот взнос, если готовы "
                      "раньше предложить больше средств в пределах своего потолка.")

    if not items:
        if "holding_demand" in answers:
            recommend("holding_demand", answers["holding_demand"], "Сохраните этот нижний порог, "
                      "если такой вклад холдинга всё ещё нужен городу для софинансирования.")
        else:
            fallback_id = next((field_id for field_id in fields if field_id in answers and field_id != "custom_instructions"), None)
            if fallback_id is not None:
                recommend(fallback_id, answers[fallback_id],
                          "Сохраните этот ответ, если выбранный приоритет остаётся важным для следующей партии.")
    return QuestionnaireReview(context=context, items=items)
