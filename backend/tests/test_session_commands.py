"""Unit coverage of the session command boundary without HTTP or SQLite."""

import json
import sqlite3
import unittest
from unittest.mock import Mock

from fastapi import HTTPException

from web_backend.sessions import GameSession, SessionStore


class SessionCommandTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock(spec_set=SessionStore)
        self.store.save.side_effect = json.dumps
        self.session = GameSession.create(self.store, "owner", "game", images=False)
        self.session.state.update(status="running", phase="positions")

    def change_pause(self, key, *, pause):
        command = "pause" if pause else "continue"

        def apply():
            self.session.state["pause_state"] = "paused" if pause else "none"
            self.session.emit("pause.changed")
            return self.session.public()

        return self.session.command(key, command, None, apply)

    def test_failed_write_leaves_the_snapshot_and_event_cursor_intact(self):
        self.store.save.side_effect = sqlite3.OperationalError("storage unavailable")
        with self.assertRaises(sqlite3.OperationalError):
            self.change_pause("first-pause", pause=True)

        self.assertEqual(self.session.public()["pause_state"], "none")
        self.assertEqual(self.session.event_page(0), {"events": [], "next_cursor": 0, "has_more": False})

        self.store.save.side_effect = json.dumps
        retried = self.change_pause("first-pause", pause=True)
        self.assertEqual(retried["pause_state"], "paused")
        self.assertEqual(retried["last_event_id"], 1)
        self.assertEqual([event["type"] for event in self.session.event_page(0)["events"]], ["pause.changed"])

    def test_replay_returns_original_snapshot_after_the_journal_advances(self):
        first = self.change_pause("first-pause", pause=True)
        speaker = first["scenario"]["roles"][0]["name"]
        self.session.record_history([{"turn": 1, "speaker": speaker, "command": "Обсудим смету."}])

        replay = self.change_pause("first-pause", pause=True)

        self.assertEqual(replay["last_event_id"], 1)
        self.assertEqual(replay["messages"], [])
        self.assertEqual(self.session.public()["last_event_id"], 2)
        self.assertEqual(self.session.public()["messages"][0]["content"], "Обсудим смету.")

    def test_key_reuse_for_a_different_command_preserves_the_original_state(self):
        self.change_pause("first-pause", pause=True)

        with self.assertRaises(HTTPException) as conflict:
            self.change_pause("first-pause", pause=False)

        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(conflict.exception.detail["code"], "IDEMPOTENCY_CONFLICT")
        self.assertEqual(self.session.public()["pause_state"], "paused")
        self.assertEqual(self.session.public()["last_event_id"], 1)
