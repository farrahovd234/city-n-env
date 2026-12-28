"""Шаг 5: отчёт по шаблону (без LLM) и газетная заметка «Вестника города N, 2036»."""

from __future__ import annotations

from typing import Any

from economy.config import MILLION as MLN

from .catalog import (CONDITIONS, FULL, GUILT, GUILT_LABELS, PARTIAL, PLANT_MODE,
                      RECONSTRUCTION_LABEL, RECONSTRUCTION_OWNER, ROLE_LABELS, SENSORS,
                      TARIFFS, TECHNOLOGY, TECHNOLOGY_LABELS, TIMELINE, VOTE_LABELS, WATER)
from .config import ovos_config, water_max_months
from .protocol import meets_funding_threshold


def millions(amount: float) -> str:
    """Сумма в миллионах без единиц: 225 000 000 → «225»."""
    return f"{amount / MLN:.7f}".rstrip("0").rstrip(".").replace(".", ",")


def mln(amount: float) -> str:
    return millions(amount) + " млн ₽"


def terms(result: dict[str, Any]) -> str:
    month, promised = result["commissioning_month"], result["promised_months"]
    if month is None:
        return f"обещано {promised} мес., очистные не введены за 10 лет"
    return f"обещано {promised} мес., очистные введены на {month}-м месяце"


def condition_value(condition: str, value: Any) -> str:
    if condition == GUILT:
        return GUILT_LABELS[value]
    if condition == TECHNOLOGY:
        return TECHNOLOGY_LABELS.get(str(value), str(value))
    if isinstance(value, bool):
        return "включено" if value else "не включено"
    return str(value)


def condition_execution(result: dict[str, Any], condition: str) -> str:
    if condition == GUILT:
        return "решение: действует, если протокол принят"
    return result["execution"]["conditions"].get(condition, "—")


def temporary_measures(result: dict[str, Any]) -> str:
    conditions = result["execution"]["conditions"]
    water = conditions.get(WATER, "не включена")
    tariffs = conditions.get(TARIFFS, "не включена")
    return f"гарантия питьевой воды — {water}, подвоз до ввода очистных, не дольше {water_max_months() // 12} лет; " \
           f"заморозка тарифов на время работ — {tariffs}"


def cost_split(result: dict[str, Any]) -> str:
    protocol = result["protocol"]
    total = protocol["total_cost"]
    parts = [f"{ROLE_LABELS[role]} — {mln(amount)} ({amount / total:.0%})"
             for role, amount in protocol["contributions"].items()]
    text = "; ".join(parts) if parts else "взносов нет"
    text += f". Фактически внесено {mln(result['paid'])} из {mln(total)}"
    return text


