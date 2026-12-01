"""Доступные аргументы анкеты и подсказки по текущему проекту соглашения."""

import json
import re

from .report import exact_money
from .rules import contribution_limit, project_funding
from .schemas import speech_key


MILLION = 1_000_000
ADMIN = "city_administration"
HOLDING = "industrial_holding"
REGION = "regional_government"
RESIDENTS = "city_residents"
NGO = "environmental_ngo"

RESPONSIBILITY_POSITIONS = {
    "shared": "разделить ответственность между городом и холдингом",
    "holding": "возложить ответственность на холдинг целиком",
    "city": "возложить ответственность на город целиком",
}
# Условия, которые роль вправе запрашивать у другой стороны, следуя своей анкете.
REQUESTABLE_CONDITIONS = {
    ADMIN: ("timeline",),
    HOLDING: ("tax_relief", "protest_moratorium"),
    REGION: ("timeline",),
    RESIDENTS: ("water_supply", "tariffs_freeze", "open_sensors", "timeline"),
    NGO: ("plant_mode", "timeline"),
}


FUNDING_REPLIES = {
    ADMIN: "Кто из вас может взять на себя часть остатка? Городу нужно ещё обеспечить людей водой.",
    HOLDING: "Регион, сколько из оставшейся суммы вы можете подтвердить прямо сейчас?",
    REGION: "Холдинг, какую сумму вы готовы вписать в протокол до голосования?",
}


ROLE_ARGUMENTS = {
    ADMIN: {
        "cost_split": "Город один стройку не вытянет. Холдинг, область, какую долю каждый из вас готов взять на себя?",
        "water_cost": "Если берёмся подвозить воду, на стройку из городского бюджета останется меньше. Кто готов взять на себя разницу?",
        "city_delivery": "Людям нужна вода на время работ. Давайте решим, из каких денег город сможет её подвозить.",
        "tariffs": "Семьи и так пострадали. Давайте решим, кто оплатит стройку, чтобы её стоимость не вернулась к людям новой квитанцией.",
    },
    HOLDING: {
        "jobs": "У меня люди спрашивают, сохранятся ли их рабочие места. Если обсуждаем режим комбината, давайте сразу скажем, до какого момента он будет действовать.",
        "shared_cost": "Мы готовы вложиться. Регион, сколько вы можете подтвердить сейчас? От этого зависит, какой взнос мы сможем предложить.",
        "schedule": "Красивую дату в протокол вписать легко. Когда деньги действительно поступят и можно будет начать работы?",
        "operation": "Если вводим ограничения на время стройки, нужен понятный срок. Когда комиссия вернётся к вопросу о режиме работы?",
    },
    REGION: {
        "cofunding": "Областные деньги должны дополнять вклад предприятия. Нужны подтверждённые суммы, чтобы понимать, какую часть проекта ещё предстоит оплатить.",
        "accountability": "Давайте по очереди. Что каждая сторона готова подтвердить сегодня, чтобы после заседания можно было спросить за конкретное обещание?",
        "milestones": "Мне нужен срок, за которым мы сможем следить. Если работы отстанут, кто соберёт комиссию и когда?",
        "seal_funding": "Перед голосованием предлагаю сверить деньги, закреплённые в проекте. Условные обещания оставим предметом переговоров до их подтверждения.",
    },
    RESIDENTS: {
        "daily_life": "Мы не можем отложить вопрос с водой до открытия очистных. Чем наши семьи будут пользоваться до этого?",
        "tariff_impact": "Что увидят семьи в квитанциях, пока идёт ремонт? Ждём прямого ответа от администрации по тарифам.",
        "public_control": "Где мы сами сможем увидеть, что стало с водой? Хотим сверять ваши обещания с замерами по ходу работ.",
        "delivery_details": "Если в проект попадёт подвоз воды, сразу уточним, как о нём узнают жители разных районов. Одного обещания о доставке для этого мало.",
    },
    NGO: {
        "measurements": "По каким замерам мы поймём, что сбросы меняются? Договоримся об этом сейчас, чтобы жители могли сверить цифры сами.",
        "river_load": "Река будет принимать стоки и во время ремонта. Что мы можем сделать для неё до пуска новых очистных?",
        "independent_control": "Давайте мерить качество воды и во время работ, и после запуска. Иначе нам будет не с чем сравнивать результат.",
        "data_access": "Если замеры будут открыты, где житель их найдёт? Давайте договоримся о доступе сейчас, пока мы за одним столом.",
    },
}

