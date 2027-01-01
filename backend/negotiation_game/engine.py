"""Оркестрация переговоров, независимая от среды запуска."""

import asyncio
import copy
import json
import logging
import random
from contextlib import nullcontext
from typing import Any, Literal

from consequences_model.config import execution_config, merge_model_config
from .defaults import DEFAULT_PROJECT_COST

logger = logging.getLogger(__name__)
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from .ovos import render_procedural_ovos
from .report import (
    format_money,
    render_dialogue,
    render_draft_treaty,
    render_history,
    render_other_levers,
    render_player_levers,
    render_profile,
    render_state,
    render_voter_checklist,
)
from .rules import is_owner, prepare_player_turn, project_funding, sync_player_budgets
from .schemas import (
    PlayerTurn,
    normalize_player_turn,
    player_turn_examples,
    player_turn_tool_schema,
    public_speech,
    repeats_history_mosaic,
    repeats_position,
    strip_custom_instruction,
)

DEFAULT_VOTING_TEMPERATURE = 0.1
BargainingOrder = Literal["round_robin", "dynamic"]
BARGAINING_ORDERS: tuple[BargainingOrder, ...] = ("round_robin", "dynamic")
CONTENT_FILTER_REASONS = {"blacklist", "content_filter"}


class _RepetitionError(ValueError):
    """Реплика повторяет чужую или собственную прошлую позицию."""


def validate_bargaining_config(
    max_rounds: Any, bargaining_order: Any
) -> tuple[int, BargainingOrder]:
    if (
        isinstance(max_rounds, bool)
        or not isinstance(max_rounds, int)
        or max_rounds < 1
    ):
        raise ValueError("max_rounds должно быть целым числом не меньше 1.")
    if bargaining_order not in BARGAINING_ORDERS:
        raise ValueError(f"Неизвестный режим очередности торга: {bargaining_order!r}")
    return max_rounds, bargaining_order


def _plural_ru(count: int, one: str, few: str, many: str) -> str:
    n = abs(count) % 100
    if 11 <= n <= 14:
        return many
    tail = n % 10
    if tail == 1:
        return one
    if 2 <= tail <= 4:
        return few
    return many


