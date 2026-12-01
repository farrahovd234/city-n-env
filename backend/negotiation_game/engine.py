"""Оркестрация переговоров, независимая от среды запуска."""

import base64
import asyncio
from contextlib import nullcontext
import copy
import json
import random
import zlib
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from langchain_core.exceptions import OutputParserException

from langchain_core.messages import HumanMessage, SystemMessage

from .bargaining import (
    CONFIRM_FUNDING_OFFER, NegotiatedMove, add_pledge_requirements, advance_negotiation, compatible_funding_plan,
    conditional_funding_offer, confirm_funding_offer, priority_request,
)
from .dialogue import (
    condition_requests, discussion_options, funding_hint, render_discussion, requested_conditions,
)
from .schemas import (
    Demand, PlayerTurn, player_turn_tool_schema,
    normalize_player_turn, player_turn_examples, public_speech, speech_key,
)
from .rules import prepare_player_turn, is_owner, project_funding, questionnaire_game
from .run_store import RunStore
from .voice import saved_instructions, style_speech, tone_reaction
from .report import (
    exact_money,
    format_money,
    render_turn_decision,
    render_profile,
    render_player_levers,
    render_calculator,
    render_state,
    render_draft_treaty,
    render_voter_checklist,
    render_history,
    render_dialogue,
    render_partial_report,
)

DEFAULT_PROJECT_COST = 270_000_000.0  # 270 млн руб. по умолчанию

RAG_ROLE_BY_PLAYER_ID = {
    "city_administration": "admin",
    "industrial_holding": "holding",
    "regional_government": "region",
    "city_residents": "residents",
    "environmental_ngo": "ngo",
}


# Эти фрагменты описывают регламент пилота и карточки до появления веб-анкет.
# Общие факты, ролевой контекст и методические материалы по-прежнему доступны.
QUESTIONNAIRE_STALE_RAG_IDS = {
    "F-11", "F-12", "F-13",
    "ADM-04", "ADM-08", "ADM-09", "HLD-04", "HLD-08",
    "REG-04", "REG-08", "RES-04", "RES-08", "NGO-04", "NGO-08",
}


def _rag_role(profile: dict, speaker: str) -> str:
    player_id = profile.get("id")
    if not isinstance(player_id, str) or player_id not in RAG_ROLE_BY_PLAYER_ID:
        raise ValueError(f"Неизвестная RAG-роль: игрок {speaker!r}, id={player_id!r}")
    return RAG_ROLE_BY_PLAYER_ID[player_id]


def _rag_chunk_text(record: dict) -> str:
    """Текст фактов без каталогового заголовка и технической обёртки.

    Убираются только точные заголовки/примечание из метаданных записи.
    Сами факты, ограничения роли и ссылки внутри документа сохраняются.
    """
    text = record["text"].strip()
    title = record.get("document_title")
    section = record.get("section_title")
    if title:
        text = text.removeprefix(title + "\n")
    if section:
        text = text.removeprefix(f"{record['chunk_id']}. {section}\n")
    note = record.get("authority_note")
    if note:
        text = text.removesuffix("\nКонтекст использования: " + note)
    return text.strip()


def search_enabled(record: dict) -> bool:
    """Allow explicit main-index entries and legacy canonical material only."""
    if "index_policy" in record:
        return record["index_policy"] == "main_index"
    return record.get("area") in ("shared", "role", "judge", "methodology")


def _get_default_settings() -> dict:
    """Дефолтные параметры сценария (если узел GameSettings не подключен)."""
    return {
        "total_cost": DEFAULT_PROJECT_COST,
        "levers": [
            {
                "id": "guilt",
                "title": "Признание вины за аварию",
                "aliases": ["вина", "виновность", "ответственность_за_аварию", "guilt"],
                "type": "str",
                "allowed": ["shared", "holding", "city"],
                "owner": "Региональная власть",
                "cost": 0.0,
                "default": "shared",
                "description": "Юридическое признание вины: shared (обоюдная вина — компромисс), holding (вина завода), city (вина города)",
            },
            {
                "id": "plant_mode",
                "title": "Режим работы предприятия",
                "aliases": ["режим", "мощность", "режим_завода", "plant_mode"],
                "type": "str",
                "allowed": ["100%", "70%"],
                "owner": "Промышленный холдинг",
                "cost": 0.0,
                "default": "100%",
                "description": "Режим мощности комбината: 100% (сохранение занятости и выручки), 70% (временное ограничение для снижения сбросов)",
            },
            {
                "id": "timeline",
                "title": "Срок реконструкции (мес.)",
                "aliases": ["срок", "время", "месяцы", "timeline", "timeline_months"],
                "type": "int",
                "owner": "Промышленный холдинг",
                "cost": 0.0,
                "default": 36,
                "min_value": 24,
                "max_value": 48,
                "description": "Срок ввода пусковых комплексов очистных сооружений (24, 36 или 48 месяцев)",
            },
            {
                "id": "tariffs_freeze",
                "title": "Заморозка тарифов ЖКХ",
                "aliases": ["тарифы", "заморозка", "заморозка_тарифов", "tariffs", "tariffs_freeze"],
                "type": "bool",
                "owner": "Администрация города N",
                "cost": 0.0,
                "default": False,
                "description": "Мораторий на повышение тарифов на водоснабжение и водоотведение для населения города",
            },
            {
                "id": "tax_relief",
                "title": "Налоговые льготы предприятию",
                "aliases": ["льготы", "налоги", "налоговые_льготы", "tax", "tax_relief"],
                "type": "bool",
                "owner": "Региональная власть",
                "cost": 0.0,
                "default": False,
                "description": "Региональные налоговые преференции и льгота по налогу на имущество для холдинга на период инвестпроекта",
            },
            {
                "id": "open_sensors",
                "title": "Открытые эко-датчики 24/7",
                "aliases": ["датчики", "мониторинг", "экомониторинг", "сенсоры", "open_sensors", "sensors"],
                "type": "bool",
                "owner": "Экологическая организация (НКО)",
                "cost": 0.0,
                "default": False,
                "description": "Установка автоматических станций онлайн-контроля сбросов в реку с открытой публикацией данных 24/7",
            },
            {
                "id": "protest_moratorium",
                "title": "Мораторий на протесты и судебные иски",
                "aliases": ["протесты", "мораторий", "митинги", "иски", "protest_moratorium", "moratorium"],
                "type": "bool",
                "owner": "Инициативная группа жителей",
                "cost": 0.0,
                "default": False,
                "description": "Отказ жителей и активистов от перекрытия дорог, несанкционированных акций и отзыв коллективных исков в суд",
            },
            {
                "id": "water_supply",
                "title": "Гарантия питьевой воды жителям",
                "aliases": ["вода", "водоснабжение", "питьевая_вода", "water", "water_supply"],
                "type": "bool",
                "owner": "Администрация города N",
                "cost": 20_000_000.0,
                "default": False,
                "description": "Внебюджетная доставка чистой питьевой воды жителям моногорода до ввода сооружений",
            },
        ],
    }


