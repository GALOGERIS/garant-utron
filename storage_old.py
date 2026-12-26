from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Storage:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    display_name TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS users_username_idx
                    ON users(username COLLATE NOCASE);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL DEFAULT 'awaiting_role',
                    requester_id INTEGER NOT NULL,
                    buyer_id INTEGER NOT NULL,
                    seller_id INTEGER NOT NULL,
                    amount TEXT,
                    currency TEXT,
                    fee_percent TEXT,
                    fee_amount TEXT,
                    payout_amount TEXT,
                    payment_method TEXT,
                    buyer_terms_confirmed INTEGER NOT NULL DEFAULT 0,
                    seller_terms_confirmed INTEGER NOT NULL DEFAULT 0,
                    buyer_was_admin INTEGER NOT NULL DEFAULT 0,
                    seller_was_admin INTEGER NOT NULL DEFAULT 0,
                    previous_permissions_json TEXT,
                    status_message_id INTEGER,
                    admin_message_id INTEGER,
                    stage_updated_at TEXT,
                    last_reminder_at TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    payment_details_shown_at TEXT,
                    payment_message_id INTEGER,
                    buyer_payment_sent_at TEXT,
                    paid_at TEXT,
                    seller_transfer_confirmed INTEGER NOT NULL DEFAULT 0,
                    buyer_receipt_confirmed INTEGER NOT NULL DEFAULT 0,
                    seller_paid_at TEXT,
                    completed_at TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS deals_one_active_idx
                    ON deals(status) WHERE status IN ('active', 'dispute');

                CREATE TABLE IF NOT EXISTS deal_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    deal_id INTEGER NOT NULL REFERENCES deals(id),
                    actor_id INTEGER,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                """
            )
            existing = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(deals)").fetchall()
            }
            migrations = {
                "admin_message_id": "INTEGER",
                "stage_updated_at": "TEXT",
                "last_reminder_at": "TEXT",
                "payment_details_shown_at": "TEXT",
                "payment_message_id": "INTEGER",
                "buyer_payment_sent_at": "TEXT",
                "seller_transfer_confirmed": "INTEGER NOT NULL DEFAULT 0",
                "buyer_receipt_confirmed": "INTEGER NOT NULL DEFAULT 0",
                "seller_paid_at": "TEXT",
            }
            for column, definition in migrations.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE deals ADD COLUMN {column} {definition}")

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row else None

    def register_user(self, user: dict[str, Any]) -> None:
        user_id = int(user["id"])
        username = (user.get("username") or "").lstrip("@") or None
        display_name = " ".join(
            part for part in (user.get("first_name"), user.get("last_name")) if part
        ).strip() or username or str(user_id)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO users(user_id, username, display_name, last_seen_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username=excluded.username,
                    display_name=excluded.display_name,
                    last_seen_at=excluded.last_seen_at
                """,
                (user_id, username, display_name, utc_now()),
            )

    def find_user_by_username(self, username: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (username.lstrip("@"),),
            ).fetchone()
        return self._dict(row)

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._dict(row)

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, utc_now()),
            )

    def ensure_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES (?, ?, ?)
                """,
                (key, value, utc_now()),
            )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def all_settings(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def create_deal(self, requester_id: int, buyer_id: int, seller_id: int) -> dict[str, Any]:
        default_fee = self.get_setting("default_fee", "5")
        created = utc_now()
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO deals(status, requester_id, buyer_id, seller_id, fee_percent, created_at)
                VALUES ('awaiting_role', ?, ?, ?, ?, ?)
                """,
                (requester_id, buyer_id, seller_id, default_fee, created),
            )
            deal_id = int(cursor.lastrowid)
        self.add_event(deal_id, requester_id, "deal_created")
        return self.get_deal(deal_id)  # type: ignore[return-value]

    def get_deal(self, deal_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        return self._dict(row)

    def get_active_deal(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM deals WHERE status IN ('active', 'dispute') ORDER BY id LIMIT 1"
            ).fetchone()
        return self._dict(row)

    def list_pending(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM deals WHERE status = 'pending' ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def has_open_pair(self, first_user_id: int, second_user_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM deals
                WHERE status IN ('awaiting_role', 'pending', 'active', 'dispute')
                  AND ((buyer_id = ? AND seller_id = ?) OR (buyer_id = ? AND seller_id = ?))
                LIMIT 1
                """,
                (first_user_id, second_user_id, second_user_id, first_user_id),
            ).fetchone()
        return row is not None

    def pending_count_for(self, user_id: int) -> int:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total FROM deals
                WHERE status IN ('awaiting_role', 'pending') AND requester_id = ?
                """,
                (user_id,),
            ).fetchone()
        return int(row["total"])

    def update_deal(self, deal_id: int, **fields: Any) -> dict[str, Any]:
        allowed = {
            "status", "buyer_id", "seller_id", "amount", "currency", "fee_percent",
            "fee_amount", "payout_amount", "payment_method", "buyer_terms_confirmed",
            "seller_terms_confirmed", "buyer_was_admin", "seller_was_admin",
            "previous_permissions_json", "status_message_id", "admin_message_id", "started_at",
            "stage_updated_at", "last_reminder_at",
            "payment_details_shown_at", "buyer_payment_sent_at", "paid_at",
            "payment_message_id",
            "seller_transfer_confirmed", "buyer_receipt_confirmed", "seller_paid_at",
            "completed_at",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError("Неизвестные поля сделки: " + ", ".join(sorted(unknown)))
        if not fields:
            deal = self.get_deal(deal_id)
            if not deal:
                raise KeyError(deal_id)
            return deal
        columns = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [deal_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE deals SET {columns} WHERE id = ?", values)
        deal = self.get_deal(deal_id)
        if not deal:
            raise KeyError(deal_id)
        return deal

    def add_event(
        self,
        deal_id: int,
        actor_id: int | None,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO deal_events(deal_id, actor_id, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (deal_id, actor_id, event_type, json.dumps(payload or {}, ensure_ascii=False), utc_now()),
            )

