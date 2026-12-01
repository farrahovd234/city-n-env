"""Repeat fixed questionnaire scenarios through the public API with a live model."""

import asyncio
from contextvars import ContextVar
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

from negotiation_game.bargaining import priority_request
from negotiation_game.engine import NegotiationEngine
from negotiation_game.rules import is_owner
from negotiation_game.schemas import speech_key
from negotiation_game.voice import PROFANITY
from web_backend.app import create_app
from web_backend.scenario import CONFIG


FIXTURES = Path(__file__).with_name("live_cases.json")
BACKEND = FIXTURES.parent.parent
PHASES = ("positions", "negotiation", "amendments")


def provider_config():
    settings = {**dotenv_values(BACKEND / ".env"), **os.environ}
    url = settings.get("CITY_N_LLM_BASE_URL")
    if url:
        return url, settings.get("CITY_N_LLM_MODEL") or CONFIG["model"], settings.get("CITY_N_LLM_API_KEY") or "local"
    proxy = {**dotenv_values(BACKEND / "gpt2giga.env"), **os.environ}
    if not proxy.get("GPT2GIGA_API_KEY") and not (BACKEND / "gpt2giga.env").is_file():
        raise ValueError("Для живых проверок запустите gpt2giga или задайте CITY_N_LLM_BASE_URL.")
    port = proxy.get("GPT2GIGA_PORT") or "8090"
    return f"http://127.0.0.1:{port}/v1", proxy.get("GIGACHAT_MODEL") or CONFIG["model"], proxy.get("GPT2GIGA_API_KEY") or "local"


def capture_engine(engine, result):
    previous = engine._debug_initial_state
    owners = {item["id"]: item["owner"] for item in getattr(engine, "_live_levers", [])}
    turns, violations = [], []
    for entry in result["history"]:
        turn, speaker, current = entry["turn"], entry["speaker"], entry["state"]
        for name, player in current["players"].items():
            pledge = player["contribution"] or 0
            limit = min(player["max_budget"] - player["spent_on_levers"], player["contribution_cap"])
            if round(pledge * 100) > round(limit * 100):
                violations.append(f"Ход {turn}: превышен бюджет")
            if name != speaker and pledge != (previous["players"][name]["contribution"] or 0):
                violations.append(f"Ход {turn}: изменён чужой взнос")
        for key, value in current["levers"].items():
            if value != previous["levers"].get(key) and not is_owner(owners[key], speaker):
                violations.append(f"Ход {turn}: изменено чужое условие {key}")
        if entry["phase"] != 3:
            action = entry["action"]
            status = action.get("status")
            if status == "position_preserved" and current != previous:
                violations.append(f"Ход {turn}: резервная реплика изменила протокол")
            incoming = priority_request(previous, speaker)
            response = None
            if incoming:
                response = next(
                    (item for item in action.get("applied", [])
                     if item["kind"] == "DEMAND_RESPONSE" and item["demand_id"] == incoming["id"]), None
                )
            request = {key: incoming[key] for key in ("id", "from", "demand_type", "lever_id")} if incoming else None
            turns.append({"turn": turn, "status": status, "discussion": action.get("discussion"),
                          "incoming_request": request,
                          "formal_response": response["decision"] if response else None})
        previous = current
    calls = engine._debug_calls
    errors = [call.get("error", "") for call in calls] + [result.get("error") or ""]
    return {
        "turns": turns,
        "violations": violations,
        "vote_explanations": {vote["player"]: vote["comment"] for vote in result.get("voting_summary", {}).get("records", [])},
        "successful_model_requests": sum("response" in call for call in calls),
        "rejected_model_answers": sum(bool(call.get("validation_error")) for call in calls),
        "provider_errors": sorted(set(re.findall(r"\b(?:401|402|403|429|500|502|503|504)\b", "\n".join(errors)))),
    }


