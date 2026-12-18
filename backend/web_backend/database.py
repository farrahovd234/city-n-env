"""PostgreSQL storage for accounts and archived game snapshots."""

from hashlib import sha256
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool


class Database:
    def __init__(self, dsn):
        self.pool = ConnectionPool(
            dsn, min_size=1, max_size=8, open=False, kwargs={"row_factory": dict_row}
        )

    def start(self):
        self.pool.open(wait=True)
        with self.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(66186317)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY)"
            )
            migrations = Path(__file__).with_name("migrations")
            for path in sorted(migrations.glob("*.sql")):
                applied = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = %s", (path.stem,)
                ).fetchone()
                if not applied:
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute(
                        "INSERT INTO schema_migrations VALUES (%s)", (path.stem,)
                    )
            conn.execute(
                """
                UPDATE games SET snapshot = snapshot || %s
                WHERE snapshot->>'status' = 'running'
                """,
                (Jsonb({
                    "status": "failed",
                    "pause_state": "none",
                    "current_role_id": None,
                    "available_actions": [],
                    "error": {
                        "code": "SERVER_RESTARTED",
                        "message": "Сервер перезапустился. Сохранённые реплики доступны в журнале.",
                    },
                }),),
            )

    def register(self, user_id, name, email, password_hash, token, expires_at):
        with self.pool.connection() as conn:
            user = conn.execute(
                """
                INSERT INTO users (id, name, email, password_hash)
                VALUES (%s, %s, %s, %s) ON CONFLICT (email) DO NOTHING
                RETURNING id, name, email
                """,
                (user_id, name, email, password_hash),
            ).fetchone()
            if user:
                self._insert_session(conn, user_id, token, expires_at)
            return user

    def credentials(self, email):
        with self.pool.connection() as conn:
            return conn.execute(
                "SELECT id, name, email, password_hash FROM users WHERE email = %s",
                (email,),
            ).fetchone()

    @staticmethod
    def _insert_session(conn, user_id, token, expires_at):
        conn.execute("DELETE FROM auth_sessions WHERE expires_at <= now()")
        conn.execute(
            "INSERT INTO auth_sessions (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
            (sha256(token.encode()).digest(), user_id, expires_at),
        )

    def insert_session(self, user_id, token, expires_at):
        with self.pool.connection() as conn:
            self._insert_session(conn, user_id, token, expires_at)

    def account(self, token):
        with self.pool.connection() as conn:
            return conn.execute(
                """
                SELECT users.id, users.name, users.email FROM auth_sessions
                JOIN users ON users.id = auth_sessions.user_id
                WHERE token_hash = %s AND expires_at > now()
                """,
                (sha256(token.encode()).digest(),),
            ).fetchone()

    def logout(self, token):
        with self.pool.connection() as conn:
            conn.execute(
                "DELETE FROM auth_sessions WHERE token_hash = %s",
                (sha256(token.encode()).digest(),),
            )

    def save_game(self, owner_id, snapshot):
        snapshot = snapshot.copy()
        messages = snapshot.pop("messages")
        with self.pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO games (id, user_id, snapshot, messages)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET snapshot = EXCLUDED.snapshot, messages = EXCLUDED.messages
                WHERE games.user_id = EXCLUDED.user_id
                """,
                (snapshot["game_id"], owner_id, Jsonb(snapshot), Jsonb(messages)),
            )

    def game(self, owner_id, game_id):
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT snapshot, messages FROM games WHERE user_id = %s AND id = %s",
                (owner_id, game_id),
            ).fetchone()
            return {**row["snapshot"], "messages": row["messages"]} if row else None

    def games(self, owner_id):
        with self.pool.connection() as conn:
            return conn.execute(
                """
                SELECT id AS game_id, created_at, snapshot->>'status' AS status,
                    jsonb_array_length(messages) AS message_count
                FROM games WHERE user_id = %s ORDER BY created_at DESC, id DESC
                """,
                (owner_id,),
            ).fetchall()