def render_report(result: dict[str, Any]) -> str:
    outcome, protocol, execution = result["outcome"], result["protocol"], result["execution"]
    lines = ["# Модель последствий: город N через 10 лет", ""]
    if result.get("scenario_title"):
        lines += [f"**Сценарий:** «{result['scenario_title']}»", ""]
    lines += [f"**Исход: «{outcome['name']}».** {outcome['description']}", "",
             f"Почему: {outcome['rule']}.", "",
             "## Кто что сделал", "",
             "| Роль | Голос | Взнос | Исполнение взноса |", "| --- | --- | --- | --- |"]
    for role, label in ROLE_LABELS.items():
        amount = protocol["contributions"].get(role)
        lines.append(f"| {label} | {VOTE_LABELS[protocol['votes'][role]]} | "
                     f"{mln(amount) if amount else '—'} | {execution['contributions'].get(role, '—')} |")
    lines += ["", "| Условие протокола | Значение | Владелец | Исполнение |", "| --- | --- | --- | --- |",
              f"| {RECONSTRUCTION_LABEL} | срок {protocol['conditions'][TIMELINE]} мес. | "
              f"{ROLE_LABELS[RECONSTRUCTION_OWNER]} | {execution['reconstruction']} |"]
    for condition, info in CONDITIONS.items():
        if condition == TIMELINE:
            continue
        lines.append(f"| {info['label']} | {condition_value(condition, protocol['conditions'][condition])} | "
                     f"{ROLE_LABELS[info['owner']]} | {condition_execution(result, condition)} |")

    lines += ["", "## Финансовая нагрузка по заявленным обязательствам", "",
              "| Роль | Взнос | Отдельные расходы | Всего заявлено | Бюджет | Доля бюджета | Сверх бюджета |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in result["financial_load"]:
        budget = mln(row["budget_rub"]) if row["budget_rub"] is not None else "—"
        percent = f"{row['budget_used_percent']:g}%" if row["budget_used_percent"] is not None else "—"
        excess = mln(row["over_budget_rub"]) if row["over_budget_rub"] is not None else "—"
        lines.append(f"| {ROLE_LABELS[row['role_id']]} | {mln(row['pledged_rub'])} | "
                     f"{mln(row['spent_on_conditions_rub'])} | {mln(row['committed_rub'])} | "
                     f"{budget} | {percent} | {excess} |")

    lines += ["", "## Итоги по срокам и финансированию", "",
              f"- **Распределение затрат:** {cost_split(result)}.",
              f"- **Сроки:** {terms(result)}.",
              f"- **Доступность временных мер:** {temporary_measures(result)}."]

    if result.get("metrics") and result.get("kpis"):
        health = result["metrics"]["health"]
        migration = result["metrics"]["migration"]
        esg = result["metrics"]["esg"]
        political = result["metrics"]["political"]
        acc = (result.get("ovos_review") or {}).get("repeat_accident") or {}
        lines += ["", "## Итоговые показатели за 10 лет", "",
                  f"- **Потеряли здоровье:** {health['lost_health']:,} чел. "
                  f"(тяжёлые/летальные исходы: {health['deaths']:,} чел., {health['death_rate_pct']:g}%; "
                  f"ущерб: {mln(health['health_damage_rub'])}).".replace(",", " "),
                  f"- **Чистая миграция:** {migration['net_migration']:+,} чел.; "
                  f"капитализация города: {migration['city_capital_pct']:+.1f}% "
                  f"({mln(migration['city_capital_delta_rub'])}).".replace(",", " "),
                  f"- **ESG-капитализация холдинга:** {esg['esg_delta_mln']:+.0f} млн ₽.",
                  f"- **Политический статус:** мэр — «{political['mayor_status']}», губернатор — «{political['governor_status']}»."]
        if acc.get("risk_pct") is not None:
            if acc.get("rolled"):
                verdict = "произошла" if acc.get("occurred") else "не произошла"
                lines.append(f"- **Повторная авария:** риск {acc['risk_pct']}% ({acc['label']}), "
                             f"seed `{acc['seed']}` — **{verdict}**.")
            else:
                lines.append(f"- **Повторная авария:** риск {acc['risk_pct']}% ({acc['label']}).")
        protest = (result.get("ovos_review") or {}).get("protest_risk") or {}
        if protest.get("risk_pct") is not None:
            if protest.get("rolled"):
                verdict = "произошли" if protest.get("occurred") else "не произошли"
                lines.append(f"- **Протесты и забастовки:** риск {protest['risk_pct']}% ({protest['label']}), "
                             f"seed `{protest['seed']}` — **{verdict}**.")
            else:
                lines.append(f"- **Протесты и забастовки:** риск {protest['risk_pct']}% ({protest['label']}).")
        sabs = (result.get("ovos_review") or {}).get("sabotages") or {}
        for item in sabs.values():
            if item.get("triggered"):
                lines.append(f"- **{item['title']}:** сработало ({item['reason']}).")

        has_scenario_delta = any(
            result["kpis"][role].get("scenario_delta_mln") for role in ROLE_LABELS
        )
        if has_scenario_delta:
            lines += ["", "## Личные KPI сторон (10 лет)", "",
                      "| Роль | Итоговый KPI | Эффект сценария |",
                      "| --- | --- | --- |"]
            for role, label in ROLE_LABELS.items():
                kpi = result["kpis"][role]
                s_delta = float(kpi.get("scenario_delta_mln") or 0.0)
                s_text = f"{s_delta:+.1f} млн ₽".replace(".", ",") if s_delta else "—"
                lines.append(f"| {label} | {mln(kpi['total_rub'])} | {s_text} |")
        else:
            lines += ["", "## Личные KPI сторон (10 лет)", "",
                      "| Роль | Итоговый KPI |",
                      "| --- | --- |"]
            for role, label in ROLE_LABELS.items():
                kpi = result["kpis"][role]
                lines.append(f"| {label} | {mln(kpi['total_rub'])} |")

    if result.get("role_fates"):
        lines += ["", "## Судьбы участников (10 лет)", ""]
        for role, label in ROLE_LABELS.items():
            fate = result["role_fates"].get(role)
            if not fate:
                continue
            tags = f" _({' · '.join(fate['tags'])})_" if fate.get("tags") else ""
            lines.append(f"- **{label} — {fate['title']}** [{fate['tone_label']}]: {fate['summary']}{tags}")

    if result.get("public_discussion_protocol"):
        lines += ["", "## Протокол общественных обсуждений (ОВОС)", "",
                  "| Критерий | Статус | Комментарий |", "| --- | --- | --- |"]
        for row in result["public_discussion_protocol"]:
            lines.append(f"| {row['criterion']} | {row['status']} | {row['note']} |")

    lines += ["", "## Почему так", ""]
    lines += [f"{number}. {rule['text']} _({rule['source']})_"
              for number, rule in enumerate(result["explanation"]["rules"], 1)]
    lines += ["", "## Без вклада роли", "", "| Если бы не выполнила свои обязательства | Исход |", "| --- | --- |"]
    lines += [f"| {ROLE_LABELS[role]} | {name} |" for role, name in result["explanation"]["without_role"].items()]
    lines += ["", "## Допущения", "",
              "Пороги правил, коэффициенты исполнения и влияние условий протокола — наша формализация, требуют "
              "согласования с заказчицей. "
              "Прогноз — учебная гипотеза, а не прогноз по реальной реке."]
    if result["warnings"]:
        lines += ["", "## Предупреждения", ""] + [f"- {warning}" for warning in result["warnings"]]
    return "\n".join(lines)


def render_herald_text(result: dict[str, Any]) -> str:
    """Живая газетная заметка одним абзацем о том, каким стал город N через 10 лет."""
    outcome, protocol = result["outcome"], result["protocol"]
    outcome_id = outcome["id"]
    conditions = result["execution"]["conditions"]
    pledged = sum(protocol["contributions"].values())
    if not protocol["accepted"]:
        sentences = ["Стороны не приняли протокол, и через десять лет после слушаний у города N так и нет "
                     "обновлённых очистных."]
        if pledged:
            sentences.append(f"На стройку обещали {mln(pledged)}, но в общую смету не поступило ни рубля.")
        else:
            sentences.append("Согласовать распределение общей сметы сторонам так и не удалось.")
        measures = {
            WATER: "мэрия частично организовала подвоз питьевой воды",
            PLANT_MODE: "холдинг частично снизил мощность комбината",
            SENSORS: "НКО частично запустила открытый мониторинг реки",
        }
        started = [text for condition, text in measures.items() if conditions.get(condition) == PARTIAL]
        if started:
            sentences.append("При этом " + ", ".join(started) + ".")
        else:
            sentences.append("Самостоятельных мер по реке и питьевой воде стороны не предприняли.")
        if outcome_id == "each_for_self":
            sentences.append(
                "Однако без единого бюджета реконструкция так и осталась на бумаге: город и предприятие "
                "действуют порознь, закрывая лишь самые острые локальные задачи. Река восстанавливается медленно, "
                "жители по-прежнему не доверяют отчётам, а спор о финансировании остаётся нерешённым спустя десятилетие."
            )
        else:
            sentences.append(
                "Изношенные сооружения продолжают сбрасывать в реку неочищенные стоки, набережная пустеет "
                "при малейшем запахе с промзоны, а взаимные упрёки мэрии и комбината тянутся из года в год. "
                "Доверие горожан к местной власти подорвано, и каждый новый сезон лишь усиливает напряжение "
                "вокруг градообразующего предприятия."
            )
        return " ".join(sentences)

    month, promised = result["commissioning_month"], result["promised_months"]
    if month is None:
        lead = "Очистные города N так и не заработали за десять лет после слушаний."
    elif month > promised:
        lead = f"Очистные города N заработали на {month}-м месяце вместо {promised}-го, указанного в протоколе."
    else:
        lead = f"Очистные города N заработали на {month}-м месяце, в обещанный срок."

    paid, total = result["paid"], protocol["total_cost"]
    if paid == total:
        funding = f"В строительство вложили все {mln(total)} по принятому протоколу."
    elif paid > total:
        funding = f"В строительство вложили {mln(paid)} при смете {mln(total)}."
    else:
        funding = f"В общую смету поступило {mln(paid)} из {mln(total)}."
    sentences = [lead, funding]
    if not meets_funding_threshold(paid, total):
        sentences.append("Этой суммы не хватило для завершения стройки.")
    if outcome_id == "without_residents":
        sentences.append("Жители и НКО не поддержали протокол на голосовании.")

    water = conditions.get(WATER)
    if water == PARTIAL:
        sentences.append("Обещание подвоза питьевой воды выполнили лишь частично.")
    elif month is not None and month > promised:
        if water == FULL and month > water_max_months():
            sentences.append(f"Подвоз питьевой воды закончился после {water_max_months()}-го месяца, ещё до запуска очистных.")
        elif water == FULL:
            sentences.append("Пока шли работы, мэрия подвозила жителям питьевую воду.")
        else:
            sentences.append("На время задержки подвоз питьевой воды не организовали.")

    if outcome_id == "compromise" and water != PARTIAL:
        partial = next((CONDITIONS[condition]["label"] for condition, level in conditions.items() if level == PARTIAL), None)
        if partial:
            sentences.append(f"Условие «{partial}» выполнили лишь частично.")
        elif any(vote is not True for vote in protocol["votes"].values()):
            sentences.append("Протокол поддержали не все стороны.")

    if conditions.get(SENSORS) == FULL:
        sentences.append("Открытые датчики публикуют замеры реки, и жители могут сами посмотреть данные.")
    elif outcome_id == "closed_data":
        sentences.append("У жителей по-прежнему нет полных открытых данных о состоянии реки.")

    ovos = result.get("ovos_review") or {}
    ovos_challenge = ovos.get("challenge") or {}
    pdk_breach = ovos.get("pdk_breach") or {}
    repeat_accident = ovos.get("repeat_accident") or {}
    protest_risk = ovos.get("protest_risk") or {}
    sabotages = ovos.get("sabotages") or {}
    if ovos_challenge.get("triggers") and month is not None:
        sentences.append(
            f"Надзорные претензии и оспаривание ОВОС задержали ввод очистных ещё на {ovos_challenge['delay_months']} мес."
        )
    if pdk_breach.get("breached"):
        annulled_ids = pdk_breach.get("annulled") or []
        if annulled_ids:
            annulled_names = ", ".join(CONDITIONS[cid]["label"].lower() for cid in annulled_ids)
            sentences.append(
                f"Контрольные точки снижения выбросов ПДК были сорваны, поэтому утратили силу: {annulled_names}."
            )
        else:
            sentences.append(
                "Контрольные точки снижения выбросов ПДК были сорваны, что обернулось дополнительным штрафом для предприятия."
            )
    if repeat_accident.get("occurred"):
        sentences.append(
            "Спустя несколько лет после запуска произошла повторная авария со вторичным сбросом: "
            "она усилила ущерб здоровью горожан и обернулась внеплановым штрафом для предприятия."
        )
    ovos_cfg = ovos_config()
    if protest_risk.get("occurred"):
        sentences.append(str(ovos_cfg["protest_risk"]["herald"]))
    sab_cfg = ovos_cfg["sabotages"]
    for key, item in sabotages.items():
        if not item.get("triggered"):
            continue
        meta = sab_cfg.get(key) or (ovos_cfg["no_pdk_inspection"] if key == "no_pdk_inspection" else {})
        herald_line = meta.get("herald")
        if herald_line:
            sentences.append(str(herald_line))
    if conditions.get(PLANT_MODE) == FULL and (month is None or month > 24):
        sentences.append("Затяжной режим работы комбината на 70% мощности заметно ударил по деловой активности и доходам города.")

    epilogues = {
        "second_accident": (
            "Даже построенные сооружения не уберегли реку от нового удара: доверие горожан к комбинату и надзору "
            "оказалось подорвано надолго, а экологическая повестка вновь стала главной темой города N."
        ),
        "pdk_failure": (
            "Формальные обещания не выдержали проверки контрольными точками: после срыва ПДК город вернулся к "
            "взаимным претензиям, надзорным проверкам и праву жителей на протест."
        ),
        "industrial_slump": (
            "Воздух и река стали чище, но цена оказалась тяжёлой: длительное сжатие производства ударило по "
            "зарплатам и подрядчикам, и часть семей уехала искать работу в другие регионы."
        ),
        "closed_data": (
            "Хотя вода стала заметно чище и очистные справляются с нагрузкой, закрытость замеров порождает слухи: "
            "горожане с недоверием смотрят на официальные отчёты, а репутационный фон вокруг холдинга остаётся насторожённым."
        ),
        "without_residents": (
            "Решение провели без согласия горожан и эко-активистов, поэтому даже на фоне идущих работ оно "
            "воспринимается как навязанное сверху: протестная повестка не утихает, а экологический вопрос остаётся политизированным."
        ),
        "dolgostroy": (
            "Затянувшиеся сроки и перебои с водой в годы ожидания истощили терпение горожан: даже после запуска "
            "оборудования доверие к властям и подрядчикам восстанавливается с трудом, а память о долгострое ещё долго определяет настроение в городе."
        ),
        "nedostroy": (
            "Застывшая стройка на берегу стала символом сорванных обещаний: временные меры к десятому году иссякли, "
            "неочищенные стоки продолжают поступать в реку, а вокруг комбината и мэрии не утихает затяжной конфликт."
        ),
        "compromise": (
            "Итоговое решение далось путём взаимных уступок: не все меры вышли на максимальный уровень, "
            "но город получил обновлённые очистные без повторной аварии и срыва ключевых ограничений."
        ),
    }
    if outcome_id == "open_river":
        sentences.append(
            "Очистные модернизированы по технологии НДТ, жители и экологи поддержали протокол на голосовании, "
            "а открытые датчики и общественная приёмка ОВОС закрепили доверие к проекту."
        )
    elif outcome_id in epilogues:
        sentences.append(epilogues[outcome_id])
    return " ".join(sentences)
