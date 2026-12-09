"""Run clean questionnaire scenarios through the HTTP API against a live model."""

import asyncio
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from dotenv import dotenv_values
import httpx
from langchain_openai import ChatOpenAI

from consequences_model.catalog import MODEL_VERSION, OUTCOMES
from negotiation_game.engine import NegotiationEngine
from negotiation_game.rules import contribution_limit, is_owner
from web_backend.__main__ import LOCAL_HOST, listening, start_proxy
from web_backend.app import create_app
from web_backend.questionnaires import vote_objections
from web_backend.scenario import CONFIG, game_settings


FIXTURES = Path(__file__).with_name("live_cases.json")
BACKEND = FIXTURES.parent.parent
JOURNAL_PROVENANCE = "Наблюдение по журналу."
VALID_VOTES = {"for", "against", "abstain"}
OUTCOME_NAMES = {item["name"] for item in OUTCOMES.values()}
NEAR_DUPLICATE_RATIO = 0.82


@dataclass(frozen=True)
class ProxyConfig:
    env_path: Path
    host: str
    port: int


@dataclass(frozen=True)
class ProviderConfig:
    url: str
    model_name: str
    api_key: str
    proxy: ProxyConfig | None = None


def provider_config() -> ProviderConfig:
    settings = {**dotenv_values(BACKEND / ".env"), **os.environ}
    url = settings.get("CITY_N_LLM_BASE_URL")
    if url:
        return ProviderConfig(
            url=url,
            model_name=settings.get("CITY_N_LLM_MODEL") or CONFIG["model"],
            api_key=settings.get("CITY_N_LLM_API_KEY") or "local",
        )
    proxy_path = BACKEND / "gpt2giga.env"
    proxy = {**dotenv_values(proxy_path), **os.environ}
    if not proxy.get("GPT2GIGA_API_KEY") and not proxy_path.is_file():
        raise ValueError("Для живых проверок запустите gpt2giga или задайте CITY_N_LLM_BASE_URL.")
    host = proxy.get("GPT2GIGA_HOST") or LOCAL_HOST
    port = int(proxy.get("GPT2GIGA_PORT") or 8090)
    url_host = f"[{host}]" if ":" in host else host
    return ProviderConfig(
        url=f"http://{url_host}:{port}/v1",
        model_name=proxy.get("GIGACHAT_MODEL") or CONFIG["model"],
        api_key=proxy.get("GPT2GIGA_API_KEY") or "local",
        proxy=ProxyConfig(env_path=proxy_path, host=host, port=port),
    )


def _expected_sequence(scenario: dict) -> list[tuple[str, str]]:
    roles = scenario["role_order"]
    bargaining_turns = scenario["max_bargaining_turns"]
    return (
        [("positions", role) for role in roles]
        + [("negotiation", roles[index % len(roles)]) for index in range(bargaining_turns)]
        + [("amendments", role) for role in roles]
    )


def capture_engine(engine: NegotiationEngine, result: dict) -> dict:
    debug = result.get("debug") or {}
    previous = debug.get("initial_state")
    owners = {item["id"]: item["owner"] for item in getattr(engine, "_live_levers", [])}
    turns, violations = [], []
    for entry in result.get("history", []):
        turn, speaker, current = entry["turn"], entry["speaker"], entry["state"]
        for name, player in current["players"].items():
            pledge = player["contribution"] or 0
            limit = contribution_limit(player)
            if limit is None:
                limit = max(0.0, player["max_budget"] - player["spent_on_levers"])
            if round(pledge * 100) > round(limit * 100):
                violations.append(f"Ход {turn}: превышен бюджет ({name})")
            if name != speaker and pledge != (previous["players"][name]["contribution"] or 0):
                violations.append(f"Ход {turn}: изменён чужой взнос ({name})")
        for key, value in current["levers"].items():
            if value != previous["levers"].get(key) and not is_owner(owners[key], speaker):
                violations.append(f"Ход {turn}: изменено чужое условие {key}")
        if entry["phase"] != 3:
            action = entry["action"]
            status = action.get("status")
            if status == "position_preserved" and current != previous:
                violations.append(f"Ход {turn}: резервная реплика изменила протокол")
            turns.append({
                "turn": turn,
                "phase": entry["phase"],
                "speaker": speaker,
                "status": status,
                "applied_count": len(action.get("applied", [])),
                "addressed_to": entry.get("target"),
            })
        previous = current

    calls = debug.get("calls", [])
    errors = [call.get("error", "") for call in calls] + [result.get("error") or ""]
    return {
        "turns": turns,
        "violations": violations,
        "final_state": result.get("state"),
        "vote_explanations": {
            vote["player"]: vote["comment"]
            for vote in result.get("voting_summary", {}).get("records", [])
        },
        "content_filter_calls": [
            {"phase": call["phase"], "turn": call["turn"], "player": call["player"], "reason": call["content_filter"]}
            for call in calls
            if call.get("content_filter")
        ],
        "validation_errors": [
            {"phase": call["phase"], "turn": call["turn"], "player": call["player"], "error": call["validation_error"]}
            for call in calls
            if call.get("validation_error")
        ],
        "successful_model_requests": sum("response" in call for call in calls),
        "rejected_model_answers": sum(bool(call.get("validation_error")) for call in calls),
        "provider_errors": sorted(set(re.findall(r"\b(?:401|402|403|429|500|502|503|504)\b", "\n".join(errors)))),
    }


