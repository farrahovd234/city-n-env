"""City N questionnaires and the strategies derived from their answers."""

import json
from pathlib import Path

from consequences_model.catalog import TIMELINE_MONTHS

from .scenario import ROLES
from PROMPT_CONFIG import EXTENDED_TIMELINE_CONDITIONS


QUESTIONNAIRES = json.loads(Path(__file__).with_name("questionnaires.json").read_text(encoding="utf-8"))
MILLION = 1_000_000
MAX_CUSTOM_INSTRUCTIONS = 6000

FINANCIAL_FIELDS = {"start_money", "comfort_money", "max_money"}
CONTRIBUTION_REQUIREMENTS = {
    "holding_demand": ("industrial_holding", "холдинга"),
    "region_demand": ("regional_government", "области"),
    "holding_min": ("industrial_holding", "холдинга"),
}
STANDARD_TIMELINE = 36
for role in ROLES:
    for field in QUESTIONNAIRES[role["player_id"]]["fields"]:
        if field["id"] in FINANCIAL_FIELDS:
            field["number_range"] = {"minimum": 0, "maximum": role["budget_millions"], "unit": "млн ₽"}
        elif field["id"] == "timeline":
            minimum, maximum = TIMELINE_MONTHS
            field["number_range"] = {"minimum": minimum, "maximum": maximum, "unit": "мес."}
            if role["player_id"] in EXTENDED_TIMELINE_CONDITIONS:
                field["hint"] = EXTENDED_TIMELINE_CONDITIONS[role["player_id"]].capitalize() + "."

def questionnaire_answers(submitted: dict) -> tuple[dict, list]:
    answers = {}
    errors = []

    def reject(path, message):
        errors.append({"path": ["answers", *path], "message": message})

    for role_id in sorted(submitted.keys() - QUESTIONNAIRES.keys()):
        reject([role_id], "Неизвестная роль.")
    for role_id, questionnaire in QUESTIONNAIRES.items():
        if role_id not in submitted:
            reject([role_id], "Заполните анкету этой роли.")
            continue
        values = submitted[role_id]
        fields = {field["id"]: field for field in questionnaire["fields"]}
        for field_id in sorted(values.keys() - fields.keys()):
            reject([role_id, field_id], "Неизвестный вопрос.")
        normalized = {}
        for field_id, field in fields.items():
            value = values.get(field_id, "")
            if field["required"]:
                if bounds := field.get("number_range"):
                    low, high = bounds["minimum"], bounds["maximum"]
                    if type(value) is not int or not low <= value <= high:
                        reject([role_id, field_id], f"Введите целое число от {low} до {high} {bounds['unit']}.")
                        continue
                elif not any(type(value) is type(option["value"]) and value == option["value"]
                             for option in field["options"]):
                    reject([role_id, field_id], "Выберите один из предложенных вариантов.")
                    continue
            elif not isinstance(value, str) or len(value.strip()) > MAX_CUSTOM_INSTRUCTIONS:
                reject([role_id, field_id], f"Введите текст длиной до {MAX_CUSTOM_INSTRUCTIONS} символов.")
                continue
            normalized[field_id] = value.strip() if field_id == "custom_instructions" else value

        if "max_money" in normalized:
            cap = normalized["max_money"]
            if cap < normalized.get("comfort_money", 0):
                reject([role_id, "max_money"], "Потолок взноса должен быть не ниже комфортного взноса.")
            if normalized.get("start_money", 0) > cap:
                reject([role_id, "start_money"], "Стартовый взнос не может превышать потолок.")
            if role_id == "city_administration" and normalized.get("water_supply") and cap > 10:
                reject([role_id, "max_money"], "При подвозе воды допустимый взнос города — до 10 млн ₽.")
        answers[role_id] = normalized
    return answers, errors