class NegotiationEngine:
    """Runs one party using Python mappings and the configured player models."""

    @staticmethod
    def _input_data(value):
        return value

    def _player_turn_arguments(self, result: dict) -> dict:
        """Читает аргументы единственного tool call до Pydantic-валидации.

        Не извлекает действия из речи и не восстанавливает повреждённый JSON.
        """
        if not isinstance(result, dict):
            raise ValueError("Ожидался результат tool call PlayerTurn")
        raw = result.get("raw")
        tool_calls = raw.get("tool_calls", []) if isinstance(raw, dict) else getattr(raw, "tool_calls", [])
        invalid = raw.get("invalid_tool_calls", []) if isinstance(raw, dict) else getattr(raw, "invalid_tool_calls", [])
        if tool_calls or invalid:
            calls = list(tool_calls or []) + list(invalid or [])
            if len(calls) != 1 or calls[0].get("name") != "PlayerTurn":
                raise ValueError("Верни ровно один вызов функции PlayerTurn")
            arguments = calls[0].get("args")
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            if not isinstance(arguments, dict):
                raise ValueError("Аргументы PlayerTurn должны быть JSON-объектом")
            return arguments
        parsed = result.get("parsed")
        if isinstance(parsed, BaseModel):
            return parsed.model_dump()
        if isinstance(parsed, dict):
            return parsed
        raise ValueError("Модель не вернула аргументы функции PlayerTurn: "
                         + str(result.get("parsing_error") or "tool call отсутствует"))

    async def _structured_turn(self, current: dict, phase: str, turn: int, messages: list,
                         state: dict, levers_config: list[dict], total_cost: float,
                         voting: bool = False, *,
                         fixed_vote: tuple[Literal["for", "against"], str] | None = None) -> tuple[PlayerTurn | None, dict]:
        """Проверяет структурированный ход и при необходимости запрашивает уточнение."""
        # method=function_calling не требует нативной строгой JSON Schema у провайдера.
        # Если модель не поддерживает tools, завершаем запуск с явной ошибкой.
        session = getattr(self, "session", None)
        if session is not None:
            role_id = current["profile"]["id"]
            response, instructions = await session.begin_turn(role_id, turn, voting)
            if response is not None:
                answer = PlayerTurn(speech=response.get("content", "Голос игрока принят."),
                                    vote=response.get("vote"), own_contribution_millions=None,
                                    own_levers={}, demands=[], responses=[], withdrawn_demands=[], addressed_to=None)
                _, action = prepare_player_turn(answer, current["name"], state, levers_config, total_cost, voting)
                return answer, action
            if instructions:
                messages = [*messages, HumanMessage(content="Инструкции игрока для этой роли:\n" + "\n".join(instructions))]
        if fixed_vote is not None:
            vote, speech = fixed_vote
            answer = PlayerTurn(speech=speech, vote=vote, own_contribution_millions=None,
                                own_levers={}, demands=[], responses=[], withdrawn_demands=[], addressed_to=None)
            _, action = prepare_player_turn(answer, current["name"], state, levers_config, total_cost, voting)
            return answer, action
        allow_abstain = "contribution_cap" not in state["players"][current["name"]]
        questionnaire_speech = not allow_abstain and not voting
        voting_choices = "for/against/abstain" if allow_abstain else "for/against"
        speaker = current["name"]
        role_id = current["profile"]["id"]
        questionnaire_role = self._questionnaire_role(role_id) if not allow_abstain else {"role_id": role_id}
        answers = questionnaire_role.get("answers") or {}
        instructions = answers.get("custom_instructions", "")
        delivery = saved_instructions(questionnaire_role)
        history = ([row for row in getattr(self, "_live_history", []) if row["command"]]
                   if not voting and (questionnaire_speech or session is not None) else [])
        questionnaire_session = questionnaire_speech and session is not None and session.uses_questionnaires
        objections = session.vote_objections(role_id, state) if questionnaire_session else []
        role_answers = ({item["role_id"]: item["answers"] for item in self.initial_roles}
                        if questionnaire_session else {})
        options = (discussion_options(role_id, speaker, answers, state, history, phase, total_cost, objections,
                                      delivery=delivery)
                   if questionnaire_speech else {})
        last_offer = next((row["action"]["funding_offer"] for row in reversed(history)
                           if "funding_offer" in row["action"]), None)
        plan = offer = None
        if questionnaire_session and phase != "Вступление":
            plan = compatible_funding_plan(state, role_answers, total_cost, session.vote_objections)
            if last_offer or (plan is None and state["players"][speaker]["max_budget"]):
                offer = conditional_funding_offer(state, role_answers, levers_config, total_cost, session.vote_objections)
                if offer:
                    pledge, conditions = offer.changes_for(state, speaker)
                    draft = {**state, "levers": {**state["levers"], **conditions}}
                    preserves_position = not set(session.vote_objections(role_id, draft)) - set(objections)
                    if (pledge is not None or conditions) and preserves_position:
                        options[CONFIRM_FUNDING_OFFER] = (
                            "Подтвердить свою часть варианта. Оставь own_contribution без изменений и списки пустыми. "
                            "Игра сама запишет твою часть и ответит на входящий запрос, если она его выполняет."
                        )
        llm = current["llm"]
        timeout = float(getattr(self, "request_timeout_seconds", 60))
        # ChatOpenAI уже содержит созданные SDK-клиенты. Одного model_copy с
        # max_retries=0 недостаточно: копируем настройки самих клиентов тоже.
        if isinstance(llm, BaseModel) and getattr(llm, "root_async_client", None) is not None:
            root = llm.root_client.with_options(timeout=timeout, max_retries=0)
            async_root = llm.root_async_client.with_options(timeout=timeout, max_retries=0)
            llm = llm.model_copy(update={"request_timeout": timeout, "max_retries": 0,
                "root_client": root, "client": root.chat.completions,
                "root_async_client": async_root, "async_client": async_root.chat.completions})
        # Имена владельцев в настройках могут быть полными названиями ролей.
        # Разрешаем их тем же правилом, что использует игровой валидатор.
        contract_levers = [{**lever, "owner": next(
            (name for name in state["player_ids"].values() if is_owner(lever.get("owner", ""), name)),
            lever.get("owner"))} for lever in levers_config]
        structured = llm.with_structured_output(
            player_turn_tool_schema(state["player_ids"], voting, contract_levers, current["name"],
                                    allow_abstain=allow_abstain, decision_only=questionnaire_speech,
                                    discussion_options=tuple(options)),
            method="function_calling", include_raw=True)
        owned_ids = [lever["id"] for lever in contract_levers if lever["owner"] == current["name"]]
        owner_ids = {name: player_id for player_id, name in state["player_ids"].items()}
        demand_owners = {lever["id"]: owner_ids[lever["owner"]] for lever in contract_levers
                         if lever["owner"] in owner_ids and lever["owner"] != current["name"]}
        ownership = ("\nown_conditions: только " + json.dumps(owned_ids, ensure_ascii=False)
                     + ". condition_demands: точный адресат для каждого условия "
                     + json.dumps(demand_owners, ensure_ascii=False) + ".\n")
        speech_instruction = ("В discussion выбери тему из списка текущего хода. "
                              "Само действие запиши в полях решения. Публичную реплику соберёт игра. "
                              if questionnaire_speech else "speech — публичная речь без команд. ")
        vote_instruction = (f"На голосовании только речь и vote={voting_choices}. "
                            "own_contribution.action=unchanged, amount_millions=0; все списки пустые. "
                            if voting else "В этом раунде vote=none. ")
        examples = player_turn_examples(state["player_ids"], contract_levers, voting, current["name"],
                                        allow_abstain=allow_abstain, decision_only=questionnaire_speech)
        contract = (
            "Верни один вызов функции PlayerTurn строго по её схеме. " + speech_instruction +
            "Все ссылки на участников — точные player_id из списка, не имена. "
            "Деньги во входном состоянии — рубли, в ответе — миллионы. "
            "Формат вызова отличается от внутреннего STATE: null в аргументах не нужен. "
            "Собственный взнос: own_contribution={action:unchanged, amount_millions:0} — без изменений; "
            "action=set задаёт новый взнос, включая 0 для обнуления. "
            "Собственные условия меняются через own_conditions: список lever_id и value_json. "
            "Условия своей роли помещай в own_conditions, не требуй их от себя или постороннего участника. "
            "Денежные требования — только pledge_demands с amount_millions. "
            "Требования условий — только condition_demands с lever_id и value_json. "
            "value_json — значение условия строкой: true/false для bool, 24 для int, "
            "70% или holding для строкового условия. Дополнительные кавычки не нужны. "
            "condition_demands.target — player_id другого владельца этого условия из списка ниже. "
            "Пустые списки — без действий. "
            "Требования имеют ID от Python. Отвечать может только адресат, отзывать — только автор. "
            "accept не меняет обязательство автоматически: явно заполни собственный взнос или условие. "
            "Для нового требования counter_to — пустая строка; для встречного — точный ID исходного. "
            + vote_instruction +
            "Обращение ко всем — addressed_to=everyone, конкретному участнику — его player_id. "
            "Не извлекай команды из речи: действия задаются полями."
            + ownership +
            "УЧАСТНИКИ (player_id → имя): " + json.dumps(state["player_ids"], ensure_ascii=False)
            + "\nТРЕБОВАНИЯ (суммы в рублях): " + json.dumps(state["demands"], ensure_ascii=False)
            + "\nУСЛОВИЯ (ID, тип и владелец): " + json.dumps(
                [{k: lever.get(k) for k in ("id", "type", "owner", "allowed", "min_value", "max_value")}
                 for lever in contract_levers], ensure_ascii=False)
            + "\nТЕКУЩИЙ ЭТАП: " + ("голосование" if voting else "переговоры, vote=none")
            + "\n" + examples
        )
        rules = str(getattr(self, "rules_prompt", "") or "").strip()
        role = (
            f"Ты представляешь сторону «{current['name']}».\n"
            f"РОЛЬ И СТРАТЕГИЯ:\n{delivery.strategy(current['prompt'], instructions)}\n\n"
            "Используй сведения о сценарии и ограничения своей роли для принятия решений. "
            "Числа и лимиты бери из текущего состояния игры; справочные примеры не создают обязательств.\n"
        )
        if rules:
            role += "\nРЕГЛАМЕНТ ЗАСЕДАНИЯ:\n" + rules + "\n"
        if questionnaire_speech:
            role += ("\nАнкета — текущая стратегия роли, проект соглашения — источник актуальных условий. "
                     "Справочные материалы описывают ситуацию в городе. Из них не переноси "
                     "правила голосования, денежные суммы или обязательства в текущую партию. "
                     "Реагируй на зафиксированные предложения других участников. Если есть предмет торга, "
                     "зафиксируй свой взнос, поправку к условию или конкретное требование к другой стороне. "
                     "Сумма, которую ты готов предложить от своей роли, записывается через own_contribution.action=set.\n")
        else:
            role += ("В speech пиши короткую живую реплику от первого лица по-русски. Начни с предложения, "
                     "возражения или вопроса. Достаточно двух-трёх предложений. Заголовки, технические поля, "
                     "ID и имена роли в начале реплики убери.\n")
        request = [SystemMessage(content=role + "\n" + contract), *messages]
        proposed_conditions = requested_conditions(role_id, answers, state, demand_owners, speaker) if questionnaire_speech else []
        incoming = priority_request(state, speaker) if questionnaire_speech and phase != "Вступление" else None
        reaction = tone_reaction(history, speaker, incoming)
        if reaction and not questionnaire_speech:
            request.append(SystemMessage(content="Продолжи разговор по существу конкретного вопроса. "
                                                 "Сохраняй деловой ответ, даже если в журнале есть личный выпад."))
        if questionnaire_speech:
            pledge_requirements = []
            for target, minimum in delivery.pledges.items():
                player = state["players"].get(state["player_ids"].get(target))
                if target != role_id and player and (player["contribution"] or 0) < minimum * 1_000_000 <= player["max_budget"]:
                    pledge_requirements.append(Demand(target=target, demand_type="pledge", lever_id=None, value=minimum,
                                                      text="Требование по анкете", counter_to=None))
            respond_first = ""
            if incoming:
                subject = (exact_money(incoming["value"]) if incoming["demand_type"] == "pledge"
                           else json.dumps(incoming["value"], ensure_ascii=False))
                regular_turn = "Если выбираешь обычный ход, сначала ответь" if CONFIRM_FUNDING_OFFER in options else "Сначала ответь"
                respond_first = (
                    f"{regular_turn} на требование {incoming['id']} стороны «{incoming['from']}»: "
                    f"{incoming['title']} — {subject}. Используй responses: accept с явным обязательством, "
                    "reject при отказе или counter со встречным требованием к автору.\n"
                )
            if pledge_requirements:
                respond_first += "Подтверждённые денежные требования по анкете: " + json.dumps([
                    {"target": requirement.target, "amount_millions": requirement.value, "counter_to": ""}
                    for requirement in pledge_requirements
                ], ensure_ascii=False) + "\n"
            offer_prompt = offer.describe() + "\n" if offer else ""
            if CONFIRM_FUNDING_OFFER in options:
                offer_prompt += (
                    f"Твоя часть пакета — {offer.describe_part(state, speaker)}. Весь вариант укладывается в потолки и "
                    "проверенные условия анкет. Готовность обсуждать пакет допускается до подтверждения остальных частей.\n"
                )
            request.append(HumanMessage(content=(
                offer_prompt + respond_first + funding_hint(state, speaker, role_id, answers, total_cost, (plan or {}).get(speaker))
                + condition_requests(proposed_conditions)
                + ("\nЕсли индивидуальная инструкция ставит поддержку протокола в зависимость от ответственности "
                   "за аварию, в первом доступном ходе выбери подходящий код responsibility из вариантов ниже. "
                   "Если такого требования нет, используй другие темы."
                   if any(key.startswith("responsibility_") for key in options) else "")
                + "\nВыбери один новый аргумент в discussion. Пиши только его код.\n"
                + "\n".join(f"{key}: {argument}" for key, argument in options.items())
                + (f"\nЕсли готов предложить свою часть пакета, сейчас выбери discussion={CONFIRM_FUNDING_OFFER} "
                   "и оставь списки действий, включая responses, пустыми. При несогласии выбери обычный ход."
                   if CONFIRM_FUNDING_OFFER in options else "")
            )))
        wrapped = {**current, "llm": structured}
        refusal = None
        for attempt in range(2):
            result = await self._invoke_model(wrapped, phase, turn, request)
            arguments = None
            selected = None
            recovered = False
            try:
                arguments = self._player_turn_arguments(result)
                self._debug_calls[-1].update(raw_arguments=copy.deepcopy(arguments), normalization=[])
                decision_payload = arguments
                if questionnaire_speech:
                    decision_payload = dict(arguments)
                    selected = decision_payload.pop("discussion", None)
                normalized, changes = normalize_player_turn(
                    decision_payload, state["player_ids"], self._debug_calls[-1]["normalization"], levers_config,
                    decision_only=questionnaire_speech)
                if not questionnaire_speech and isinstance(normalized.get("speech"), str):
                    normalized["speech"] = public_speech(normalized["speech"], current["name"])
                self._debug_calls[-1].update(normalized_arguments=copy.deepcopy(normalized), normalization=changes)
                answer = PlayerTurn.model_validate(normalized)
                if questionnaire_speech and incoming:
                    incoming_id = incoming["id"]
                    refusal = next((response for response in answer.responses
                                    if response.demand_id == incoming_id and response.decision == "reject"), refusal)
                    # Сохраняем отказ, пока в исправленном ходе нет ответа на это требование.
                    if refusal and not any(response.demand_id == incoming_id for response in answer.responses):
                        answer = answer.model_copy(update={"responses": [*answer.responses, refusal]})
                if voting and not allow_abstain and answer.vote == "abstain":
                    raise ValueError("Допустимый голос: for или against.")
                candidate, action = prepare_player_turn(
                    answer, current["name"], state, levers_config, total_cost, voting)
                if questionnaire_session and answer.own_levers:
                    condition_draft = {**state, "levers": candidate["levers"]}
                    conflicts = set(session.vote_objections(role_id, condition_draft)) - set(objections)
                    if conflicts:
                        raise ValueError("Поправка нарушает условия анкеты роли. " + ", ".join(sorted(conflicts)))
                if (phase == "Последний раунд" and attempt == 0 and CONFIRM_FUNDING_OFFER in options
                        and selected != CONFIRM_FUNDING_OFFER and answer.own_contribution_millions is None
                        and not (answer.own_levers or answer.demands or answer.responses or answer.withdrawn_demands)):
                    if await self._confirm_open_offer({**current, "llm": llm}, turn, state, levers_config,
                                                      total_cost, offer_prompt, delivery.strategy(current["prompt"], instructions)):
                        selected = CONFIRM_FUNDING_OFFER
            except (ValidationError, ValueError, OutputParserException) as exc:
                self._debug_calls[-1]["validation_error"] = str(exc)
                errors = (exc.errors(include_url=False, include_context=False, include_input=False)
                          if isinstance(exc, ValidationError) else [{"loc": [], "msg": str(exc)}])
                self._debug_calls[-1]["validation_errors"] = errors
                if attempt == 0:
                    repair = arguments
                    if questionnaire_speech and isinstance(arguments, dict):
                        repair = {key: value for key, value in arguments.items() if key != "speech"}
                    request.append(HumanMessage(content=(
                        "Ответ не применён. Исправь весь PlayerTurn и верни один вызов функции.\n"
                        "Исходные аргументы JSON: " + json.dumps(repair, ensure_ascii=False)
                        + "\nОшибки по полям: " + json.dumps(errors, ensure_ascii=False)
                        + "\nДопустимые player_id: " + json.dumps(list(state["player_ids"]), ensure_ascii=False)
                        + "\nДля обращения ко всем используй addressed_to=everyone. Не угадывай ID. "
                        "Не меняй смысл своей позиции ради валидации. Денежные требования запиши "
                        "в pledge_demands, требования условий — в condition_demands. "
                        "value_json — значение строкой: true, false, 36, 70%, holding. "
                        "Только точные значения из ограничений условия. "
                        "Собственные условия запиши в own_conditions, требования — точному владельцу из карты ниже. "
                        "counter_to для нового требования — пустая строка. "
                        "При сомнении в корректности действия оставь соответствующий список пустым. "
                        + ownership
                        + ("На голосовании меняются только speech и vote.\n" if voting else "Вне голосования vote=none.\n")
                        + examples)))
                    continue
                if not questionnaire_speech:
                    return None, {"type": "VOTE" if voting else "SKIPPED",
                                  "vote": None, "status": "invalid_response", "applied": [],
                                  "message": "Ход пропущен: корректный ответ не получен.",
                                  "comment": "Корректный голос не получен.", "target": None}
                recovered = True
                selected = f"reply_{incoming['id']}" if incoming else None
                if phase == "Последний раунд" and not refusal and CONFIRM_FUNDING_OFFER in options:
                    if await self._confirm_open_offer({**current, "llm": llm}, turn, state, levers_config,
                                                      total_cost, offer_prompt, delivery.strategy(current["prompt"], instructions)):
                        selected = CONFIRM_FUNDING_OFFER
                answer = PlayerTurn(speech="Обсудим условия проекта.", vote=None, own_contribution_millions=None,
                                    own_levers={}, demands=[], responses=[refusal] if refusal else [],
                                    withdrawn_demands=[], addressed_to=None)
                candidate, action = prepare_player_turn(answer, speaker, state, levers_config, total_cost)
            if questionnaire_speech:
                comment = ""
                own_confirmation = None
                if offer and selected == CONFIRM_FUNDING_OFFER and selected in options:
                    own_confirmation = confirm_funding_offer(
                        offer, answer, role_id=role_id, before=state, levers=levers_config,
                        cost=total_cost, objections=session.vote_objections,
                    )
                    if own_confirmation:
                        answer, candidate, action = own_confirmation.answer, own_confirmation.state, own_confirmation.action
                if offer and not own_confirmation and candidate != state:
                    offer = conditional_funding_offer(candidate, role_answers, levers_config, total_cost,
                                                      session.vote_objections)
                if questionnaire_session and (not recovered or incoming):
                    before_advance = candidate
                    advanced = advance_negotiation(
                        NegotiatedMove(answer, candidate, action), phase=phase, role_id=role_id,
                        roles=role_answers,
                        before=state, levers=levers_config, cost=total_cost,
                        objections=session.vote_objections, requests=() if recovered else proposed_conditions,
                        offer=offer, confirmed_offer=bool(own_confirmation),
                    )
                    answer, candidate, action, comment = advanced.answer, advanced.state, advanced.action, advanced.comment
                    if offer and not own_confirmation and candidate != before_advance:
                        offer = conditional_funding_offer(candidate, role_answers, levers_config, total_cost,
                                                          session.vote_objections)
                with_requirements = add_pledge_requirements(
                    NegotiatedMove(answer, candidate, action, comment), pledge_requirements,
                    speaker=speaker, before=state, levers=levers_config, cost=total_cost,
                )
                answer, candidate, action = with_requirements.answer, with_requirements.state, with_requirements.action
                ordered = sorted(action["applied"], key=lambda item: item["kind"] != "DEMAND_RESPONSE")
                decision = render_turn_decision(ordered, state)
                objections = session.vote_objections(role_id, candidate) if questionnaire_session else []
                current_options = discussion_options(role_id, speaker, answers, candidate, history, phase, total_cost,
                                                     objections, delivery=delivery)
                eligible = {key: text for key, text in current_options.items() if key in options}
                opening_pledge = eligible.pop("opening_pledge", None)
                if opening_pledge and not any(item["kind"] == "PLEDGE" for item in action["applied"]):
                    decision = f"{opening_pledge} {decision}".strip()
                if decision:
                    covered = {item.get("lever_id") for item in action["applied"]}
                    for lever, topic in {"water_supply": "missing_water", "plant_mode": "production_limit",
                                         "tax_relief": "tax_relief"}.items():
                        if lever in covered:
                            eligible.pop(topic, None)
                if comment:
                    parts = (comment, decision) if incoming and not answer.responses else (decision, comment)
                    decision = " ".join(part for part in parts if part)
                if decision and (comment or any(item["kind"] == "DEMAND_RESPONSE" for item in action["applied"])):
                    eligible = ({selected: eligible[selected]} if isinstance(selected, str) and selected in eligible
                                and selected.startswith("responsibility_") else {})
                if phase == "Последний раунд" and not decision and not str(selected).startswith("responsibility_"):
                    pending = f"objections_{role_id}"
                    if pending in eligible:
                        selected = pending
                speech, topic = render_discussion(selected, eligible, decision, history)
                if not speech:
                    speech = self._fallback_question(current, phase, history)
                    if decision:
                        speech = f"{decision} {speech}"
                if (role_id == "industrial_holding" and answers.get("tax_relief") and not candidate["levers"]["tax_relief"]
                        and any(item["kind"] == "PLEDGE" and item["contribution"] > answers["comfort_money"] * 1_000_000
                                and item["contribution"] != state["players"][speaker]["contribution"]
                                for item in action["applied"])):
                    speech += " Сумма указана в проекте. На голосовании поддержим его при налоговой льготе."
                if offer:
                    final_terms = {key for key in offer.conditions if not candidate["levers"][key]}
                    previous_terms = {key for key in (last_offer or {}).get("conditions", {})
                                      if not candidate["levers"][key]}
                    if not last_offer or last_offer["contributions"] != offer.contributions or final_terms != previous_terms:
                        speech += " " + offer.describe()
                        action["funding_offer"] = {"contributions": offer.contributions, "conditions": offer.conditions}
                if reaction:
                    speech = f"{reaction} {speech}"
                if delivery.tone and not recovered:
                    speech = await self._style_turn({**current, "llm": llm}, turn, speech, delivery.tone, history,
                                                    address=delivery.address)
                elif delivery.tone or delivery.address:
                    previous = [row["command"] for row in history]
                    speech = style_speech(speech, delivery.tone, None, previous, address=delivery.address)
                answer = answer.model_copy(update={"speech": speech})
                action.update(message=speech, discussion=topic)
                if recovered:
                    action["status"] = "questionnaire_response" if action["applied"] else "position_preserved"
            elif reaction:
                speech = f"{reaction} {answer.speech}"
                answer = answer.model_copy(update={"speech": speech})
                action["message"] = speech
            state.clear()
            state.update(candidate)
            return answer, action

    async def _confirm_open_offer(self, current, turn, state, levers, total_cost, offer_context, strategy):
        keep_position = "keep_funding_position"
        schema = {"name": "PlayerTurn", "description": "Решение по своей части предложенного пакета",
                  "parameters": {"type": "object", "properties": {"discussion": {"type": "string",
                                  "enum": [CONFIRM_FUNDING_OFFER, keep_position]}},
                                 "required": ["discussion"], "additionalProperties": False}}
        speaker = current["name"]
        messages = [
            SystemMessage(content=f"Ты представляешь «{speaker}». Реши, готова ли твоя сторона записать свою часть "
                          "общего предложения в проект. Верни только PlayerTurn с полем discussion. "
                          f"Согласие — {CONFIRM_FUNDING_OFFER}. Сохранение позиции — {keep_position}."),
            HumanMessage(content=f"{strategy}\n\n{render_draft_treaty(state, levers, total_cost)}\n\n"
                         f"{offer_context}Стороны подтверждают свои части по очереди. Остальные обязательства "
                         "и итоговое голосование оцениваются отдельно."),
        ]
        try:
            wrapped = {**current, "llm": current["llm"].with_structured_output(
                schema, method="function_calling", include_raw=True)}
            async with asyncio.timeout(15):
                result = await self._invoke_model(wrapped, "Последний раунд", turn, messages)
            payload = dict(self._player_turn_arguments(result))
            self._debug_calls[-1]["raw_arguments"] = copy.deepcopy(payload)
            if payload.pop("discussion", None) != CONFIRM_FUNDING_OFFER:
                return False
            if not payload:
                return True
            normalized, _ = normalize_player_turn(payload, state["player_ids"], [], levers, decision_only=True)
            answer = PlayerTurn.model_validate(normalized)
            return (answer.own_contribution_millions is None and answer.vote is None
                    and not (answer.own_levers or answer.responses or answer.demands or answer.withdrawn_demands))
        except Exception:
            # При сбое необязательного уточнения используем уже проверенный первый ход.
            return False

    async def _style_turn(self, current, turn, speech, tone, history, *, address=None):
        previous = [row["command"] for row in history]
        labels = {"coarse": "резко, с ненаправленным ни на кого матом", "formal": "официально и уважительно",
                  "direct": "жёстко и прямо", "casual": "разговорно и непринуждённо",
                  "playful": "кокетливо, с лёгким флиртом и театральной игривостью"}
        request = [
            SystemMessage(content="Дай одну короткую вводную реплику на русском, не более девяти слов. "
                          "Передай заданный тон. Без имён, чисел, фактов, обещаний и оскорблений собеседников. "
                          "Ответь только вводной репликой, не повторяй её основную часть."),
            HumanMessage(content=f"Тон: {labels[tone]}. Сторона: {current['name']}. Основная часть: {speech}"),
        ]
        phrase = None
        try:
            async with asyncio.timeout(15):
                response = await self._invoke_model(current, "Оформление реплики", turn, request)
                phrase = response.content
        except Exception:
            # Оформление не должно останавливать уже проверенный игровой ход.
            pass
        return style_speech(speech, tone, phrase, previous, address=address)

    def _questionnaire_role(self, role_id):
        return next((role for role in getattr(self, "initial_roles", [])
                     if role["role_id"] == role_id), {"role_id": role_id})

    @staticmethod
    def _fallback_question(current, phase, history):
        speaker = current["name"]
        used = {speech_key(row["command"]) for row in history}
        if phase == "Вступление":
            question = f"Готова ли комиссия обсудить условия стороны «{speaker}»?"
        elif phase == "Переговоры":
            question = f"Какое встречное предложение может принять сторона «{speaker}»?"
        else:
            question = f"Есть ли последние поправки к предложению стороны «{speaker}»?"
        if speech_key(question) not in used:
            return question
        return next(text for row in reversed(history)
                    if speech_key(text := f"Что ещё можно согласовать по реплике №{row['turn']}?") not in used)

    async def _invoke_model(self, current: dict, phase: str, turn: int, messages: list):
        call = {
            "phase": phase,
            "turn": turn,
            "player": current["name"],
            "messages": [{"role": message.type, "content": str(message.content)} for message in messages],
        }
        self._debug_calls.append(call)

        async with getattr(self, "model_request_lock", nullcontext()):
            return await self._request_model(current, phase, turn, messages, call)

    async def _request_model(self, current, phase, turn, messages, call):
        max_attempts = int(getattr(self, "request_attempts", 2))
        timeout = float(getattr(self, "request_timeout_seconds", 60))
        for attempt in range(1, max_attempts + 1):
            call["attempt"] = attempt
            self.status = f"{phase}: {current['name']}, ход {turn}, попытка {attempt}"
            self._save_progress()
            try:
                async with asyncio.timeout(timeout):
                    response = await current["llm"].ainvoke(messages)
                raw = response.get("raw") if isinstance(response, dict) else response
                content = raw.model_dump(mode="json") if isinstance(raw, BaseModel) else getattr(raw, "content", raw)
                call["response"] = content if isinstance(content, str) else str(content)
                # Пауза между запросами для предотвращения превышения burst-лимитов API (GigaChat / OpenAI)
                await asyncio.sleep(1.0)
                return response
            except asyncio.CancelledError:
                call["status"] = "cancelled"
                raise
            except Exception as exc:
                err_str = str(exc).lower()
                err_name = type(exc).__name__

                # Определяем ошибки rate limit (429) или временные сбои шлюза / сети
                is_rate_limit = (
                    "429" in err_str
                    or "rate limit" in err_str
                    or "ratelimit" in err_name.lower()
                    or "too many requests" in err_str
                )
                status_code = getattr(exc, "status_code", None)
                is_transient = isinstance(exc, (TimeoutError, ConnectionError)) or is_rate_limit or status_code in {500, 502, 503, 504} or any(
                    sig in err_str
                    for sig in [
                        "500", "502", "503", "504",
                        "timeout", "timed out", "connection",
                        "remote disconnected", "server disconnected", "overloaded"
                    ]
                )

                call["error"] = f"{err_name}: {exc}"
                if attempt < max_attempts and is_transient:
                    # Извлекаем retry-after если сервер вернул конкретное время ожидания
                    retry_after = None
                    resp_obj = getattr(exc, "response", None)
                    if resp_obj is not None:
                        hdrs = getattr(resp_obj, "headers", None)
                        if hdrs:
                            ra_hdr = hdrs.get("retry-after") or hdrs.get("Retry-After")
                            if ra_hdr:
                                try:
                                    retry_after = float(ra_hdr)
                                except (ValueError, TypeError):
                                    pass

                    if retry_after is not None and retry_after > 0:
                        wait_time = min(retry_after, 10.0)
                    else:
                        wait_time = min(2.0 ** attempt + random.uniform(0, 0.5), 10.0)

                    call.setdefault("retries", []).append({
                        "attempt": attempt,
                        "error": f"{err_name}: {exc}",
                        "wait_time": round(wait_time, 2),
                    })
                    self._save_progress()
                    await asyncio.sleep(wait_time)
                else:
                    if is_rate_limit:
                        raise RuntimeError(
                            f"Превышен лимит запросов к модели ({err_name}: 429 Rate Limit) для игрока '{current['name']}'. "
                            f"Было выполнено {attempt} попыток с паузами. Проверьте ограничения перед повторным запуском "
                            f"или проверьте квоту/баланс токенов в личном кабинете GigaChat."
                        ) from exc
                    if isinstance(exc, TimeoutError):
                        raise TimeoutError(
                            f"Модель {current['name']} не ответила за {timeout:g} секунд"
                        ) from exc
                    raise

    def _save_progress(self, status="running", error=None):
        store = getattr(self, "_run_store", None)
        session = getattr(self, "session", None)
        if status == "running" and session is not None:
            session.record_history(self._live_history)
        if store is None:
            return None
        state = self._live_state
        total_cost = self._live_cost
        history = self._live_history
        payload = {
            "status": status, "error": error, "state": copy.deepcopy(state),
            "history": copy.deepcopy(history), "total_cost": total_cost,
            "total_money": sum(p.get("contribution") or 0 for p in state["players"].values()),
            "consensus_reached": None, "voting_summary": None,
            "progress": str(getattr(self, "status", "")),
            "players": [{k: v for k, v in p["profile"].items() if k != "llm"}
                        for p in self._live_players],
            "rag_retrievals": copy.deepcopy(self._rag_audit),
            "debug": self._debug_data(history, state),
            "report": render_partial_report(history, state, total_cost,
                                             self._live_levers, status, error),
        }
        store.save(payload)
        return payload

    def _debug_data(self, history: list, state: dict | None) -> dict:
        return {
            "calls": self._debug_calls,
            "initial_state": self._debug_initial_state,
            "updates": [
                {"turn": item["turn"], "phase": item["phase"], "player": item["speaker"],
                 "applied": item["action"].get("applied", []), "state": item["state"]}
                for item in history
            ],
            "last_state": copy.deepcopy(state),
        }


    # RAG, Контекст

    async def _rag_context(self, speaker, profile, history, phase, retrieve=True) -> str:
        config = self._input_data(getattr(self, "rag_config", None))
        if not config or not getattr(self, "use_rag", True):
            return ""

        role = _rag_role(profile, speaker)
        payload = config.get("corpus_b64")
        if not payload:
            raise ValueError("RAG: отсутствует корпус обязательных фактов и инструкций (corpus_b64)")
        if getattr(self, "_rag_corpus_payload", None) != payload:
            try:
                raw = zlib.decompress(base64.b64decode(payload)).decode("utf-8")
                records = [json.loads(line) for line in raw.splitlines() if line.strip()]
                if any(not isinstance(record, dict)
                       or not isinstance(record.get("chunk_id"), str)
                       or not isinstance(record.get("text"), str)
                       or not isinstance(record.get("audience"), list) for record in records):
                    raise ValueError("Неверная структура фрагментов корпуса")
            except (ValueError, zlib.error, UnicodeError) as exc:
                raise ValueError("RAG: не удалось прочитать корпус обязательного контекста") from exc
            self._rag_corpus_records = records
            self._rag_corpus_payload = payload
        records = self._rag_corpus_records
        if getattr(getattr(self, "session", None), "uses_questionnaires", False):
            records = [record for record in records if record.get("area") != "judge"
                       and record["chunk_id"] not in QUESTIONNAIRE_STALE_RAG_IDS]
        core = [record for record in records
                if record.get("area") in {"shared", "role"} and role in record.get("audience", [])]
        if not any(record.get("area") == "shared" for record in core) or not any(
                record.get("area") == "role" for record in core):
            raise ValueError(f"RAG: неполный обязательный контекст для роли {role!r}")
        core_ids = {record["chunk_id"] for record in core}
        allowed_extra = {record["chunk_id"]: record for record in records
                         if record.get("area") not in {"shared", "role"}
                         and role in record.get("audience", []) and search_enabled(record)}
        parts = [_rag_chunk_text(record) for record in core]

        if not hasattr(self, "_rag_audit"):
            self._rag_audit = []
        audit = {"speaker": speaker, "phase": phase, "role": role,
                 "core_chunk_ids": [record["chunk_id"] for record in core], "chunk_ids": [],
                 "retrieval_status": "skipped"}
        self._rag_audit.append(audit)
        if not retrieve:
            return "\n\n".join(parts)
        if not allowed_extra:
            audit["skip_reason"] = "no_allowed_sources"
            return "\n\n".join(parts)
        if not config.get("embedding_base_url"):
            audit["skip_reason"] = "embedding_provider_unconfigured"
            return "\n\n".join(parts)

        recent = "\n".join(str(h.get("action", {}).get("message", ""))[:900] for h in history[-2:])
        query = (f"{speaker}. Этап {phase}. {profile.get('intent', '')}\n"
                 f"Текущая тема переговоров: {recent}")[:6000]
        try:
            import chromadb
            from chromadb.config import Settings
            from openai import AsyncOpenAI
            key = config.get("embedding_api_key", "")
            if hasattr(key, "get_secret_value"):
                key = key.get_secret_value()
            async with AsyncOpenAI(base_url=config["embedding_base_url"], api_key=key, timeout=30, max_retries=0) as client:
                async with asyncio.timeout(30):
                    vector = (await client.embeddings.create(model=config["embedding_model"], input=query)).data[0].embedding
            if len(vector) != config["dimension"]:
                raise ValueError("Размерность запроса не совпадает с базой")
            db = chromadb.PersistentClient(path=config["chroma_path"], settings=Settings(anonymized_telemetry=False))
            collection = db.get_collection(config["collection_name"], embedding_function=None)
            result = collection.query(
                query_embeddings=[vector],
                n_results=config["top_k"],
                where={"$and": [{"visible_" + role: True}, {"area": {"$nin": ["shared", "role"]}},
                                 {"search_enabled": True}]},
                include=["documents", "metadatas", "distances"],
            )
            chunks = [allowed_extra[cid] for cid, meta in
                      zip(result["ids"][0], result["metadatas"][0])
                      if cid in allowed_extra and cid not in core_ids and search_enabled(meta)
                      and meta.get("area") not in {"shared", "role"}]
        except Exception as exc:
            audit["retrieval_status"] = "error"
            audit["error_type"] = type(exc).__name__
            return "\n\n".join(parts)

        audit["retrieval_status"] = "ok"
        audit["chunk_ids"] = [record["chunk_id"] for record in chunks]
        parts.extend(_rag_chunk_text(record)[:3500] for record in chunks)
        return "\n\n".join(parts)


    # ШАБЛОНЫ ПРОМПТОВ

    @staticmethod
    def _build_prompt_phase1(speaker, player_prompt, profile, state, history, rules_prompt, turn, total_phase1, levers_config, total_cost):
        return (
            f"=== 🏛️ ЭТАП 1 ИЗ 3: ВСТУПИТЕЛЬНЫЕ ЗАЯВЛЕНИЯ (Выступление {turn} из {total_phase1}) ===\n\n"
            f"Сторона: {speaker}\n"
            f"Участники: {', '.join(state['players'].keys())}\n\n"
            f"ЭКОНОМИЧЕСКИЙ ПРОФИЛЬ:\n{render_profile(profile, state, speaker)}\n\n"
            f"{render_player_levers(speaker, levers_config, state.get('levers', {}))}\n\n"
            f"{render_state(state, levers_config, total_cost)}"
        )

    @staticmethod
    def _build_prompt_phase2(speaker, player_prompt, profile, state, history, rules_prompt, turn_in_phase, max_phase_turns, global_turn, levers_config, total_cost):
        _, deficit = project_funding(state, total_cost)
        banner = f"ЭТАП 2 ИЗ 3: ПЕРЕГОВОРЫ И ТОРГ (Раунд {turn_in_phase} из {max_phase_turns})"
        banner += (f" | ДЕФИЦИТ: {format_money(deficit)}"
                   if deficit > (0 if questionnaire_game(state) else 1000) else " | БЮДЖЕТ СОБРАН")
        incoming = []
        for demand in state.get("demands", []):
            if demand.get("target") != speaker or demand.get("status") != "pending":
                continue
            value = format_money(demand["value"]) if demand.get("demand_type") == "pledge" else str(demand.get("value"))
            incoming.append(f"- @{demand['from']}: {demand.get('title', 'Взнос')} — {value}")
        demands_block = "\nТРЕБОВАНИЯ К ВАШЕЙ СТОРОНЕ:\n" + "\n".join(incoming) + "\n" if incoming else ""
        return (
            f"=== 💬 {banner} ===\n\n"
            f"Сторона: {speaker}\n"
            f"Участники: {', '.join(state['players'].keys())}\n\n"
            f"ЭКОНОМИЧЕСКИЙ ПРОФИЛЬ:\n{render_profile(profile, state, speaker)}\n\n"
            f"{render_player_levers(speaker, levers_config, state.get('levers', {}))}\n\n"
            f"{render_state(state, levers_config, total_cost)}\n"
            f"{demands_block}\n"
            f"ИСТОРИЯ ПЕРЕГОВОРОВ:\n{render_history(history)}"
        )

    @staticmethod
    def _build_prompt_last_call(speaker, player_prompt, profile, state, history, rules_prompt, turn_counter, levers_config, total_cost, deficit, available_money):
        return (
            f"=== 🔔 ФИНАЛЬНЫЙ РАУНД СОГЛАСОВАНИЯ / LAST CALL (Ход {turn_counter}) ===\n\n"
            f"Сторона: {speaker}\n"
            f"Участники: {', '.join(state['players'].keys())}\n\n"
            f"ЭКОНОМИЧЕСКИЙ ПРОФИЛЬ:\n{render_profile(profile, state, speaker)}\n\n"
            f"{render_player_levers(speaker, levers_config, state.get('levers', {}))}\n\n"
            f"{render_calculator(state, total_cost)}\n\n"
            f"Остаточный дефицит: {format_money(deficit)}.\n"
            f"Доступный остаток вашей стороны: {format_money(available_money)}."
        )

    @staticmethod
    def _build_prompt_phase3(speaker, player_prompt, profile, state, turn_in_phase, total_voters, majority_threshold, levers_config, total_cost):
        return (
            f"=== 🗳️ ЭТАП 3 ИЗ 3: ГОЛОСОВАНИЕ (Голос {turn_in_phase} из {total_voters}) ===\n\n"
            f"Сторона: {speaker}\n"
            f"Голосов «за» для принятия: {majority_threshold} из {total_voters}.\n\n"
            f"{render_draft_treaty(state, levers_config, total_cost)}\n\n"
            f"{render_voter_checklist(speaker, profile, state, levers_config, total_cost)}"
        )
    def _init_session(self) -> tuple[list[dict], list[str], dict, dict]:
        player_data = self.players
        if not player_data:
            raise ValueError("Требуется хотя бы один игрок.")

        players = []
        for data in player_data:
            profile = self._input_data(data)
            name = str(profile.get("player_name") or profile.get("name") or "").strip()
            money_val = profile.get("budget_millions")
            if money_val is not None:
                try:
                    profile["money"] = float(money_val) * 1_000_000.0
                except (ValueError, TypeError):
                    pass
            elif "budget" in profile and "money" not in profile:
                profile["money"] = float(profile["budget"])
            prompt = str(profile.get("prompt", "")).strip()
            llm = profile.get("llm")

            if not name:
                raise ValueError("Имя игрока не может быть пустым.")
            if not prompt:
                raise ValueError(f"Промпт пуст для игрока '{name}'.")
            if llm is None and profile.get("control_mode") != "human":
                raise ValueError(f"Языковая модель не инициализирована для игрока '{name}'.")

            if (getattr(self, "use_rag", True)
                    and self._input_data(getattr(self, "rag_config", None))):
                _rag_role(profile, name)

            players.append({
                "name": name,
                "llm": llm,
                "prompt": prompt,
                "profile": profile,
            })

        names_by_id = {}
        for player in players:
            player_id = player["profile"].get("id")
            if not isinstance(player_id, str) or not player_id or player_id in names_by_id:
                raise ValueError("У каждого игрока должен быть уникальный непустой id")
            names_by_id[player_id] = player["name"]
        names = [p["name"] for p in players]
        if len(names) != len(set(names)):
            raise ValueError("Имена игроков должны быть уникальными.")

        # Получение настроек сценария
        settings_data = self._input_data(getattr(self, "settings", None))
        settings_data = copy.deepcopy(settings_data) if isinstance(settings_data, dict) and settings_data else _get_default_settings()

        if "components" in settings_data and not settings_data.get("total_cost"):
            calc_cost = sum(c.get("cost", 0) for c in settings_data["components"])
            settings_data["total_cost"] = float(calc_cost) if calc_cost > 0 else DEFAULT_PROJECT_COST
        elif "total_cost" not in settings_data:
            settings_data["total_cost"] = DEFAULT_PROJECT_COST

        if "levers" not in settings_data or not settings_data["levers"]:
            settings_data["levers"] = _get_default_settings()["levers"]

        total_cost = float(settings_data["total_cost"])
        levers_config = settings_data["levers"]

        state = {
            "player_ids": names_by_id,
            "next_demand_id": 1,
            "total_cost": total_cost,
            "players": {
                p["name"]: {
                    "contribution": None,
                    "share": None,
                    "spent_on_levers": 0.0,
                    "max_budget": float(p["profile"].get("money", 0.0)),
                }
                for p in players
            },
            "levers": {
                lev["id"]: lev.get("default")
                for lev in levers_config
            },
            "demands": [],
        }
        for role in getattr(self, "initial_roles", []):
            name = names_by_id[role["role_id"]]
            if "contribution_cap_rub" in role:
                state["players"][name]["contribution_cap"] = role["contribution_cap_rub"]
            answer = PlayerTurn(speech="Начальные настройки", vote=None,
                                own_contribution_millions=role["pledged_rub"] / 1_000_000,
                                own_levers=role["conditions"], demands=[], responses=[],
                                withdrawn_demands=[], addressed_to=None)
            state, _ = prepare_player_turn(answer, name, state, levers_config, total_cost)

        return players, names, state, settings_data

    async def _run_phase1(self, players: list[dict], state: dict, history: list[dict], rules: str, turn_counter: int, levers_config: list[dict], total_cost: float) -> int:
        num_players = len(players)
        for p_idx in range(num_players):
            turn_counter += 1
            current = players[p_idx]
            speaker = current["name"]

            prompt = self._build_prompt_phase1(
                speaker=speaker,
                player_prompt=current["prompt"],
                profile=current["profile"],
                state=state,
                history=history,
                rules_prompt=rules,
                turn=turn_counter,
                total_phase1=num_players,
                levers_config=levers_config,
                total_cost=total_cost,
            )

            system_message = (
                "Ты участник общественных слушаний по экологическому кризису в городе N. "
                "ИДЕТ ЭТАП 1: ВСТУПИТЕЛЬНЫЕ ЗАЯВЛЕНИЯ СТОРОН. "
                "Официально озвучь стартовую позицию своей роли, финансовые рамки и ключевые требования. "
                "Заяви свой планируемый взнос и начальные параметры. "
                "Обязательства и требования фиксируются из структурированных полей ответа."
            )

            prompt += "\n\n" + await self._rag_context(speaker, current["profile"], history, 1)

            answer, action = await self._structured_turn(
                current, "Вступление", turn_counter,
                [SystemMessage(content=system_message), HumanMessage(content=prompt)],
                state, levers_config, total_cost,
            )
            command = answer.speech if answer is not None else ""
            history.append({
                "turn": turn_counter,
                "phase": 1,
                "speaker": speaker,
                "target": action.get("target"),
                "command": command,
                "structured_response": answer.model_dump() if answer is not None else None,
                "action": action,
                "state": copy.deepcopy(state),
            })
            self._save_progress()
        return turn_counter

    async def _run_phase2(self, players: list[dict], state: dict, history: list[dict], rules: str, turn_counter: int, max_turns: int, levers_config: list[dict], total_cost: float) -> int:
        num_players = len(players)
        name_to_idx = {p["name"]: idx for idx, p in enumerate(players)}
        names = [p["name"] for p in players]

        pending_speaker_idx = None
        dialogue_pairs = []
        turns_silent = {p["name"]: 0 for p in players}
        last_speaker_name = None

        for b_turn in range(max_turns):
            turn_counter += 1

            # 1. Защита от голодания (starvation prevention):
            # Если кто-то молчит 3 или более раундов, он получает безусловный приоритет на выступление
            max_silent_turns = max(turns_silent.values()) if turns_silent else 0
            starved_player = None
            if max_silent_turns >= 3:
                candidates = [p_name for p_name in names if turns_silent[p_name] == max_silent_turns and p_name != last_speaker_name]
                if candidates:
                    starved_player = candidates[0]

            # 2. Ограничение повтора реплик между одной парой (максимум 2 раза подряд)
            if pending_speaker_idx is not None and len(dialogue_pairs) >= 2:
                last_s, last_t = dialogue_pairs[-1]
                if last_t is not None:
                    target_pair = {last_s, last_t}
                    recent_count = 0
                    for s_name, t_name in reversed(dialogue_pairs):
                        if t_name is not None and {s_name, t_name} == target_pair:
                            recent_count += 1
                        else:
                            break
                    if recent_count >= 2:
                        pending_speaker_idx = None

            # 3. Определение следующего оратора
            if starved_player is not None:
                pending_name = players[pending_speaker_idx]["name"] if pending_speaker_idx is not None else None
                if pending_name is None or turns_silent[starved_player] > turns_silent.get(pending_name, 0):
                    current_idx = name_to_idx[starved_player]
                    pending_speaker_idx = None
                else:
                    current_idx = pending_speaker_idx
                    pending_speaker_idx = None
            elif pending_speaker_idx is not None:
                # Cooldown: один и тот же игрок не может говорить два раунда подряд
                if players[pending_speaker_idx]["name"] == last_speaker_name:
                    eligible = [p_name for p_name in names if p_name != last_speaker_name]
                    silent_longest = max(eligible, key=lambda p_name: (turns_silent[p_name], -name_to_idx[p_name]))
                    current_idx = name_to_idx[silent_longest]
                else:
                    current_idx = pending_speaker_idx
                pending_speaker_idx = None
            else:
                eligible = [p_name for p_name in names if p_name != last_speaker_name]
                if not eligible:
                    eligible = names
                silent_longest = max(eligible, key=lambda p_name: (turns_silent[p_name], -name_to_idx[p_name]))
                current_idx = name_to_idx[silent_longest]

            current = players[current_idx]
            if getattr(self, "session", None) is not None:
                current = players[b_turn]
            speaker = current["name"]
            last_speaker_name = speaker

            for p_name in names:
                turns_silent[p_name] = 0 if p_name == speaker else turns_silent[p_name] + 1

            prompt = self._build_prompt_phase2(
                speaker=speaker,
                player_prompt=current["prompt"],
                profile=current["profile"],
                state=state,
                history=history,
                rules_prompt=rules,
                turn_in_phase=b_turn + 1,
                max_phase_turns=max_turns,
                global_turn=turn_counter,
                levers_config=levers_config,
                total_cost=total_cost,
            )

            _, cur_deficit = project_funding(state, total_cost)
            if cur_deficit > (0 if questionnaire_game(state) else 1000):
                deficit_clause = (
                    f"⚠️ Дефицит бюджета: {format_money(cur_deficit)}. "
                    "Торгуйся, выдвигай встречные требования или предлагай компромиссное финансирование."
                )
            else:
                deficit_clause = f"✅ БЮДЖЕТ 100% СОБРАН ({format_money(total_cost)})! Можно переходить к подтверждению сделки."

            system_message = (
                "Ты участник общественных слушаний по экологическому кризису в городе N. "
                "ИДЕТ ЭТАП 2: ПЕРЕГОВОРЫ И СОГЛАСОВАНИЕ УСЛОВИЙ. "
                f"{deficit_clause} "
                "Веди живой диалог от лица своей роли: заявляй или изменяй свой взнос, переключай доступные условия, "
                "выдвигай встречные требования и ультиматумы к другим участникам. "
                "НЕ повторяй свои вступительные речи слово в слово — отвечай на реплики оппонентов и развивай компромисс! "
                "Обращайся к конкретным сторонам через @Имя или прямо в речи. "
                "Обсуждай параметры текущего проекта: взносы, тарифы, датчики, сроки, мощность, "
                "льготы, мораторий и питьевую воду; не выдумывай внешние структуры и источники средств. "
                "Обязательства и требования фиксируются из структурированных полей ответа."
            )

            prompt += "\n\n" + await self._rag_context(speaker, current["profile"], history, 2)

            answer, action = await self._structured_turn(
                current, "Переговоры", turn_counter,
                [SystemMessage(content=system_message), HumanMessage(content=prompt)],
                state, levers_config, total_cost,
            )
            command = answer.speech if answer is not None else ""
            target_player = action.get("target")
            dialogue_pairs.append((speaker, target_player))
            pending_speaker_idx = name_to_idx.get(target_player)

            history.append({
                "turn": turn_counter,
                "phase": 2,
                "speaker": speaker,
                "target": target_player,
                "command": command,
                "structured_response": answer.model_dump() if answer is not None else None,
                "action": action,
                "state": copy.deepcopy(state),
            })
            self._save_progress()

            # Проверка условий завершения торга и перехода к голосованию (Фаза 3)
            total_c = sum(v["contribution"] for v in state["players"].values() if v.get("contribution") is not None)
            budget_covered = total_c >= (total_cost - 100_000.0)
            has_pending_demands = any(d.get("status") == "pending" for d in state.get("demands", []))

            # Переговоры не завершаются раньше, чем каждый участник высказался хотя бы дважды
            min_turns_to_finish = num_players * 2

            if (b_turn + 1) >= min_turns_to_finish:
                recent_history = history[-num_players:]

                # 2. Бюджет полностью собран И нет неразрешенных встречных требований
                if budget_covered and not has_pending_demands:
                    break

                # 3. Полный застой в переговорах: за последние раунды никто не менял параметров
                has_any_changes = any(h.get("action", {}).get("applied") for h in recent_history)
                if not has_any_changes and (b_turn + 1) >= (num_players * 3):
                    break

        # Проверяем, нужен ли Last Call (Финальный раунд закрытия дефицита)
        total_c = sum(v["contribution"] for v in state["players"].values() if v.get("contribution") is not None)
        if getattr(self, "session", None) is None and total_c < (total_cost - 100_000.0):
            turn_counter = await self._run_last_call(
                players=players,
                state=state,
                history=history,
                rules=rules,
                turn_counter=turn_counter,
                levers_config=levers_config,
                total_cost=total_cost,
            )

        return turn_counter

    async def _run_last_call(self, players: list[dict], state: dict, history: list[dict], rules: str, turn_counter: int, levers_config: list[dict], total_cost: float, *, amendments: bool = False) -> int:
        for current in players:
            _, cur_deficit = project_funding(state, total_cost)
            if not amendments and cur_deficit <= 1000:
                break

            speaker = current["name"]
            base_budget = current["profile"].get("money", 0)
            p_state = state["players"].get(speaker, {})
            current_contrib = p_state.get("contribution") or 0.0
            spent_levers = p_state.get("spent_on_levers", 0.0)
            available_money = max(0.0, base_budget - spent_levers - current_contrib)

            if not amendments and base_budget <= 0 and not any(l["owner"] == speaker for l in levers_config):
                continue

            turn_counter += 1
            prompt = self._build_prompt_last_call(
                speaker=speaker,
                player_prompt=current["prompt"],
                profile=current["profile"],
                state=state,
                history=history,
                rules_prompt=rules,
                turn_counter=turn_counter,
                levers_config=levers_config,
                total_cost=total_cost,
                deficit=cur_deficit,
                available_money=available_money,
            )

            system_message = (
                "ВНИМАНИЕ! ИДЕТ ФИНАЛЬНЫЙ РАУНД (LAST CALL) ПЕРЕД СОСТАВЛЕНИЕМ СОГЛАШЕНИЯ И ГОЛОСОВАНИЕМ. "
                f"Текущий реальный дефицит бюджета проекта: {format_money(cur_deficit)}. "
                "Это твой последний шанс подтвердить или увеличить свой взнос, скорректировать параметры или согласовать компромисс. "
                "Если ты не можешь увеличить взнос, подтверди свою окончательную позицию."
            )

            if amendments:
                system_message = (
                    "РАУНД 3: ПОПРАВКИ. Предложи поправку к текущим договорённостям или подтверди позицию. "
                    "Учитывай все опубликованные реплики. Меняй только обязательства своей роли."
                )
                prompt = (f"Сторона: {speaker}\n\n{render_draft_treaty(state, levers_config, total_cost)}"
                          f"\n\n{render_history(history)}")

            prompt += "\n\n" + await self._rag_context(speaker, current["profile"], history, 2, retrieve=False)

            answer, action = await self._structured_turn(
                current, "Последний раунд", turn_counter,
                [SystemMessage(content=system_message), HumanMessage(content=prompt)],
                state, levers_config, total_cost,
            )
            command = answer.speech if answer is not None else ""
            history.append({
                "turn": turn_counter,
                "phase": 2,
                "is_last_call": True,
                "speaker": speaker,
                "target": action.get("target"),
                "command": command,
                "structured_response": answer.model_dump() if answer is not None else None,
                "action": action,
                "state": copy.deepcopy(state),
            })
            self._save_progress()

        return turn_counter

    async def _run_phase3(self, players: list[dict], state: dict, history: list[dict], turn_counter: int, levers_config: list[dict], total_cost: float) -> dict:
        num_players = len(players)
        total_money, deficit = project_funding(state, total_cost)
        session = getattr(self, "session", None)
        majority_threshold = num_players if session is not None else (num_players // 2) + 1
        questionnaire_vote = session is not None and getattr(session, "uses_questionnaires", False)
        budget_closed = deficit <= (0 if questionnaire_vote else 100_000.0)

        voting_records = []

        for p_idx in range(num_players):
            turn_counter += 1
            current = players[p_idx]
            speaker = current["name"]

            prompt = self._build_prompt_phase3(
                speaker=speaker,
                player_prompt=current["prompt"],
                profile=current["profile"],
                state=state,
                turn_in_phase=p_idx + 1,
                total_voters=num_players,
                majority_threshold=majority_threshold,
                levers_config=levers_config,
                total_cost=total_cost,
            )

            deficit_info = f"Текущий статус бюджета проекта: {'✅ ПОЛНОСТЬЮ ЗАКРЫТ' if budget_closed else '⚠️ ДЕФИЦИТ ' + format_money(deficit)}. "
            voting_rule = ("Голосуй ЗА только при полной смете и выполнении ключевых условий из своей анкеты. "
                           "В остальных случаях голосуй ПРОТИВ. "
                           if questionnaire_vote else
                           "Прими взвешенное решение: если компромисс приемлем, допустимо голосовать ЗА или ВОЗДЕРЖАЛСЯ. ")
            system_message = (
                "ИДЕТ ЭТАП 3: ФИНАЛЬНОЕ ПОИМЕННОЕ ГОЛОСОВАНИЕ ПО ПРОЕКТУ СОГЛАШЕНИЯ. "
                "Оцени зафиксированный Проект Соглашения строго с точки зрения интересов и красных линий своей роли. "
                f"{deficit_info}"
                f"{voting_rule}"
                "Не вспоминай эмоциональные споры из диалога — голосуй исключительно по тексту Соглашения и своему чек-листу! "
                "Верни структурированный голос в vote, обоснование — в speech. "
                + (f"Соглашение принимается единогласно ({num_players} из {num_players}). " if session is not None else
                   f"Соглашение принимается большинством голосов (не менее {majority_threshold} из {num_players}). ")
            )
            if not questionnaire_vote:
                system_message += "Дефицит бюджета (при наличии) фиксируется в протоколе для покрытия из резервных фондов."

            if session is not None:
                prompt += "\n\nПрогноз по протоколу:\n" + session.forecast_context()
            if not questionnaire_vote:
                prompt += "\n\n" + await self._rag_context(speaker, current["profile"], history, 3, retrieve=False)

            fixed_vote = None
            if questionnaire_vote:
                objections = session.vote_objections(current["profile"]["id"], state)
                if not budget_closed:
                    objections.insert(0, f"до полной сметы не хватает {exact_money(deficit)}")
                if objections:
                    reasons = ". ".join((reason[:1].upper() + reason[1:]).rstrip(".") for reason in objections)
                    fixed_vote = ("against", f"Голосую против. {reasons}.")
                else:
                    fixed_vote = ("for", "Поддерживаю протокол. Смета собрана, обязательные условия нашей анкеты соблюдены.")
            answer, action = await self._structured_turn(
                current, "Голосование", turn_counter,
                [SystemMessage(content=system_message), HumanMessage(content=prompt)],
                state, levers_config, total_cost, voting=True, fixed_vote=fixed_vote,
            )
            command = answer.speech if answer is not None else ""
            vote_decision = action["vote"]
            if session is not None and vote_decision is None:
                raise ValueError("Не получен действительный голос роли")
            vote_comment = action["comment"]

            voting_records.append({
                "player": speaker,
                "vote": vote_decision,
                "comment": vote_comment,
                "status": action["status"],
            })

            history.append({
                "turn": turn_counter,
                "phase": 3,
                "speaker": speaker,
                "target": action.get("target"),
                "command": command,
                "structured_response": answer.model_dump() if answer is not None else None,
                "action": action,
                "state": copy.deepcopy(state),
            })
            self._save_progress()

        votes_for = sum(1 for v in voting_records if v["vote"] == "ЗА")
        votes_against = sum(1 for v in voting_records if v["vote"] == "ПРОТИВ")
        votes_abstain = sum(1 for v in voting_records if v["vote"] == "ВОЗДЕРЖАЛСЯ")
        protocol_passed = votes_for >= majority_threshold and (budget_closed or not questionnaire_vote)

        voting_summary = {
            "records": voting_records,
            "votes_for": votes_for,
            "votes_against": votes_against,
            "votes_abstain": votes_abstain,
            "votes_invalid": sum(v["status"] == "invalid_response" for v in voting_records),
            "majority_threshold": majority_threshold,
            "quorum": num_players,
            "deficit": deficit,
            "budget_closed": budget_closed,
            "passed": protocol_passed,
        }

        serializable_profiles = []
        for p in players:
            prof = copy.copy(p["profile"])
            prof.pop("llm", None)
            serializable_profiles.append(prof)

        dialogue_text = render_dialogue(
            history=history,
            state=state,
            voting_summary=voting_summary,
            total_cost=total_cost,
            levers_config=levers_config,
        )

        return {
            "report": dialogue_text,
            "files": {},
            "history": history,
            "rag_retrievals": getattr(self, "_rag_audit", []),
            "players": serializable_profiles,
            "state": copy.deepcopy(state),
            "voting_summary": voting_summary,
            "consensus_reached": protocol_passed,
            "total_money": total_money,
            "total_cost": total_cost,
            "deficit": deficit,
        }

    async def run_game(self, run_store: RunStore | None = None) -> dict:
        self._rag_audit = []
        self._debug_calls = []
        self._debug_initial_state = None
        self._run_store = None
        history = []
        state = None
        try:
            request_timeout = float(getattr(self, "request_timeout_seconds", 60))
            game_timeout = float(getattr(self, "game_timeout_seconds", 900))
            attempts = int(getattr(self, "request_attempts", 2))
            if not 0 < request_timeout <= 3600 or not 0 < game_timeout <= 86400 or not 1 <= attempts <= 3:
                raise ValueError("Лимит запроса: 1–3600 секунд; игры: 1–86400 секунд; попыток: 1–3")
            players, names, state, settings_data = self._init_session()
            self._debug_initial_state = copy.deepcopy(state)
            rules = str(getattr(self, "rules_prompt", "") or "").strip()
            total_cost = float(settings_data.get("total_cost", DEFAULT_PROJECT_COST))
            levers_config = settings_data.get("levers") or _get_default_settings()["levers"]
            max_turns = max(5, int(settings_data.get("max_rounds") or getattr(self, "turns", 15) or 15))
            self._live_players, self._live_history = players, history
            self._live_state, self._live_cost, self._live_levers = state, total_cost, levers_config
            session = getattr(self, "session", None)
            if session is None or run_store is not None:
                self._run_store = run_store if run_store is not None else RunStore()
            self._save_progress()
            if session is not None:
                await session.begin_phase("positions")
            async with asyncio.timeout(game_timeout if session is None else None):
                turn_counter = await self._run_phase1(players, state, history, rules, 0, levers_config, total_cost)
                if session is not None:
                    await session.begin_phase("negotiation")
                    max_turns = len(players)
                turn_counter = await self._run_phase2(players, state, history, rules, turn_counter, max_turns, levers_config, total_cost)
                if session is not None:
                    await session.begin_phase("amendments")
                    turn_counter = await self._run_last_call(players, state, history, rules, turn_counter,
                                                          levers_config, total_cost, amendments=True)
                    await session.prepare_protocol(state, [p["profile"] for p in players], total_cost, levers_config)
                    await session.begin_phase("voting")
                result = await self._run_phase3(players, state, history, turn_counter, levers_config, total_cost)
            result["status"] = "completed"
            result["error"] = None
            result["debug"] = self._debug_data(history, state)
            if self._run_store is not None:
                self._run_store.save(result)
            self.status = "Игра завершена"
            return result
        except asyncio.CancelledError:
            # Сохраняем последние ходы и даём вызывающему коду завершить отмену.
            try:
                self._save_progress("cancelled", "Выполнение отменено")
            except OSError:
                pass  # Уже сохранённые ходы остаются на диске; отмена имеет приоритет.
            raise
        except Exception as exc:
            detail = str(exc)
            if isinstance(exc, TimeoutError) and not detail:
                detail = "Истёк общий лимит времени игры"
            error = f"{type(exc).__name__}: {detail}"
            self.status = "Игра прервана: " + type(exc).__name__
            if self._run_store is not None:
                try:
                    return self._save_progress("failed", error)
                except OSError as save_error:
                    error += f"; не удалось обновить файлы: {type(save_error).__name__}"
            text = "# Игра прервана\n\n" + error
            return {"status": "failed", "error": error, "report": text, "files": {},
                    "history": history, "state": state, "consensus_reached": None,
                    "debug": self._debug_data(history, state)}
