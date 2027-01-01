"""Математическое ядро модели последствий (v6, разделы 3.1–3.4 и 4).

Все числовые веса и пороги читаются из `config.json` через `config.py`, а прямые
стоимости/бонусы рычагов и стартовые бюджеты по умолчанию — из `economy` (единый источник правды).
"""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any

from economy.budgets import lever_effects_for_value
from economy.config import MILLION, role_budget_millions

from .catalog import (
    ADMIN,
    GOVERNOR_LEADER,
    GOVERNOR_NEUTRAL,
    GOVERNOR_RED_ZONE,
    GUILT_ON_CITY,
    GUILT_ON_HOLDING,
    HOLDING,
    MAYOR_CRITICIZED,
    MAYOR_REELECTED,
    MAYOR_RESIGNATION,
    MORATORIUM,
    NGO,
    OVOS_RISK_LABELS,
    PDK_PLAN,
    PLANT_MODE,
    PUBLIC_OVERSIGHT,
    REGION,
    RESIDENTS,
    SENSORS,
    TARIFFS,
    TAX_RELIEF,
    TECHNOLOGY,
    TECHNOLOGY_BASIC,
    TECHNOLOGY_LABELS,
    TECHNOLOGY_NDT,
    WATER,
)
from .config import (
    esg_config,
    health_config,
    horizon_months,
    kpi_config,
    migration_config,
    ovos_config,
    political_config,
    water_max_months,
)


def _lever_delta_mln(
    lever_id: str,
    value: Any,
    role_id: str,
    *,
    lever_overrides: dict[str, Any] | None = None,
) -> float:
    """Денежный эффект рычага для роли в млн ₽ из единого конфига экономики."""
    return float(lever_effects_for_value(lever_id, value, lever_overrides=lever_overrides).get(role_id, 0))