FUNDED_ARGUMENTS = {
    ADMIN: {
        "cost_split": "Смета собрана, теперь давайте сверим даты взносов.",
        "water_cost": "Смета стройки закрыта. Нужно проверить, есть ли средства на отдельную статью расходов по подвозу воды.",
    },
    HOLDING: {
        "shared_cost": "Смета собрана. Согласуем порядок перечисления взносов, чтобы начать подготовку к работам.",
        "schedule": "Финансирование согласовано. Предлагаем сверить сроки перечисления денег с графиком работ.",
    },
    REGION: {
        "cofunding": "Взносы подтверждены. Теперь важно распределить ответственность за исполнение обязательств.",
        "seal_funding": "По смете договорились. Предлагаю определить, как стороны будут подтверждать перечисление взносов.",
    },
}


def announced_responsibility(speaker, history) -> str | None:
    for row in reversed(history):
        if row["speaker"] != speaker:
            continue
        topic = row["action"].get("discussion") or ""
        if topic.startswith("responsibility_"):
            return topic.removeprefix("responsibility_")
    return None


def discussion_options(role_id, speaker, answers, state, history, phase, total_cost, objections=(),
                       *, delivery) -> dict[str, str]:
    """Подбирает фактические поводы для реплики с учётом уже сказанного."""
    arguments = {}
    opening = phase == "Вступление"
    prior_topics = {row["action"].get("discussion") for row in history}
    stated = {speech_key(row["command"]) for row in history}
    pledge = state["players"][speaker]["contribution"] or 0
    allowed_guilt = delivery.allowed_guilt
    actual = state["levers"]["guilt"]
    mentions_responsibility = re.search(r"\b(?:ответственност\w*|вин[аеуыой]|винов\w*)\b", delivery.tactics, re.IGNORECASE)
    if not announced_responsibility(speaker, history):
        for value, position in RESPONSIBILITY_POSITIONS.items():
            if allowed_guilt is not None and actual not in allowed_guilt and value in allowed_guilt:
                arguments[f"responsibility_{value}"] = (
                    f"Для нашей поддержки нужно {position}. Сейчас в проекте зафиксировано другое решение. "
                    "Просим обсудить этот пункт до голосования."
                )
            elif allowed_guilt is None and mentions_responsibility and value != actual:
                arguments[f"responsibility_{value}"] = f"Предлагаем {position}. Давайте обсудим этот вариант."

    if phase == "Последний раунд" and objections:
        reasons = ". ".join((reason[:1].upper() + reason[1:]).rstrip(".") for reason in objections)
        arguments[f"objections_{role_id}"] = f"Прежде чем голосовать, нам нужно вернуться к этим условиям. {reasons}."

    if opening and pledge:
        arguments["opening_pledge"] = f"На старте готовы вложить {exact_money(pledge)}."

    if not opening:
        for demand in reversed(state["demands"]):
            if demand["target"] != speaker or demand["status"] != "pending" or demand.get("response"):
                continue
            if demand["demand_type"] == "pledge":
                subject = f"ваш запрос на взнос в {exact_money(demand['value'])}"
                follow_up = "Надо сверить, как этот взнос сочетается с долями остальных участников."
            else:
                subject = f"ваше предложение по условию «{demand['title']}»"
                follow_up = {
                    "water_supply": "Сначала сверим, как оплатить доставку воды вместе со стройкой.",
                    "timeline": "Нужно увязать новый срок с графиком работ и финансированием.",
                    "plant_mode": "Нужно согласовать, сколько времени предприятие сможет работать в таком режиме.",
                    "tax_relief": "Области важно понимать, какую сумму предприятие готово подтвердить в обмен.",
                    "protest_moratorium": "Сначала нужно договориться о выполнении обязательств перед жителями.",
                    "guilt": "Важно зафиксировать основания такой ответственности.",
                }.get(demand["lever_id"], "Нужно согласовать порядок выполнения этого обязательства.")
            arguments[f"reply_{demand['id']}"] = f"{demand['from']}, услышали {subject}. {follow_up}"

        if role_id in {ADMIN, HOLDING, REGION}:
            _, deficit = project_funding(state, total_cost)
            for row in reversed(history):
                partner = row["speaker"]
                if partner == speaker:
                    continue
                before = state["players"][partner]["contribution"]
                if not before or not any(
                        action["kind"] == "PLEDGE" and action["contribution"] == before
                        for action in row["action"].get("applied", [])):
                    continue
                funding = (f"До полной сметы остаётся {exact_money(deficit)}. {FUNDING_REPLIES[role_id]}"
                           if deficit else "Сумма собрана. Можно сосредоточиться на условиях, от которых зависит запуск работ.")
                arguments[f"funding_reply_{row['turn']}"] = (
                    f"Учли подтверждённый взнос стороны «{partner}» в {exact_money(before)}. {funding}"
                )
                break

    levers = state["levers"]
    if role_id == RESIDENTS:
        if answers.get("water_supply") and not levers["water_supply"]:
            arguments["missing_water"] = (
                "До запуска очистных семьям по-прежнему нужна питьевая вода. Просим администрацию закрепить доставку на время работ."
            )
        if answers.get("protest_moratorium") is False:
            arguments["protest_rights"] = "Жители хотят сохранить возможность добиваться исполнения обещаний через протесты и суд."
    elif role_id == HOLDING and answers.get("tax_relief") and not levers["tax_relief"]:
        arguments["tax_relief"] = (
            "Если от предприятия нужен взнос выше комфортного уровня, просим область обсудить налоговую льготу."
        )
    elif role_id == NGO and answers.get("plant_mode") == "70%" and levers["plant_mode"] != "70%":
        arguments["production_limit"] = "Просим предприятие ограничить мощность до 70% на время работ. Это снизит нагрузку на реку."
    elif role_id == ADMIN and levers["water_supply"]:
        arguments["water_in_draft"] = "Подвоз воды уже предусмотрен. Давайте уточним график и пункты выдачи по районам."

    role_arguments = ROLE_ARGUMENTS.get(role_id, {})
    if project_funding(state, total_cost)[1] == 0:
        role_arguments = {**role_arguments, **FUNDED_ARGUMENTS.get(role_id, {})}
        if role_id == ADMIN:
            role_arguments["tariffs"] = (
                "Заморозка тарифов на воду уже в проекте. Нужно объяснить жителям, как проверить её по квитанциям."
                if levers["tariffs_freeze"] else
                "В проекте пока нет заморозки тарифов на воду. Смету стройки собрали. Обсудим, что будет с тарифами на время работ?"
            )
    if role_id == HOLDING and answers.get("plant_mode") == levers["plant_mode"] == "100%":
        role_arguments = {**role_arguments,
                          "jobs": "Нам важно сохранить рабочие места. В проекте пока полная мощность. Если обсуждаем ограничения, на какой срок?"}
    if role_id == RESIDENTS and levers["water_supply"]:
        role_arguments = {**role_arguments,
                          "daily_life": "Подвоз предусмотрели, это хорошо. Как получат воду те, кому далеко идти до места выдачи?",
                          "delivery_details": "Теперь важно, чтобы о подвозе узнали все. Где жильцам искать график своего района?"}
    if role_id == ADMIN and levers["water_supply"]:
        role_arguments = {**role_arguments,
                          "city_delivery": "Подвоз воды согласован. Предлагаю определить, кто будет принимать заявки от районов."}
        role_arguments.pop("water_cost")
    if phase == "Последний раунд":
        role_arguments = dict(reversed(role_arguments.items()))
    arguments.update(role_arguments)
    return {key: argument for key, argument in arguments.items()
            if key not in prior_topics and speech_key(argument) not in stated}


