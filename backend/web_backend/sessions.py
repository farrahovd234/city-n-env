"""In-memory state and execution control for interactive games."""

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from consequences_model.catalog import MODEL_VERSION
from consequences_model.metrics import derive_seed
from fastapi import HTTPException
from negotiation_game.engine import NegotiationEngine

from .game_contract import (
    SPEECH_PHASES,
    default_settings,
    make_protocol,
    projection,
    questionnaire_levers,
    scenario_contract,
    votes,
)
from .questionnaires import MILLION, vote_objections
from .scenario import game_profiles, resolve_scenario_id, split_game_options

logger = logging.getLogger(__name__)
SESSION_TTL = timedelta(days=7)
COOKIE = "city_n_owner"
EVENT_LIMIT = 256
EVENT_PAGE = 50
COMMAND_LIMIT = 128


def error(status, code, message, fields=()):
    return HTTPException(
        status, detail={"code": code, "message": message, "field_errors": list(fields)}
    )


def now():
    return datetime.now(timezone.utc)


class GameSession:
    def __init__(self, owner, game_id, images, *, options=None):
        self.state = {
            "game_id": game_id,
            "status": "draft",
            "phase": None,
            "pause_state": "none",
            "expires_at": (now() + SESSION_TTL).isoformat(),
            "last_event_id": 0,
            "scenario": scenario_contract(options),
            "settings": default_settings(),
            "current_role_id": None,
            "messages": [],
            "protocol": None,
            "forecast": None,
            "protocol_status": "pending",
            "vote_summary": None,
            "result": None,
            "error": None,
        }
        self.record = {
            "owner": owner,
            "events": [],
            "commands": {},
            "settings_saved": False,
            "result_input": None,
        }
        self.images = images
        self.options = options
        self.changed = asyncio.Event()
        self.in_step = False
        self.history_offset = 0
        self.save = None

    def current_scenario_id(self):
        saved = (self.state.get("settings") or {}).get("scenario_id")
        current = (self.state.get("scenario") or {}).get("scenario_id")
        return resolve_scenario_id(saved or current)

    def draft_scenario(self):
        return scenario_contract(self.options, scenario_id=self.current_scenario_id())

    def public(self):
        state = self.state
        actions = []
        if state["status"] == "draft":
            state = {**state, "scenario": self.draft_scenario()}
            actions = ["settings", "cancel"]
            if self.record.get("settings_saved"):
                actions.append("start")
        elif state["status"] == "running":
            actions = [
                "cancel",
                "pause" if state["pause_state"] == "none" else "continue",
            ]
        elif (
            state["status"] == "failed"
            and (state["error"] or {}).get("code") == "RESULT_FAILED"
            and self.record.get("result_input")
        ):
            actions = ["retry_result"]
        result = state["result"]
        if (
            state["status"] == "completed"
            and result
            and (
                result.get("model_version") != MODEL_VERSION
                or result.get("role_fates") is None
            )
            and self.record.get("result_input")
        ):
            try:
                result = self._final_projection()
            except Exception:
                logger.warning(
                    "Не удалось пересчитать сохранённую партию %s",
                    state["game_id"],
                    exc_info=True,
                )
        return {**state, "result": result, "available_actions": actions}

    def vote_objections(self, role_id, state):
        role = next(
            role
            for role in self.state["settings"]["roles"]
            if role["role_id"] == role_id
        )
        return vote_objections(role_id, role["answers"], state)

    def emit(self, kind, payload=None):
        self.state["last_event_id"] += 1
        events = self.record["events"]
        events.append(
            {
                "event_id": self.state["last_event_id"],
                "type": kind,
                "payload": payload or {},
            }
        )
        if len(events) > EVENT_LIMIT:
            del events[:-EVENT_LIMIT]
        if self.save:
            self.save(self.public())

    def event_page(self, after):
        events = self.record["events"]
        last_event_id = self.state["last_event_id"]
        oldest_cursor = events[0]["event_id"] - 1 if events else last_event_id
        if not oldest_cursor <= after <= last_event_id:
            raise error(
                409, "EVENT_CURSOR_EXPIRED", "Загрузите актуальное состояние игры."
            )
        page = [event for event in events if event["event_id"] > after][:EVENT_PAGE]
        cursor = page[-1]["event_id"] if page else after
        return {
            "events": page,
            "next_cursor": cursor,
            "has_more": cursor < self.state["last_event_id"],
        }

    def command(self, key, command, body, apply):
        fingerprint = hashlib.sha256(
            json.dumps([command, body], sort_keys=True).encode()
        ).hexdigest()
        commands = self.record["commands"]
        entry = commands.get(key)
        if entry is not None:
            if entry["fingerprint"] != fingerprint:
                raise error(
                    409, "IDEMPOTENCY_CONFLICT", "Для другой команды нужен новый ключ."
                )
            return self.public()
        response = apply()
        commands[key] = {"fingerprint": fingerprint}
        while len(commands) > COMMAND_LIMIT:
            commands.pop(next(iter(commands)))
        self.changed.set()
        return response

    async def checkpoint(self):
        self.in_step = False
        if self.state["pause_state"] == "requested":
            self.state["pause_state"] = "paused"
            self.emit("pause.changed")
        while self.state["pause_state"] == "paused":
            self.changed.clear()
            await self.changed.wait()
        self.in_step = True

    async def begin_phase(self, phase):
        await self.checkpoint()
        if phase == self.state["phase"] and self.state["current_role_id"] is None:
            return
        self.state.update(phase=phase, current_role_id=None)
        self.emit("phase.changed")

    async def begin_turn(self, role_id, turn):
        await self.checkpoint()
        self.state["current_role_id"] = role_id
        self.emit("turn.started", {"role_id": role_id, "turn_id": str(turn)})

    def record_history(self, history):
        phase = self.state["phase"]
        if phase not in SPEECH_PHASES or self.history_offset == len(history):
            return
        role_by_name = {
            role["name"]: role["id"] for role in self.state["scenario"]["roles"]
        }
        for row in history[self.history_offset :]:
            content = row["command"] or row["action"]["message"]
            if not content:
                continue
            turn = str(row["turn"])
            message = {
                "message_id": turn,
                "turn_id": turn,
                "role_id": role_by_name[row["speaker"]],
                "phase": phase,
                "content": content,
            }
            if not row["command"]:
                message["skipped"] = True
            self.state["messages"].append(message)
            self.emit("message.created", message)
        self.history_offset = len(history)

    async def prepare_protocol(self, state, profiles, total_cost, levers):
        await self.begin_phase("preparing_protocol")
        self.state["protocol"] = make_protocol(state, levers)
        await self.begin_phase("forecasting")
        scenario_id = state.get("scenario_id") or self.current_scenario_id()
        raw = {
            "status": "completed",
            "scenario_id": scenario_id,
            "state": state,
            "total_cost": total_cost,
            "players": [
                {key: value for key, value in profile.items() if key != "llm"}
                for profile in profiles
            ],
            "consensus_reached": True,
            "voting_summary": {
                "records": [
                    {"player": profile["name"], "vote": "ЗА"} for profile in profiles
                ]
            },
        }
        self.state["forecast"] = await asyncio.to_thread(
            projection,
            raw,
            self.state["protocol"]["version"],
            basis="proposed_protocol",
            images=False,
            roll_events=False,
            scenario_id=scenario_id,
        )

    def forecast_context(self):
        return ""

    def fail(self, code=None, text=None):
        if code is None:
            if self.record.get("result_input"):
                code, text = (
                    "RESULT_FAILED",
                    "Не удалось рассчитать последствия. Повторите расчёт.",
                )
            else:
                code, text = "GAME_FAILED", "Не удалось завершить игру."
        self.state.update(
            status="failed",
            error={"code": code, "message": text},
            current_role_id=None,
            pause_state="none",
        )
        self.emit("game.failed")

    def _final_projection(self):
        raw = self.record["result_input"]
        basis = (
            "accepted_protocol"
            if self.state["protocol_status"] == "accepted"
            else "no_agreement"
        )
        seed = raw.get("seed")
        if not isinstance(seed, int) or isinstance(seed, bool):
            seed = derive_seed(game_id=self.state["game_id"])
            raw["seed"] = seed
        return projection(
            raw,
            self.state["protocol"]["version"],
            basis=basis,
            images=self.images,
            seed=seed,
            roll_events=True,
            scenario_id=raw.get("scenario_id"),
        )

    async def calculate_result(self):
        await self.checkpoint()
        result = await asyncio.to_thread(self._final_projection)
        await self.checkpoint()
        self.state.update(status="completed", phase=None, result=result)
        self.emit("game.completed")

    async def play(self, factory, options, *, model_request_lock=None):
        scenario_id = self.current_scenario_id()
        settings, engine_options = split_game_options(options, scenario_id=scenario_id)
        engine = NegotiationEngine()
        for key, value in engine_options.items():
            setattr(engine, key, value)
        engine.model_request_lock = model_request_lock
        roles = self.state["settings"]["roles"]
        engine.players = game_profiles(
            {role["role_id"]: role["strategy"] for role in roles if role["strategy"]},
            factory,
            scenario_id=scenario_id,
        )
        engine.settings = settings
        engine.settings["levers"] = questionnaire_levers(scenario_id=scenario_id)
        budget_by_id = {profile["id"]: int(profile["budget"]) for profile in engine.players}
        roles = [
            {
                **role,
                "contribution_cap_rub": (
                    role["answers"]["max_money"] * MILLION
                    if "max_money" in role["answers"]
                    else budget_by_id.get(role["role_id"], 0)
                ),
            }
            for role in roles
        ]
        engine.initial_roles, engine.session = roles, self
        raw = await engine.run_game()
        if raw["status"] != "completed":
            code = {
                "preparing_protocol": "PROTOCOL_FAILED",
                "forecasting": "FORECAST_FAILED",
            }.get(self.state["phase"], "GAME_FAILED")
            self.fail(code, "Не удалось завершить текущий этап игры.")
            return
        self.record["result_input"] = {
            key: raw[key]
            for key in (
                "status",
                "state",
                "total_cost",
                "consensus_reached",
                "voting_summary",
            )
        }
        self.record["result_input"]["scenario_id"] = scenario_id
        self.record["result_input"]["players"] = [
            {key: role[key] for key in ("id", "name", "budget")}
            for role in raw["players"]
        ]
        self.record["result_input"]["seed"] = derive_seed(game_id=self.state["game_id"])
        self.state.update(
            protocol_status="accepted" if raw["consensus_reached"] else "rejected",
            vote_summary=votes(raw),
            phase="calculating_result",
            current_role_id=None,
        )
        self.emit("vote.closed")
        self.emit("phase.changed")

        await self.calculate_result()
