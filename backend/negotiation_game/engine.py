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

from .schemas import (
    PlayerTurn, player_turn_tool_schema,
    normalize_player_turn, player_turn_examples, public_speech,
)
from PROMPT_CONFIG import (build_voting_messages, build_discussion_messages,
                           DISCUSSION_VALIDATION_FEEDBACK)
from .rules import prepare_player_turn, is_owner, project_funding
from .report import (
    format_money,
    render_profile,
    render_player_levers,
    render_other_levers,
    render_state,
    render_draft_treaty,
    render_voter_checklist,
    render_history,
    render_dialogue,
)

DEFAULT_PROJECT_COST = 270_000_000.0  # 270 млн руб. по умолчанию
DEFAULT_VOTING_TEMPERATURE = 0.1
CONTENT_FILTER_REASONS = {"blacklist", "content_filter"}


def _content_filter_reason(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    raw = result.get("raw")
    meta = raw.get("response_metadata", {}) if isinstance(raw, dict) else getattr(raw, "response_metadata", None)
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

RAG_ROLE_BY_PLAYER_ID = {
    "city_administration": "admin",
    "industrial_holding": "holding",
    "regional_government": "region",
    "city_residents": "residents",
    "environmental_ngo": "ngo",
}
# Устаревшие/противоречащие веб-сценарию чанки корпуса (судья, правила v0.2.0, "бюджеты не заданы", посторонние детали про ДТП и PR).
STALE_WEB_RAG_IDS = frozenset({
    "F-07", "F-08", "F-09", "F-11", "F-12", "F-13",
    "ADM-04", "ADM-08", "ADM-09",
    "HLD-04", "HLD-08",
    "REG-04", "REG-08",
    "RES-04", "RES-08",
    "NGO-04", "NGO-08",
})
CLARIFICATION_BY_ROLE = {
    "city_administration": "Холдинг и область, какие взносы вы готовы подтвердить в протоколе?",
    "industrial_holding": "Регион, какие условия нужны для согласования налоговых льгот?",
    "regional_government": "Холдинг, что нужно согласовать, чтобы вы подтвердили свой взнос и срок реконструкции?",
    "city_residents": "Администрация, как вы предлагаете обеспечить жителей питьевой водой до запуска очистных?",
    "environmental_ngo": "Холдинг, какой режим работы вы готовы зафиксировать до запуска новых очистных?",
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

    async def _structured_turn(self, current: dict, phase: str, turn: int, messages: list | Any,
                         state: dict, levers_config: list[dict], total_cost: float,
                         voting: bool = False, *, forced_against: str | None = None,
                          history: list[dict] | None = None,
                          turn_kind: str | None = None) -> tuple[PlayerTurn | None, dict]:
        """Проверяет структурированный ход и при необходимости запрашивает уточнение."""
        # method=function_calling не требует нативной строгой JSON Schema у провайдера.
        # Если модель не поддерживает tools, завершаем запуск с явной ошибкой.
        session = getattr(self, "session", None)
        if session is not None:
            await session.begin_turn(current["profile"]["id"], turn)
        if forced_against is not None:
            answer = PlayerTurn(speech=forced_against, vote="against", own_contribution_millions=None,
                                own_levers={}, demands=[], responses=[], withdrawn_demands=[], addressed_to=None)
            _, action = prepare_player_turn(answer, current["name"], state, levers_config, total_cost, voting)
            return answer, action
        llm = current["llm"]
        timeout = float(getattr(self, "request_timeout_seconds", 60))
        # ChatOpenAI уже содержит созданные SDK-клиенты. Одного model_copy с
        # max_retries=0 недостаточно: копируем настройки самих клиентов тоже.
        if isinstance(llm, BaseModel):
            update: dict[str, Any] = {}
            if getattr(llm, "root_async_client", None) is not None:
                root = llm.root_client.with_options(timeout=timeout, max_retries=0)
                async_root = llm.root_async_client.with_options(timeout=timeout, max_retries=0)
                update.update({
                    "request_timeout": timeout, "max_retries": 0,
                    "root_client": root, "client": root.chat.completions,
                    "root_async_client": async_root, "async_client": async_root.chat.completions,
                })
            if voting and hasattr(llm, "temperature"):
                update["temperature"] = float(getattr(self, "voting_temperature", DEFAULT_VOTING_TEMPERATURE))
            if update:
                llm = llm.model_copy(update=update)
        # Имена владельцев в настройках могут быть полными названиями ролей.
        # Разрешаем их тем же правилом, что использует игровой валидатор.
        contract_levers = [{**lever, "owner": next(
            (name for name in state["player_ids"].values() if is_owner(lever.get("owner", ""), name)),
            lever.get("owner"))} for lever in levers_config]
        structured = llm.with_structured_output(
            player_turn_tool_schema(state["player_ids"], voting, contract_levers, current["name"]),
            method="function_calling", include_raw=True)
        request = list(messages)
        wrapped = {**current, "llm": structured}
        result = await self._invoke_model(wrapped, phase, turn, request)
        filter_reason = _content_filter_reason(result)
        if filter_reason is not None:
            self._debug_calls[-1]["content_filter"] = filter_reason
            raise ValueError(f"Модель отклонила ход: {filter_reason}")
        try:
            arguments = self._player_turn_arguments(result)
            self._debug_calls[-1].update(raw_arguments=copy.deepcopy(arguments), normalization=[])
            normalized, changes = normalize_player_turn(
                arguments, state["player_ids"], self._debug_calls[-1]["normalization"], levers_config)
            if isinstance(normalized.get("speech"), str):
                normalized["speech"] = public_speech(normalized["speech"], current["name"])
            self._debug_calls[-1].update(normalized_arguments=copy.deepcopy(normalized), normalization=changes)
            answer = PlayerTurn.model_validate(normalized)
            if turn_kind in {"statement", "objection", "reply"}:
                self._validate_discussion_turn(answer, turn_kind)
            candidate, action = prepare_player_turn(
                answer, current["name"], state, levers_config, total_cost, voting)
        except (ValidationError, ValueError, OutputParserException) as exc:
            self._debug_calls[-1]["validation_error"] = str(exc)
            self._debug_calls[-1]["validation_errors"] = (
                exc.errors(include_url=False, include_context=False, include_input=False)
                if isinstance(exc, ValidationError) else [{"loc": [], "msg": str(exc)}])
            raise ValueError(f"Некорректный ответ модели для {current['name']} ({phase}, ход {turn}): {exc}") from exc
        state.clear()
        state.update(candidate)
        return answer, action

    async def _listener_turn(self, current: dict, turn: int, messages: list) -> tuple[str, dict]:
        """A listener speaks as plain text and cannot call PlayerTurn."""
        session = getattr(self, "session", None)
        if session is not None:
            await session.begin_turn(current["profile"]["id"], turn)
        result = await self._invoke_model(current, "Замечание", turn, messages)
        filter_reason = _content_filter_reason(result)
        if filter_reason is not None:
            self._debug_calls[-1]["content_filter"] = filter_reason
            raise ValueError(f"Модель отклонила замечание: {filter_reason}")
        speech = public_speech(getattr(result, "content", ""), current["name"])
        if not speech:
            raise ValueError(f"Пустое замечание роли {current['name']}")
        return speech, {"type": "OBJECTION", "status": "spoken", "applied": [], "target": None}

    @staticmethod
    def _validate_discussion_turn(answer: PlayerTurn, kind: str) -> None:
        if answer.demands or answer.responses or answer.withdrawn_demands:
            raise ValueError(DISCUSSION_VALIDATION_FEEDBACK["formal_demands"])
        if kind == "objection" and (answer.own_contribution_millions is not None or answer.own_levers):
            raise ValueError(DISCUSSION_VALIDATION_FEEDBACK["objection_changes_protocol"])

    async def _invoke_model(self, current: dict, phase: str, turn: int, messages: list):
        call = {
            "phase": phase,
            "turn": turn,
            "player": current["name"],
            "messages": [{"role": message.type, "content": str(message.content)} for message in messages],
        }
        self._debug_calls.append(call)
        print("PROMT",messages)
        async with getattr(self, "model_request_lock", None) or nullcontext():
            return await self._request_model(current, phase, turn, messages, call)

    async def _request_model(self, current: dict, phase: str, turn: int, messages: list, call: dict):
        timeout = float(getattr(self, "request_timeout_seconds", 60))
        call["attempt"] = 1
        self.status = f"{phase}: {current['name']}, ??? {turn}"
        self._save_progress()
        try:
            async with asyncio.timeout(timeout):
                response = await current["llm"].ainvoke(messages)
            raw = response.get("raw") if isinstance(response, dict) else response
            content = raw.model_dump(mode="json") if isinstance(raw, BaseModel) else getattr(raw, "content", raw)
            call["response"] = content if isinstance(content, str) else str(content)
            return response
        except asyncio.CancelledError:
            call["status"] = "cancelled"
            raise
        except Exception as exc:
            call["error"] = f"{type(exc).__name__}: {exc}"
            raise

    def _save_progress(self):
        session = getattr(self, "session", None)
        if session is not None:
            session.record_history(self._live_history)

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

    async def _rag_context(self, speaker, profile, history, phase, retrieve=True, *, include_shared: bool = True) -> str:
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
        is_web_session = getattr(self, "session", None) is not None
        allowed_areas = {"shared", "role"} if include_shared else {"role"}
        core = [record for record in records
                if record.get("area") in allowed_areas and role in record.get("audience", [])
                and (not is_web_session or record["chunk_id"] not in STALE_WEB_RAG_IDS)]
        if include_shared and not any(record.get("area") == "shared" for record in core):
            raise ValueError(f"RAG: неполный обязательный контекст для роли {role!r}")
        if not any(record.get("area") == "role" for record in core):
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


    # ЕДИНАЯ СБОРКА ПРОМПТА ХОДА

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

    async def _run_discussion(self, players: list[dict], state: dict, history: list[dict],
                              levers_config: list[dict], total_cost: float) -> int:
        session = getattr(self, "session", None)
        turn_counter = 0
        for chair_idx, chair in enumerate(players):
            objections = []
            sequence = [(chair, "statement")]
            sequence.extend((player, "objection") for idx, player in enumerate(players) if idx != chair_idx)
            sequence.append((chair, "reply"))
            for current, kind in sequence:
                if session is not None and (kind == "statement" or kind == "objection" and not objections):
                    await session.begin_phase("positions" if kind == "statement" else "negotiation")
                turn_counter += 1
                speaker = current["name"]
                messages = build_discussion_messages(
                    current=current, history=history, kind=kind,
                    chair=chair["name"], objections=objections)
                if kind == "objection":
                    speech, action = await self._listener_turn(current, turn_counter, messages)
                    answer = None
                else:
                    answer, action = await self._structured_turn(
                        current, "Доклад" if kind == "statement" else "Ответ",
                        turn_counter, messages, state, levers_config, total_cost,
                        history=history, turn_kind=kind)
                    speech = answer.speech
                entry = {
                    "turn": turn_counter, "phase": 1 if kind == "statement" else 2,
                    "speaker": speaker, "target": chair["name"] if kind == "objection" else action.get("target"),
                    "command": speech,
                    "structured_response": answer.model_dump() if answer is not None else None,
                    "action": action, "state": copy.deepcopy(state),
                }
                history.append(entry)
                if kind == "objection":
                    objections.append(entry)
                self._save_progress()
        return turn_counter

    async def _run_phase3(self, players: list[dict], state: dict, history: list[dict], turn_counter: int, levers_config: list[dict], total_cost: float) -> dict:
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
            messages = build_voting_messages(
                current=current, state=state, levers_config=levers_config,
                total_cost=total_cost, turn_number=p_idx + 1, total_voters=num_players,
                majority_threshold=majority_threshold, forecast_context=forecast_text)

            forced_against = None
            if session is not None:
                objections = session.vote_objections(current["profile"]["id"], state)
                if objections:
                    forced_against = "Голосую против. В проекте " + ", ".join(objections) + "."
            answer, action = await self._structured_turn(
                current, "Голосование", turn_counter, messages,
                state, levers_config, total_cost, voting=True, forced_against=forced_against,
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
        protocol_passed = votes_for >= majority_threshold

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

    async def run_game(self) -> dict:
        self._rag_audit = []
        self._debug_calls = []
        self._debug_initial_state = None
        history = []
        state = None
        try:
            request_timeout = float(getattr(self, "request_timeout_seconds", 60))
            game_timeout = float(getattr(self, "game_timeout_seconds", 900))
            if not 0 < request_timeout <= 3600 or not 0 < game_timeout <= 86400:
                raise ValueError("Лимит запроса: 1–3600 секунд; игры: 1–86400 секунд")
            players, names, state, settings_data = self._init_session()
            self._debug_initial_state = copy.deepcopy(state)
            rules = str(getattr(self, "rules_prompt", "") or "").strip()
            total_cost = float(settings_data.get("total_cost", DEFAULT_PROJECT_COST))
            levers_config = settings_data.get("levers") or _get_default_settings()["levers"]
            self._live_players, self._live_history = players, history
            self._live_state, self._live_cost, self._live_levers = state, total_cost, levers_config
            session = getattr(self, "session", None)
            self._save_progress()
            async with asyncio.timeout(game_timeout if session is None else None):
                turn_counter = await self._run_discussion(players, state, history, levers_config, total_cost)
                if session is not None:
                    await session.prepare_protocol(state, [p["profile"] for p in players], total_cost, levers_config)
                    await session.begin_phase("voting")
                result = await self._run_phase3(players, state, history, turn_counter, levers_config, total_cost)
            result["status"] = "completed"
            result["error"] = None
            result["debug"] = self._debug_data(history, state)
            self.status = "Игра завершена"
            return result
        except Exception as exc:
            detail = str(exc)
            if isinstance(exc, TimeoutError) and not detail:
                detail = "Истёк общий лимит времени игры"
            error = f"{type(exc).__name__}: {detail}"
            self.status = "Игра прервана: " + type(exc).__name__
            text = "# Игра прервана\n\n" + error
            return {"status": "failed", "error": error, "report": text, "files": {},
                    "history": history, "state": state, "consensus_reached": None,
                    "debug": self._debug_data(history, state)}