def render_discussion(selected, options, decision, history) -> tuple[str, str | None]:
    """Принимает выбор темы от модели, оставляя за игрой формулировку."""
    used = {speech_key(row["command"]) for row in history}
    previous_sentences = {speech_key(sentence) for row in history
                          for sentence in re.split(r"(?<=[.!?])\s+(?=[А-ЯЁ])", row["command"])}
    if not isinstance(selected, str) or selected not in options:
        selected = None
    options = {key: argument for key, argument in options.items()
               if key == selected or not key.startswith("responsibility_")}
    choices = [selected, *[key for key in options if key != selected]] if selected else options
    for key in choices:
        argument = " ".join(sentence for sentence in re.split(r"(?<=[.!?])\s+(?=[А-ЯЁ])", options[key])
                            if speech_key(sentence) not in previous_sentences)
        if not argument:
            continue
        text = f"{decision} {argument}" if decision else argument
        if speech_key(text) not in used:
            return text, key
    return (decision, None) if decision and speech_key(decision) not in used else ("", None)


def funding_hint(state, speaker, role_id, answers, total_cost, recommended=None) -> str:
    player = state["players"][speaker]
    if player["max_budget"] == 0:
        return "У твоей стороны нет бюджета на реконструкцию. Оставь собственный взнос без изменений."
    pledge = player["contribution"] or 0
    _, deficit = project_funding(state, total_cost)
    if recommended is not None and recommended > pledge:
        return (
            f"До полной сметы не хватает {exact_money(deficit)}. "
            f"С совместимой схемой доплат твой итоговый взнос составит {exact_money(recommended)}. "
            f"Если готов подтвердить, передай own_contribution={_json_offer(recommended)}. "
            f"Чтобы явно сохранить свой текущий взнос, передай own_contribution={_json_offer(pledge)}."
        )
    if deficit == 0:
        return "Смета закрыта. Сохрани текущий взнос, если у тебя нет конкретной причины его менять."

    limit = contribution_limit(player)
    comfortable = answers.get("comfort_money", 0) * MILLION
    if role_id == HOLDING and answers.get("tax_relief") and not state["levers"]["tax_relief"]:
        limit = min(limit, max(pledge, comfortable))
    maximum = min(limit, pledge + deficit)
    if maximum <= pledge:
        return "При текущих условиях ты исчерпал лимит взноса. Обсуди условия сделки или запроси недостающие средства у других сторон."

    offers = []
    if pledge < comfortable < maximum:
        offers.append(comfortable)
    offers.append(maximum)
    examples = " или ".join(_json_offer(amount) for amount in offers)
    return (
        f"До полной сметы не хватает {exact_money(deficit)}. "
        f"Ты сейчас вносишь {exact_money(pledge)}. Допустимый предмет торга для own_contribution: {examples}. "
        "Выбери, какую сумму готов подтвердить при текущих условиях. "
        "Если сумма не подходит, оставь прежний взнос и укажи конкретное условие или встречное требование."
    )


