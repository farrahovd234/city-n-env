"""Build model messages and role strategies from PROMPT_CONFIG data."""

import json
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from consequences_model.catalog import TIMELINE_MONTHS
from negotiation_game.report import render_draft_treaty, render_voter_checklist, render_history, format_money
from negotiation_game.rules import contribution_limit, is_owner
from PROMPT_CONFIG import (STATE_PROMPT, CASE_PROMPT, NEGOTIATION_CONTEXT, REPORT_PROMPT, ANSWER_PROMPT,
                           LISTENER_PROMPT, CUSTOM_INSTRUCTION_HEADING, ROLE_DESCRIPTIONS,
                           EXTENDED_TIMELINE_CONDITIONS, FINANCIAL_FIELDS,
                           CONTRIBUTION_REQUIREMENTS, STANDARD_TIMELINE,
                           STRATEGY_SECTIONS, STRATEGY_TEXT, PERSONAL_PROMPT_HEADING,
                           DISCUSSION_TURN_TEXT, DISCUSSION_HISTORY_HEADING,
                           DISCUSSION_OBJECTIONS_HEADING, DISCUSSION_OBJECTION_LINE,
                           VOTING_PROMPT, VOTING_TURN_TEXT, VOTING_FORECAST_HEADING)

def build_strategy(role_id: str, answers: dict, own_conditions: list[dict], budget: int, questionnaire: dict) -> str:
    condition_titles = [condition["title"] for condition in own_conditions]
    owned = {condition["id"] for condition in own_conditions}
    funding = []
    if "max_money" in answers:
        def amount(value):
            percent = (STRATEGY_TEXT["percent"].format(percent=round(value / 270 * 100))
                       if role_id != "regional_government" else "")
            return STRATEGY_TEXT["amount"].format(value=value, percent=percent)

        funding.append(STRATEGY_TEXT["budget"].format(budget=budget))
        water_supply = role_id == "city_administration" and answers["water_supply"]
        cap = min(answers["max_money"], 10) if water_supply else answers["max_money"]
        if water_supply:
            funding.append(STRATEGY_TEXT["water_reserve"])
        if "start_money" in answers:
            funding.append(STRATEGY_TEXT["start_money"].format(amount=amount(answers["start_money"])))
        comfort = answers["comfort_money"]
        funding.extend((
            STRATEGY_TEXT["comfort_money"].format(amount=amount(comfort)),
            STRATEGY_TEXT["max_money"].format(amount=amount(cap)),
        ))
    else:
        funding.append(STRATEGY_TEXT["zero_money"])

    positions = []
    for field in questionnaire["fields"]:
        key = field["id"]
        if key in FINANCIAL_FIELDS or not field["options"]:
            continue
        value = answers[key]
        if bounds := field.get("number_range"):
            choice = next((option["label"] for option in field["options"] if option["value"] == value),
                          f"{value} {bounds['unit']}")
        else:
            choice = next(option["label"] for option in field["options"] if option["value"] == value)
        if key == "timeline" and role_id in EXTENDED_TIMELINE_CONDITIONS and STANDARD_TIMELINE < value < TIMELINE_MONTHS[1]:
            choice += f" ({EXTENDED_TIMELINE_CONDITIONS[role_id]})"
        if key == "tax_relief" and role_id == "industrial_holding" and value:
            choice = STRATEGY_TEXT["tax_relief"].format(comfort_money=answers["comfort_money"])
        if key in owned:
            stance = STRATEGY_TEXT["owned"]
        elif key in CONTRIBUTION_REQUIREMENTS:
            stance = STRATEGY_TEXT["contribution_demand"]
            choice = value
        else:
            stance = STRATEGY_TEXT["other"]
        positions.append(STRATEGY_TEXT["position"].format(label=field["label"], stance=stance, choice=choice))

    strategy = "\n".join((
        STRATEGY_SECTIONS[0],
        ROLE_DESCRIPTIONS[role_id],
        STRATEGY_TEXT["own_conditions"].format(conditions=", ".join(condition_titles)),
        "",
        STRATEGY_SECTIONS[1],
        *funding,
        "",
        STRATEGY_SECTIONS[2],
        *positions,


    ))
    if answers["custom_instructions"]:
        strategy += CUSTOM_INSTRUCTION_HEADING + answers["custom_instructions"]
    return strategy