async def play(client, case, defaults, audit):
    async def post(url, **headers):
        return (await client.post(url, headers={"Idempotency-Key": uuid4().hex, **headers})).raise_for_status()

    created = await post("/api/v1/games")
    path = created.headers["Location"]
    settings = {"mode": case.get("mode", "manual")}
    if settings["mode"] == "manual":
        changes = case.get("changes", {})
        settings["answers"] = {role: {**answers, **changes.get(role, {})} for role, answers in defaults.items()}
    saved = (await client.put(f"{path}/settings", json=settings)).raise_for_status().json()
    await post(f"{path}/start", **{"X-Settings-Revision": str(saved["last_event_id"])})
    while (snapshot := (await client.get(path)).raise_for_status().json())["status"] == "running":
        await asyncio.sleep(1)

    violations = audit.get("violations", []).copy()
    row = {"status": snapshot["status"], "issues": violations, "engine": audit}
    if snapshot["status"] != "completed":
        violations.append((snapshot["error"] or {}).get("code") or snapshot["status"])
        return row

    messages = snapshot["messages"]
    expected_order = [(phase, role) for phase in PHASES for role in defaults]
    if [(msg["phase"], msg["role_id"]) for msg in messages] != expected_order:
        violations.append("Нарушена последовательность 15 реплик")
    if len({msg["message_id"] for msg in messages}) != 15 or any(msg.get("skipped") for msg in messages):
        violations.append("Есть пропуск или повтор ID реплики")
    tokens = [speech_key(msg["content"]) for msg in messages]
    if any(not words for words in tokens) or len(set(tokens)) != len(tokens):
        violations.append("Есть пустые реплики или дословные повторы")
    near_duplicates = [
        [left + 1, right + 1] for right, words in enumerate(tokens)
        for left, earlier in enumerate(tokens[:right]) if min(len(words), len(earlier)) >= 10
        and SequenceMatcher(None, earlier, words, autojunk=False).ratio() >= 0.82
    ]
    for msg, words in zip(messages, tokens):
        if msg["role_id"] in case.get("coarse_roles", []) and PROFANITY.isdisjoint(words):
            violations.append(f"Не соблюдён заданный тон в {msg['message_id']}")

    protocol = snapshot["protocol_status"]
    ballot = {vote["role_id"]: vote["vote"] for vote in snapshot["vote_summary"]["votes"]}
    items = {item["item_id"]: item for item in snapshot["protocol"]["items"]}
    funding = items["project_funding"]["funding"]
    pledges = sum(round(entry["amount_rub"] * 100) for entry in funding)
    target = round(snapshot["scenario"]["total_cost_rub"] * 100)
    passed = ballot.keys() == defaults.keys() and set(ballot.values()) == {"for"} and pledges >= target
    if ballot.keys() != defaults.keys() or (protocol == "accepted") != passed:
        violations.append("Решение не соответствует голосам и финансированию")
    if protocol != case["expected_protocol"]:
        violations.append(f"Ожидался протокол {case['expected_protocol']}, получен {protocol}")
    for role in case.get("expected_against", []):
        if ballot.get(role) != "against":
            violations.append(f"Роль {role} не проголосовала против")
    result = snapshot["result"]
    if not result or not result["herald_text"] or not result["outcome_title"] or not result["image_url"]:
        violations.append("Отсутствует газета или иллюстрация")
    elif (await client.get(result["image_url"])).status_code != 200:
        violations.append("Иллюстрация недоступна")

    rows = audit.get("turns", [])
    if len(rows) != 15:
        violations.append("Неполная запись о действиях агентов")
    if not audit.get("successful_model_requests"):
        violations.append("Нет успешных запросов к живой модели")
    requested_topics = {
        role: any(msg["role_id"] == role and entry["discussion"] == topic
                  for msg, entry in zip(messages, rows))
        for role, topic in case.get("expected_discussion", {}).items()
    }
    for role, announced in requested_topics.items():
        if not announced:
            violations.append(f"Роль {role} не озвучила заданное условие до голосования")
    row.update(protocol=protocol, votes=ballot, pledged_rub=pledges / 100,
               conditions={name: item["value"] for name, item in items.items() if item.get("value") is not None},
               outcome=result["outcome_title"] if result else None, messages=messages,
               near_duplicates=near_duplicates, fallback_turns=[entry["turn"] for entry in rows
                                                                  if entry["status"] == "position_preserved"],
               questionnaire_responses=[entry["turn"] for entry in rows if entry["status"] == "questionnaire_response"],
               requested_topics=requested_topics)
    return row


async def run_live_checks(repeats):
    url, model_name, key = provider_config()
    fixtures = json.loads(FIXTURES.read_text(encoding="utf-8"))
    audit_context = ContextVar("qa_audit")
    original_run = NegotiationEngine.run_game

    async def record_run(engine, *args, **kwargs):
        result = await original_run(engine, *args, **kwargs)
        audit_context.get().update(capture_engine(engine, result))
        return result

    def model_factory(role_id, temperature):
        return ChatOpenAI(base_url=url, model=model_name, temperature=temperature, api_key=key, max_retries=0)

    async def check(app, case, replay):
        audit = {}
        token = audit_context.set(audit)
        start = monotonic()
        try:
            async with asyncio.timeout(600), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://qa.test"
            ) as client:
                row = await play(client, case, fixtures["answers"], audit)
        except (TimeoutError, httpx.HTTPStatusError) as exc:
            detail = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else "Истекло время партии"
            row = {"issues": [detail], "engine": audit}
        finally:
            audit_context.reset(token)
        row.update(case=case["id"], replay=replay, seconds=round(monotonic() - start, 1))
        status = ", ".join(row["issues"]) if row["issues"] else row["outcome"]
        print(f"  {case['id']} · {replay}/{repeats} · {status} · {row['seconds']} c", flush=True)
        return row

    print(f"Живые партии · {model_name} · {len(fixtures['cases']) * repeats}", flush=True)
    rows = []
    with TemporaryDirectory(prefix="city-n-qa-live-") as directory, patch.object(NegotiationEngine, "run_game", record_run):
        app = create_app(runs_dir=directory, model_factory=model_factory, embedding_base_url="", images=True)
        async with app.router.lifespan_context(app):
            cases = fixtures["cases"]
            for replay in range(1, repeats + 1):
                for offset in range(0, len(cases), 3):
                    batch = await asyncio.gather(*(check(app, case, replay) for case in cases[offset:offset + 3]))
                    rows.extend(batch)
                    if any(set(row["engine"].get("provider_errors", [])) & {"401", "402", "403"} for row in batch):
                        return {"model": model_name, "parties": rows,
                                "error": "Провайдер отказал в авторизации или доступе к модели."}
    return {"model": model_name, "parties": rows}
