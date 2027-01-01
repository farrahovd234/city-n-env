"""Шаг 4: какие правила сработали и на что они опираются."""

from __future__ import annotations

from typing import Any

from .catalog import (CONDITIONS, FULL, NONE, PARTIAL, RECONSTRUCTION_OWNER,
                      ROLE_LABELS, SENSORS, VOTE_LABELS, WATER)
from .config import execution_config, water_max_months
from .protocol import Protocol, meets_funding_threshold
from .report import millions

SOURCE_FORMALIZATION = "наша формализация"
SOURCE_OVOS_MONITORING = "процедура ОВОС и мониторинг (наша формализация)"
SOURCE_OUTCOMES = "каталог исходов (наша формализация)"


def rule(step: str, text: str, source: str) -> dict[str, str]:
    return {"step": step, "text": text, "source": source}


def execution_rules(protocol: Protocol, facts: dict[str, Any]) -> list[dict[str, str]]:
    rules = []
    if not protocol.accepted:
        rules.append(rule("Исполнение", "Протокол отклонён. Взносы в общую смету и реконструкция не исполняются.",
                          SOURCE_FORMALIZATION))
        for condition in facts["standalone_measures"]:
            owner = ROLE_LABELS[CONDITIONS[condition]["owner"]]
            label = CONDITIONS[condition]["label"]
            rules.append(rule("Исполнение", f"{owner}: «{label}» выполняется частично своими силами.",
                              SOURCE_FORMALIZATION))
        return rules
    owners = {RECONSTRUCTION_OWNER, *protocol.contributions,
              *(CONDITIONS[condition]["owner"] for condition in protocol.included)}
    for role in ROLE_LABELS:
        if role not in owners:
            continue
        voted = f"«{VOTE_LABELS[protocol.votes[role]]}»"
        text = f"голос {voted} → обязательства " + ("выполняются частично, учитывается 50% взноса"
                                                   if protocol.opposes(role)
                                                   else "по принятому протоколу выполняются полностью, учитывается 100% взноса")
        rules.append(rule("Исполнение", f"{ROLE_LABELS[role]}: {text}.", SOURCE_FORMALIZATION))

    for condition, value in facts["conditions"].items():
        if value != FULL:
            done = "выполнено частично" if value == PARTIAL else "не выполнено"
            rules.append(rule("Исполнение", f"Условие «{CONDITIONS[condition]['label']}» {done} → на город не влияет.",
                              SOURCE_FORMALIZATION))

    if SENSORS not in protocol.included:
        rules.append(rule("Исполнение", "Открытые датчики не включены в протокол: независимого контроля нет, "
                                        "истинное состояние реки неизвестно.", SOURCE_OVOS_MONITORING))
    elif facts["monitoring_ok"]:
        rules.append(rule("Исполнение", "Открытые датчики НКО публикуют данные, доступные всем сторонам.",
                          SOURCE_OVOS_MONITORING))
    return rules


