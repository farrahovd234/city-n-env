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
TurnText = Annotated[StrictStr, Field(min_length=1)]
AmountMillions = Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]
LeverValue = StrictBool | StrictInt | TurnText
Vote = Literal["for", "against", "abstain"]

PUBLIC_CONDITIONS = {
    "tariffs_freeze": {"true": "заморозка тарифов на воду", "false": "тарифы на воду без заморозки"},
    "tax_relief": {"true": "налоговые льготы для холдинга", "false": "без налоговых льгот для холдинга"},
    "water_supply": {"true": "подвоз питьевой воды", "false": "без подвоза питьевой воды"},
    "open_sensors": {"true": "открытые данные датчиков", "false": "закрытые данные датчиков"},
    "protest_moratorium": {"true": "мораторий на протесты и иски", "false": "сохраняем право на протесты и иски"},
    "guilt": {"shared": "разделённая ответственность", "holding": "ответственность холдинга", "city": "ответственность города"},
}
CONDITION_ASSIGNMENT = rf"\b({'|'.join(PUBLIC_CONDITIONS)})\s*[:=]\s*(true|false|shared|holding|city)\b"
def public_speech(speech: str, speaker: str) -> str:
    """Translate explicit model fields without interpreting any game action."""
    speech = re.sub(rf"\s*\((?:{CONDITION_ASSIGNMENT}|shared|holding|city)\)", "", speech)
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
        description='Значение условия строкой: для bool true/false; для int число; для строкового enum точное допустимое значение, например 100% или 70% для plant_mode.'
    )


class PlayerTurnInput(TurnSchema):
    """Формат модели без union и null: Gpt2Giga обрезает альтернативы типов.

    Это транспортный DTO, а не замена внутреннего игрового контракта.
    """

    speech: TurnText
    own_contribution: ContributionInput
    own_conditions: list[ConditionInput]
    addressed_to: TurnText = Field(description="Точный player_id; everyone — обращение ко всем")
    vote: Literal["none", "for", "against", "abstain"]


class PlayerVoteInput(TurnSchema):
    speech: TurnText
    vote: Vote


def player_turn_tool_schema(player_ids: dict, voting: bool = False,
                            levers_config: list[dict] | None = None, speaker: str | None = None) -> dict:
    """Транспортная схема; внутренний PlayerTurn проверяется после нормализации.

    Игровые проверки остаются обязательными: JSON Schema не выражает
    права владельцев и состояние игры.
    """
    schema = copy.deepcopy((PlayerVoteInput if voting else PlayerTurnInput).model_json_schema())
    schema["title"] = "PlayerTurn"
    if voting:
        return schema
    ids = list(player_ids)
    if not ids:
        raise ValueError("Нет допустимых player_id")
    definitions = schema["$defs"]
    fields = schema["properties"]
    if levers_config:
        own_levers = [lever for lever in levers_config if speaker is None or lever["owner"] == speaker]
        own = [lever["id"] for lever in own_levers]
        if own:
            definitions["ConditionInput"]["properties"]["lever_id"]["enum"] = own
            formats = []
            for lever in own_levers:
                if "allowed" in lever:
                    values = ", ".join(str(value) for value in lever["allowed"])
                elif lever["type"] == "bool":
                    values = "true, false"
                else:
                    values = f"целое число от {lever['min_value']} до {lever['max_value']}"
                formats.append(f"{lever['id']}: {values}")
            fields["own_conditions"]["description"] = (
                "Указывай только явно выбранные собственные условия; если значение не выбрано, "
                "не добавляй условие. Для value_json используй ровно одно из допустимых значений: "
                + "; ".join(formats))
        fields["own_conditions"]["maxItems"] = len(own)
    fields["addressed_to"] = {"type": "string", "enum": [*ids, "everyone"],
                              "description": "Точный player_id; обращение ко всем — everyone"}
    fields["vote"] = {"type": "string", "enum": ["none"]}
    return schema