def _speech_words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", text.casefold()))


def _check_repetitions(messages: list[dict], fallback_turns: set[int]) -> tuple[list[str], list[list[int]], list[list[int]]]:
    """Independent repetition audit (does not call engine's repeats_position)."""
    issues = []
    tokens = [_speech_words(msg["content"]) for msg in messages]
    if any(not words for words in tokens):
        issues.append("Есть пустые реплики")
    if len(set(tokens)) != len(tokens):
        issues.append("Есть дословные повторы реплик")

    own_near, other_near = [], []
    for right, current in enumerate(messages):
        if int(current["turn_id"]) in fallback_turns:
            continue
        right_words = tokens[right]
        for left, earlier in enumerate(messages[:right]):
            if int(earlier["turn_id"]) in fallback_turns:
                continue
            left_words = tokens[left]
            if min(len(right_words), len(left_words)) < 10:
                continue
            matcher = SequenceMatcher(None, left_words, right_words, autojunk=False)
            ratio = matcher.ratio()
            block = matcher.find_longest_match().size
            same_role = current["role_id"] == earlier["role_id"]
            if ratio >= NEAR_DUPLICATE_RATIO or (block >= 12 and block * 2 >= len(right_words)):
                (own_near if same_role else other_near).append([left + 1, right + 1])
                kind = "самоповтор" if same_role else "повтор чужой реплики"
                issues.append(f"Обнаружен {kind} ({ratio:.0%}): реплики {left + 1} и {right + 1}")
    return issues, own_near, other_near


async def _check_assistant(client: httpx.AsyncClient, path: str, role_id: str, own_count: int) -> tuple[dict, list[str]]:
    issues = []
    analysis_resp = await client.post(
        f"{path}/analysis",
        json={"role_id": role_id, "complete_from_journal": True},
        headers={"Idempotency-Key": uuid4().hex},
    )
    if analysis_resp.status_code != 200:
        issues.append(f"Помощник вернул HTTP {analysis_resp.status_code}")
        return {"role_id": role_id, "status_code": analysis_resp.status_code}, issues
    analysis = analysis_resp.json()
    findings = analysis["findings"]
    if len(findings) != own_count or analysis["missing_message_ids"]:
        issues.append(f"Помощник разобрал {len(findings)} из {own_count} реплик роли {role_id}")
    journal_fallbacks = sum(item["observation"].startswith(JOURNAL_PROVENANCE) for item in findings)

    review_resp = await client.get(f"{path}/analysis/questionnaire/{role_id}")
    if review_resp.status_code != 200:
        issues.append(f"Обзор анкеты роли {role_id} вернул HTTP {review_resp.status_code}")
        return {
            "role_id": role_id,
            "findings": len(findings),
            "journal_fallbacks": journal_fallbacks,
            "questionnaire_status_code": review_resp.status_code,
        }, issues
    review = review_resp.json()
    if not review.get("items"):
        issues.append(f"Обзор анкеты роли {role_id} пуст")
    return {
        "role_id": role_id,
        "findings": len(findings),
        "journal_fallbacks": journal_fallbacks,
        "verdicts": [item["verdict"] for item in findings],
        "questionnaire_items": len(review["items"]),
    }, issues


