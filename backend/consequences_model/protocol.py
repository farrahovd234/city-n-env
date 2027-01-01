"""Адаптер: итог игры Влада → Протокол."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .catalog import (CONDITION_DEFAULTS, CONDITIONS, GAME_VOTES, GUILT, GUILT_LABELS,
                      PLANT_MODE, PLANT_MODES, PLANT_REDUCED, ROLE_LABELS, TECHNOLOGY, TECHNOLOGY_MODES,
                      TECHNOLOGY_NDT, TIMELINE, YES_NO_CONDITIONS)
from .config import execution_config, timeline_months


def meets_funding_threshold(paid: float, total: float, *, config: dict[str, Any] | None = None) -> bool:
    exec_cfg = config["execution"] if config is not None else execution_config()
    return paid / total >= float(exec_cfg["min_coverage_to_build"])


@dataclass(frozen=True)
class Protocol:
    total_cost: float
    contributions: dict[str, float]
    conditions: dict[str, Any]
    votes: dict[str, bool | None]
    accepted: bool
    budgets: dict[str, float] = field(default_factory=dict)
    spent_on_conditions: dict[str, float] = field(default_factory=dict)
    warnings: tuple[str, ...] = field(default=())

    def supports(self, role: str) -> bool:
        """Роль поддержала протокол: голос «за». «Против» и «воздержался» — не поддержка."""
        return self.votes[role] is True

    def opposes(self, role: str) -> bool:
        """Роль проголосовала «против» (активное несогласие снижает полноту исполнения)."""
        return self.votes[role] is False

    @property
    def included(self) -> list[str]:
        """Условия, которые стали обязательствами владельцев: включённые «да/нет», режим 70% и технология НДТ."""
        return [condition for condition in CONDITIONS
                if (condition in YES_NO_CONDITIONS and self.conditions[condition] is True)
                or (condition == PLANT_MODE and self.conditions[condition] == PLANT_REDUCED)
                or (condition == TECHNOLOGY and self.conditions[condition] == TECHNOLOGY_NDT)]

    @property
    def promised_months(self) -> int:
        return int(self.conditions[TIMELINE])

    def overspend(self, role: str) -> float:
        """Насколько взнос роли вместе с расходами на условия больше её бюджета."""
        return self.contributions.get(role, 0) + self.spent_on_conditions.get(role, 0) - self.budgets[role]

    def financial_load(self) -> list[dict[str, float | str | None]]:
        rows = []
        for role in ROLE_LABELS:
            budget = self.budgets.get(role)
            pledged = self.contributions.get(role, 0)
            spending = self.spent_on_conditions.get(role, 0)
            committed = pledged + spending
            rows.append({"role_id": role, "budget_rub": budget, "pledged_rub": pledged,
                         "spent_on_conditions_rub": spending, "committed_rub": committed,
                         "budget_used_percent": round(100 * committed / budget, 2) if budget else None,
                         "over_budget_rub": max(0, self.overspend(role)) if budget is not None else None})
        return rows


def valid(condition: str, value: Any) -> bool:
    if condition == TIMELINE:
        low, high = timeline_months()
        return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    if condition == PLANT_MODE:
        return value in PLANT_MODES
    if condition == TECHNOLOGY:
        return value in TECHNOLOGY_MODES
    if condition == GUILT:
        return value in GUILT_LABELS
    return isinstance(value, bool)


def read_protocol(game_result: dict[str, Any]) -> Protocol:
    """Собирает итоговый протокол из результата партии."""
    warnings: list[str] = []
    roles: dict[str, str] = {}  # имя игрока → роль
    budgets = {}
    for profile in game_result.get("players") or []:
        if profile.get("id") not in ROLE_LABELS:
            warnings.append(f"Неизвестная роль {profile.get('id')} у игрока «{profile.get('name')}»: "
                            "игрок не учитывается.")
            continue
        roles[profile["name"]] = profile["id"]
        if profile.get("budget") is not None:
            budgets[profile["id"]] = profile["budget"]

    def role_of(name: str) -> str | None:
        if name not in roles:
            warnings.append(f"Неизвестный игрок «{name}»: его взнос и голос не учитываются.")
        return roles.get(name)

    state = game_result["state"]
    contributions, spent_on_conditions = {}, {}
    for name, record in (state.get("players") or {}).items():
        role = role_of(name)
        if role and record.get("contribution"):
            contributions[role] = record["contribution"]
        if role and record.get("spent_on_levers"):
            spent_on_conditions[role] = record["spent_on_levers"]

    game_conditions = state.get("levers") or {}
    conditions = {}
    for condition, default in CONDITION_DEFAULTS.items():
        value = game_conditions.get(condition, default)
        if not valid(condition, value):
            warnings.append(f"Недопустимое значение {value!r} условия «{CONDITIONS[condition]['label']}»: "
                            "взято значение по умолчанию.")
            value = default
        conditions[condition] = value
    for condition in game_conditions:
        if condition not in CONDITIONS:
            warnings.append(f"Неизвестное условие {condition}: в прогнозе не учитывается.")

    # Игрок без записи о голосе считается воздержавшимся.
    votes: dict[str, bool | None] = {role: None for role in ROLE_LABELS}
    for record in (game_result.get("voting_summary") or {}).get("records") or []:
        role = role_of(record.get("player"))
        if role and record.get("vote") not in GAME_VOTES:
            warnings.append(f"Неизвестный голос «{record.get('vote')}» у игрока «{record.get('player')}»: считается "
                            "«воздержался».")
        if role:
            votes[role] = GAME_VOTES.get(record.get("vote"))

    return Protocol(game_result["total_cost"], contributions, conditions, votes,
                    bool(game_result.get("consensus_reached")), budgets, spent_on_conditions,
                    tuple(dict.fromkeys(warnings)))
