"""City N strategic questionnaires calibrated dynamically per scenario."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from economy import MILLION, project_cost_millions, role_budget_millions
from negotiation_game.rules import contribution_limit
from negotiation_game.schemas import CUSTOM_INSTRUCTION_HEADING
from scenarios import scenario_economy_preset

from .scenario import resolve_scenario_id, scenario_roles

RAW_TEMPLATE = json.loads(
    Path(__file__).with_name("questionnaires.json").read_text(encoding="utf-8")
)
MAX_CUSTOM_INSTRUCTIONS = 6000
FINANCIAL_FIELDS = frozenset({"max_money"})


def _format_millions(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def questionnaires_for_scenario(scenario_id: str | None = None) -> dict[str, dict[str, Any]]:
    """Возвращает 5 анкет со стратегическими регуляторами и потолком бюджета сценария."""
    resolved = resolve_scenario_id(scenario_id)
    roles = scenario_roles(resolved)
    result: dict[str, dict[str, Any]] = {}
    for role in roles:
        role_id = role["player_id"]
        budget = int(role["budget_millions"])
        fields: list[dict[str, Any]] = deepcopy(RAW_TEMPLATE["strategic_fields"])
        defaults: dict[str, Any] = deepcopy(RAW_TEMPLATE["defaults"])
        if budget > 0:
            fin_field = deepcopy(RAW_TEMPLATE["financial_field"])
            fin_field["number_range"] = {
                "minimum": 0,
                "maximum": budget,
                "unit": "млн ₽",
            }
            fin_field["label"] = (
                f"{fin_field['label']} (резерв роли: {_format_millions(budget)} млн ₽)"
            )
            fields.append(fin_field)
            defaults["max_money"] = budget
        fields.append(deepcopy(RAW_TEMPLATE["custom_field"]))
        result[role_id] = {"fields": fields, "defaults": defaults}
    return result


# Дефолтная анкета для совместимости с импортами.
QUESTIONNAIRES = questionnaires_for_scenario()


def questionnaire_answers(
    submitted: dict,
    *,
    scenario_id: str | None = None,
) -> tuple[dict, list]:
    """Валидирует ответы 5 ролей по анкете активного сценария."""
    questionnaires = questionnaires_for_scenario(scenario_id)
    answers: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = []

    def reject(path, message):
        errors.append({"path": ["answers", *path], "message": message})

    for role_id in sorted(submitted.keys() - questionnaires.keys()):
        reject([role_id], "Неизвестная роль.")
    for role_id, questionnaire in questionnaires.items():
        if role_id not in submitted:
            reject([role_id], "Заполните анкету этой роли.")
            continue
        values = submitted[role_id]
        if not isinstance(values, dict):
            reject([role_id], "Некорректный формат ответов роли.")
            continue
        fields = {field["id"]: field for field in questionnaire["fields"]}
        for field_id in sorted(values.keys() - fields.keys()):
            reject([role_id, field_id], "Неизвестный вопрос.")
        normalized: dict[str, Any] = {}
        for field_id, field in fields.items():
            value = values.get(field_id, "")
            if field["required"]:
                if bounds := field.get("number_range"):
                    low, high = bounds["minimum"], bounds["maximum"]
                    if type(value) is not int or not low <= value <= high:
                        reject([role_id, field_id], f"Введите целое число от {low} до {high} {bounds['unit']}.")
                        continue
                elif not any(
                    type(value) is type(option["value"]) and value == option["value"]
                    for option in field["options"]
                ):
                    reject([role_id, field_id], "Выберите один из предложенных вариантов.")
                    continue
            elif not isinstance(value, str) or len(value.strip()) > MAX_CUSTOM_INSTRUCTIONS:
                reject([role_id, field_id], f"Введите текст длиной до {MAX_CUSTOM_INSTRUCTIONS} символов.")
                continue
            normalized[field_id] = value.strip() if field_id == "custom_instructions" else value
        answers[role_id] = normalized
    return answers, errors


def vote_objections(role_id: str, answers: dict, state: dict) -> list[str]:
    """Проверяет только объективные бюджетные нарушения (личные решения остаются за моделью)."""
    name = state.get("player_ids", {}).get(role_id)
    if not name or name not in state.get("players", {}):
        return []
    player = state["players"][name]
    pledge = float(player.get("contribution") or 0.0)
    limit = contribution_limit(player)
    if limit is not None and pledge > limit + 1e-6:
        return [f"собственный взнос превышает допустимый потолок {limit / MILLION:g} млн ₽"]
    return []


def build_strategy(
    role_id: str,
    answers: dict,
    own_conditions: list[dict],
    budget: int,
    *,
    scenario_id: str | None = None,
) -> str:
    """Собирает компактную стратегию агента из questionnaires.json (без дублирования данных движка).

    Список рычагов, их сценарные стоимости и правила голосования движок передаёт отдельно на каждом ходе.
    UI-прологи, дилеммы, брифинги ролей и KPI-правила сценария сюда никогда не попадают.
    """
    resolved = resolve_scenario_id(scenario_id)
    preset_id = scenario_economy_preset(resolved)
    project_cost = project_cost_millions(preset_id)
    actual_budget = budget if budget is not None else role_budget_millions(role_id, preset_id=preset_id)

    tpl = RAW_TEMPLATE["strategy_templates"]
    if actual_budget > 0:
        cap = int(answers.get("max_money", actual_budget))
        percent = f" ({round(cap / project_cost * 100)}% сметы)" if project_cost > 0 else ""
        budget_line = tpl["budget_with_cap"].format(
            budget=_format_millions(actual_budget),
            project_cost=_format_millions(project_cost),
            cap=_format_millions(cap),
            percent=percent,
        )
    else:
        budget_line = tpl["budget_zero"].format(project_cost=_format_millions(project_cost))

    directives_map = RAW_TEMPLATE["strategy_directives"]
    profile_lines = [
        f"- {sentence}"
        for field in RAW_TEMPLATE["strategic_fields"]
        if (sentence := directives_map.get(field["id"], {}).get(
            str(answers.get(field["id"], RAW_TEMPLATE["defaults"][field["id"]]))
        ))
    ]

    strategy = "\n".join(
        (
            RAW_TEMPLATE["role_intros"][role_id],
            budget_line,
            *profile_lines,
            tpl["voting_note"],
        )
    )
    custom = str(answers.get("custom_instructions") or "").strip()
    if custom:
        strategy += CUSTOM_INSTRUCTION_HEADING + custom
    return strategy