def money_rules(
    protocol: Protocol,
    facts: dict[str, Any],
    *,
    config: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    paid, total = facts["paid"], protocol.total_cost
    covered = f"По модели внесено {millions(paid)} из {millions(total)} млн ₽"
    if not protocol.accepted:
        text = f"{covered}. Общая реконструкция не началась, поскольку протокол отклонён."
    elif facts["month"] is not None:
        delays = [f"обещано {facts['promised_months']}"] + [
            f"{months:+d} — {reason}" for months, reason in facts["delays"]
        ]
        text = f"{covered} → очистные введены на {facts['month']}-м месяце: " + ", ".join(delays) + "."
    elif not meets_funding_threshold(paid, total, config=config):
        exec_cfg = config["execution"] if config is not None else execution_config()
        min_coverage = float(exec_cfg["min_coverage_to_build"])
        text = f"{covered}, меньше {min_coverage:.0%} → очистные не введены за 10 лет."
    elif facts["reconstruction"] == NONE:
        text = f"{covered}. Реконструкция не выполняется, поэтому очистные не введены."
    else:
        month = facts["promised_months"] + sum(delay for delay, _ in facts["delays"])
        text = f"{covered}. Расчётный ввод на {month}-м месяце выходит за десятилетний горизонт."
    rules = [rule("Деньги и сроки", text, SOURCE_FORMALIZATION)]
    if facts["late_water_gap"]:
        w_max = int(config["water_max_months"]) if config is not None else water_max_months()
        if WATER in facts["acting"]:
            text = f"Подвоз действовал до {w_max}-го месяца, очистные ввели на {facts['month']}-м месяце."
        else:
            text = "На время задержки ввода очистных подвоз воды не был обеспечен полностью."
        rules.append(rule("Временные меры", text, SOURCE_FORMALIZATION))
    ovos = facts.get("ovos_challenge") or {}
    for trigger in ovos.get("triggers") or ():
        rules.append(rule(
            "ОВОС",
            f"Сработал триггер оспаривания ОВОС «{trigger['label']}»: +{trigger['delay_months']} мес. к сроку, "
            f"штраф холдингу −{trigger['fine_mln']:g} млн ₽.",
            SOURCE_FORMALIZATION,
        ))
    pdk = facts.get("pdk_breach") or {}
    if pdk.get("breached"):
        annulled = ", ".join(CONDITIONS[cid]["label"] for cid in pdk.get("annulled") or ())
        suffix = f"; аннулированы: {annulled}" if annulled else ""
        rules.append(rule(
            "ПДК",
            f"Срыв контрольных точек ПДК ({'; '.join(pdk['reasons'])}): штраф холдингу −{pdk['fine_mln']:g} млн ₽{suffix}.",
            SOURCE_FORMALIZATION,
        ))
    return rules


def fired_rules(
    protocol: Protocol,
    facts: dict[str, Any],
    outcome: dict[str, str],
    *,
    repeat_accident: dict[str, Any] | None = None,
    protest_risk: dict[str, Any] | None = None,
    sabotages: dict[str, dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    rules = execution_rules(protocol, facts) + money_rules(protocol, facts, config=config)
    if repeat_accident and repeat_accident.get("rolled") and repeat_accident.get("occurred"):
        rules.append(rule(
            "Повторная авария",
            f"При вероятности {repeat_accident['risk_pct']}% произошёл вторичный сброс: "
            f"+20% к ущербу здоровью, штраф холдингу −{repeat_accident['fine_mln']:g} млн ₽ "
            f"(seed {repeat_accident['seed']}).",
            SOURCE_FORMALIZATION,
        ))
    if protest_risk and protest_risk.get("rolled") and protest_risk.get("occurred"):
        esg_text = f"{protest_risk['esg_penalty_mln']:+g}".replace("-", "−")
        mig_text = f"{protest_risk['migration_penalty']:+d}".replace("-", "−")
        rules.append(rule(
            "Протесты и иски",
            f"При вероятности {protest_risk['risk_pct']}% ({protest_risk['label']}) вспыхнули протесты и забастовка: "
            f"HLD −{protest_risk['fine_holding_mln']:g} млн ₽, REG −{protest_risk['fine_region_mln']:g} млн ₽, "
            f"ADM −{protest_risk['fine_admin_mln']:g} млн ₽, ESG {esg_text} млн ₽, "
            f"миграция {mig_text} чел. (seed {protest_risk['seed']}).",
            SOURCE_FORMALIZATION,
        ))
    if sabotages:
        for item in sabotages.values():
            if not item.get("triggered"):
                continue
            effects = []
            for field, label in (
                ("fine_holding_mln", "HLD −"),
                ("fine_region_mln", "REG −"),
                ("fine_admin_mln", "ADM −"),
            ):
                val = float(item.get(field) or 0.0)
                if val:
                    effects.append(f"{label}{val:g} млн ₽")
            esg_val = float(item.get("esg_penalty_mln") or 0.0)
            if esg_val:
                effects.append(f"ESG {esg_val:+g} млн ₽".replace("-", "−"))
            title = str(item.get("title") or "Кризисное событие")
            reason = str(item.get("reason") or "")
            summary = f"{title} ({reason}): {', '.join(effects)}." if reason else f"{title}: {', '.join(effects)}."
            rules.append(rule(title, summary, SOURCE_FORMALIZATION))
    rules.append(rule("Исход", f"Исход «{outcome['name']}»: {outcome['rule']}.", SOURCE_OUTCOMES))
    return rules