def derive_seed(
    *,
    seed: int | None = None,
    game_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """Возвращает устойчивый seed для детерминированного розыгрыша повторной аварии."""
    if isinstance(seed, int) and not isinstance(seed, bool):
        return seed
    if isinstance(game_id, str) and game_id:
        return int.from_bytes(hashlib.sha256(game_id.encode("utf-8")).digest()[:8], "big")
    serialized = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return int.from_bytes(hashlib.sha256(serialized).digest()[:8], "big")


def evaluate_ovos_challenge(
    *,
    accepted: bool,
    promised_months: int,
    acting: set[str],
    support: dict[str, bool],
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.3.1. Проверяет три независимых триггера оспаривания ОВОС."""
    triggers: list[dict[str, Any]] = []
    if not accepted:
        return {
            "level": "low",
            "level_label": OVOS_RISK_LABELS["low"],
            "delay_months": 0,
            "fine_mln": 0.0,
            "fine_rub": 0,
            "triggers": triggers,
        }

    cfg = (config["ovos"] if config is not None else ovos_config())["challenge_triggers"]
    open_sensors = SENSORS in acting
    public_oversight = PUBLIC_OVERSIGHT in acting
    is_basic = TECHNOLOGY not in acting

    if not open_sensors and not public_oversight:
        item = cfg["no_transparency"]
        triggers.append({
            "id": "no_transparency",
            "label": "Нет открытых датчиков и общественного контроля ОВОС",
            "delay_months": int(item["delay_months"]),
            "fine_mln": float(item["fine_mln"]),
        })
    if not support.get(RESIDENTS) and not support.get(NGO):
        item = cfg["no_public_support"]
        triggers.append({
            "id": "no_public_support",
            "label": "Ни жители, ни Эко-НКО не проголосовали «за»",
            "delay_months": int(item["delay_months"]),
            "fine_mln": float(item["fine_mln"]),
        })
    slow = cfg["slow_basic"]
    if promised_months >= int(slow["timeline_months"]) and is_basic:
        triggers.append({
            "id": "slow_basic",
            "label": f"Срок {int(slow['timeline_months'])} мес. при базовом ремонте (без НДТ)",
            "delay_months": int(slow["delay_months"]),
            "fine_mln": float(slow["fine_mln"]),
        })

    count = len(triggers)
    level = "low" if count == 0 else ("elevated" if count == 1 else "critical")
    delay_months = sum(int(item["delay_months"]) for item in triggers)
    fine_mln = sum(float(item["fine_mln"]) for item in triggers)
    return {
        "level": level,
        "level_label": OVOS_RISK_LABELS[level],
        "delay_months": delay_months,
        "fine_mln": fine_mln,
        "fine_rub": round(fine_mln * MILLION),
        "triggers": triggers,
    }


def evaluate_pdk_breach(
    *,
    accepted: bool,
    acting: set[str],
    paid_rub: float,
    total_cost_rub: float,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.3.3. Проверяет срыв контрольных точек ПДК (6 и 12 мес.)."""
    if not accepted or PDK_PLAN not in acting:
        return {
            "breached": False,
            "reasons": [],
            "annulled": [],
            "fine_mln": 0.0,
            "fine_rub": 0,
        }

    cfg = (config["ovos"] if config is not None else ovos_config())["pdk_breach"]
    min_coverage = float(cfg["min_coverage"])
    coverage = (paid_rub / total_cost_rub) if total_cost_rub > 0 else 1.0

    reasons: list[str] = []
    if coverage < min_coverage:
        reasons.append(f"недофинансирование сметы ({coverage:.0%} < {min_coverage:.0%})")
    if PLANT_MODE not in acting and TECHNOLOGY not in acting:
        reasons.append("работа комбината на 100% мощности при базовом ремонте (без НДТ)")

    if not reasons:
        return {
            "breached": False,
            "reasons": [],
            "annulled": [],
            "fine_mln": 0.0,
            "fine_rub": 0,
        }

    annulled = [lever_id for lever_id in (MORATORIUM, TAX_RELIEF) if lever_id in acting]
    fine_mln = float(cfg["fine_mln"])
    return {
        "breached": True,
        "reasons": reasons,
        "annulled": annulled,
        "fine_mln": fine_mln,
        "fine_rub": round(fine_mln * MILLION),
    }


def evaluate_repeat_accident(
    *,
    acting: set[str],
    commissioning_month: int | None,
    seed: int,
    roll_events: bool,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.3.2. Рассчитывает вероятность повторной аварии и (при roll_events=True) разыгрывает её."""
    if commissioning_month is None:
        return {
            "risk_pct": None,
            "label": "не рассчитывается (очистные не введены)",
            "rolled": False,
            "occurred": False,
            "seed": None,
            "fine_mln": 0.0,
            "fine_rub": 0,
        }

    ovos_cfg = config["ovos"] if config is not None else ovos_config()
    risks = ovos_cfg["repeat_accident_risk_pct"]
    has_ndt = TECHNOLOGY in acting
    has_sensors = SENSORS in acting
    has_oversight = PUBLIC_OVERSIGHT in acting

    if has_ndt:
        if has_sensors and has_oversight:
            risk_pct, label = int(risks["ndt_full_control"]), "минимальный"
        else:
            risk_pct, label = int(risks["ndt_partial_or_no_control"]), "низкий"
    else:
        if has_sensors and has_oversight:
            risk_pct, label = int(risks["basic_full_control"]), "умеренный"
        elif has_sensors or has_oversight:
            risk_pct, label = int(risks["basic_partial_control"]), "повышенный"
        else:
            risk_pct, label = int(risks["basic_no_control"]), "критический"

    occurred = False
    rolled = False
    if roll_events:
        rolled = True
        occurred = random.Random(seed).random() < (risk_pct / 100.0)

    fine_mln = float(ovos_cfg["repeat_accident_fine_mln"]) if occurred else 0.0
    return {
        "risk_pct": risk_pct,
        "label": label,
        "rolled": rolled,
        "occurred": occurred,
        "seed": seed if rolled else None,
        "fine_mln": fine_mln,
        "fine_rub": round(fine_mln * MILLION),
    }


_PROTEST_SEED_SALT = 0x50524F54


def evaluate_protest_risk(
    *,
    accepted: bool,
    acting: set[str],
    support: dict[str, bool],
    commissioning_month: int | None,
    pdk_breached: bool,
    seed: int,
    roll_events: bool,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.3.4. Риск забастовок, протестов и коллективных исков (рычаг protest_moratorium)."""
    ovos_cfg = config["ovos"] if config is not None else ovos_config()
    cfg = ovos_cfg["protest_risk"]
    labels = cfg["labels"]
    has_moratorium = MORATORIUM in acting
    if not accepted:
        key = "rejected_protocol"
    elif commissioning_month is None:
        key = "nedostroy_with_moratorium" if has_moratorium else "nedostroy_no_moratorium"
    elif has_moratorium:
        key = "protected_by_moratorium"
    elif not support.get(RESIDENTS):
        key = "no_resident_support"
    elif pdk_breached or TARIFFS not in acting:
        key = "unmet_conditions"
    else:
        key = "calm"
    risk_pct, label = int(cfg[key]), str(labels[key])

    protest_seed = seed ^ _PROTEST_SEED_SALT
    occurred = False
    rolled = False
    if roll_events and risk_pct > 0:
        rolled = True
        occurred = random.Random(protest_seed).random() < (risk_pct / 100.0)
    elif roll_events and risk_pct == 0:
        rolled = True
        occurred = False

    fine_holding = float(cfg["fine_holding_mln"]) if occurred else 0.0
    fine_region = float(cfg["fine_region_mln"]) if occurred else 0.0
    fine_admin = float(cfg["fine_admin_mln"]) if occurred else 0.0
    migration_penalty = int(cfg["migration_penalty"]) if occurred else 0
    esg_penalty = float(cfg["esg_penalty_mln"]) if occurred else 0.0

    return {
        "protected": has_moratorium and accepted and commissioning_month is not None,
        "risk_pct": risk_pct,
        "label": label,
        "rolled": rolled,
        "occurred": occurred,
        "seed": protest_seed if rolled else None,
        "fine_holding_mln": fine_holding,
        "fine_region_mln": fine_region,
        "fine_admin_mln": fine_admin,
        "migration_penalty": migration_penalty,
        "esg_penalty_mln": esg_penalty,
    }


def evaluate_sabotages(
    *,
    accepted: bool,
    acting: set[str],
    commissioning_month: int | None,
    contributions_paid_rub: dict[str, float],
    total_cost_rub: float,
    ovos_challenge_level: str,
    pdk_breached: bool,
    net_migration: int,
    config: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """3.3.5. Кризисные события и саботажи (связи переменных против HLD и REG)."""
    ovos_cfg = config["ovos"] if config is not None else ovos_config()
    sab_cfg = ovos_cfg["sabotages"]
    insp_cfg = ovos_cfg["no_pdk_inspection"]
    horizon = int(config["horizon_months"]) if config is not None else horizon_months()
    build_months = commissioning_month if commissioning_month is not None else horizon

    has_plant_70 = PLANT_MODE in acting
    has_ndt = TECHNOLOGY in acting
    has_sensors = SENSORS in acting
    has_oversight = PUBLIC_OVERSIGHT in acting
    has_pdk = PDK_PLAN in acting

    hld_share = (float(contributions_paid_rub.get(HOLDING, 0.0)) / total_cost_rub) if total_cost_rub > 0 else 0.0
    reg_share = (float(contributions_paid_rub.get(REGION, 0.0)) / total_cost_rub) if total_cost_rub > 0 else 0.0

    # 1. Бегство кадров с комбината (против HLD, частично REG и ADM).
    wf = sab_cfg["workforce_flight"]
    wf_reasons = []
    if net_migration <= int(wf["migration_threshold"]):
        wf_reasons.append(wf["reasons"]["critical_migration"].format(net_migration=net_migration))
    elif has_plant_70 and build_months > 24 and net_migration <= int(wf["migration_threshold_plant_70"]):
        wf_reasons.append(
            wf["reasons"]["prolonged_plant_70"].format(build_months=build_months, net_migration=net_migration)
        )
    wf_triggered = bool(wf_reasons)

    # 2. Федеральная ревизия и секвестр (против REG).
    fa = sab_cfg["federal_audit_strike"]
    fa_reasons = []
    if commissioning_month is None:
        fa_reasons.append(fa["reasons"]["nedostroy"])
    min_reg_share = float(fa["min_region_share"])
    if accepted and (pdk_breached or ovos_challenge_level == "critical") and reg_share < min_reg_share:
        fa_reasons.append(fa["reasons"]["low_region_share"].format(reg_share=reg_share, min_share=min_reg_share))
    fa_triggered = bool(fa_reasons)

    # 3. Экологический стоп-кран (остановка комбината на 90 суток, против HLD).
    rs = sab_cfg["regulator_shutdown"]
    rs_reasons = []
    eco_neglect = pdk_breached or (not has_sensors and not has_oversight and not has_pdk)
    min_hld_share = float(rs["min_holding_share"])
    if eco_neglect and not accepted:
        rs_reasons.append(rs["reasons"]["no_agreement"])
    elif eco_neglect and accepted and hld_share < min_hld_share:
        rs_reasons.append(rs["reasons"]["low_holding_share"].format(hld_share=hld_share, min_share=min_hld_share))
    rs_triggered = bool(rs_reasons)

    # 4. Внеплановая проверка Росприроднадзора при 100% мощности без НДТ и плана ПДК.
    insp_triggered = not has_pdk and not has_plant_70 and not has_ndt
    insp_reason = str(insp_cfg["reason"]) if insp_triggered else ""

    return {
        "workforce_flight": {
            "title": str(wf["title"]),
            "criterion": str(wf["criterion"]),
            "triggered": wf_triggered,
            "reason": "; ".join(wf_reasons),
            "fine_holding_mln": float(wf["fine_holding_mln"]) if wf_triggered else 0.0,
            "esg_penalty_mln": float(wf["esg_penalty_mln"]) if wf_triggered else 0.0,
            "fine_region_mln": float(wf["fine_region_mln"]) if wf_triggered else 0.0,
            "fine_admin_mln": float(wf["fine_admin_mln"]) if wf_triggered else 0.0,
        },
        "federal_audit_strike": {
            "title": str(fa["title"]),
            "criterion": str(fa["criterion"]),
            "triggered": fa_triggered,
            "reason": "; ".join(fa_reasons),
            "fine_region_mln": float(fa["fine_region_mln"]) if fa_triggered else 0.0,
            "fine_holding_mln": float(fa["fine_holding_mln"]) if fa_triggered else 0.0,
        },
        "regulator_shutdown": {
            "title": str(rs["title"]),
            "criterion": str(rs["criterion"]),
            "triggered": rs_triggered,
            "reason": "; ".join(rs_reasons),
            "fine_holding_mln": float(rs["fine_holding_mln"]) if rs_triggered else 0.0,
            "esg_penalty_mln": float(rs["esg_penalty_mln"]) if rs_triggered else 0.0,
            "fine_region_mln": float(rs["fine_region_mln"]) if rs_triggered else 0.0,
        },
        "no_pdk_inspection": {
            "title": str(insp_cfg["title"]),
            "criterion": str(insp_cfg["criterion"]),
            "triggered": insp_triggered,
            "reason": insp_reason,
            "fine_holding_mln": float(insp_cfg["fine_holding_mln"]) if insp_triggered else 0.0,
            "fine_region_mln": float(insp_cfg["fine_region_mln"]) if insp_triggered else 0.0,
        },
    }


def compute_health(
    *,
    acting: set[str],
    commissioning_month: int | None,
    pdk_breached: bool = False,
    repeat_accident_occurred: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.1. Заболеваемость, смертность и медико-экономический ущерб за горизонт 10 лет."""
    cfg = config["health"] if config is not None else health_config()
    horizon = int(config["horizon_months"]) if config is not None else horizon_months()
    water_limit = int(config["water_max_months"]) if config is not None else water_max_months()

    build_months = commissioning_month if commissioning_month is not None else horizon
    post_months = max(0, horizon - build_months) if commissioning_month is not None else 0

    water_protected_months = min(build_months, water_limit) if WATER in acting else 0
    unprotected_months = max(0, build_months - water_protected_months)

    base_build_illness = (
        water_protected_months * float(cfg["illness_with_water_per_month"])
        + unprotected_months * float(cfg["illness_no_water_per_month"])
    )
    multiplier = 1.0
    if PLANT_MODE in acting:
        multiplier *= float(cfg["plant_70_multiplier"])
    if PDK_PLAN in acting and not pdk_breached:
        multiplier *= float(cfg["pdk_plan_multiplier"])
    if SENSORS not in acting:
        multiplier *= float(cfg["no_sensors_multiplier"])

    build_illness = base_build_illness * multiplier
    post_illness = 0.0 if (TECHNOLOGY in acting) else (post_months * float(cfg["illness_basic_post_per_month"]))
    base_lost_health = build_illness + post_illness

    if repeat_accident_occurred:
        lost_health = round(base_lost_health * float(cfg["repeat_accident_multiplier"]))
    else:
        lost_health = round(base_lost_health)

    death_rate = (
        float(cfg["death_rate_prolonged"])
        if unprotected_months > int(cfg["prolonged_no_water_months"])
        else float(cfg["death_rate_base"])
    )
    deaths = round(lost_health * death_rate)
    damage_per_1000 = float(cfg["damage_mln_per_1000"])
    damage_mln = round((lost_health / 1000.0) * damage_per_1000, 2)
    damage_rub = round((lost_health / 1000.0) * damage_per_1000 * MILLION)

    return {
        "lost_health": lost_health,
        "lost_health_base": round(base_lost_health),
        "deaths": deaths,
        "death_rate_pct": round(death_rate * 100, 1),
        "health_damage_mln": damage_mln,
        "health_damage_rub": damage_rub,
        "unprotected_water_months": unprotected_months,
        "repeat_accident_applied": repeat_accident_occurred,
    }


def compute_migration_and_capital(
    *,
    outcome_id: str,
    acting: set[str],
    support: dict[str, bool],
    commissioning_month: int | None,
    protest_risk: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.2. Чистая миграция населения и изменение капитализации города N за 10 лет."""
    cfg = config["migration"] if config is not None else migration_config()
    horizon = int(config["horizon_months"]) if config is not None else horizon_months()
    water_limit = int(config["water_max_months"]) if config is not None else water_max_months()

    build_months = commissioning_month if commissioning_month is not None else horizon
    has_ndt = TECHNOLOGY in acting
    has_sensors = SENSORS in acting
    has_oversight = PUBLIC_OVERSIGHT in acting
    has_water = WATER in acting
    has_plant_70 = PLANT_MODE in acting
    has_pdk = PDK_PLAN in acting

    components: list[dict[str, Any]] = []
    if outcome_id == "open_river" and has_ndt and has_sensors and has_oversight:
        base_migration = int(cfg["open_river_ndt_base"])
        components.append({"label": "«Открытая река» с НДТ, датчиками и приёмкой", "value": base_migration})
    elif commissioning_month is None:
        base_migration = int(cfg["stagnation_base"])
        components.append({"label": "Недострой / застой (очистные не введены)", "value": base_migration})
    else:
        base_migration = 0

    dirty_water_months = max(0, build_months - water_limit) if has_water else build_months
    dirty_water_months = min(dirty_water_months, int(cfg["dirty_water_max_months"]))
    dirty_water_migration = round(float(cfg["dirty_water_per_year"]) * (dirty_water_months / 12.0))
    if dirty_water_migration:
        components.append({
            "label": f"Жизнь с грязной водой ({dirty_water_months} мес., учёт до {int(cfg['dirty_water_max_months'])} мес.)",
            "value": dirty_water_migration,
        })

    distrust_migration = int(cfg["distrust"]) if (not has_sensors and not has_oversight) else 0
    if distrust_migration:
        components.append({"label": "Непрозрачность и недоверие (нет датчиков и приёмки)", "value": distrust_migration})

    conflict_migration = int(cfg["conflict"]) if (not support.get(RESIDENTS) and not support.get(NGO)) else 0
    if conflict_migration:
        components.append({"label": "Общественный конфликт (жители и НКО против)", "value": conflict_migration})

    peak_migration = int(cfg["peak_emissions"]) if (not has_plant_70 and not has_pdk and not has_water) else 0
    if peak_migration:
        components.append({"label": "Пиковые выбросы (100% без ПДК и подвоза воды)", "value": peak_migration})

    plant_70_migration = round(float(cfg["plant_70_per_year"]) * (build_months / 12.0)) if has_plant_70 else 0
    if plant_70_migration:
        components.append({
            "label": f"Экономический спад на режиме 70% ({build_months} мес.)",
            "value": plant_70_migration,
        })

    protest_migration = int(protest_risk["migration_penalty"]) if (protest_risk and protest_risk.get("occurred")) else 0
    if protest_migration:
        components.append({"label": "Протесты, забастовка и судебные иски", "value": protest_migration})

    net_migration = (
        base_migration
        + dirty_water_migration
        + distrust_migration
        + conflict_migration
        + peak_migration
        + plant_70_migration
        + protest_migration
    )

    capital_pct_raw = (net_migration / 1000.0) * float(cfg["capital_pct_per_1000"])
    if has_ndt:
        capital_pct_raw += float(cfg["capital_pct_ndt"])
    if (has_plant_70 and build_months > int(cfg["capital_long_70_threshold_months"])) or commissioning_month is None:
        capital_pct_raw += float(cfg["capital_pct_long_70"])

    capital_pct = max(float(cfg["capital_pct_min"]), min(float(cfg["capital_pct_max"]), capital_pct_raw))
    capital_delta_rub = round(capital_pct * float(cfg["capital_mln_per_pct"]) * MILLION)
    capital_delta_mln = round(capital_delta_rub / MILLION, 1)

    return {
        "net_migration": net_migration,
        "components": components,
        "city_capital_pct": round(capital_pct, 1),
        "city_capital_pct_exact": capital_pct,
        "city_capital_delta_mln": capital_delta_mln,
        "city_capital_delta_rub": capital_delta_rub,
    }


def compute_esg(
    *,
    accepted: bool,
    acting: set[str],
    guilt: str | None,
    ovos_challenge_level: str,
    lost_health: int,
    commissioning_month: int | None = 1,
    pdk_breached: bool = False,
    protest_occurred: bool = False,
    holding_opposed: bool = False,
    sabotages: dict[str, dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """3.4.1. ESG-капитализация Холдинга в млн ₽."""
    cfg = config["esg_mln"] if config is not None else esg_config()
    commissioned = accepted and commissioning_month is not None
    has_ndt = TECHNOLOGY in acting
    has_sensors = SENSORS in acting
    has_oversight = PUBLIC_OVERSIGHT in acting

    items: list[dict[str, Any]] = []
    if commissioned and has_ndt:
        items.append({"label": "Технология НДТ", "value_mln": float(cfg["ndt"])})
    if accepted and has_sensors:
        items.append({"label": "Открытые датчики 24/7", "value_mln": float(cfg["open_sensors"])})
    if commissioned and has_oversight:
        items.append({"label": "Общественный экоконтроль (приёмка ОВОС)", "value_mln": float(cfg["public_oversight"])})
    if commissioned and guilt != GUILT_ON_HOLDING:
        items.append({"label": "Нет единоличного признания вины холдинга", "value_mln": float(cfg["guilt_not_holding"])})
    if not has_sensors and not has_oversight:
        items.append({"label": "Непрозрачность (нет датчиков и контроля)", "value_mln": float(cfg["no_transparency"])})
    if PDK_PLAN not in acting and float(cfg.get("no_pdk_plan", 0.0)) != 0.0:
        items.append({"label": "Отсутствие плана снижения ПДК", "value_mln": float(cfg["no_pdk_plan"])})
    if ovos_challenge_level == "critical":
        items.append({"label": "Критический риск оспаривания ОВОС", "value_mln": float(cfg["critical_ovos"])})
    threshold = int(cfg["high_health_loss_threshold"])
    if lost_health > threshold:
        items.append({"label": f"Высокие потери здоровья (> {threshold:,} чел.)".replace(",", " "),
                      "value_mln": float(cfg["high_health_loss"])})
    if not commissioned and float(cfg.get("nedostroy", 0.0)) != 0.0:
        items.append({"label": "Срыв ввода очистных (недострой / нет соглашения)", "value_mln": float(cfg["nedostroy"])})
    if pdk_breached and float(cfg.get("pdk_breach", 0.0)) != 0.0:
        items.append({"label": "Срыв контрольных точек ПДК", "value_mln": float(cfg["pdk_breach"])})
    if accepted and holding_opposed and float(cfg.get("holding_opposition", 0.0)) != 0.0:
        items.append({"label": "Уклонение от принятого протокола (голос «против»)", "value_mln": float(cfg["holding_opposition"])})
    if protest_occurred:
        ovos_cfg = config["ovos"] if config is not None else ovos_config()
        esg_pen = float(ovos_cfg["protest_risk"]["esg_penalty_mln"])
        if esg_pen != 0.0:
            items.append({"label": "Забастовка и судебные иски (S-риск)", "value_mln": esg_pen})
    if sabotages:
        wf = sabotages.get("workforce_flight") or {}
        if wf.get("triggered") and float(wf.get("esg_penalty_mln", 0.0)) != 0.0:
            items.append({"label": "Бегство кадров (S-риск)", "value_mln": float(wf["esg_penalty_mln"])})
        rs = sabotages.get("regulator_shutdown") or {}
        if rs.get("triggered") and float(rs.get("esg_penalty_mln", 0.0)) != 0.0:
            items.append({"label": "Экологический стоп-кран (E-риск)", "value_mln": float(rs["esg_penalty_mln"])})

    total_mln = sum(item["value_mln"] for item in items)
    return {
        "esg_delta_mln": total_mln,
        "esg_delta_rub": round(total_mln * MILLION),
        "factors": items,
    }


def compute_political_statuses(
    *,
    accepted: bool,
    acting: set[str],
    guilt: str | None,
    commissioning_month: int | None,
    promised_months: int,
    net_migration: int,
    ovos_challenge_level: str,
    pdk_breached: bool,
    lost_health: int,
    config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """3.4.2. Политический статус мэра (ADM) и губернатора (REG) на горизонте 10 лет."""
    cfg = config["political"] if config is not None else political_config()
    has_water = WATER in acting
    has_tariffs = TARIFFS in acting
    has_ndt = TECHNOLOGY in acting

    if (
        commissioning_month is None
        or not has_water
        or (guilt == GUILT_ON_CITY and ovos_challenge_level == "critical")
        or net_migration <= int(cfg["mayor_critical_migration"])
    ):
        mayor = MAYOR_RESIGNATION
    elif (
        accepted
        and commissioning_month is not None
        and has_water
        and has_tariffs
        and net_migration >= int(cfg["mayor_reelect_min_migration"])
        and ovos_challenge_level != "critical"
    ):
        mayor = MAYOR_REELECTED
    else:
        mayor = MAYOR_CRITICIZED

    if (
        commissioning_month is None
        or ovos_challenge_level == "critical"
        or pdk_breached
        or lost_health > int(cfg["governor_critical_lost_health"])
    ):
        governor = GOVERNOR_RED_ZONE
    elif (
        accepted
        and commissioning_month is not None
        and commissioning_month <= promised_months
        and has_ndt
        and ovos_challenge_level == "low"
        and not pdk_breached
    ):
        governor = GOVERNOR_LEADER
    else:
        governor = GOVERNOR_NEUTRAL

    return {"mayor_status": mayor, "governor_status": governor}


def compute_kpis(
    *,
    accepted: bool,
    acting: set[str],
    guilt: str | None,
    commissioning_month: int | None,
    contributions_paid_rub: dict[str, float],
    budgets_rub: dict[str, float] | None,
    health: dict[str, Any],
    migration: dict[str, Any],
    ovos_challenge: dict[str, Any],
    pdk_breach: dict[str, Any],
    repeat_accident: dict[str, Any],
    esg: dict[str, Any],
    protest_risk: dict[str, Any] | None = None,
    sabotages: dict[str, dict[str, Any]] | None = None,
    opposes: dict[str, bool] | None = None,
    config: dict[str, Any] | None = None,
    lever_overrides: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """4. Личные денежные KPI всех 5 ролей за 10 лет (млн ₽) с разбивкой по слагаемым."""
    cfg = config["kpi_mln"] if config is not None else kpi_config()
    ovos_cfg = config["ovos"] if config is not None else ovos_config()
    horizon = int(config["horizon_months"]) if config is not None else horizon_months()
    budgets = budgets_rub or {}

    build_months = commissioning_month if commissioning_month is not None else horizon
    post_months = max(0, horizon - build_months) if commissioning_month is not None else 0
    health_damage_mln = health["health_damage_rub"] / MILLION
    city_cap_mln = migration["city_capital_delta_rub"] / MILLION

    has_plant_70 = PLANT_MODE in acting
    has_ndt = TECHNOLOGY in acting
    has_oversight = PUBLIC_OVERSIGHT in acting
    has_pdk = PDK_PLAN in acting
    has_sensors = SENSORS in acting
    has_water = WATER in acting
    has_tariffs = TARIFFS in acting
    has_tax_relief = TAX_RELIEF in acting  # уже аннулирован при pdk_breach

    def _paid_mln(role_id: str) -> float:
        return float(contributions_paid_rub.get(role_id, 0.0)) / MILLION

    def _budget_mln(role_id: str) -> float:
        if role_id in budgets:
            return float(budgets[role_id]) / MILLION
        return float(role_budget_millions(role_id))

    def _entry(role_items: list[tuple[str, float]]) -> dict[str, Any]:
        breakdown = [{"label": label, "value_mln": round(val, 1)} for label, val in role_items if val != 0]
        total_mln = round(sum(val for _, val in role_items), 1)
        return {
            "total_mln": total_mln,
            "total_rub": round(total_mln * MILLION),
            "breakdown": breakdown,
            "lost_health": health["lost_health"],
            "deaths": health["deaths"],
        }

    # HLD — Холдинг (прямые стоимости и бонус льгот берутся из economy/config.json)
    hld_cfg = cfg[HOLDING]
    if commissioning_month is not None:
        hld_rate = float(hld_cfg["profit_70_per_month"] if has_plant_70 else hld_cfg["profit_100_per_month"])
        hld_profit = build_months * hld_rate + post_months * float(hld_cfg["profit_100_per_month"])
    else:
        early = min(int(hld_cfg["nedostroy_transition_months"]), horizon)
        late = horizon - early
        hld_rate_early = float(hld_cfg["profit_70_per_month"] if has_plant_70 else hld_cfg["profit_100_per_month"])
        hld_profit = early * hld_rate_early + late * float(hld_cfg["profit_nedostroy_after_48_per_month"])

    commissioned = accepted and commissioning_month is not None
    protest_occurred = bool(protest_risk and protest_risk.get("occurred"))
    opp = opposes or {}
    net_mig = int(migration.get("net_migration", 0))
    sab = sabotages or {}
    wf_sab = sab.get("workforce_flight") or {}
    fa_sab = sab.get("federal_audit_strike") or {}
    rs_sab = sab.get("regulator_shutdown") or {}
    insp_sab = sab.get("no_pdk_inspection") or {}

    hld_mig_thr = int(hld_cfg.get("migration_threshold", -1000))
    hld_mig_loss = 0.0
    if net_mig < hld_mig_thr:
        excess = (hld_mig_thr - net_mig) / 1000.0
        hld_mig_loss = min(
            float(hld_cfg.get("migration_loss_cap", 500.0)),
            excess * float(hld_cfg.get("migration_loss_per_1000", 0.0)),
        )
    severe_health = (not commissioned) or bool(repeat_accident.get("occurred")) or (not has_ndt)
    hld_health_share = float(
        hld_cfg.get("health_liability_severe", 0.0) if severe_health else hld_cfg.get("health_liability_base", 0.0)
    )
    if accepted and guilt == GUILT_ON_HOLDING:
        hld_health_share *= float(hld_cfg.get("health_liability_guilt_multiplier", 1.0))

    hld_items = [
        ("Операционная прибыль за 10 лет", hld_profit),
        ("Налоговые льготы", _lever_delta_mln(TAX_RELIEF, True, HOLDING, lever_overrides=lever_overrides) if (has_tax_relief and commissioned) else 0.0),
        ("ESG-капитализация", float(esg["esg_delta_mln"])),
        ("Взнос в смету", -_paid_mln(HOLDING)),
        ("Прямые затраты: НДТ", _lever_delta_mln(TECHNOLOGY, TECHNOLOGY_NDT, HOLDING, lever_overrides=lever_overrides) if has_ndt else 0.0),
        ("Прямые затраты: приёмка ОВОС", _lever_delta_mln(PUBLIC_OVERSIGHT, True, HOLDING, lever_overrides=lever_overrides) if has_oversight else 0.0),
        ("Прямые затраты: план ПДК", _lever_delta_mln(PDK_PLAN, True, HOLDING, lever_overrides=lever_overrides) if has_pdk else 0.0),
        ("Штрафы ОВОС", -float(ovos_challenge["fine_mln"])),
        ("Штраф за срыв ПДК", -float(pdk_breach["fine_mln"])),
        ("Штраф за повторную аварию", -float(repeat_accident["fine_mln"])),
        ("Внеплановая проверка (нет плана ПДК)", -float(insp_sab.get("fine_holding_mln", 0.0)) if insp_sab.get("triggered") else 0.0),
        ("Потери от оттока кадров", -hld_mig_loss),
        ("Ответственность за ущерб здоровью", -health_damage_mln * hld_health_share),
        ("Убытки от забастовки и судов", -float(protest_risk["fine_holding_mln"]) if protest_occurred else 0.0),
        ("Бегство кадров с комбината", -float(wf_sab.get("fine_holding_mln", 0.0)) if wf_sab.get("triggered") else 0.0),
        ("Экологический стоп-кран (остановка на 90 сут.)", -float(rs_sab.get("fine_holding_mln", 0.0)) if rs_sab.get("triggered") else 0.0),
        ("Встречная проверка после ревизии региона", -float(fa_sab.get("fine_holding_mln", 0.0)) if fa_sab.get("triggered") else 0.0),
        ("Уклонение от принятого протокола (голос «против»)", -float(hld_cfg.get("opposition_fine", 0.0)) if (accepted and opp.get(HOLDING)) else 0.0),
        ("Дисконт актива и иски (недострой)", -float(hld_cfg.get("nedostroy_fine", 0.0)) if commissioning_month is None else 0.0),
        ("Признание вины за холдингом", -float(hld_cfg["guilt_fine"]) if (accepted and guilt == GUILT_ON_HOLDING) else 0.0),
    ]

    # ADM — Администрация
    adm_cfg = cfg[ADMIN]
    adm_items = [
        ("Стартовый резерв", _budget_mln(ADMIN)),
        ("Экономия на ЧС после ввода очистных", float(adm_cfg["commissioning_savings"]) if commissioned else 0.0),
        ("Изменение капитализации города", city_cap_mln),
        ("Взнос в смету", -_paid_mln(ADMIN)),
        ("Подвоз питьевой воды", _lever_delta_mln(WATER, True, ADMIN, lever_overrides=lever_overrides) if has_water else 0.0),
        ("Заморозка тарифов ЖКХ", _lever_delta_mln(TARIFFS, True, ADMIN, lever_overrides=lever_overrides) if has_tariffs else 0.0),
        ("Издержки на урегулирование протестов", -float(protest_risk["fine_admin_mln"]) if protest_occurred else 0.0),
        ("Кризисные расходы из-за бегства кадров", -float(wf_sab.get("fine_admin_mln", 0.0)) if wf_sab.get("triggered") else 0.0),
        ("Признание вины за городом", -float(adm_cfg["guilt_fine"]) if (accepted and guilt == GUILT_ON_CITY) else 0.0),
        ("Доля ущерба здоровью", -health_damage_mln * float(adm_cfg["health_damage_share"])),
    ]

    # REG — Регион
    reg_cfg = cfg[REGION]
    if commissioning_month is not None:
        reg_rate = float(reg_cfg["tax_70_per_month"] if has_plant_70 else reg_cfg["tax_100_per_month"])
        reg_taxes = build_months * reg_rate + post_months * float(reg_cfg["tax_100_per_month"])
    else:
        early = min(int(reg_cfg["nedostroy_transition_months"]), horizon)
        late = horizon - early
        reg_rate_early = float(reg_cfg["tax_70_per_month"] if has_plant_70 else reg_cfg["tax_100_per_month"])
        reg_taxes = early * reg_rate_early + late * float(reg_cfg["tax_nedostroy_after_48_per_month"])
    if has_ndt and commissioned:
        reg_taxes += float(reg_cfg["tax_ndt_bonus"])

    reg_mig_thr = int(reg_cfg.get("migration_threshold", -1000))
    reg_mig_loss = 0.0
    if net_mig < reg_mig_thr:
        excess = (reg_mig_thr - net_mig) / 1000.0
        reg_mig_loss = min(
            float(reg_cfg.get("migration_loss_cap", 350.0)),
            excess * float(reg_cfg.get("migration_loss_per_1000", 0.0)),
        )
    reg_cap_loss = (
        city_cap_mln * float(reg_cfg.get("capital_loss_share", 0.0))
        if city_cap_mln < 0
        else 0.0
    )

    reg_items = [
        ("Стартовый резерв", _budget_mln(REGION)),
        ("Налоговые поступления за 10 лет", reg_taxes),
        ("Взнос в смету", -_paid_mln(REGION)),
        ("Налоговые льготы холдингу", _lever_delta_mln(TAX_RELIEF, True, REGION, lever_overrides=lever_overrides) if (has_tax_relief and commissioned) else 0.0),
        ("Инспекционный контроль ПДК", _lever_delta_mln(PDK_PLAN, True, REGION, lever_overrides=lever_overrides) if has_pdk else 0.0),
        ("Потери налоговой базы от оттока", -reg_mig_loss),
        ("Доля падения капитализации города", reg_cap_loss),
        ("Внеплановая проверка (нет плана ПДК)", -float(insp_sab.get("fine_region_mln", 0.0)) if insp_sab.get("triggered") else 0.0),
        ("Издержки на урегулирование протестов", -float(protest_risk["fine_region_mln"]) if protest_occurred else 0.0),
        ("Программы занятости (бегство кадров)", -float(wf_sab.get("fine_region_mln", 0.0)) if wf_sab.get("triggered") else 0.0),
        ("Падение налогов при остановке завода", -float(rs_sab.get("fine_region_mln", 0.0)) if rs_sab.get("triggered") else 0.0),
        ("Федеральная ревизия и секвестр", -float(fa_sab.get("fine_region_mln", 0.0)) if fa_sab.get("triggered") else 0.0),
        ("Саботаж принятого протокола (голос «против»)", -float(reg_cfg["opposition_fine"]) if (accepted and opp.get(REGION)) else 0.0),
        ("Доля ущерба здоровью", -health_damage_mln * float(reg_cfg["health_damage_share"])),
    ]

    # RES — Жители
    res_cfg = cfg[RESIDENTS]
    res_items = [
        ("Благополучие от чистой воды", float(res_cfg["clean_water_wellbeing"]) if commissioned else 0.0),
        ("Изменение капитализации города", city_cap_mln),
        ("Рост тарифов ЖКХ (нет заморозки)", -float(res_cfg["no_tariffs_penalty"]) if not has_tariffs else 0.0),
        ("Доля ущерба здоровью", -health_damage_mln * float(res_cfg["health_damage_share"])),
    ]

    # NGO — Эко-НКО
    ngo_cfg = cfg[NGO]
    min_risk = int(ovos_cfg["repeat_accident_risk_pct"]["ndt_full_control"])
    prevented_damage = max(0.0, float(ngo_cfg["baseline_health_damage"]) - health_damage_mln) if commissioned else 0.0
    ngo_items = [
        ("Предотвращённый ущерб здоровью", prevented_damage),
        ("Внедрение технологии НДТ", float(ngo_cfg["ndt_bonus"]) if (has_ndt and commissioned) else 0.0),
        (f"Минимальный риск повторной аварии ({min_risk}%)",
         float(ngo_cfg["min_risk_bonus"]) if (commissioned and repeat_accident["risk_pct"] == min_risk) else 0.0),
        ("Провал миссии (недострой)", -float(ngo_cfg.get("nedostroy_penalty", 0.0)) if commissioning_month is None else 0.0),
        ("Отсутствие открытых датчиков 24/7", -float(ngo_cfg["no_sensors_penalty"]) if not has_sensors else 0.0),
        ("Отсутствие общественного контроля ОВОС", -float(ngo_cfg["no_oversight_penalty"]) if not has_oversight else 0.0),
    ]

    return {
        HOLDING: _entry(hld_items),
        ADMIN: _entry(adm_items),
        REGION: _entry(reg_items),
        RESIDENTS: _entry(res_items),
        NGO: _entry(ngo_items),
    }


def build_public_discussion_protocol(
    *,
    accepted: bool,
    promised_months: int,
    commissioning_month: int | None,
    acting: set[str],
    included: set[str],
    support: dict[str, bool],
    technology: str,
    ovos_challenge: dict[str, Any],
    pdk_breach: dict[str, Any],
    repeat_accident: dict[str, Any],
    protest_risk: dict[str, Any] | None = None,
    sabotages: dict[str, dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Формирует структурированную таблицу «Протокол общественных обсуждений» (слой 3)."""
    tech_label = TECHNOLOGY_LABELS.get(technology, technology)
    water_limit = int(config["water_max_months"]) if config is not None else water_max_months()
    ovos_cfg = config["ovos"] if config is not None else ovos_config()
    inactive_note = str(ovos_cfg["sabotage_inactive_note"])

    if PDK_PLAN not in included:
        pdk_status, pdk_note = "не включён", "промежуточные контрольные точки 6 и 12 мес. не зафиксированы"
    elif not accepted:
        pdk_status, pdk_note = "не вступил в силу", "протокол не принят"
    elif pdk_breach["breached"]:
        pdk_status, pdk_note = "сорван", "; ".join(pdk_breach["reasons"])
    else:
        pdk_status, pdk_note = "выполнен", "контрольные точки 6 и 12 мес. обеспечены"

    if commissioning_month is None:
        timeline_status, timeline_note = "недострой", f"обещано {promised_months} мес., не введены за 10 лет"
    elif commissioning_month > promised_months:
        timeline_status = "задержка"
        timeline_note = f"обещано {promised_months} мес., фактический ввод на {commissioning_month}-м мес."
    else:
        timeline_status = "в срок"
        timeline_note = f"введены на {commissioning_month}-м мес. (обещано {promised_months} мес.)"

    if repeat_accident["risk_pct"] is None:
        acc_status, acc_note = "не применим", "очистные не введены"
    elif repeat_accident["rolled"]:
        acc_status = "произошла" if repeat_accident["occurred"] else "не произошла"
        acc_note = f"риск {repeat_accident['risk_pct']}% ({repeat_accident['label']}), проверка по seed"
    else:
        acc_status = f"риск {repeat_accident['risk_pct']}%"
        acc_note = f"уровень {repeat_accident['label']} (до голосования не разыгрывается)"

    res_ok = support.get(RESIDENTS, False)
    ngo_ok = support.get(NGO, False)

    return [
        {
            "criterion": "Открытые эко-датчики 24/7",
            "status": "да" if SENSORS in acting else "нет",
            "note": "независимый онлайн-мониторинг работает" if SENSORS in acting else "нет прозрачного онлайн-контроля",
        },
        {
            "criterion": "Общественный экоконтроль (приёмка ОВОС)",
            "status": "да" if PUBLIC_OVERSIGHT in acting else "нет",
            "note": "НКО и жители участвуют в приёмке этапов" if PUBLIC_OVERSIGHT in acting else "риск оспаривания заключения ОВОС",
        },
        {
            "criterion": "Технология очистки",
            "status": tech_label,
            "note": "обнуляет фоновый вред после ввода" if TECHNOLOGY in acting else "остаётся фоновое загрязнение и риск аварии",
        },
        {
            "criterion": "План поэтапного снижения ПДК",
            "status": pdk_status,
            "note": pdk_note,
        },
        {
            "criterion": "Срок реконструкции",
            "status": timeline_status,
            "note": timeline_note,
        },
        {
            "criterion": "Гарантия питьевой воды",
            "status": "да" if WATER in acting else "нет",
            "note": f"подвоз до ввода (не дольше {water_limit} мес.)" if WATER in acting else "питьевой подвоз не обеспечен полностью",
        },
        {
            "criterion": "Поддержка общественности",
            "status": "есть" if (res_ok or ngo_ok) else "нет",
            "note": f"жители: {'за' if res_ok else 'не поддержали'}, НКО: {'за' if ngo_ok else 'не поддержали'}",
        },
        {
            "criterion": "Риск оспаривания ОВОС",
            "status": ovos_challenge["level_label"],
            "note": (
                f"+{ovos_challenge['delay_months']} мес., штраф HLD −{ovos_challenge['fine_mln']:g} млн ₽"
                if ovos_challenge["triggers"]
                else "процедурных нарушений не выявлено"
            ),
        },
        {
            "criterion": "Повторная авария за 10 лет",
            "status": acc_status,
            "note": acc_note,
        },
        *(
            [{
                "criterion": "Протесты, забастовки и суды",
                "status": (
                    ("произошли" if protest_risk["occurred"] else "не произошли")
                    if protest_risk["rolled"]
                    else f"риск {protest_risk['risk_pct']}%"
                ),
                "note": (
                    f"риск {protest_risk['risk_pct']}% ({protest_risk['label']})"
                    if protest_risk["rolled"]
                    else f"уровень {protest_risk['label']} (до голосования не разыгрывается)"
                ),
            }]
            if protest_risk is not None
            else []
        ),
        *(
            [
                {
                    "criterion": str(item["criterion"]),
                    "status": "сработал" if item.get("triggered") else "нет",
                    "note": item.get("reason") or inactive_note,
                }
                for item in sabotages.values()
            ]
            if sabotages is not None
            else []
        ),
    ]


def evaluate_v6_metrics(
    *,
    accepted: bool,
    outcome_id: str,
    promised_months: int,
    base_commissioning_month: int | None,
    acting: set[str],
    included: set[str],
    support: dict[str, bool],
    guilt: str | None,
    technology: str = TECHNOLOGY_BASIC,
    paid_rub: float,
    total_cost_rub: float,
    contributions_paid_rub: dict[str, float],
    budgets_rub: dict[str, float] | None = None,
    opposes: dict[str, bool] | None = None,
    seed: int | None = None,
    roll_events: bool = True,
    config: dict[str, Any] | None = None,
    lever_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Единый расчёт всех метрик v6."""
    horizon = int(config["horizon_months"]) if config is not None else horizon_months()
    effective_acting = set(acting)
    opp = opposes or {}

    pdk_breach = evaluate_pdk_breach(
        accepted=accepted,
        acting=effective_acting,
        paid_rub=paid_rub,
        total_cost_rub=total_cost_rub,
        config=config,
    )
    for annulled_id in pdk_breach["annulled"]:
        effective_acting.discard(annulled_id)

    ovos_challenge = evaluate_ovos_challenge(
        accepted=accepted,
        promised_months=promised_months,
        acting=effective_acting,
        support=support,
        config=config,
    )
    if base_commissioning_month is None:
        commissioning_month = None
    else:
        shifted = base_commissioning_month + int(ovos_challenge["delay_months"])
        commissioning_month = shifted if shifted <= horizon else None

    resolved_seed = derive_seed(
        seed=seed,
        payload={
            "accepted": accepted,
            "promised_months": promised_months,
            "commissioning_month": commissioning_month,
            "acting": sorted(effective_acting),
            "paid_rub": paid_rub,
            "total_cost_rub": total_cost_rub,
        },
    )
    repeat_accident = evaluate_repeat_accident(
        acting=effective_acting,
        commissioning_month=commissioning_month,
        seed=resolved_seed,
        roll_events=roll_events,
        config=config,
    )
    protest_risk = evaluate_protest_risk(
        accepted=accepted,
        acting=effective_acting,
        support=support,
        commissioning_month=commissioning_month,
        pdk_breached=pdk_breach["breached"],
        seed=resolved_seed,
        roll_events=roll_events,
        config=config,
    )
    health = compute_health(
        acting=effective_acting,
        commissioning_month=commissioning_month,
        pdk_breached=pdk_breach["breached"],
        repeat_accident_occurred=repeat_accident["occurred"],
        config=config,
    )
    migration = compute_migration_and_capital(
        outcome_id=outcome_id,
        acting=effective_acting,
        support=support,
        commissioning_month=commissioning_month,
        protest_risk=protest_risk,
        config=config,
    )
    sabotages = evaluate_sabotages(
        accepted=accepted,
        acting=effective_acting,
        commissioning_month=commissioning_month,
        contributions_paid_rub=contributions_paid_rub,
        total_cost_rub=total_cost_rub,
        ovos_challenge_level=ovos_challenge["level"],
        pdk_breached=pdk_breach["breached"],
        net_migration=migration["net_migration"],
        config=config,
    )
    esg = compute_esg(
        accepted=accepted,
        acting=effective_acting,
        guilt=guilt,
        ovos_challenge_level=ovos_challenge["level"],
        lost_health=health["lost_health"],
        commissioning_month=commissioning_month,
        pdk_breached=pdk_breach["breached"],
        protest_occurred=protest_risk["occurred"],
        holding_opposed=bool(opp.get(HOLDING, False)),
        sabotages=sabotages,
        config=config,
    )
    political = compute_political_statuses(
        accepted=accepted,
        acting=effective_acting,
        guilt=guilt,
        commissioning_month=commissioning_month,
        promised_months=promised_months,
        net_migration=migration["net_migration"],
        ovos_challenge_level=ovos_challenge["level"],
        pdk_breached=pdk_breach["breached"],
        lost_health=health["lost_health"],
        config=config,
    )
    kpis = compute_kpis(
        accepted=accepted,
        acting=effective_acting,
        guilt=guilt,
        commissioning_month=commissioning_month,
        contributions_paid_rub=contributions_paid_rub,
        budgets_rub=budgets_rub,
        health=health,
        migration=migration,
        ovos_challenge=ovos_challenge,
        pdk_breach=pdk_breach,
        repeat_accident=repeat_accident,
        esg=esg,
        protest_risk=protest_risk,
        sabotages=sabotages,
        opposes=opp,
        config=config,
        lever_overrides=lever_overrides,
    )
    public_discussion_protocol = build_public_discussion_protocol(
        accepted=accepted,
        promised_months=promised_months,
        commissioning_month=commissioning_month,
        acting=effective_acting,
        included=included,
        support=support,
        technology=technology,
        ovos_challenge=ovos_challenge,
        pdk_breach=pdk_breach,
        repeat_accident=repeat_accident,
        protest_risk=protest_risk,
        sabotages=sabotages,
        config=config,
    )
    return {
        "commissioning_month": commissioning_month,
        "effective_acting": sorted(effective_acting),
        "seed": resolved_seed if roll_events else None,
        "roll_events": roll_events,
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
        "public_discussion_protocol": public_discussion_protocol,
    }
