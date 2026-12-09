"""Shared deterministic helpers for City N QA modules."""

import asyncio
import json

import httpx

from test_consequences_model import ADMIN, HOLDING, MLN, NGO, REGION, RESIDENTS, ROLES
from test_web_api import PAUSE, is_voting_request


__all__ = [
    "ADMIN",
    "HOLDING",
    "MLN",
    "NGO",
    "REGION",
    "RESIDENTS",
    "ROLES",
    "FastGameClock",
    "assert_player_turn_schema",
    "tool_reply_for",
]


class FastGameClock:
    """Drop provider pacing/retry sleep in the engine while keeping loop yields intact."""

    def __getattr__(self, name):
        return getattr(asyncio, name)

    @staticmethod
    async def sleep(_seconds):
        await PAUSE(0)


def tool_reply_for(tool_name: str, payload: dict) -> httpx.Response:
    """Build a synthetic Chat Completions function-calling response for any tool name."""
    return httpx.Response(
        200,
        json={
            "id": "qa-fixture",
            "object": "chat.completion",
            "created": 0,
            "model": "qa-fixture",
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "qa-fixture",
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "arguments": json.dumps(payload, ensure_ascii=False),
                        },
                    }],
                },
            }],
        },
    )


def assert_player_turn_schema(body: dict) -> tuple[str, bool]:
    """Validate that an LLM request exposes only PlayerTurn with the expected vote enum."""
    tools = body.get("tools") or []
    assert len(tools) == 1, tools
    tool = tools[0]["function"]
    assert tool["name"] == "PlayerTurn", tool["name"]
    voting = is_voting_request(body)
    vote_enum = tool["parameters"]["properties"]["vote"]["enum"]
    expected_enum = ["for", "against", "abstain"] if voting else ["none"]
    assert vote_enum == expected_enum, vote_enum
    return body["model"], voting