def decode_player_turn_input(payload: dict, levers_config: list[dict] | None = None) -> dict:
    """Детерминированный перевод явно заданных действий во внутренний контракт."""
    wire = PlayerTurnInput.model_validate(payload)

    conditions = {lever["id"]: lever for lever in (levers_config or [])}

    def value_json(text, path, lever_id):
        condition = conditions.get(lever_id, {})
        if condition.get("type") == "bool":
            aliases = {"true": True, "false": False, "да": True, "нет": False,
                       "включить": True, "выключить": False}
            normalized = text.strip().lower()
            if normalized in aliases:
                return aliases[normalized]
        # Это явный выбор из enum строкового условия, без дополнительного
        # JSON-кодирования. Произвольные строки и значения других типов не угадываем.
        if condition.get("type") == "str":
            allowed = condition.get("allowed", [])
            if text in allowed:
                return text
            # У процентного enum запись числа без знака процента однозначна.
            if text.isdecimal() and f"{text}%" in allowed:
                return f"{text}%"
        try:
            value = json.loads(text)
        except ValueError as exc:
            allowed = condition.get("allowed")
            hint = f"; допустимые строки: {allowed}" if condition.get("type") == "str" else ""
            raise ValueError(f"{path}.value_json: неверное значение {text!r} условия {lever_id}{hint}") from exc
        if condition.get("type") == "str" and type(value) is int and f"{value}%" in condition.get("allowed", []):
            return f"{value}%"
        return value

    own_levers = {}
    for index, condition in enumerate(wire.own_conditions):
        value = value_json(condition.value_json, f"own_conditions.{index}", condition.lever_id)
        if condition.lever_id in own_levers:
            previous = own_levers[condition.lever_id]
            if type(previous) is type(value) and previous == value:
                continue
            raise ValueError(f"own_conditions.{index}.lever_id: повторное изменение одного условия")
        own_levers[condition.lever_id] = value
    return {"speech": wire.speech,
            "own_contribution_millions": (wire.own_contribution.amount_millions
                                           if wire.own_contribution.action == "set" else None),
            "own_levers": own_levers,
            "addressed_to": None if wire.addressed_to == "everyone" else wire.addressed_to,
            "vote": None if wire.vote == "none" else wire.vote}


def normalize_player_turn(payload: dict, player_ids: dict,
                          audit: list[dict] | None = None,
                          levers_config: list[dict] | None = None,
                          voting: bool = False) -> tuple[dict, list[dict]]:
    """Только однозначные преобразования; суммы и смысл действий не исправляются."""
    if not isinstance(payload, dict):
        raise ValueError("PlayerTurn должен быть JSON-объектом")
    if voting:
        vote = PlayerVoteInput.model_validate(payload)
        return {"speech": vote.speech, "own_contribution_millions": None,
                "own_levers": {}, "addressed_to": None, "vote": vote.vote}, [] if audit is None else audit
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

    if any(key in normalized for key in ("own_contribution", "own_conditions")):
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
        normalized = decode_player_turn_input(normalized, levers_config)
        changes.append({"field": "$", "operation": "decode_player_turn_input"})

    for key in ("own_contribution_millions", "addressed_to", "vote"):
        nullable(normalized, key, key)
    player_reference(normalized, "addressed_to", "addressed_to", everyone=True)
    return normalized, changes


def player_turn_examples(player_ids: dict, levers_config: list[dict], voting: bool,
                         speaker: str | None = None, discussion: bool = False) -> str:
    """Компактный образец синтаксиса без навязывания решений."""
    empty = {"speech": "Позиция участника.",
             "own_contribution": {"action": "unchanged", "amount_millions": 0},
             "own_conditions": [],
             "addressed_to": "everyone", "vote": "none"}
    if voting or discussion:
        empty["vote"] = "abstain"
        if discussion:
            empty["vote"] = "none"
        return "ПРИМЕР ФОРМАТА (не копируй решение): " + json.dumps(empty, ensure_ascii=False)
    return "ПРИМЕР ФОРМАТА (не копируй решение): " + json.dumps(empty, ensure_ascii=False)
