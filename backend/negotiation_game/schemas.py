"""Схемы и нормализация структурированных ответов игроков."""

import copy
from difflib import SequenceMatcher
import json
import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt,
    StrictStr, model_validator,
)

PlayerId = Annotated[StrictStr, Field(min_length=1)]
DemandId = Annotated[StrictStr, Field(min_length=1)]
TurnText = Annotated[StrictStr, Field(min_length=1)]
AmountMillions = Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]
LeverValue = StrictBool | StrictInt | TurnText
DemandValue = LeverValue | StrictFloat
Vote = Literal["for", "against", "abstain"]
DemandDecision = Literal["accept", "reject", "counter"]

PUBLIC_CONDITIONS = {
    "tariffs_freeze": {"true": "заморозка тарифов на воду", "false": "тарифы на воду без заморозки"},
    "tax_relief": {"true": "налоговые льготы для холдинга", "false": "без налоговых льгот для холдинга"},
    "water_supply": {"true": "подвоз питьевой воды", "false": "без подвоза питьевой воды"},
    "open_sensors": {"true": "открытые данные датчиков", "false": "закрытые данные датчиков"},
    "protest_moratorium": {"true": "мораторий на протесты и иски", "false": "сохраняем право на протесты и иски"},
    "guilt": {"shared": "обоюдная вина города и холдинга", "holding": "ответственность холдинга", "city": "ответственность города"},
    "technology": {"basic": "базовый ремонт", "ndt": "технология НДТ"},
    "public_oversight": {"true": "общественный экоконтроль", "false": "без общественного экоконтроля"},
    "pdk_plan": {"true": "план снижения выбросов ПДК", "false": "без плана снижения выбросов ПДК"},
}
CONDITION_ASSIGNMENT = rf"\b({'|'.join(PUBLIC_CONDITIONS)})\s*[:=]\s*(true|false|shared|holding|city|basic|ndt)\b"
CUSTOM_INSTRUCTION_HEADING = "\n\nИндивидуальная инструкция от участника:\n"


def strip_custom_instruction(prompt: str) -> tuple[str, bool]:
    """Удаляет блок свободной инструкции из стратегии роли, сохраняя ответы анкеты."""
    for marker in (CUSTOM_INSTRUCTION_HEADING, CUSTOM_INSTRUCTION_HEADING.strip()):
        idx = prompt.find(marker)
        if idx != -1:
            return prompt[:idx].rstrip(), True
    return prompt, False


def public_speech(speech: str, speaker: str) -> str:
    """Translate explicit model fields without interpreting any game action."""
    speech = re.sub(rf"\s*\((?:{CONDITION_ASSIGNMENT}|shared|holding|city|basic|ndt)\)", "", speech, flags=re.IGNORECASE)
    speech = re.sub(CONDITION_ASSIGNMENT, lambda match: PUBLIC_CONDITIONS[match[1]].get(match[2], match[0]), speech)
    speech = re.sub(r"""(?:\bguilt\s*[:=]\s*)?["'«]?\bshared\b["'»]?""",
                    PUBLIC_CONDITIONS["guilt"]["shared"], speech, flags=re.IGNORECASE)
    speech = re.sub(rf"^{re.escape(speaker)}:\s*", "", speech, flags=re.IGNORECASE)
    speech = re.sub(r"^стартовая позиция и требования[.\n]\s*", "", speech, flags=re.IGNORECASE).strip()
    return speech[:1].upper() + speech[1:]


def _word_ngrams(tokens: list[str], n: int = 5) -> set[tuple[str, ...]]:
    if len(tokens) < n:
        return set()
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


def _covered_fraction(words: list[str], ngrams: set[tuple[str, ...]], n: int = 5) -> float:
    """Доля слов в words, входящих хотя бы в одну точную n-грамму из ngrams."""
    if len(words) < n or not ngrams:
        return 0.0
    covered = [False] * len(words)
    for i in range(len(words) - n + 1):
        if tuple(words[i:i + n]) in ngrams:
            for j in range(i, i + n):
                covered[j] = True
    return sum(covered) / len(words)


def repeats_position(speech: str, earlier_speech: str, *, same_speaker: bool = False) -> bool:
    """Определяет дословное повторение чужой или собственной прошлой реплики."""
    words = re.findall(r"\w+", speech.casefold())
    if len(words) < 6:
        return False
    earlier = re.findall(r"\w+", earlier_speech.casefold())
    if words == earlier:
        return True
    if len(words) < 12:
        return False
    matcher = SequenceMatcher(None, words, earlier, autojunk=False)
    match = matcher.find_longest_match()
    if (match.size >= 12 and match.size * 2 >= len(words)) or matcher.ratio() >= 0.80:
        return True
    if _covered_fraction(words, _word_ngrams(earlier)) >= 0.55:
        return True
    if same_speaker:
        return False
    return match.size >= 16 or (match.size >= 12 and any(
        word in {"мы", "наш", "наше", "наши", "нам", "мой"}
        for word in words[match.a:match.a + match.size]
    ))


