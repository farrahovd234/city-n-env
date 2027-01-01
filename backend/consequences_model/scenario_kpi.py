"""Декларативный расчёт сценарных поправок к личным KPI ролей (без eval)."""

from __future__ import annotations

from typing import Any

from economy.budgets import role_budget_breakdown
from economy.config import MILLION, role_budget_millions

from .catalog import (
    MORATORIUM,
    PDK_PLAN,
    PLANT_MODE,
    PUBLIC_OVERSIGHT,
    RESIDENTS,
    ROLE_LABELS,
    SENSORS,
    TARIFFS,
    TAX_RELIEF,
    TECHNOLOGY,
    TECHNOLOGY_BASIC,
    TECHNOLOGY_NDT,
    TIMELINE,
    WATER,
)

_BOOL_LEVERS = (
    WATER,
    TARIFFS,
    SENSORS,
    TAX_RELIEF,
    MORATORIUM,
    PUBLIC_OVERSIGHT,
    PDK_PLAN,
)


def _compare(actual: Any, op: str, expected: Any) -> bool:
    """Безопасное сравнение значений без исключений при None."""
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    if actual is None or expected is None:
        return False
    if op == "<":
        return actual < expected
    if op == "<=":
        return actual <= expected
    if op == ">":
        return actual > expected
    if op == ">=":
        return actual >= expected
    raise ValueError(f"Неизвестный оператор сравнения: {op!r}")


def _acting_levers_dict(
    *,
    acting: set[str],
    promised_months: int,
    guilt: str | None,
) -> dict[str, Any]:
    """Собирает словарь действующих рычагов после исполнения и аннулирования ПДК."""
    levers: dict[str, Any] = {
        TIMELINE: int(promised_months),
        "guilt": guilt or "shared",
        PLANT_MODE: "70%" if PLANT_MODE in acting else "100%",
        TECHNOLOGY: TECHNOLOGY_NDT if TECHNOLOGY in acting else TECHNOLOGY_BASIC,
    }
    for lever_id in _BOOL_LEVERS:
        levers[lever_id] = lever_id in acting
    return levers


def _effective_remaining_mln(
    *,
    role_id: str,
    budgets_rub: dict[str, float],
    acting_levers: dict[str, Any],
    paid_role_mln: float,
    lever_overrides: dict[str, Any] | None,
    economy_preset_id: str | None,
) -> float:
    """Остаток доступного резерва роли в млн ₽ после активных рычагов и взноса в смету."""
    if role_id in budgets_rub:
        base_budget_rub = float(budgets_rub[role_id])
    else:
        base_budget_rub = float(role_budget_millions(role_id, preset_id=economy_preset_id) * MILLION)
    breakdown = role_budget_breakdown(
        role_id,
        base_budget_rub,
        acting_levers,
        lever_overrides=lever_overrides,
    )
    effective_mln = float(breakdown["effective_budget"]) / MILLION
    return max(0.0, effective_mln - paid_role_mln)