def _content_filter_reason(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    raw = result.get("raw")
    meta = (
        raw.get("response_metadata", {})
        if isinstance(raw, dict)
        else getattr(raw, "response_metadata", None)
    )
    if isinstance(meta, dict):
        reason = meta.get("finish_reason")
        if isinstance(reason, str) and reason.lower() in CONTENT_FILTER_REASONS:
            return reason.lower()
    return None


def _is_content_filter_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.lower() in CONTENT_FILTER_REASONS:
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        err_code = err.get("code")
        if isinstance(err_code, str) and err_code.lower() in CONTENT_FILTER_REASONS:
            return True
    text = str(exc).lower()
    return any(reason in text for reason in CONTENT_FILTER_REASONS)


CLARIFICATION_BY_ROLE = {
    "city_administration": "Холдинг и область, какие взносы вы готовы подтвердить в протоколе?",
    "industrial_holding": "Регион, какие условия нужны для согласования налоговых льгот?",
    "regional_government": "Холдинг, что нужно согласовать, чтобы вы подтвердили свой взнос и срок реконструкции?",
    "city_residents": "Администрация, как вы предлагаете обеспечить жителей питьевой водой до запуска очистных?",
    "environmental_ngo": "Холдинг, какой режим работы вы готовы зафиксировать до запуска новых очистных?",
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
        tool_calls = (
            raw.get("tool_calls", [])
            if isinstance(raw, dict)
            else getattr(raw, "tool_calls", [])
        )
        invalid = (
            raw.get("invalid_tool_calls", [])
            if isinstance(raw, dict)
            else getattr(raw, "invalid_tool_calls", [])
        )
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
        raise ValueError(
            "Модель не вернула аргументы функции PlayerTurn: "
            + str(result.get("parsing_error") or "tool call отсутствует")
        )

    async def _structured_turn(
        self,
        current: dict,
        phase: str,
        turn: int,
        messages: list | Any,
        state: dict,
        levers_config: list[dict],
        total_cost: float,
        voting: bool = False,
        *,
        forced_against: str | None = None,
        history: list[dict] | None = None,
    ) -> tuple[PlayerTurn | None, dict]:
        """Проверяет структурированный ход и при необходимости запрашивает уточнение."""
        # method=function_calling не требует нативной строгой JSON Schema у провайдера.
        # Если модель не поддерживает tools, завершаем запуск с явной ошибкой.
        session = getattr(self, "session", None)
        if session is not None:
            await session.begin_turn(current["profile"]["id"], turn)
        if forced_against is not None:
            answer = PlayerTurn(
                speech=forced_against,
                vote="against",
                own_contribution_millions=None,
                own_levers={},
                demands=[],
                responses=[],
                withdrawn_demands=[],
                addressed_to=None,
            )
            _, action = prepare_player_turn(
                answer, current["name"], state, levers_config, total_cost, voting
            )
            return answer, action
        llm = current["llm"]
        timeout = float(getattr(self, "request_timeout_seconds", 60))
        # ChatOpenAI уже содержит созданные SDK-клиенты. Одного model_copy с
        # max_retries=0 недостаточно: копируем настройки самих клиентов тоже.
        if isinstance(llm, BaseModel):
            update: dict[str, Any] = {}
            if getattr(llm, "root_async_client", None) is not None:
                root = llm.root_client.with_options(timeout=timeout, max_retries=0)
                async_root = llm.root_async_client.with_options(
                    timeout=timeout, max_retries=0
                )
                update.update(
                    {
                        "request_timeout": timeout,
                        "max_retries": 0,
                        "root_client": root,
                        "client": root.chat.completions,
                        "root_async_client": async_root,
                        "async_client": async_root.chat.completions,
                    }
                )
            if voting and hasattr(llm, "temperature"):
                update["temperature"] = float(
                    getattr(self, "voting_temperature", DEFAULT_VOTING_TEMPERATURE)
                )
            if update:
                llm = llm.model_copy(update=update)
        # Имена владельцев в настройках могут быть полными названиями ролей.
        # Разрешаем их тем же правилом, что использует игровой валидатор.
        contract_levers = [
            {
                **lever,
                "owner": next(
                    (
                        name
                        for name in state["player_ids"].values()
                        if is_owner(lever.get("owner", ""), name)
                    ),
                    lever.get("owner"),
                ),
            }
            for lever in levers_config
        ]
        structured = llm.with_structured_output(
            player_turn_tool_schema(
                state["player_ids"], voting, contract_levers, current["name"]
            ),
            method="function_calling",
            include_raw=True,
        )
        owned_ids = [
            lever["id"]
            for lever in contract_levers
            if lever["owner"] == current["name"]
        ]
        owner_ids = {name: player_id for player_id, name in state["player_ids"].items()}
        demand_owners = {
            lever["id"]: owner_ids[lever["owner"]]
            for lever in contract_levers
            if lever["owner"] in owner_ids and lever["owner"] != current["name"]
        }
        ownership = (
            "\nown_conditions: только "
            + json.dumps(owned_ids, ensure_ascii=False)
            + ". condition_demands: точный адресат для каждого условия "
            + json.dumps(demand_owners, ensure_ascii=False)
            + ".\n"
        )

        live_speeches = [
            (row["speaker"], row["command"])
            for row in getattr(self, "_live_history", [])
            if row["command"] and row["action"].get("status") != "position_preserved"
        ]
        other_speeches = [
            text for speaker, text in live_speeches if speaker != current["name"]
        ]
        own_speeches = [
            text for speaker, text in live_speeches if speaker == current["name"]
        ]

        async def preserve_position(
            *, allow_llm_fallback: bool
        ) -> tuple[PlayerTurn, dict]:
            if voting:
                speech = "Воздерживаюсь от голосования по текущему проекту протокола."
            else:
                speech = None
                if allow_llm_fallback:
                    speech = await self._llm_fallback_speech(
                        {**current, "llm": llm},
                        phase,
                        turn,
                        state,
                        history or getattr(self, "_live_history", []),
                        other_speeches,
                        own_speeches,
                    )
                if not speech:
                    speech = self._reserve_speech(current, state)
            answer = PlayerTurn(
                speech=speech,
                vote="abstain" if voting else None,
                own_contribution_millions=None,
                own_levers={},
                demands=[],
                responses=[],
                withdrawn_demands=[],
                addressed_to=None,
            )
            _, action = prepare_player_turn(
                answer, current["name"], state, levers_config, total_cost, voting=voting
            )
            action["status"] = "position_preserved"
            return answer, action

        base_prompt, has_custom = strip_custom_instruction(current["prompt"])
        build_messages = (
            messages if callable(messages) else (lambda _role_prompt: list(messages))
        )
        request = build_messages(current["prompt"])
        wrapped = {**current, "llm": structured}
        had_content_filter = False
        stats = getattr(self, "_turn_stats", None)
        if stats is not None:
            stats["total_turns"] += 1
        for attempt in range(2):
            try:
                result = await self._invoke_model(wrapped, phase, turn, request)
            except Exception as exc:
                if not _is_content_filter_error(exc):
                    raise
                filter_reason = "content_filter"
            else:
                filter_reason = _content_filter_reason(result)
            if filter_reason is not None:
                had_content_filter = True
                self._debug_calls[-1]["content_filter"] = filter_reason
                logger.warning(
                    "Ход %s (%s, %s), попытка %s: content_filter=%s",
                    turn, phase, current["name"], attempt + 1, filter_reason,
                )
                if attempt == 0 and has_custom:
                    request = build_messages(base_prompt)
                    if stats is not None:
                        stats["retried"] += 1
                    continue
                if stats is not None:
                    stats["preserved"] += 1
                return await preserve_position(allow_llm_fallback=False)
            arguments = None
            candidate = None
            action = None
            answer = None
            try:
                arguments = self._player_turn_arguments(result)
                self._debug_calls[-1].update(
                    raw_arguments=copy.deepcopy(arguments), normalization=[]
                )
                normalized, changes = normalize_player_turn(
                    arguments,
                    state["player_ids"],
                    self._debug_calls[-1]["normalization"],
                    levers_config,
                )
                if isinstance(normalized.get("speech"), str):
                    normalized["speech"] = public_speech(
                        normalized["speech"], current["name"]
                    )
                self._debug_calls[-1].update(
                    normalized_arguments=copy.deepcopy(normalized),
                    normalization=changes,
                )
                answer = PlayerTurn.model_validate(normalized)
                candidate, action = prepare_player_turn(
                    answer, current["name"], state, levers_config, total_cost, voting
                )
                auto_fixes = [
                    item for item in action.get("applied", []) if item.get("kind") == "AUTO_FIX"
                ]
                if auto_fixes:
                    if stats is not None:
                        stats["autofixed"] += len(auto_fixes)
                    logger.info(
                        "Ход %s (%s, %s), попытка %s: автоправки=%s",
                        turn, phase, current["name"], attempt + 1,
                        json.dumps(auto_fixes, ensure_ascii=False),
                    )
                if not voting:
                    reason = self._repetition_reason(
                        answer.speech, other_speeches, own_speeches
                    )
                    if reason is not None:
                        if attempt == 0:
                            if stats is not None:
                                stats["repetition_retries"] += 1
                            raise _RepetitionError(reason)
                        if stats is not None:
                            stats["repetition_accepted"] += 1
                        logger.info(
                            "Ход %s (%s, %s), попытка %s: повтор речи принят, чтобы сохранить валидные параметры (%s)",
                            turn, phase, current["name"], attempt + 1, reason,
                        )
            except (ValidationError, ValueError, OutputParserException) as exc:
                self._debug_calls[-1]["validation_error"] = str(exc)
                errors = (
                    exc.errors(
                        include_url=False, include_context=False, include_input=False
                    )
                    if isinstance(exc, ValidationError)
                    else [{"loc": [], "msg": str(exc)}]
                )
                self._debug_calls[-1]["validation_errors"] = errors
                logger.warning(
                    "Ход %s (%s, %s), попытка %s: ошибка (%s): %s",
                    turn, phase, current["name"], attempt + 1,
                    type(exc).__name__, str(exc),
                )
                if attempt == 0:
                    if stats is not None:
                        stats["retried"] += 1
                    is_rep_only = isinstance(exc, _RepetitionError) and candidate is not None
                    repair = arguments
                    if not voting and isinstance(arguments, dict) and not is_rep_only:
                        repair = {
                            key: value
                            for key, value in arguments.items()
                            if key != "speech"
                        }
                    if is_rep_only:
                        repair_note = (
                            "\nТвои параметры протокола (взнос, условия, требования, ответы) проверены и полностью валидны! "
                            "Сохрани их в новом вызове без изменений и перепиши ТОЛЬКО поле speech другими словами: "
                            "отреагируй на последнюю реплику собеседников, уточни компромисс или задай прямой вопрос.\n"
                        )
                    elif voting:
                        repair_note = (
                            "\nНа голосовании меняются только speech и vote (for, against или abstain); "
                            "own_contribution={action:unchanged, amount_millions:0}, addressed_to=everyone, "
                            "все списки пустые.\n"
                        )
                    else:
                        repair_note = (
                            "\nДопустимые player_id: "
                            + json.dumps(list(state["player_ids"]), ensure_ascii=False)
                            + "\nДля обращения ко всем используй addressed_to=everyone. Не угадывай ID. "
                            "Не меняй смысл своей позиции ради валидации и не обнуляй свой взнос или свои условия — "
                            "исправь только указанные ошибки по полям. "
                            "Денежные требования запиши в pledge_demands, требования условий — в condition_demands. "
                            "value_json — значение строкой: true, false, 36, 70%, basic, ndt, holding. "
                            "Только точные значения из ограничений условия. "
                            "Собственные условия запиши в own_conditions, требования — точному владельцу из карты ниже. "
                            "counter_to для нового требования — пустая строка. "
                            + ownership
                            + "Вне голосования vote=none.\n"
                        )
                        if "превышает допустимый потолок" in str(exc):
                            repair_note += (
                                "В этом же ходе укажи own_contribution.action=set и amount_millions не выше "
                                "доступного потолка из ошибки выше (или отключи часть своих платных условий).\n"
                            )
                        elif "недостаточно бюджета" in str(exc):
                            repair_note += (
                                "У роли недостаточно бюджета для этого условия: отключи часть платных условий или не включай новое.\n"
                            )
                        elif "accept по требованию" in str(exc) or "два разных взноса" in str(exc):
                            repair_note += (
                                "Устрани противоречие между responses (accept) и указанным значением в own_contribution / own_conditions.\n"
                            )
                    header = (
                        "Параметры приняты, но speech повторяет прошлую реплику. Перепиши speech и верни один вызов PlayerTurn.\n"
                        if is_rep_only
                        else "Ответ не применён. Исправь весь PlayerTurn и верни один вызов функции.\n"
                    )
                    request.append(
                        HumanMessage(
                            content=(
                                header
                                + "Исходные аргументы JSON: "
                                + json.dumps(repair, ensure_ascii=False)
                                + "\nОшибки по полям: "
                                + json.dumps(errors, ensure_ascii=False)
                                + repair_note
                                + player_turn_examples(
                                    state["player_ids"],
                                    contract_levers,
                                    voting,
                                    current["name"],
                                )
                            )
                        )
                    )
                    continue
                if not voting or had_content_filter:
                    if stats is not None:
                        stats["preserved"] += 1
                    logger.warning(
                        "Ход %s (%s, %s): переход в position_preserved (allow_llm_fallback=%s)",
                        turn, phase, current["name"], not had_content_filter,
                    )
                    return await preserve_position(
                        allow_llm_fallback=not had_content_filter
                    )
                return None, {
                    "type": "VOTE",
                    "vote": None,
                    "status": "invalid_response",
                    "applied": [],
                    "message": "Ход пропущен: корректный ответ не получен.",
                    "comment": "Корректный голос не получен.",
                    "target": None,
                }
            if attempt == 0 and stats is not None:
                stats["first_try"] += 1
            state.clear()
            state.update(candidate)
            return answer, action

    @staticmethod
    def _repetition_reason(
        speech: str, other_speeches: list[str], own_speeches: list[str]
    ) -> str | None:
        if any(repeats_position(speech, text) for text in other_speeches):
            return "speech повторяет чужую позицию или фразу. Напиши собственную реакцию от своей роли."
        if any(
            repeats_position(speech, text, same_speaker=True) for text in own_speeches
        ):
            return "speech пересказывает или повторяет твою прошлую реплику. Сформулируй новый аргумент, поправку или вопрос."
        if repeats_history_mosaic(speech, [*other_speeches, *own_speeches]):
            return "speech собрана из уже прозвучавших фрагментов. Ответь живой новой формулировкой по текущему раскладу."
        return None

    async def _llm_fallback_speech(
        self,
        current: dict,
        phase: str,
        turn: int,
        state: dict,
        history: list[dict],
        other_speeches: list[str],
        own_speeches: list[str],
    ) -> str | None:
        """Генерирует живую реплику без tool-вызова, если обе попытки PlayerTurn не прошли валидацию."""
        speaker = current["name"]
        recent = render_history(history[-4:]) if history else "(начало переговоров)"
        incoming = [
            f"- {d['from']}: {d.get('title', 'Взнос')} ({format_money(d['value']) if d.get('demand_type') == 'pledge' else d.get('value')})"
            for d in state.get("demands", [])
            if d.get("target") == speaker
            and d.get("status") == "pending"
            and not d.get("withdrawn")
        ]
        demands_hint = (
            ("\nОткрытые требования к твоей стороне:\n" + "\n".join(incoming))
            if incoming
            else ""
        )
        stats = getattr(self, "_turn_stats", None)
        if stats is not None:
            stats["fallbacks"] += 1
        state_summary = render_state(
            state,
            getattr(self, "_live_levers", []),
            float(getattr(self, "_live_cost", DEFAULT_PROJECT_COST)),
        )
        prompt = [
            SystemMessage(
                content=(
                    f"Ты представляешь сторону «{speaker}» на переговорах города N.\n"
                    f"Ответь живой короткой репликой по-русски (2–3 предложения) от первого лица по сути последних слов участников. "
                    "Твой этот ход НЕ меняет протокол: НЕ называй новые суммы своего взноса, НЕ обещай включить или изменить условия, "
                    "которых сейчас нет в протоколе ниже. Опирайся только на фактические цифры и статусы из протокола, "
                    "не повторяй свои прежние формулировки и не выводи технические ID."
                )
            ),
            HumanMessage(
                content=f"Твоя стратегия:\n{current['prompt']}\n\nТекущее состояние протокола (фактическое):\n{state_summary}\n\nПоследние реплики:\n{recent}{demands_hint}"
            ),
        ]
        try:
            async with asyncio.timeout(
                min(12.0, float(getattr(self, "request_timeout_seconds", 60)))
            ):
                response = await self._invoke_model(
                    current, f"{phase} (реплика)", turn, prompt
                )
        except Exception as exc:
            if _is_content_filter_error(exc):
                return None
            return None
        if _content_filter_reason(response) is not None:
            return None
        content = getattr(response, "content", None)
        if not isinstance(content, str) or not content.strip():
            return None
        speech = public_speech(content, speaker)
        if not speech:
            return None
        used = {
            row["command"]
            for row in getattr(self, "_live_history", [])
            if row["command"]
        }
        if (
            speech in used
            or self._repetition_reason(speech, other_speeches, own_speeches) is not None
        ):
            return None
        return speech

    def _reserve_speech(self, current: dict, state: dict | None = None) -> str:
        used = {row["command"] for row in self._live_history}
        if state:
            speaker = current["name"]
            for demand in state.get("demands", []):
                if (
                    demand.get("target") == speaker
                    and demand.get("status") == "pending"
                ):
                    subj = (
                        format_money(demand["value"])
                        if demand.get("demand_type") == "pledge"
                        else str(demand.get("title") or demand.get("lever_id"))
                    )
                    candidate = (
                        f"{demand['from']}, уточните условия по вашему требованию ({subj}), "
                        "чтобы мы могли согласовать итоговый пакет."
                    )
                    if candidate not in used:
                        return candidate
        question = CLARIFICATION_BY_ROLE.get(current["profile"]["id"])
        if question and question not in used:
            return question
        for row in reversed(self._live_history):
            follow_up = f"Какие поправки можем обсудить после реплики №{row['turn']}?"
            if row["command"] and follow_up not in used:
                return follow_up
        return "Что нам осталось согласовать перед голосованием?"

    async def _invoke_model(self, current: dict, phase: str, turn: int, messages: list):
        call = {
            "phase": phase,
            "turn": turn,
            "player": current["name"],
            "messages": [
                {"role": message.type, "content": str(message.content)}
                for message in messages
            ],
        }
        self._debug_calls.append(call)

        async with getattr(self, "model_request_lock", None) or nullcontext():
            return await self._request_model(current, phase, turn, messages, call)

    async def _request_model(
        self, current: dict, phase: str, turn: int, messages: list, call: dict
    ):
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
                content = (
                    raw.model_dump(mode="json")
                    if isinstance(raw, BaseModel)
                    else getattr(raw, "content", raw)
                )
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
                is_transient = not _is_content_filter_error(exc) and (
                    isinstance(exc, (TimeoutError, ConnectionError))
                    or is_rate_limit
                    or status_code in {500, 502, 503, 504}
                    or any(
                        sig in err_str
                        for sig in [
                            "500",
                            "502",
                            "503",
                            "504",
                            "timeout",
                            "timed out",
                            "connection",
                            "remote disconnected",
                            "server disconnected",
                            "overloaded",
                        ]
                    )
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
                        wait_time = min(2.0**attempt + random.uniform(0, 0.5), 10.0)

                    call.setdefault("retries", []).append(
                        {
                            "attempt": attempt,
                            "error": f"{err_name}: {exc}",
                            "wait_time": round(wait_time, 2),
                        }
                    )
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

    def _save_progress(self):
        session = getattr(self, "session", None)
        if session is not None:
            session.record_history(self._live_history)

    def _debug_data(self, history: list, state: dict | None) -> dict:
        return {
            "calls": self._debug_calls,
            "stats": dict(getattr(self, "_turn_stats", {})),
            "initial_state": self._debug_initial_state,
            "updates": [
                {
                    "turn": item["turn"],
                    "phase": item["phase"],
                    "player": item["speaker"],
                    "applied": item["action"].get("applied", []),
                    "state": item["state"],
                }
                for item in history
            ],
            "last_state": copy.deepcopy(state),
        }

    # ЕДИНАЯ СБОРКА ПРОМПТА ХОДА

    def _build_turn_messages(
        self,
        *,
        phase_key: Literal["positions", "negotiation", "amendments", "voting"],
        current: dict,
        state: dict,
        history: list[dict],
        levers_config: list[dict],
        total_cost: float,
        turn_in_phase: int,
        phase_total: int,
        majority_threshold: int | None = None,
        forecast_context: str = "",
        role_prompt: str | None = None,
        turns_spoken_by_me: int | None = None,
        max_bargaining_turns: int | None = None,
        bargaining_order: str | None = None,
    ) -> list:
        """Единая точка сборки [SystemMessage, HumanMessage] для любого этапа игры."""
        speaker = current["name"]
        voting = phase_key == "voting"
        rules = str(getattr(self, "rules_prompt", "") or "").strip()

        contract_levers = [
            {
                **lever,
                "owner": next(
                    (
                        name
                        for name in state["player_ids"].values()
                        if is_owner(lever.get("owner", ""), name)
                    ),
                    lever.get("owner"),
                ),
            }
            for lever in levers_config
        ]
        owned_ids = [
            lever["id"] for lever in contract_levers if lever["owner"] == speaker
        ]
        ownership = (
            "\nown_conditions: только "
            + json.dumps(owned_ids, ensure_ascii=False)
            + ".\n"
        )

        if voting:
            contract = (
                "ФОРМАТ ВЫЗОВА PlayerTurn (голосование):\n"
                "Верни один вызов функции PlayerTurn строго по схеме: speech и vote (for, against или abstain). "
                "Обязательства на голосовании не меняются: own_contribution={action:unchanged, amount_millions:0}, "
                "addressed_to=everyone, все списки пустые.\n"
                + player_turn_examples(
                    state["player_ids"], contract_levers, True, speaker
                )
            )
            speech_rules = (
                "В speech кратко обоснуй голос от первого лица по-русски (2–3 предложения) "
                "по тексту протокола и чек-листу. Не вставляй имя роли в начало, технические ID и true/false."
            )
        else:
            contract = (
                "ФОРМАТ ВЫЗОВА PlayerTurn (переговоры, vote=none):\n"
                "Верни один вызов PlayerTurn по схеме; обязательства и требования задаются полями, а не текстом speech. "
                "Ссылки на участников — точные player_id (для всех — addressed_to=everyone). "
                "Входные суммы показаны в рублях, в аргументах указывай миллионы рублей. "
                "Свой взнос: own_contribution={action:unchanged, amount_millions:0} или action=set (включая 0). "
                "Если в речи называешь или подтверждаешь свою сумму взноса — обязательно задай её через action=set. "
                "Свои условия: own_conditions (lever_id, value_json: строка вроде true/false, 36, 70%, holding). "
                "Требования к другим: pledge_demands (amount_millions) и condition_demands (target — владелец условия из блока ЧУЖИЕ УСЛОВИЯ). "
                'Для нового требования counter_to=""; для встречного — точный id исходного. '
                "Отвечать (responses: accept/reject/counter) может только адресат по id; при accept явно укажи свой взнос или условие. "
                "Отзывать (withdrawn_demands) может только автор."
                + ownership
                + "УЧАСТНИКИ (player_id → имя): "
                + json.dumps(state["player_ids"], ensure_ascii=False)
                + "\n"
                + player_turn_examples(
                    state["player_ids"], contract_levers, False, speaker
                )
            )
            speech_rules = (
                "В speech пиши живую реплику от первого лица по-русски (2–4 предложения), как на заседании: "
                "начни сразу с предложения, возражения, вопроса, возмущения или эмоционального давления. "
                "Реагируй на уже прозвучавшие позиции, не пересказывай вступительную речь и не повторяй дословно прошлые реплики; "
                "чужие взносы и условия не приписывай себе. "
                "Не обещай и не отменяй чужие условия от своего лица: каждое условие меняет только его владелец. "
                "Не выноси в речь имя роли перед текстом, технические ID, true/false и латинские значения вроде shared, holding или city — "
                "пиши живым русским языком своей роли («заморозить тарифы», «обоюдная вина», «вина холдинга») и не повторяй чужие формулировки дословно. "
                "Числа, остаток сметы и лимиты бери только из раздела бюджета (не заявляй, что бюджет закрыт, если в расчёте не хватает средств)."
            )

        collected, deficit = project_funding(state, total_cost)
        is_payer = (state["players"].get(speaker, {}).get("max_budget") or 0) > 0
        has_incoming = any(
            d.get("target") == speaker
            and d.get("status") == "pending"
            and not d.get("withdrawn")
            and not d.get("response")
            for d in state.get("demands", [])
        )
        addressed_to_me = bool(history and history[-1].get("target") == speaker)

        if phase_key == "positions":
            horizon_word = (
                _plural_ru(max_bargaining_turns, "реплика", "реплики", "реплик")
                if max_bargaining_turns is not None
                else ""
            )
            horizon_note = (
                f" Впереди после вступлений — {max_bargaining_turns} {horizon_word} переговоров и финальный круг поправок (по 1 реплике от стороны)."
                if max_bargaining_turns is not None
                else ""
            )
            stage_task = (
                "ИДЕТ ЭТАП 1: ВСТУПИТЕЛЬНЫЕ ЗАЯВЛЕНИЯ СТОРОН. "
                "Озвучь стартовую позицию роли, интересы и ключевые требования; "
                "заяви начальный взнос (если у стороны есть бюджет) и свои условия протокола. "
                f"Если предыдущие участники уже высказались, отреагируй на их позиции.{horizon_note}"
            )
            banner = f"=== ЭТАП 1 ИЗ 3: ВСТУПИТЕЛЬНЫЕ ЗАЯВЛЕНИЯ (выступление {turn_in_phase} из {phase_total}) ==="
        elif phase_key == "negotiation":
            remaining_after = max(0, phase_total - turn_in_phase)
            num_players = len(state["players"])
            rem_word = _plural_ru(remaining_after, "ход", "хода", "ходов")
            rr_note = ""
            if bargaining_order == "round_robin" and num_players > 0:
                my_left = remaining_after // num_players
                rr_note = f" (у твоей стороны останется ещё {my_left} {_plural_ru(my_left, 'ход', 'хода', 'ходов')} в этом этапе)"
            if remaining_after == 0:
                pacing_note = "Это последний ход этапа переговоров; дальше по 1 финальной реплике в поправках и голосование."
            elif remaining_after < num_players:
                pacing_note = (
                    f"Завершение этапа: после этого хода в переговорах останется {remaining_after} {rem_word}{rr_note}, "
                    "затем по 1 финальной реплике в поправках и голосование."
                )
            else:
                pacing_note = (
                    f"После этого хода в переговорах останется {remaining_after} {rem_word}{rr_note} "
                    "и по 1 финальной реплике в поправках перед голосованием."
                )
            budget_note = ""
            if is_payer:
                budget_note = (
                    f" В смете сейчас {format_money(collected)} из {format_money(total_cost)} (не хватает {format_money(deficit)})."
                    if deficit > 0
                    else f" Смета полностью закрыта ({format_money(total_cost)})."
                )
            focus = ""
            if addressed_to_me:
                focus += f" Предыдущая реплика ({history[-1]['speaker']}) адресована именно тебе — ответь на неё по существу."
            if has_incoming:
                focus += " К твоей стороне есть открытые требования — явно ответь на них в responses (accept/reject/counter)."
            stage_task = (
                "ИДЕТ ЭТАП 2: ПЕРЕГОВОРЫ И СОГЛАСОВАНИЕ УСЛОВИЙ ПРОТОКОЛА. "
                f"{pacing_note}{budget_note}{focus} "
                "Веди живой торг с позиции своей роли: отстаивай свои красные линии, добивайся уступок от нужных сторон и реагируй на последние реплики, не пересказывая вступление. "
                "Обращайся к конкретным сторонам по имени в речи и через addressed_to, а требования по условиям адресуй строго их владельцу. "
                "Обсуждай параметры текущего проекта протокола и его бюджеты; "
                "увеличение срока реконструкции и налоговые льготы повышают доступный бюджет холдинга для взноса в смету. "
                "Новые механизмы сверх этого списка не предлагай."
            )
            banner = f"=== ЭТАП 2 ИЗ 3: ПЕРЕГОВОРЫ (ход {turn_in_phase} из {phase_total}, до поправок осталось {remaining_after}) ==="
        elif phase_key == "amendments":
            remaining_speakers = max(0, phase_total - turn_in_phase)
            speakers_note = (
                f"после тебя выступят ещё {remaining_speakers} {_plural_ru(remaining_speakers, 'участник', 'участника', 'участников')}"
                if remaining_speakers > 0
                else "сразу после тебя начнётся голосование"
            )
            budget_note = (
                f" В смете сейчас {format_money(collected)} из {format_money(total_cost)}, не хватает {format_money(deficit)}."
                if (is_payer and deficit > 0)
                else ""
            )
            stage_task = (
                "РАУНД 3: ПОПРАВКИ. Это твоя последняя реплика перед голосованием: после неё менять свой взнос, условия и отвечать на требования уже нельзя "
                f"({speakers_note}).{budget_note} "
                "Предложи итоговую поправку к проекту протокола или коротко обоснуй свою позицию с учётом последних реплик, "
                "не пересказывая вступительную речь. Ответь на оставшиеся к твоей стороне требования; меняй только обязательства своей роли."
            )
            banner = f"=== ЭТАП 3 (ПОПРАВКИ): ФИНАЛЬНАЯ РЕПЛИКА ПЕРЕД ГОЛОСОВАНИЕМ ({turn_in_phase} из {phase_total}) ==="
        else:
            voters = len(state["players"])
            threshold = (
                majority_threshold
                if majority_threshold is not None
                else (voters // 2) + 1
            )
            coverage_ratio = (collected / total_cost) if total_cost > 0 else 1.0
            coverage_pct = round(coverage_ratio * 100)
            consequences_overrides = state.get("consequences_overrides")
            exec_cfg = (
                merge_model_config(consequences_overrides)["execution"]
                if consequences_overrides
                else execution_config()
            )
            min_build_ratio = float(exec_cfg["min_coverage_to_build"])
            min_build_pct = round(min_build_ratio * 100)
            if deficit <= 0:
                deficit_info = "Статус бюджета проекта: ПОЛНОСТЬЮ ЗАКРЫТ (100%)."
                budget_outcome_note = (
                    f"протокол принимается большинством голосов (не менее {threshold} из {voters})."
                )
            elif coverage_ratio < min_build_ratio:
                deficit_info = (
                    f"Статус бюджета проекта: КРИТИЧЕСКИЙ НЕДОБОР — собрано {format_money(collected)} "
                    f"из {format_money(total_cost)} ({coverage_pct}%), ДЕФИЦИТ {format_money(deficit)} "
                    f"(ниже порога {min_build_pct}%!)."
                )
                budget_outcome_note = (
                    f"протокол принимается большинством голосов (не менее {threshold} из {voters}), "
                    f"но при сборе ниже {min_build_pct}% стройка НЕ начнётся даже при принятии — будет гарантированный недострой."
                )
            else:
                deficit_info = (
                    f"Статус бюджета проекта: собрано {format_money(collected)} из {format_money(total_cost)} "
                    f"({coverage_pct}%), ДЕФИЦИТ {format_money(deficit)}."
                )
                budget_outcome_note = (
                    f"протокол принимается большинством голосов (не менее {threshold} из {voters}), "
                    "даже при умеренном остаточном дефиците сметы (он сдвигает сроки, но позволяет начать стройку)."
                )
            stage_task = (
                "ИДЕТ ЭТАП 3: ФИНАЛЬНОЕ ПОИМЕННОЕ ГОЛОСОВАНИЕ ПО ПРОЕКТУ ПРОТОКОЛА. "
                f"{deficit_info} "
                "Оцени зафиксированный проект протокола по своему чек-листу и красным линиям анкеты. "
                "Допустимо голосовать ЗА (for), ПРОТИВ (against) или ВОЗДЕРЖАЛСЯ (abstain). "
                "Если личные обязательные красные линии твоей роли соблюдены, рабочий компромисс лучше срыва всего проекта; "
                f"{budget_outcome_note}"
            )
            banner = f"=== ГОЛОСОВАНИЕ (Голос {turn_in_phase} из {phase_total}) ==="

        active_prompt = current["prompt"] if role_prompt is None else role_prompt
        sys_sections = [
            f"Ты представляешь сторону «{speaker}».\nРОЛЬ И СТРАТЕГИЯ:\n{active_prompt}"
        ]
        if rules:
            sys_sections.append("РЕГЛАМЕНТ ЗАСЕДАНИЯ:\n" + rules)
        sys_sections.extend([stage_task, speech_rules, contract])

        user_sections = [
            banner,
            f"Сторона: {speaker}\nУчастники: {', '.join(state['players'].keys())}",
        ]

        if voting:
            voters = len(state["players"])
            threshold = (
                majority_threshold
                if majority_threshold is not None
                else (voters // 2) + 1
            )
            user_sections.append(f"Голосов «за» для принятия: {threshold} из {voters}.")
            user_sections.append(render_draft_treaty(state, levers_config, total_cost))
            user_sections.append(
                render_voter_checklist(
                    speaker, current["profile"], state, levers_config, total_cost
                )
            )
            user_sections.append(render_procedural_ovos(state, total_cost))
            if forecast_context:
                user_sections.append("Прогноз по протоколу:\n" + forecast_context)
        else:
            user_sections.append(
                f"ЭКОНОМИЧЕСКИЙ ПРОФИЛЬ:\n{render_profile(current['profile'], state, speaker)}"
            )
            user_sections.append(
                render_player_levers(
                    speaker,
                    levers_config,
                    state.get("levers", {}),
                    lever_overrides=state.get("lever_effect_overrides"),
                )
            )
            other_levers_block = render_other_levers(
                speaker,
                levers_config,
                state.get("levers", {}),
                state["player_ids"],
                lever_overrides=state.get("lever_effect_overrides"),
            )
            if other_levers_block:
                user_sections.append(other_levers_block)
            if phase_key == "amendments":
                user_sections.append(
                    render_draft_treaty(state, levers_config, total_cost)
                )
                user_sections.append(render_procedural_ovos(state, total_cost))
            else:
                user_sections.append(render_state(state, levers_config, total_cost))
            incoming = []
            demand_labels = {
                "shared": "обоюдная вина города и холдинга",
                "holding": "вина холдинга",
                "city": "вина города",
                "basic": "базовый ремонт",
                "ndt": "технология НДТ",
            }
            for demand in state.get("demands", []):
                if (
                    demand.get("target") != speaker
                    or demand.get("status") != "pending"
                    or demand.get("withdrawn")
                    or demand.get("response")
                ):
                    continue
                if demand.get("demand_type") == "pledge":
                    val = format_money(demand["value"])
                else:
                    raw_val = demand.get("value")
                    if raw_val is True:
                        val = "включить"
                    elif raw_val is False:
                        val = "отменить"
                    else:
                        val = demand_labels.get(str(raw_val), str(raw_val))
                incoming.append(
                    f"- [{demand['id']}] {demand['from']}: {demand.get('title', 'Взнос')} — {val}"
                )
            if incoming:
                user_sections.append(
                    "ТРЕБОВАНИЯ К ВАШЕЙ СТОРОНЕ (ответь через responses по id):\n"
                    + "\n".join(incoming)
                )
            if history:
                limit = None if phase_key == "positions" else 8
                user_sections.append(
                    f"ИСТОРИЯ ПЕРЕГОВОРОВ:\n{render_history(history, recent_limit=limit)}"
                )

        return [
            SystemMessage(content="\n\n".join(sys_sections)),
            HumanMessage(content="\n\n".join(user_sections)),
        ]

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
            if llm is None:
                raise ValueError(
                    f"Языковая модель не инициализирована для игрока '{name}'."
                )

            players.append(
                {
                    "name": name,
                    "llm": llm,
                    "prompt": prompt,
                    "profile": profile,
                }
            )

        names_by_id = {}
        for player in players:
            player_id = player["profile"].get("id")
            if (
                not isinstance(player_id, str)
                or not player_id
                or player_id in names_by_id
            ):
                raise ValueError("У каждого игрока должен быть уникальный непустой id")
            names_by_id[player_id] = player["name"]
        names = [p["name"] for p in players]
        if len(names) != len(set(names)):
            raise ValueError("Имена игроков должны быть уникальными.")

        # Получение настроек сценария
        settings_data = self._input_data(getattr(self, "settings", None))
        settings_data = copy.deepcopy(settings_data)

        if "components" in settings_data and not settings_data.get("total_cost"):
            calc_cost = sum(c.get("cost", 0) for c in settings_data["components"])
            settings_data["total_cost"] = (
                float(calc_cost) if calc_cost > 0 else DEFAULT_PROJECT_COST
            )
        elif "total_cost" not in settings_data:
            settings_data["total_cost"] = DEFAULT_PROJECT_COST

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
            "levers": {lev["id"]: lev.get("default") for lev in levers_config},
            "demands": [],
        }
        if settings_data.get("scenario_id"):
            state["scenario_id"] = str(settings_data["scenario_id"])
        if settings_data.get("lever_effect_overrides"):
            state["lever_effect_overrides"] = copy.deepcopy(settings_data["lever_effect_overrides"])
        if settings_data.get("consequences_overrides"):
            state["consequences_overrides"] = copy.deepcopy(settings_data["consequences_overrides"])
        sync_player_budgets(state, total_cost)
        for role in getattr(self, "initial_roles", []):
            name = names_by_id[role["role_id"]]
            if "contribution_cap_rub" in role:
                state["players"][name]["contribution_cap"] = role[
                    "contribution_cap_rub"
                ]
            answer = PlayerTurn(
                speech="Начальные настройки",
                vote=None,
                own_contribution_millions=role["pledged_rub"] / 1_000_000,
                own_levers=role["conditions"],
                demands=[],
                responses=[],
                withdrawn_demands=[],
                addressed_to=None,
            )
            state, _ = prepare_player_turn(
                answer, name, state, levers_config, total_cost
            )

        return players, names, state, settings_data

    async def _run_phase1(
        self,
        players: list[dict],
        state: dict,
        history: list[dict],
        rules: str,
        turn_counter: int,
        levers_config: list[dict],
        total_cost: float,
        *,
        max_bargaining_turns: int | None = None,
    ) -> int:
        num_players = len(players)
        for p_idx in range(num_players):
            turn_counter += 1
            current = players[p_idx]
            speaker = current["name"]

            build_messages = lambda rp: self._build_turn_messages(
                phase_key="positions",
                current=current,
                state=state,
                history=history,
                levers_config=levers_config,
                total_cost=total_cost,
                turn_in_phase=turn_counter,
                phase_total=num_players,
                role_prompt=rp,
                max_bargaining_turns=max_bargaining_turns,
            )

            answer, action = await self._structured_turn(
                current,
                "Вступление",
                turn_counter,
                build_messages,
                state,
                levers_config,
                total_cost,
                history=history,
            )
            command = answer.speech if answer is not None else ""
            history.append(
                {
                    "turn": turn_counter,
                    "phase": 1,
                    "speaker": speaker,
                    "target": action.get("target"),
                    "command": command,
                    "structured_response": answer.model_dump()
                    if answer is not None
                    else None,
                    "action": action,
                    "state": copy.deepcopy(state),
                }
            )
            self._save_progress()
        return turn_counter

    @staticmethod
    def _next_dynamic_speaker(
        players: list[dict],
        name_to_idx: dict[str, int],
        turns_silent: dict[str, int],
        dialogue_pairs: list[tuple[str, str | None]],
        pending_speaker_idx: int | None,
        last_speaker_name: str | None,
        pending_demand_targets: set[str] | None = None,
        turns_spoken: dict[str, int] | None = None,
    ) -> int:
        names = [p["name"] for p in players]
        first_round = bool(turns_spoken) and any(
            turns_spoken.get(name, 0) == 0 for name in names
        )
        if first_round and pending_speaker_idx is not None:
            if turns_spoken.get(players[pending_speaker_idx]["name"], 0) > 0:
                pending_speaker_idx = None

        # 1. Защита от голодания: участник, пропустивший полный круг (>= max(3, N) ходов), получает приоритет
        starvation_limit = max(3, len(players))
        max_silent_turns = max(turns_silent.values(), default=0)
        starved_player = None
        if max_silent_turns >= starvation_limit:
            candidates = [
                p_name
                for p_name in names
                if turns_silent[p_name] == max_silent_turns
                and p_name != last_speaker_name
            ]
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

        # 3. Определение следующего оратора (голодающий -> адресат с cooldown -> открытые требования -> самый долго молчавший)
        if starved_player is not None:
            pending_name = (
                players[pending_speaker_idx]["name"]
                if pending_speaker_idx is not None
                else None
            )
            if pending_name is None or turns_silent[starved_player] > turns_silent.get(
                pending_name, 0
            ):
                return name_to_idx[starved_player]
            return pending_speaker_idx
        if (
            pending_speaker_idx is not None
            and players[pending_speaker_idx]["name"] != last_speaker_name
        ):
            return pending_speaker_idx
        eligible = [p_name for p_name in names if p_name != last_speaker_name] or names
        if first_round:
            unspoken = [
                p_name for p_name in eligible if turns_spoken.get(p_name, 0) == 0
            ]
            if unspoken:
                eligible = unspoken
        demanded = pending_demand_targets or set()
        next_speaker = max(
            eligible,
            key=lambda p_name: (
                turns_silent[p_name] + (1 if p_name in demanded else 0),
                p_name in demanded,
                -name_to_idx[p_name],
            ),
        )
        return name_to_idx[next_speaker]

    async def _run_phase2(
        self,
        players: list[dict],
        state: dict,
        history: list[dict],
        rules: str,
        turn_counter: int,
        max_turns: int,
        levers_config: list[dict],
        total_cost: float,
        bargaining_order: BargainingOrder = "round_robin",
    ) -> int:
        num_players = len(players)
        name_to_idx = {p["name"]: idx for idx, p in enumerate(players)}
        names = [p["name"] for p in players]

        pending_speaker_idx = None
        dialogue_pairs = []
        turns_silent = {p["name"]: 0 for p in players}
        turns_spoken = {p["name"]: 0 for p in players}
        last_speaker_name = None

        for b_turn in range(max_turns):
            turn_counter += 1

            if bargaining_order == "round_robin":
                current_idx = b_turn % num_players
            else:
                pending_targets = {
                    d["target"]
                    for d in state.get("demands", [])
                    if d.get("status") == "pending"
                    and not d.get("withdrawn")
                    and not d.get("response")
                }
                current_idx = self._next_dynamic_speaker(
                    players,
                    name_to_idx,
                    turns_silent,
                    dialogue_pairs,
                    pending_speaker_idx,
                    last_speaker_name,
                    pending_targets,
                    turns_spoken=turns_spoken,
                )
            pending_speaker_idx = None

            current = players[current_idx]
            speaker = current["name"]
            last_speaker_name = speaker
            turns_spoken[speaker] += 1

            for p_name in names:
                turns_silent[p_name] = (
                    0 if p_name == speaker else turns_silent[p_name] + 1
                )

            build_messages = lambda rp, b_idx=b_turn, spoken=turns_spoken[speaker]: (
                self._build_turn_messages(
                    phase_key="negotiation",
                    current=current,
                    state=state,
                    history=history,
                    levers_config=levers_config,
                    total_cost=total_cost,
                    turn_in_phase=b_idx + 1,
                    phase_total=max_turns,
                    role_prompt=rp,
                    turns_spoken_by_me=spoken,
                    bargaining_order=bargaining_order,
                )
            )

            answer, action = await self._structured_turn(
                current,
                "Переговоры",
                turn_counter,
                build_messages,
                state,
                levers_config,
                total_cost,
                history=history,
            )
            command = answer.speech if answer is not None else ""
            target_player = action.get("target")
            route_target = target_player
            if route_target is None:
                demand_targets = [
                    item["target"]
                    for item in action.get("applied", [])
                    if item.get("kind") == "DEMAND" and item.get("status") == "pending"
                ]
                if len(set(demand_targets)) == 1:
                    route_target = demand_targets[0]
            dialogue_pairs.append((speaker, route_target))
            pending_speaker_idx = name_to_idx.get(route_target)

            history.append(
                {
                    "turn": turn_counter,
                    "phase": 2,
                    "speaker": speaker,
                    "target": target_player,
                    "command": command,
                    "structured_response": answer.model_dump()
                    if answer is not None
                    else None,
                    "action": action,
                    "state": copy.deepcopy(state),
                }
            )
            self._save_progress()

            # Проверка условий завершения торга и перехода к голосованию (Фаза 3)
            _, deficit = project_funding(state, total_cost)
            budget_covered = deficit <= 0
            has_pending_demands = any(
                d.get("status") == "pending" and not d.get("withdrawn")
                for d in state.get("demands", [])
            )

            # Переговоры не завершаются раньше, чем каждый участник высказался хотя бы дважды
            min_turns_to_finish = num_players * 2

            if (b_turn + 1) >= min_turns_to_finish:
                recent_history = history[-num_players:]

                # 2. Бюджет полностью собран И нет неразрешенных встречных требований
                if budget_covered and not has_pending_demands:
                    break

                # 3. Полный застой в переговорах: за последние раунды никто не менял параметров
                has_any_changes = any(
                    h.get("action", {}).get("applied") for h in recent_history
                )
                if not has_any_changes and (b_turn + 1) >= (num_players * 3):
                    break

        return turn_counter

    async def _run_amendments(
        self,
        players: list[dict],
        state: dict,
        history: list[dict],
        turn_counter: int,
        levers_config: list[dict],
        total_cost: float,
    ) -> int:
        num_players = len(players)
        for p_idx, current in enumerate(players):
            speaker = current["name"]
            turn_counter += 1

            build_messages = lambda rp, idx=p_idx: self._build_turn_messages(
                phase_key="amendments",
                current=current,
                state=state,
                history=history,
                levers_config=levers_config,
                total_cost=total_cost,
                turn_in_phase=idx + 1,
                phase_total=num_players,
                role_prompt=rp,
            )

            answer, action = await self._structured_turn(
                current,
                "Поправки",
                turn_counter,
                build_messages,
                state,
                levers_config,
                total_cost,
                history=history,
            )
            command = answer.speech if answer is not None else ""
            history.append(
                {
                    "turn": turn_counter,
                    "phase": 2,
                    "is_last_call": True,
                    "speaker": speaker,
                    "target": action.get("target"),
                    "command": command,
                    "structured_response": answer.model_dump()
                    if answer is not None
                    else None,
                    "action": action,
                    "state": copy.deepcopy(state),
                }
            )
            self._save_progress()

        return turn_counter

    async def _run_phase3(
        self,
        players: list[dict],
        state: dict,
        history: list[dict],
        turn_counter: int,
        levers_config: list[dict],
        total_cost: float,
    ) -> dict:
        num_players = len(players)
        total_money, deficit = project_funding(state, total_cost)
        session = getattr(self, "session", None)
        majority_threshold = (num_players // 2) + 1
        budget_closed = deficit <= 0

        voting_records = []

        for p_idx in range(num_players):
            turn_counter += 1
            current = players[p_idx]
            speaker = current["name"]

            forecast_text = session.forecast_context() if session is not None else ""

            build_messages = lambda rp, idx=p_idx: self._build_turn_messages(
                phase_key="voting",
                current=current,
                state=state,
                history=history,
                levers_config=levers_config,
                total_cost=total_cost,
                turn_in_phase=idx + 1,
                phase_total=num_players,
                majority_threshold=majority_threshold,
                forecast_context=forecast_text,
                role_prompt=rp,
            )

            forced_against = None
            if session is not None:
                objections = session.vote_objections(current["profile"]["id"], state)
                if objections:
                    forced_against = (
                        "Голосую против. В проекте " + ", ".join(objections) + "."
                    )
            answer, action = await self._structured_turn(
                current,
                "Голосование",
                turn_counter,
                build_messages,
                state,
                levers_config,
                total_cost,
                voting=True,
                forced_against=forced_against,
            )
            command = answer.speech if answer is not None else ""
            vote_decision = action["vote"]
            if session is not None and vote_decision is None:
                raise ValueError("Не получен действительный голос роли")
            vote_comment = action["comment"]

            voting_records.append(
                {
                    "player": speaker,
                    "vote": vote_decision,
                    "comment": vote_comment,
                    "status": action["status"],
                }
            )

            history.append(
                {
                    "turn": turn_counter,
                    "phase": 3,
                    "speaker": speaker,
                    "target": action.get("target"),
                    "command": command,
                    "structured_response": answer.model_dump()
                    if answer is not None
                    else None,
                    "action": action,
                    "state": copy.deepcopy(state),
                }
            )
            self._save_progress()

        votes_for = sum(1 for v in voting_records if v["vote"] == "ЗА")
        votes_against = sum(1 for v in voting_records if v["vote"] == "ПРОТИВ")
        votes_abstain = sum(1 for v in voting_records if v["vote"] == "ВОЗДЕРЖАЛСЯ")
        protocol_passed = votes_for >= majority_threshold

        voting_summary = {
            "records": voting_records,
            "votes_for": votes_for,
            "votes_against": votes_against,
            "votes_abstain": votes_abstain,
            "votes_invalid": sum(
                v["status"] == "invalid_response" for v in voting_records
            ),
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
            "players": serializable_profiles,
            "state": copy.deepcopy(state),
            "voting_summary": voting_summary,
            "consensus_reached": protocol_passed,
            "total_money": total_money,
            "total_cost": total_cost,
            "deficit": deficit,
        }

    async def run_game(self) -> dict:
        self._debug_calls = []
        self._debug_initial_state = None
        self._turn_stats = {
            "total_turns": 0,
            "first_try": 0,
            "retried": 0,
            "autofixed": 0,
            "repetition_retries": 0,
            "repetition_accepted": 0,
            "preserved": 0,
            "fallbacks": 0,
        }
        history = []
        state = None
        try:
            request_timeout = float(getattr(self, "request_timeout_seconds", 60))
            game_timeout = float(getattr(self, "game_timeout_seconds", 900))
            attempts = int(getattr(self, "request_attempts", 2))
            if (
                not 0 < request_timeout <= 3600
                or not 0 < game_timeout <= 86400
                or not 1 <= attempts <= 3
            ):
                raise ValueError(
                    "Лимит запроса: 1–3600 секунд; игры: 1–86400 секунд; попыток: 1–3"
                )
            players, names, state, settings_data = self._init_session()
            self._debug_initial_state = copy.deepcopy(state)
            rules = str(getattr(self, "rules_prompt", "") or "").strip()
            total_cost = float(settings_data.get("total_cost", DEFAULT_PROJECT_COST))
            levers_config = settings_data.get("levers")
            raw_turns = (
                settings_data["max_rounds"]
                if "max_rounds" in settings_data
                else len(players)
            )
            raw_order = (
                settings_data["bargaining_order"]
                if "bargaining_order" in settings_data
                else "round_robin"
            )
            max_turns, bargaining_order = validate_bargaining_config(
                raw_turns, raw_order
            )
            self._live_players, self._live_history = players, history
            self._live_state, self._live_cost, self._live_levers = (
                state,
                total_cost,
                levers_config,
            )
            session = getattr(self, "session", None)
            self._save_progress()
            if session is not None:
                await session.begin_phase("positions")
            async with asyncio.timeout(game_timeout if session is None else None):
                turn_counter = await self._run_phase1(
                    players,
                    state,
                    history,
                    rules,
                    0,
                    levers_config,
                    total_cost,
                    max_bargaining_turns=max_turns,
                )
                if session is not None:
                    await session.begin_phase("negotiation")
                turn_counter = await self._run_phase2(
                    players,
                    state,
                    history,
                    rules,
                    turn_counter,
                    max_turns,
                    levers_config,
                    total_cost,
                    bargaining_order=bargaining_order,
                )
                if session is not None:
                    await session.begin_phase("amendments")
                    turn_counter = await self._run_amendments(
                        players, state, history, turn_counter, levers_config, total_cost
                    )
                    await session.prepare_protocol(
                        state,
                        [p["profile"] for p in players],
                        total_cost,
                        levers_config,
                    )
                    await session.begin_phase("voting")
                result = await self._run_phase3(
                    players, state, history, turn_counter, levers_config, total_cost
                )
            result["status"] = "completed"
            result["error"] = None
            result["debug"] = self._debug_data(history, state)
            self.status = "Игра завершена"
            logger.info(
                "Игра завершена: статистика ходов=%s, собрано=%s/%s",
                json.dumps(self._turn_stats, ensure_ascii=False),
                format_money(result.get("total_money", 0)),
                format_money(total_cost),
            )
            return result
        except Exception as exc:
            detail = str(exc)
            if isinstance(exc, TimeoutError) and not detail:
                detail = "Истёк общий лимит времени игры"
            error = f"{type(exc).__name__}: {detail}"
            self.status = "Игра прервана: " + type(exc).__name__
            text = "# Игра прервана\n\n" + error
            return {
                "status": "failed",
                "error": error,
                "report": text,
                "files": {},
                "history": history,
                "state": state,
                "consensus_reached": None,
                "debug": self._debug_data(history, state),
            }