def repeats_history_mosaic(speech: str, earlier_speeches: list[str]) -> bool:
    """Ловит реплики, склеенные из дословных фрагментов нескольких прошлых реплик."""
    words = re.findall(r"\w+", speech.casefold())
    if len(words) < 20 or not earlier_speeches:
        return False
    ngrams: set[tuple[str, ...]] = set()
    for text in earlier_speeches:
        ngrams.update(_word_ngrams(re.findall(r"\w+", text.casefold())))
    return _covered_fraction(words, ngrams) >= 0.65


class TurnSchema(BaseModel):
    """Общие ограничения структурированного ответа игрока (Pydantic v2)."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )


class Demand(TurnSchema):
    """Новое требование; его ID назначает Python после проверки хода."""

    target: PlayerId = Field(description="Стабильный player_id адресата требования")
    demand_type: Literal["pledge", "lever"]
    lever_id: TurnText | None = Field(
        description="ID условия протокола для lever; null для pledge"
    )
    value: DemandValue = Field(
        description="Для pledge — сумма в млн рублей; для lever — значение условия"
    )
    text: TurnText = Field(description="Краткая суть требования")
    counter_to: DemandId | None = Field(
        description="ID исходного требования для встречного предложения; иначе null"
    )

    @model_validator(mode="after")
    def validate_demand(self) -> "Demand":
        if self.demand_type == "pledge":
            if self.lever_id is not None:
                raise ValueError("Для pledge lever_id должен быть null")
            # bool является подклассом int, но денежной суммой не является.
            if type(self.value) not in (int, float) or self.value < 0:
                raise ValueError("Для pledge value — неотрицательное число миллионов")
        else:
            if self.lever_id is None:
                raise ValueError("Для lever требуется lever_id")
            if type(self.value) not in (bool, int, str):
                raise ValueError("Для lever value должен иметь тип bool, int или str")
        return self


class DemandResponse(TurnSchema):
    """Решение адресата по конкретному требованию; обязательства не меняет."""

    demand_id: DemandId
    decision: DemandDecision


class PlayerTurn(TurnSchema):
    """Ответ игрока. Все поля обязательны, отсутствие действия задаётся явно.

    Существование ID, права игрока, соответствие этапу и согласованность действий
    требуют отдельной проверки по состоянию игры до атомарного применения хода.
    """

    speech: TurnText = Field(description="Публичная речь игрока без технических команд")
    own_contribution_millions: AmountMillions | None = Field(
        description="Новый собственный взнос в млн рублей; null — без изменений; 0 — обнулить"
    )
    own_levers: dict[TurnText, LeverValue] = Field(
        description="Изменения собственных условий по их ID; пустой объект — без изменений"
    )
    demands: list[Demand] = Field(description="Новые требования и встречные предложения")
    responses: list[DemandResponse] = Field(description="Ответы на адресованные игроку требования")
    withdrawn_demands: list[DemandId] = Field(description="ID отзываемых собственных требований")
    addressed_to: PlayerId | None = Field(
        description="player_id адресата публичной реплики; null — обращение ко всем"
    )
    vote: Vote | None = Field(
        description="Голос по итоговому протоколу; вне финального голосования — null"
    )


class ContributionInput(TurnSchema):
    action: Literal["unchanged", "set"]
    amount_millions: AmountMillions

    @model_validator(mode="after")
    def validate_unchanged(self) -> "ContributionInput":
        if self.action == "unchanged" and self.amount_millions != 0:
            raise ValueError("При action=unchanged amount_millions должен быть 0 (служебное значение)")
        return self


class ConditionInput(TurnSchema):
    lever_id: TurnText
    value_json: TurnText = Field(
        description='Значение условия строкой: true/false, 36, 70%, ndt, basic или holding. Строка должна точно соответствовать допустимому значению условия.'
    )


class PledgeDemandInput(TurnSchema):
    target: PlayerId
    amount_millions: AmountMillions
    text: TurnText
    counter_to: StrictStr = Field(description="Точный ID встречного требования; пустая строка для нового")


class ConditionDemandInput(ConditionInput):
    target: PlayerId
    text: TurnText
    counter_to: StrictStr = Field(description="Точный ID встречного требования; пустая строка для нового")


class PlayerTurnInput(TurnSchema):
    """Формат модели без union и null: Gpt2Giga обрезает альтернативы типов.

    Это транспортный DTO, а не замена внутреннего игрового контракта.
    """

    speech: TurnText
    own_contribution: ContributionInput
    own_conditions: list[ConditionInput]
    pledge_demands: list[PledgeDemandInput]
    condition_demands: list[ConditionDemandInput]
    responses: list[DemandResponse]
    withdrawn_demands: list[DemandId]
    addressed_to: TurnText = Field(description="Точный player_id; everyone — обращение ко всем")
    vote: Literal["none", "for", "against", "abstain"]


def player_turn_tool_schema(player_ids: dict, voting: bool = False,
                            levers_config: list[dict] | None = None, speaker: str | None = None) -> dict:
    """Транспортная схема; внутренний PlayerTurn проверяется после нормализации.

    Два варианта требования разделены для генератора. Игровые проверки остаются
    обязательными: JSON Schema не выражает права владельцев и состояние игры.
    """
    schema = copy.deepcopy(PlayerTurnInput.model_json_schema())
    schema["title"] = "PlayerTurn"
    ids = list(player_ids)
    if not ids:
        raise ValueError("Нет допустимых player_id")
    definitions = schema["$defs"]
    for title in ("PledgeDemandInput", "ConditionDemandInput"):
        definitions[title]["properties"]["target"] = {
            "type": "string", "enum": ids, "description": "Точный player_id адресата требования"}
    fields = schema["properties"]
    if levers_config:
        own = [lever["id"] for lever in levers_config if speaker is None or lever["owner"] == speaker]
        other = [lever for lever in levers_config if lever["owner"] != speaker]
        if own:
            definitions["ConditionInput"]["properties"]["lever_id"]["enum"] = own
        fields["own_conditions"]["maxItems"] = len(own)
        if other:
            definitions["ConditionDemandInput"]["properties"]["lever_id"]["enum"] = [lever["id"] for lever in other]
            owners = {lever["owner"] for lever in other}
            targets = [pid for pid, name in player_ids.items() if name in owners]
            if targets:
                definitions["ConditionDemandInput"]["properties"]["target"]["enum"] = targets
        else:
            fields["condition_demands"]["maxItems"] = 0
    fields["addressed_to"] = {"type": "string", "enum": [*ids, "everyone"],
                              "description": "Точный player_id; обращение ко всем — everyone"}
    if voting:
        definitions["ContributionInput"]["properties"]["action"]["enum"] = ["unchanged"]
        definitions["ContributionInput"]["properties"]["amount_millions"]["maximum"] = 0
        fields["addressed_to"]["enum"] = ["everyone"]
        for name in ("own_conditions", "pledge_demands", "condition_demands", "responses", "withdrawn_demands"):
            fields[name]["maxItems"] = 0
        fields["vote"] = {"type": "string", "enum": ["for", "against", "abstain"]}
    else:
        fields["vote"] = {"type": "string", "enum": ["none"]}
    return schema


def decode_player_turn_input(payload: dict, levers_config: list[dict] | None = None) -> dict:
    """Детерминированный перевод явно заданных действий во внутренний контракт."""
    wire = PlayerTurnInput.model_validate(payload)

    conditions = {lever["id"]: lever for lever in (levers_config or [])}

    def value_json(text, path, lever_id):
        condition = conditions.get(lever_id, {})
        # Это явный выбор из enum строкового условия, без дополнительного
        # JSON-кодирования. Произвольные строки и значения других типов не угадываем.
        if condition.get("type") == "str" and text in condition.get("allowed", []):
            return text
        try:
            return json.loads(text)
        except ValueError as exc:
            allowed = condition.get("allowed")
            hint = f"; допустимые строки: {allowed}" if condition.get("type") == "str" else ""
            raise ValueError(f"{path}.value_json: неверное значение условия {lever_id}{hint}") from exc

    own_levers = {}
    for index, condition in enumerate(wire.own_conditions):
        value = value_json(condition.value_json, f"own_conditions.{index}", condition.lever_id)
        if condition.lever_id in own_levers:
            previous = own_levers[condition.lever_id]
            if type(previous) is type(value) and previous == value:
                continue
            raise ValueError(f"own_conditions.{index}.lever_id: повторное изменение одного условия")
        own_levers[condition.lever_id] = value
    demands = [{"target": demand.target, "demand_type": "pledge", "lever_id": None,
                "value": demand.amount_millions, "text": demand.text,
                "counter_to": demand.counter_to or None} for demand in wire.pledge_demands]
    demands.extend({"target": demand.target, "demand_type": "lever", "lever_id": demand.lever_id,
                    "value": value_json(demand.value_json, f"condition_demands.{index}", demand.lever_id),
                    "text": demand.text, "counter_to": demand.counter_to or None}
                   for index, demand in enumerate(wire.condition_demands))
    return {"speech": wire.speech,
            "own_contribution_millions": (wire.own_contribution.amount_millions
                                           if wire.own_contribution.action == "set" else None),
            "own_levers": own_levers, "demands": demands,
            "responses": [response.model_dump() for response in wire.responses],
            "withdrawn_demands": list(wire.withdrawn_demands),
            "addressed_to": None if wire.addressed_to == "everyone" else wire.addressed_to,
            "vote": None if wire.vote == "none" else wire.vote}


def normalize_player_turn(payload: dict, player_ids: dict,
                          audit: list[dict] | None = None,
                          levers_config: list[dict] | None = None) -> tuple[dict, list[dict]]:
    """Только однозначные преобразования; суммы и смысл действий не исправляются."""
    if not isinstance(payload, dict):
        raise ValueError("PlayerTurn должен быть JSON-объектом")
    normalized = copy.deepcopy(payload)
    changes = [] if audit is None else audit
    aliases = {}
    for player_id, name in player_ids.items():
        aliases.setdefault(name, []).append(player_id)

    def replace(record, key, value, path):
        before = record[key]
        record[key] = value
        changes.append({"field": path, "before": before, "after": value})

    def nullable(record, key, path):
        if key in record and isinstance(record[key], str) and record[key].strip() in ("", "null"):
            replace(record, key, None, path)

    def player_reference(record, key, path, everyone=False):
        value = record.get(key)
        if not isinstance(value, str) or value in player_ids:
            return
        if everyone and value == "все":
            replace(record, key, None, path)
        elif len(aliases.get(value, [])) == 1:
            replace(record, key, aliases[value][0], path)

    if any(key in normalized for key in ("own_contribution", "pledge_demands", "condition_demands", "own_conditions")):
        offer = normalized.get("own_contribution")
        if isinstance(offer, dict) and offer.get("action") == "unchanged":
            amount = offer.get("amount_millions")
            if type(amount) in (int, float) and amount > 0:
                replace(offer, "amount_millions", 0, "own_contribution.amount_millions")
        for key, sentinel in (("addressed_to", "everyone"), ("vote", "none")):
            if key in normalized:
                value = normalized[key]
                if value is None or (isinstance(value, str) and value.strip() in ("", "null")):
                    replace(normalized, key, sentinel, key)
                elif key == "addressed_to" and value == "все":
                    replace(normalized, key, sentinel, key)
        for key in ("pledge_demands", "condition_demands"):
            if not isinstance(normalized.get(key), list):
                continue
            for index, demand in enumerate(normalized[key]):
                if not isinstance(demand, dict) or "counter_to" not in demand:
                    continue
                value = demand["counter_to"]
                if value is None or (isinstance(value, str) and value.strip() == "null"):
                    replace(demand, "counter_to", "", f"{key}.{index}.counter_to")
        normalized = decode_player_turn_input(normalized, levers_config)
        changes.append({"field": "$", "operation": "decode_player_turn_input"})

    for key in ("own_contribution_millions", "addressed_to", "vote"):
        nullable(normalized, key, key)
    player_reference(normalized, "addressed_to", "addressed_to", everyone=True)
    demands = normalized.get("demands")
    if isinstance(demands, list):
        for index, demand in enumerate(demands):
            if not isinstance(demand, dict):
                continue
            prefix = f"demands.{index}."
            for key in ("lever_id", "counter_to"):
                nullable(demand, key, prefix + key)
            player_reference(demand, "target", prefix + "target")
    return normalized, changes


def player_turn_examples(player_ids: dict, levers_config: list[dict], voting: bool,
                         speaker: str | None = None) -> str:
    """Компактный образец синтаксиса без навязывания решений."""
    empty = {"speech": "Позиция участника.",
             "own_contribution": {"action": "unchanged", "amount_millions": 0},
             "own_conditions": [], "pledge_demands": [], "condition_demands": [],
             "responses": [], "withdrawn_demands": [],
             "addressed_to": "everyone", "vote": "none"}
    if voting:
        empty["vote"] = "abstain"
        return "ПРИМЕР ФОРМАТА (не копируй решение): " + json.dumps(empty, ensure_ascii=False)
    sample = copy.deepcopy(empty)
    target = next((pid for pid, name in player_ids.items() if name != speaker), None)
    if target is not None:
        sample["pledge_demands"] = [{"target": target, "amount_millions": 10,
                                     "text": "Просим взнос.", "counter_to": ""}]
    for lever in levers_config:
        owner_id = next((pid for pid, name in player_ids.items() if name == lever.get("owner")), None)
        if owner_id and player_ids[owner_id] != speaker and lever.get("type") == "bool":
            sample["condition_demands"] = [{"target": owner_id, "lever_id": lever["id"],
                                            "value_json": "true", "text": "Просим условие.", "counter_to": ""}]
            break
    return "ПРИМЕР ФОРМАТА (не копируй суммы и решения): " + json.dumps(sample, ensure_ascii=False)