def apply_scenario_kpis(
    kpis: dict[str, dict[str, Any]],
    *,
    kpi_rules: list[dict[str, Any]],
    accepted: bool,
    acting: set[str],
    guilt: str | None,
    promised_months: int,
    commissioning_month: int | None,
    paid_rub: float,
    total_cost_rub: float,
    contributions_paid_rub: dict[str, float],
    budgets_rub: dict[str, float],
    support: dict[str, bool],
    health: dict[str, Any],
    migration: dict[str, Any],
    ovos_challenge: dict[str, Any],
    pdk_breach: dict[str, Any],
    repeat_accident: dict[str, Any],
    esg: dict[str, Any],
    political: dict[str, str],
    opposes: dict[str, bool] | None = None,
    lever_overrides: dict[str, Any] | None = None,
    economy_preset_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Применяет декларативные правила сценария к копии kpis и добавляет прозрачную расшифровку."""
    acting_levers = _acting_levers_dict(
        acting=acting,
        promised_months=promised_months,
        guilt=guilt,
    )
    paid_ratio = (float(paid_rub) / float(total_cost_rub)) if total_cost_rub > 0 else 1.0
    common_ctx: dict[str, Any] = {
        "accepted": bool(accepted),
        "commissioned": commissioning_month is not None,
        "net_migration": int(migration["net_migration"]),
        "city_capital_pct": float(migration["city_capital_pct"]),
        "city_capital_delta_mln": float(migration["city_capital_delta_rub"]) / MILLION,
        "guilt": guilt if accepted else None,
        "ovos_level": str(ovos_challenge["level"]),
        "plant_mode_70": PLANT_MODE in acting,
        "water_supply": WATER in acting,
        "open_sensors": SENSORS in acting,
        "public_oversight": PUBLIC_OVERSIGHT in acting,
        "pdk_plan": PDK_PLAN in acting,
        "pdk_breached": bool(pdk_breach["breached"]),
        "protest_moratorium": MORATORIUM in acting,
        "has_ndt": TECHNOLOGY in acting,
        "deaths": int(health["deaths"]),
        "lost_health": int(health["lost_health"]),
        "paid_ratio": paid_ratio,
        "esg_delta_mln": float(esg["esg_delta_mln"]),
        "governor_status": str(political["governor_status"]),
        "mayor_status": str(political["mayor_status"]),
        "support_residents": bool(support.get(RESIDENTS, False)),
        "repeat_accident_risk_pct": repeat_accident["risk_pct"],
        "repeat_accident_occurred": bool(repeat_accident["occurred"]),
    }

    effects_by_role: dict[str, list[dict[str, Any]]] = {role: [] for role in ROLE_LABELS}
    deltas_by_role: dict[str, float] = {role: 0.0 for role in ROLE_LABELS}

    for rule in kpi_rules:
        role_id = str(rule["role_id"])
        if role_id not in kpis:
            continue
        rule_id = str(rule["id"])
        rule_type = str(rule["type"])
        label = str(rule["label"])
        paid_role_mln = float(contributions_paid_rub.get(role_id, 0.0)) / MILLION
        role_ctx = {**common_ctx, "paid_role_mln": paid_role_mln}

        delta_mln = 0.0
        triggered = False
        effect_label = label

        if rule_type == "remaining_multiplier":
            req_accepted = bool(rule.get("require_accepted", False))
            req_commissioned = bool(rule.get("require_commissioned", False))
            req_not_opposed = bool(rule.get("require_not_opposed", False))
            role_opposed = bool((opposes or {}).get(role_id, False))
            if (
                (not req_accepted or accepted)
                and (not req_commissioned or commissioning_month is not None)
                and (not req_not_opposed or not role_opposed)
            ):
                remaining_mln = _effective_remaining_mln(
                    role_id=role_id,
                    budgets_rub=budgets_rub,
                    acting_levers=acting_levers,
                    paid_role_mln=paid_role_mln,
                    lever_overrides=lever_overrides,
                    economy_preset_id=economy_preset_id,
                )
                cap = rule.get("cap_mln")
                capped = min(remaining_mln, float(cap)) if cap is not None else remaining_mln
                delta_mln = round(capped * float(rule["multiplier"]), 1)
                triggered = delta_mln != 0.0
            elif req_not_opposed and role_opposed and rule.get("miss_label"):
                effect_label = str(rule["miss_label"])
        elif rule_type == "condition_delta":
            all_clauses = rule.get("all") or []
            any_clauses = rule.get("any") or []
            all_ok = all(_compare(role_ctx.get(c["metric"]), c["op"], c["value"]) for c in all_clauses)
            any_ok = (not any_clauses) or any(
                _compare(role_ctx.get(c["metric"]), c["op"], c["value"]) for c in any_clauses
            )
            if all_ok and any_ok:
                delta_mln = round(float(rule["delta_mln"]), 1)
                triggered = True
            elif rule.get("miss_label"):
                effect_label = str(rule["miss_label"])
        elif rule_type == "metric_share_delta":
            metric_val = role_ctx.get(str(rule["metric"]))
            if metric_val is not None:
                delta_mln = round(float(metric_val) * float(rule["multiplier"]), 1)
                triggered = delta_mln != 0.0
        else:
            raise ValueError(f"Неизвестный тип сценарного правила {rule_type!r} ({rule_id})")

        if triggered or rule.get("miss_label"):
            effects_by_role[role_id].append(
                {
                    "id": rule_id,
                    "type": rule_type,
                    "label": effect_label,
                    "value_mln": delta_mln,
                    "triggered": triggered,
                }
            )
        if triggered and delta_mln != 0.0:
            deltas_by_role[role_id] += delta_mln

    updated: dict[str, dict[str, Any]] = {}
    for role_id, entry in kpis.items():
        role_effects = effects_by_role.get(role_id, [])
        scenario_delta = round(deltas_by_role.get(role_id, 0.0), 1)
        new_breakdown = list(entry["breakdown"])
        for eff in role_effects:
            if eff["triggered"] and eff["value_mln"] != 0.0:
                new_breakdown.append(
                    {
                        "label": f"Условия сценария: {eff['label']}",
                        "value_mln": eff["value_mln"],
                    }
                )
        new_total = round(float(entry["total_mln"]) + scenario_delta, 1)
        updated[role_id] = {
            **entry,
            "total_mln": new_total,
            "total_rub": round(new_total * MILLION),
            "breakdown": new_breakdown,
            "scenario_delta_mln": scenario_delta,
            "scenario_effects": role_effects,
        }
    return updated