def requested_conditions(role_id, answers, state, owners, speaker) -> list[dict]:
    """Показывает новые предметные требования в точном формате вызова."""
    requests = []
    for lever in REQUESTABLE_CONDITIONS.get(role_id, ()):
        if lever not in answers or lever not in owners:
            continue
        desired, actual = answers[lever], state["levers"][lever]
        if lever == "tax_relief" and role_id == HOLDING:
            player = state["players"][speaker]
            comfortable = answers["comfort_money"] * MILLION
            if ((player["contribution"] or 0) <= comfortable
                    and (contribution_limit(player) <= comfortable or not project_funding(state, state["total_cost"])[1])):
                continue
        if (desired is False or desired == actual or (type(desired) is int and desired >= actual)
                or (lever == "plant_mode" and desired != "70%")):
            continue
        target = owners[lever]
        if any(demand["from"] == speaker and demand["target_id"] == target
               and demand["lever_id"] == lever and demand["value"] == desired and not demand.get("withdrawn")
               for demand in state["demands"]):
            continue
        requests.append({"target": target, "lever_id": lever, "value": desired})
    return requests


def condition_requests(requests) -> str:
    if not requests:
        return ""
    return ("\nЕщё не согласованные пункты твоей анкеты. "
            "Если хочешь официально запросить один из них, выбери его в condition_demands: "
            + json.dumps([
                {"target": item["target"], "lever_id": item["lever_id"],
                 "value_json": json.dumps(item["value"]) if type(item["value"]) is bool else str(item["value"]),
                 "counter_to": ""}
                for item in requests
            ], ensure_ascii=False))


def _json_offer(amount):
    millions = f"{amount / MILLION:.8f}".rstrip("0").rstrip(".")
    return f'{{"action":"set","amount_millions":{millions}}}'