async def play(client: httpx.AsyncClient, case: dict, defaults: dict, audit: dict) -> dict:
    async def post(url, **headers):
        return (await client.post(url, headers={"Idempotency-Key": uuid4().hex, **headers})).raise_for_status()

    created = await post("/api/v1/games")
    path = created.headers["Location"]
    changes = case.get("changes", {})
    settings = {
        "mode": "manual",
        "answers": {role: {**answers, **changes.get(role, {})} for role, answers in defaults.items()},
    }
    saved = (await client.put(f"{path}/settings", json=settings)).raise_for_status().json()
    await post(f"{path}/start", **{"X-Settings-Revision": str(saved["last_event_id"])})
    while (snapshot := (await client.get(path)).raise_for_status().json())["status"] == "running":
        await asyncio.sleep(1)

    violations = audit.get("violations", []).copy()
    final_state = audit.pop("final_state", None)
    party = {"status": snapshot["status"], "issues": violations, "engine": audit}
    if snapshot["status"] != "completed":
        violations.append((snapshot["error"] or {}).get("code") or snapshot["status"])
        return party

    messages = snapshot["messages"]
    roles = snapshot["scenario"]["role_order"]
    max_bargaining = snapshot["scenario"]["max_bargaining_turns"]
    max_count = snapshot["scenario"]["max_dialogue_messages"]
    min_count = len(roles) * 2 + min(max_bargaining, len(roles) * 2)
    unique_ids = len({msg["message_id"] for msg in messages})
    if not (min_count <= len(messages) <= max_count) or unique_ids != len(messages):
        violations.append(f"Ожидалось от {min_count} до {max_count} уникальных реплик, получено {len(messages)}")
    if any(msg.get("skipped") for msg in messages):
        violations.append("Есть пропущенные реплики")
    if game_settings()["bargaining_order"] == "round_robin" and len(messages) == max_count:
        expected_order = _expected_sequence(snapshot["scenario"])
        if [(msg["phase"], msg["role_id"]) for msg in messages] != expected_order:
            violations.append("Нарушена последовательность раундов и ролей")

    turns = audit.get("turns", [])
    if len(turns) != len(messages):
        violations.append("Неполная запись о действиях агентов")
    if not audit.get("successful_model_requests"):
        violations.append("Нет успешных запросов к живой модели")

    fallback_turns = [entry["turn"] for entry in turns if entry["status"] == "position_preserved"]
    rep_issues, own_near, other_near = _check_repetitions(messages, set(fallback_turns))
    violations.extend(rep_issues)

    protocol_status = snapshot["protocol_status"]
    summary = snapshot["vote_summary"]
    ballot = {vote["role_id"]: vote["vote"] for vote in summary["votes"]}
    items = {item["item_id"]: item for item in snapshot["protocol"]["items"]}
    funding = items["project_funding"]["funding"]
    pledges_kopecks = sum(round(entry["amount_rub"] * 100) for entry in funding)
    target_kopecks = round(snapshot["scenario"]["total_cost_rub"] * 100)
    deficit_kopecks = max(0, target_kopecks - pledges_kopecks)

    expected_roles = set(snapshot["scenario"]["role_order"])
    votes_for = sum(vote == "for" for vote in ballot.values())
    votes_against = sum(vote == "against" for vote in ballot.values())
    votes_abstain = sum(vote == "abstain" for vote in ballot.values())
    majority = (len(expected_roles) // 2) + 1
    passed = ballot.keys() == expected_roles and set(ballot.values()) <= VALID_VOTES and votes_for >= majority
    if (
        ballot.keys() != expected_roles
        or not set(ballot.values()) <= VALID_VOTES
        or [summary["for"], summary["against"], summary["abstain"]] != [votes_for, votes_against, votes_abstain]
        or (protocol_status == "accepted") != passed
    ):
        violations.append("Решение не соответствует правилу большинства (≥ 3 из 5)")

    if final_state is not None:
        answers_map = {role["role_id"]: role["answers"] for role in snapshot["settings"]["roles"]}
        for role_id, answers in answers_map.items():
            objections = vote_objections(role_id, answers, final_state)
            if objections and ballot.get(role_id) != "against":
                violations.append(f"Роль {role_id} не проголосовала против при нарушении красной линии")

    if "expected_protocol" in case and protocol_status != case["expected_protocol"]:
        violations.append(f"Ожидался протокол {case['expected_protocol']}, получен {protocol_status}")
    if case.get("expected_deficit") and deficit_kopecks <= 0:
        violations.append("Ожидался дефицит сметы, но смета покрыта полностью")
    if (min_against := case.get("expected_min_against")) and votes_against < min_against:
        violations.append(f"Ожидалось не менее {min_against} голосов против, получено {votes_against}")

    result = snapshot["result"]
    if (
        not result
        or result.get("model_version") != MODEL_VERSION
        or not result.get("herald_text")
        or result.get("outcome_title") not in OUTCOME_NAMES
        or not result.get("image_url")
    ):
        violations.append("Отсутствует газета, иллюстрация или актуальная версия модели последствий")
    elif (await client.get(result["image_url"])).status_code != 200:
        violations.append("Иллюстрация недоступна")

    assistant_report = None
    if analyze_role := case.get("analyze_role"):
        own_count = sum(msg["role_id"] == analyze_role and not msg.get("skipped") for msg in messages)
        assistant_report, assistant_issues = await _check_assistant(client, path, analyze_role, own_count)
        violations.extend(assistant_issues)

    content_filter_calls = audit.get("content_filter_calls", [])
    party.update(
        protocol=protocol_status,
        votes=ballot,
        pledged_rub=pledges_kopecks / 100,
        deficit_rub=deficit_kopecks / 100,
        conditions={name: item["value"] for name, item in items.items() if item.get("value") is not None},
        outcome=result["outcome_title"] if result else None,
        executed_rub=result["executed_rub"] if result else None,
        commissioning_month=result["commissioning_month"] if result else None,
        messages=messages,
        own_near_duplicates=own_near,
        other_near_duplicates=other_near,
        fallback_turns=fallback_turns,
        content_filter_triggered=bool(content_filter_calls),
        content_filter_calls=content_filter_calls,
        assistant=assistant_report,
    )
    return party


async def run_live_checks(repeats: int, *, launch_gigachat: bool = False) -> dict:
    provider = provider_config()
    fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
    audit_context: ContextVar[dict] = ContextVar("qa_audit")
    original_run = NegotiationEngine.run_game

    async def record_run(engine, *args, **kwargs):
        result = await original_run(engine, *args, **kwargs)
        audit_context.get().update(capture_engine(engine, result))
        return result

    def model_factory(role_id, temperature):
        return ChatOpenAI(
            base_url=provider.url,
            model=provider.model_name,
            temperature=temperature,
            api_key=provider.api_key,
            max_retries=0,
        )

    async def check(app, case, replay):
        audit = {}
        token = audit_context.set(audit)
        start = monotonic()
        try:
            async with asyncio.timeout(600), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://qa.test"
            ) as client:
                party = await play(client, case, fixtures["answers"], audit)
        except (TimeoutError, httpx.HTTPStatusError) as exc:
            detail = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else "Истекло время партии"
            party = {"issues": [detail], "engine": audit}
        finally:
            audit_context.reset(token)
        party.update(case=case["id"], replay=replay, seconds=round(monotonic() - start, 1))
        status = ", ".join(party["issues"]) if party["issues"] else f"{party['outcome']} ({party['protocol']})"
        print(f"  {case['id']} · {replay}/{repeats} · {status} · {party['seconds']} c", flush=True)
        return party

    proxy_cm = nullcontext()
    if launch_gigachat and provider.proxy is not None:
        if not listening(provider.proxy.host, provider.proxy.port):
            proxy_cm = start_proxy(provider.proxy.env_path)

    print(f"Живые партии · {provider.model_name} · {len(fixtures['cases']) * repeats}", flush=True)
    parties = []
    with (
        proxy_cm,
        TemporaryDirectory(prefix="city-n-qa-live-") as directory,
        patch.object(NegotiationEngine, "run_game", record_run),
    ):
        app = create_app(runs_dir=directory, model_factory=model_factory, embedding_base_url="", images=True)
        async with app.router.lifespan_context(app):
            for replay in range(1, repeats + 1):
                for case in fixtures["cases"]:
                    party = await check(app, case, replay)
                    parties.append(party)
                    if set(party["engine"].get("provider_errors", [])) & {"401", "402", "403"}:
                        return {
                            "model": provider.model_name,
                            "parties": parties,
                            "error": "Провайдер отказал в авторизации или доступе к модели.",
                        }
    return {"model": provider.model_name, "parties": parties}
