"""Прогноз по итогу игры: протокол → исполнение → состояние города → исход."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from scenarios import get_scenario

from .catalog import (CONDITIONS, FULL, GUILT, HOLDING, NGO, NONE, OUTCOMES, PARTIAL, PLANT_MODE, PUBLIC_OVERSIGHT,
                      RECONSTRUCTION_OWNER, RESIDENTS, ROLE_LABELS, SENSORS, STANDALONE_CONDITIONS,
                      TECHNOLOGY, TECHNOLOGY_BASIC, WATER)
from .config import (active_model_version, execution_config, fates_config, horizon_months,
                     merge_model_config, migration_config, water_max_months)
from .explain import fired_rules
from .fates import build_role_fates
from .metrics import (build_public_discussion_protocol, compute_esg, compute_health, compute_kpis,
                      compute_migration_and_capital, compute_political_statuses, derive_seed,
                      evaluate_ovos_challenge, evaluate_pdk_breach, evaluate_protest_risk,
                      evaluate_repeat_accident, evaluate_sabotages)
from .protocol import Protocol, meets_funding_threshold, read_protocol
from .report import render_herald_text, render_report
from .scenario_kpi import apply_scenario_kpis


def execute(protocol: Protocol, excluded: str | None = None) -> dict[str, Any]:
    """Шаг 1: насколько каждая роль выполнила свои обязательства.

    excluded — роль, чьи обязательства считаются невыполненными (контрфактический прогон).
    """
    def by_vote(owner: str) -> str:
        if owner == excluded:
            return NONE
        return PARTIAL if protocol.opposes(owner) else FULL

    if protocol.accepted:
        contributions = {role: by_vote(role) for role in protocol.contributions}
        conditions = {condition: by_vote(CONDITIONS[condition]["owner"]) for condition in protocol.included}
        reconstruction = by_vote(RECONSTRUCTION_OWNER)
    else:
        contributions = dict.fromkeys(protocol.contributions, NONE)
        conditions = dict.fromkeys(protocol.included, NONE)
        for condition in STANDALONE_CONDITIONS:
            owner = CONDITIONS[condition]["owner"]
            if condition in conditions and owner != excluded and protocol.supports(owner):
                conditions[condition] = PARTIAL
        reconstruction = NONE
    return {"contributions": contributions, "conditions": conditions, "reconstruction": reconstruction}


def paid_in(protocol: Protocol, execution: dict[str, Any], *, config: dict[str, Any] | None = None) -> float:
    """Сколько денег реально внесено: полностью — весь взнос, частично — половина."""
    paid_part = (config["execution"] if config is not None else execution_config())["paid_part"]
    return sum(amount * float(paid_part[execution["contributions"][role]]) for role, amount in protocol.contributions.items())


def commissioning(protocol: Protocol, execution: dict[str, Any], *,
                  paid: float | None = None,
                  extra_delays: list[tuple[int, str]] | None = None,
                  config: dict[str, Any] | None = None) -> tuple[int | None, list[tuple[int, str]]]:
    """Месяц ввода очистных от голосования (None — не введены к году 10) и задержки с причинами."""
    paid = paid_in(protocol, execution, config=config) if paid is None else paid
    reconstruction = execution["reconstruction"]
    if reconstruction == NONE or not meets_funding_threshold(paid, protocol.total_cost, config=config):
        return None, []
    cfg = config["execution"] if config is not None else execution_config()
    delays = []
    if reconstruction == PARTIAL:
        delays.append((int(cfg["delay_partial_reconstruction_months"]), "реконструкция выполнена частично"))
    if paid < protocol.total_cost and protocol.total_cost > 0:
        ratio = (protocol.total_cost - paid) / protocol.total_cost
        if ratio <= float(cfg["minor_deficit_ratio"]):
            delays.append((int(cfg["delay_minor_underfunding_months"]), "незначительный дефицит сметы"))
        elif ratio <= float(cfg["moderate_deficit_ratio"]):
            delays.append((int(cfg["delay_moderate_underfunding_months"]), "умеренный дефицит сметы"))
        else:
            delays.append((int(cfg["delay_underfunded_months"]), "крупный дефицит сметы"))
    if extra_delays:
        delays.extend(extra_delays)
    month = protocol.promised_months + sum(months for months, _ in delays)
    horizon = int(config["horizon_months"]) if config is not None else horizon_months()
    return (month, delays) if month <= horizon else (None, delays)


def shares(protocol: Protocol) -> dict[str, float]:
    """Доля каждой роли в смете по заявленным взносам."""
    return {role: protocol.contributions.get(role, 0) / protocol.total_cost for role in ROLE_LABELS}


def _is_open_river_gold(f: dict[str, Any], *, config: dict[str, Any] | None = None) -> bool:
    mig_cfg = config["migration"] if config is not None else migration_config()
    long_70_limit = int(mig_cfg["capital_long_70_threshold_months"])
    return (
        f["month"] is not None
        and f["month"] <= f["promised_months"]
        and not (f["has_plant_70"] and f["month"] > long_70_limit)
        and f["monitoring_ok"]
        and f["has_ndt"]
        and f["has_oversight"]
        and f["ovos_challenge"]["level"] == "low"
        and not f["pdk_breach"]["breached"]
        and not f.get("repeat_accident_occurred", False)
        and all(value == FULL for value in f["levels"])
        and f["support"][RESIDENTS]
        and f["support"][NGO]
    )


def _is_industrial_slump(f: dict[str, Any], *, config: dict[str, Any] | None = None) -> bool:
    net_migration = f.get("net_migration")
    if net_migration is None or f["month"] is None or not f["has_plant_70"]:
        return False
    mig_cfg = config["migration"] if config is not None else migration_config()
    fate_cfg = config["fates"] if config is not None else fates_config()
    min_months = int(mig_cfg["capital_long_70_threshold_months"])
    max_migration = int(fate_cfg["migration_warning"])
    return f["month"] > min_months and net_migration <= max_migration


# Исходы проверяются по порядку, срабатывает первый подходящий.
ACCEPTED_RULES = (
    ("nedostroy", lambda f, _cfg: f["month"] is None),
    ("second_accident", lambda f, _cfg: bool(f.get("repeat_accident_occurred", False))),
    ("pdk_failure", lambda f, _cfg: bool(f["pdk_breach"]["breached"])),
    ("without_residents", lambda f, _cfg: not f["support"][RESIDENTS] and not f["support"][NGO]),
    ("dolgostroy", lambda f, _cfg: f["late_water_gap"]),
    ("industrial_slump", lambda f, cfg: _is_industrial_slump(f, config=cfg)),
    ("open_river", lambda f, cfg: _is_open_river_gold(f, config=cfg)),
    ("closed_data", lambda f, _cfg: not f["monitoring_ok"]),
    ("compromise", lambda f, _cfg: True),
)
REJECTED_RULES = (
    ("each_for_self", lambda f, _cfg: bool(f["standalone_measures"])),
    ("stagnation", lambda f, _cfg: True),
)


def choose_outcome(protocol: Protocol, facts: dict[str, Any], *, config: dict[str, Any] | None = None) -> dict[str, str]:
    rules = ACCEPTED_RULES if protocol.accepted else REJECTED_RULES
    outcome_id = next(outcome_id for outcome_id, applies in rules if applies(facts, config))
    return {"id": outcome_id, **OUTCOMES[outcome_id]}


def simulate(
    protocol: Protocol,
    excluded: str | None = None,
    *,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    execution = execute(protocol, excluded)
    paid = paid_in(protocol, execution, config=config)
    # Условие влияет на город, только если выполнено полностью.
    acting = {condition for condition, value in execution["conditions"].items() if value == FULL}
    support = {role: protocol.supports(role) for role in ROLE_LABELS}

    # 3.3.3. Срыв контрольных точек ПДК аннулирует мораторий и налоговые льготы.
    pdk_breach = evaluate_pdk_breach(
        accepted=protocol.accepted,
        acting=acting,
        paid_rub=paid,
        total_cost_rub=protocol.total_cost,
        config=config,
    )
    for annulled_id in pdk_breach["annulled"]:
        acting.discard(annulled_id)

    # 3.3.1. Процедурный риск оспаривания ОВОС сдвигает срок ввода очистных.
    ovos_challenge = evaluate_ovos_challenge(
        accepted=protocol.accepted,
        promised_months=protocol.promised_months,
        acting=acting,
        support=support,
        config=config,
    )
    extra_delays = [
        (int(item["delay_months"]), f"ОВОС: {item['label'].lower()}")
        for item in ovos_challenge["triggers"]
    ]
    month, delays = commissioning(protocol, execution, paid=paid, extra_delays=extra_delays, config=config)
    water_limit = int(config["water_max_months"]) if config is not None else water_max_months()

    standalone_measures = [condition for condition in STANDALONE_CONDITIONS
                           if not protocol.accepted and execution["conditions"].get(condition) == PARTIAL]
    facts = {
        "month": month,
        "delays": delays,
        "promised_months": protocol.promised_months,
        "paid": paid,
        "contributions": execution["contributions"],
        "conditions": execution["conditions"],
        "reconstruction": execution["reconstruction"],
        "levels": [*execution["contributions"].values(), *execution["conditions"].values(),
                   execution["reconstruction"]],
        "acting": acting,
        "included": protocol.included,
        "guilt": protocol.conditions[GUILT] if protocol.accepted else None,
        "support": support,
        "shares": shares(protocol),
        "late_water_gap": month is not None and month > protocol.promised_months
        and (WATER not in acting or month > water_limit),
        "standalone_measures": standalone_measures,
        "over_budget": {role for role in protocol.budgets if protocol.overspend(role) > 0},
        "monitoring_ok": SENSORS in acting,
        "has_ndt": TECHNOLOGY in acting,
        "has_oversight": PUBLIC_OVERSIGHT in acting,
        "has_plant_70": PLANT_MODE in acting,
        "pdk_breach": pdk_breach,
        "ovos_challenge": ovos_challenge,
        "repeat_accident_occurred": False,
        "net_migration": None,
    }
    return {"execution": execution, "facts": facts, "outcome": choose_outcome(protocol, facts, config=config)}


def forecast(
    game_result: dict[str, Any],
    *,
    seed: int | None = None,
    roll_events: bool = True,
    scenario_id: str | None = None,
) -> dict[str, Any]:
    """Рассчитывает прогноз по итогу партии (v6).

    До голосования следует передавать `roll_events=False`, чтобы не разыгрывать
    повторную аварию раньше финала.
    """
    game_status = game_result.get("status", "completed")
    if game_status != "completed":
        labels = {"running": "продолжается", "failed": "прервана из-за ошибки", "cancelled": "отменена"}
        label = labels.get(game_status, "имеет неизвестный статус") if isinstance(game_status, str) else "имеет неизвестный статус"
        return {
            "status": "skipped",
            "game_status": game_status,
            "herald_text": "Игра не завершена. Итоги последствий появятся после завершения партии.",
            "report": f"# Прогноз не рассчитан\n\nИгра не завершена: {label}. Смотрите промежуточный отчёт переговоров.",
        }

    effective_scenario_id = scenario_id if scenario_id is not None else game_result.get("scenario_id")
    scenario: dict[str, Any] | None = None
    model_cfg: dict[str, Any] | None = None
    lever_overrides: dict[str, Any] | None = None
    kpi_rules: list[dict[str, Any]] = []
    scenario_title: str | None = None
    economy_preset_id: str | None = None
    if effective_scenario_id:
        scenario = get_scenario(str(effective_scenario_id))
        scenario_title = str(scenario["title"])
        economy_preset_id = str(scenario["economy_preset_id"])
        lever_overrides = scenario.get("lever_effect_overrides") or {}
        consequences_overrides = scenario.get("consequences_overrides") or {}
        model_cfg = merge_model_config(consequences_overrides) if consequences_overrides else None
        kpi_rules = list(scenario.get("kpi_rules") or [])

    protocol = read_protocol(game_result)
    run = simulate(protocol, config=model_cfg)
    facts = run["facts"]
    without_role = {
        role: simulate(protocol, excluded=role, config=model_cfg)["outcome"]["name"]
        for role in ROLE_LABELS
    }

    resolved_seed = derive_seed(
        seed=seed if isinstance(seed, int) and not isinstance(seed, bool) else game_result.get("seed"),
        game_id=game_result.get("game_id"),
        payload={
            "total_cost": protocol.total_cost,
            "contributions": protocol.contributions,
            "conditions": protocol.conditions,
            "votes": protocol.votes,
            "accepted": protocol.accepted,
        },
    )
    paid_part = (model_cfg["execution"] if model_cfg is not None else execution_config())["paid_part"]
    contributions_paid_rub = {
        role: protocol.contributions.get(role, 0.0) * float(paid_part[facts["contributions"].get(role, NONE)])
        for role in ROLE_LABELS
    }
    pdk_breach = facts["pdk_breach"]
    ovos_challenge = facts["ovos_challenge"]
    repeat_accident = evaluate_repeat_accident(
        acting=facts["acting"],
        commissioning_month=facts["month"],
        seed=resolved_seed,
        roll_events=roll_events,
        config=model_cfg,
    )
    facts["repeat_accident_occurred"] = bool(repeat_accident["occurred"])
    protest_risk = evaluate_protest_risk(
        accepted=protocol.accepted,
        acting=facts["acting"],
        support=facts["support"],
        commissioning_month=facts["month"],
        pdk_breached=pdk_breach["breached"],
        seed=resolved_seed,
        roll_events=roll_events,
        config=model_cfg,
    )
    gold_candidate = (
        "open_river"
        if (protocol.accepted and _is_open_river_gold(facts, config=model_cfg))
        else run["outcome"]["id"]
    )
    health = compute_health(
        acting=facts["acting"],
        commissioning_month=facts["month"],
        pdk_breached=pdk_breach["breached"],
        repeat_accident_occurred=repeat_accident["occurred"],
        config=model_cfg,
    )
    migration = compute_migration_and_capital(
        outcome_id=gold_candidate,
        acting=facts["acting"],
        support=facts["support"],
        commissioning_month=facts["month"],
        protest_risk=protest_risk,
        config=model_cfg,
    )
    facts["net_migration"] = migration["net_migration"]
    outcome = choose_outcome(protocol, facts, config=model_cfg)
    opposes = {role: protocol.opposes(role) for role in ROLE_LABELS}
    sabotages = evaluate_sabotages(
        accepted=protocol.accepted,
        acting=facts["acting"],
        commissioning_month=facts["month"],
        contributions_paid_rub=contributions_paid_rub,
        total_cost_rub=protocol.total_cost,
        ovos_challenge_level=ovos_challenge["level"],
        pdk_breached=pdk_breach["breached"],
        net_migration=migration["net_migration"],
        config=model_cfg,
    )
    esg = compute_esg(
        accepted=protocol.accepted,
        acting=facts["acting"],
        guilt=facts["guilt"],
        ovos_challenge_level=ovos_challenge["level"],
        lost_health=health["lost_health"],
        commissioning_month=facts["month"],
        pdk_breached=pdk_breach["breached"],
        protest_occurred=protest_risk["occurred"],
        holding_opposed=opposes.get(HOLDING, False),
        sabotages=sabotages,
        config=model_cfg,
    )
    political = compute_political_statuses(
        accepted=protocol.accepted,
        acting=facts["acting"],
        guilt=facts["guilt"],
        commissioning_month=facts["month"],
        promised_months=protocol.promised_months,
        net_migration=migration["net_migration"],
        ovos_challenge_level=ovos_challenge["level"],
        pdk_breached=pdk_breach["breached"],
        lost_health=health["lost_health"],
        config=model_cfg,
    )
    kpis = compute_kpis(
        accepted=protocol.accepted,
        acting=facts["acting"],
        guilt=facts["guilt"],
        commissioning_month=facts["month"],
        contributions_paid_rub=contributions_paid_rub,
        budgets_rub=protocol.budgets,
        health=health,
        migration=migration,
        ovos_challenge=ovos_challenge,
        pdk_breach=pdk_breach,
        repeat_accident=repeat_accident,
        esg=esg,
        protest_risk=protest_risk,
        sabotages=sabotages,
        opposes=opposes,
        config=model_cfg,
        lever_overrides=lever_overrides,
    )
    if kpi_rules:
        kpis = apply_scenario_kpis(
            kpis,
            kpi_rules=kpi_rules,
            accepted=protocol.accepted,
            acting=facts["acting"],
            guilt=facts["guilt"],
            promised_months=protocol.promised_months,
            commissioning_month=facts["month"],
            paid_rub=facts["paid"],
            total_cost_rub=protocol.total_cost,
            contributions_paid_rub=contributions_paid_rub,
            budgets_rub=protocol.budgets,
            support=facts["support"],
            health=health,
            migration=migration,
            ovos_challenge=ovos_challenge,
            pdk_breach=pdk_breach,
            repeat_accident=repeat_accident,
            esg=esg,
            political=political,
            opposes={role: protocol.opposes(role) for role in ROLE_LABELS},
            lever_overrides=lever_overrides,
            economy_preset_id=economy_preset_id,
        )
    public_discussion_protocol = build_public_discussion_protocol(
        accepted=protocol.accepted,
        promised_months=protocol.promised_months,
        commissioning_month=facts["month"],
        acting=facts["acting"],
        included=set(protocol.included),
        support=facts["support"],
        technology=str(protocol.conditions.get(TECHNOLOGY, TECHNOLOGY_BASIC)),
        ovos_challenge=ovos_challenge,
        pdk_breach=pdk_breach,
        repeat_accident=repeat_accident,
        protest_risk=protest_risk,
        sabotages=sabotages,
        config=model_cfg,
    )
    role_fates = build_role_fates(
        acting=facts["acting"],
        guilt=facts["guilt"],
        commissioning_month=facts["month"],
        promised_months=protocol.promised_months,
        ovos_challenge=ovos_challenge,
        pdk_breach=pdk_breach,
        repeat_accident=repeat_accident,
        health=health,
        migration=migration,
        esg=esg,
        political=political,
        kpis=kpis,
    )

    result = {
        "model_version": active_model_version(),
        "scenario_id": str(effective_scenario_id) if effective_scenario_id else None,
        "scenario_title": scenario_title,
        "seed": resolved_seed if roll_events else None,
        "roll_events": roll_events,
        "outcome": outcome,
        "protocol": {**asdict(protocol), "included": protocol.included},
        "financial_load": protocol.financial_load(),
        "promised_months": protocol.promised_months,
        "paid": facts["paid"],
        "execution": run["execution"],
        "commissioning_month": facts["month"],
        "ovos_review": {
            "challenge": ovos_challenge,
            "pdk_breach": pdk_breach,
            "repeat_accident": repeat_accident,
            "protest_risk": protest_risk,
            "sabotages": sabotages,
        },
        "metrics": {
            "health": health,
            "migration": migration,
            "esg": esg,
            "political": political,
        },
        "kpis": kpis,
        "role_fates": role_fates,
        "public_discussion_protocol": public_discussion_protocol,
        "explanation": {
            "rules": fired_rules(
                protocol, facts, outcome,
                repeat_accident=repeat_accident, protest_risk=protest_risk,
                sabotages=sabotages, config=model_cfg,
            ),
            "without_role": without_role,
        },
        "warnings": list(protocol.warnings),
    }
    result["report"] = render_report(result)
    result["herald_text"] = render_herald_text(result)
    return result