def build_discussion_messages(*, current: dict, history: list[dict], kind: str,
                              chair: str, state: dict, levers_config: list[dict], total_cost: float,
                              objections: list[dict] | None = None) -> list:
    """Only shared context, role strategy and the public conversation reach discussion models."""
    personal_prompt = current["prompt"]
    instruction = {"statement": REPORT_PROMPT, "objection": LISTENER_PROMPT,
                   "reply": ANSWER_PROMPT}[kind]
    system = "\n\n".join((STATE_PROMPT, PERSONAL_PROMPT_HEADING.format(strategy=personal_prompt),
                          CASE_PROMPT, NEGOTIATION_CONTEXT, instruction))
    lines = [DISCUSSION_TURN_TEXT.format(chair=chair, kind=kind)]
    if kind in {"statement", "objection", "reply"}:
        target = json.loads((Path(__file__).parent / "web_backend" / "state_obje.json").read_text(encoding="utf-8-sig"))
        lines.append("Целевое состояние протокола:\n"
                     + json.dumps({"funding_by_role_millions": target["funding_by_role_millions"],
                                   "levers": target["levers"]}, ensure_ascii=False))
    contract = ["Текущее состояние протокола перед этим ходом (зафиксированные значения):",
                f"Смета проекта: {format_money(total_cost)}.", "Взносы сторон:"]
    contract.extend(f"- {name}: {format_money(player.get('contribution') or 0)}"
                    for name, player in state["players"].items())
    contract.append("Условия протокола:")
    contract.extend(f"- {lever['title']} ({lever['id']}): {state['levers'][lever['id']]}"
                    for lever in levers_config)
    lines.append("\n".join(contract))
    if kind in {"statement", "reply"}:
        player = state["players"].get(current["name"], {})
        if "max_budget" in player and "spent_on_levers" in player:
            limit = contribution_limit(player)
            if limit is not None:
                lines.append("Финансовое правило твоего хода: собственный взнос вместе с затратами на "
                             "активные собственные условия не может превысить бюджет и потолок анкеты. "
                             f"При текущих условиях предел взноса: {format_money(limit)}. "
                             "Если меняешь условия, пересчитай предел для нового состояния; "
                             "это относится и к взносу, оставленному без изменений.")
            for lever in levers_config:
                cost = float(lever.get("cost", 0))
                if (cost <= 0 or lever.get("type") != "bool"
                        or not is_owner(lever.get("owner", ""), current["name"])):
                    continue
                other_spending = player["spent_on_levers"] - (
                    cost if state["levers"].get(lever["id"]) is True else 0)
                with_lever = max(0.0, player["max_budget"] - other_spending - cost)
                if player.get("contribution_cap") is not None:
                    with_lever = min(with_lever, player["contribution_cap"])
                lines.append(f"Если установить {lever['id']}=true, взнос не более "
                             f"{format_money(with_lever)} (условие стоит {format_money(cost)}).")
    if kind == "objection":
        cycle_history = history[-(len(objections or []) + 1):]
        if cycle_history:
            lines.append("Текущий доклад и уже заданные к нему вопросы:\n" + render_history(cycle_history))
    elif kind == "reply":
        cycle_report = history[-(len(objections or []) + 1):-len(objections or [])] if objections else history[-1:]
        if cycle_report:
            lines.append("Текущий доклад:\n" + render_history(cycle_report))
    elif history:
        lines.append(DISCUSSION_HISTORY_HEADING + render_history(history))
    if kind == "reply":
        lines.append(DISCUSSION_OBJECTIONS_HEADING + "\n".join(
            DISCUSSION_OBJECTION_LINE.format(speaker=item["speaker"], speech=item["command"])
            for item in objections or []))
    return [SystemMessage(content=system), HumanMessage(content="\n\n".join(lines))]


def build_voting_messages(*, current: dict, state: dict, levers_config: list[dict],
                          total_cost: float, turn_number: int, total_voters: int,
                          majority_threshold: int, forecast_context: str = "") -> list:
    """The final protocol is shown only when each role votes."""
    speaker = current["name"]
    system = "\n\n".join((STATE_PROMPT, PERSONAL_PROMPT_HEADING.format(strategy=current["prompt"]),
                           CASE_PROMPT, NEGOTIATION_CONTEXT, VOTING_PROMPT))
    user = [VOTING_TURN_TEXT.format(turn=turn_number, total=total_voters, threshold=majority_threshold),
            render_draft_treaty(state, levers_config, total_cost),
            render_voter_checklist(speaker, current["profile"], state, levers_config, total_cost)]
    if forecast_context:
        user.append(VOTING_FORECAST_HEADING + forecast_context)
    return [SystemMessage(content=system), HumanMessage(content="\n\n".join(user))]
