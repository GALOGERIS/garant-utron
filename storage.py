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

                CREATE TABLE IF NOT EXISTS guarantor_settings (
                    guarantor_id INTEGER NOT NULL REFERENCES guarantors(user_id) ON DELETE CASCADE,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(guarantor_id, key)
                );

                CREATE TABLE IF NOT EXISTS guarantors (
                    user_id INTEGER PRIMARY KEY,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    group_chat_id INTEGER UNIQUE,
                    granted_by INTEGER,
                    granted_at TEXT NOT NULL,
                    revoked_at TEXT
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
                    completed_at TEXT,
                    assigned_guarantor_id INTEGER,
                    working_chat_id INTEGER,
                    queue_message_id INTEGER,
                    buyer_invite_link TEXT,
                    seller_invite_link TEXT,
                    invite_links_expires_at TEXT
                );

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
                "assigned_guarantor_id": "INTEGER",
                "working_chat_id": "INTEGER",
                "queue_message_id": "INTEGER",
                "buyer_invite_link": "TEXT",
                "seller_invite_link": "TEXT",
                "invite_links_expires_at": "TEXT",
            }
            for column, definition in migrations.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE deals ADD COLUMN {column} {definition}")
            # V002 permits concurrent active deals owned by different guarantors.
            # The old global index incorrectly limited the entire bot to one deal.
            conn.execute("DROP INDEX IF EXISTS deals_one_active_idx")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS deals_assigned_status_idx "
                "ON deals(assigned_guarantor_id, status)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS deals_one_active_per_guarantor_idx "
                "ON deals(assigned_guarantor_id) "
                "WHERE status IN ('active', 'dispute') AND assigned_guarantor_id IS NOT NULL"
            )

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

    def migrate_legacy_settings_to_guarantor(self, guarantor_id: int) -> None:
        """Move legacy shared settings into the original owner's private profile."""
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value, updated_at FROM settings").fetchall()
            for row in rows:
                conn.execute(
                    """INSERT OR IGNORE INTO guarantor_settings
                       (guarantor_id, key, value, updated_at) VALUES (?, ?, ?, ?)""",
                    (int(guarantor_id), str(row["key"]), str(row["value"]), str(row["updated_at"])),
                )

    def set_guarantor_setting(self, guarantor_id: int, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO guarantor_settings(guarantor_id, key, value, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(guarantor_id, key) DO UPDATE SET
                     value=excluded.value, updated_at=excluded.updated_at""",
                (int(guarantor_id), key, value, utc_now()),
            )

    def get_guarantor_setting(
        self, guarantor_id: int, key: str, default: str | None = None
    ) -> str | None:
        if default is None and key == "default_fee":
            default = "5"
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM guarantor_settings WHERE guarantor_id=? AND key=?",
                (int(guarantor_id), key),
            ).fetchone()
        return str(row["value"]) if row else default

    def all_guarantor_settings(self, guarantor_id: int) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT key, value FROM guarantor_settings WHERE guarantor_id=?",
                (int(guarantor_id),),
            ).fetchall()
        result = {str(row["key"]): str(row["value"]) for row in rows}
        result.setdefault("default_fee", "5")
        return result

    def grant_guarantor(self, user_id: int, granted_by: int) -> dict[str, Any]:
        """Grant or restore guarantor access by immutable Telegram user ID."""
        now = utc_now()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO guarantors(user_id, is_active, granted_by, granted_at, revoked_at)
                   VALUES (?, 1, ?, ?, NULL)
                   ON CONFLICT(user_id) DO UPDATE SET
                     is_active=1, granted_by=excluded.granted_by,
                     granted_at=excluded.granted_at, revoked_at=NULL""",
                (int(user_id), int(granted_by), now),
            )
        return self.get_guarantor(user_id)  # type: ignore[return-value]

    def revoke_guarantor(self, user_id: int) -> bool:
        """Revoke access but retain the record and its group history."""
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE guarantors SET is_active=0, group_chat_id=NULL, revoked_at=? WHERE user_id=? AND is_active=1",
                (utc_now(), int(user_id)),
            )
        return cursor.rowcount > 0

    def get_guarantor(self, user_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM guarantors WHERE user_id=?", (int(user_id),)).fetchone()
        return self._dict(row)

    def is_guarantor(self, user_id: int) -> bool:
        record = self.get_guarantor(user_id)
        return bool(record and record["is_active"])

    def bind_guarantor_chat(self, user_id: int, chat_id: int) -> None:
        """Bind one active guarantor to one unique Telegram group."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT is_active FROM guarantors WHERE user_id=?", (int(user_id),)
            ).fetchone()
            if not row or not row["is_active"]:
                raise ValueError("У вас нет активных прав гаранта.")
            occupied = conn.execute(
                "SELECT user_id FROM guarantors WHERE group_chat_id=? AND user_id<>? AND is_active=1",
                (int(chat_id), int(user_id)),
            ).fetchone()
            if occupied:
                raise ValueError("Эта группа уже привязана к другому гаранту.")
            conn.execute(
                "UPDATE guarantors SET group_chat_id=? WHERE user_id=?",
                (int(chat_id), int(user_id)),
            )

    def unbind_guarantor_chat(self, user_id: int) -> bool:
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE guarantors SET group_chat_id=NULL WHERE user_id=? AND group_chat_id IS NOT NULL",
                (int(user_id),),
            )
        return cursor.rowcount > 0

    def get_guarantor_by_chat(self, chat_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM guarantors WHERE group_chat_id=? AND is_active=1", (int(chat_id),)
            ).fetchone()
        return self._dict(row)

    def list_active_guarantors(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM guarantors WHERE is_active=1 ORDER BY user_id"
            ).fetchall()
        return [dict(row) for row in rows]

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

    def get_active_deal_for_guarantor(self, guarantor_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM deals WHERE assigned_guarantor_id=? "
                "AND status IN ('active', 'dispute') ORDER BY id LIMIT 1",
                (int(guarantor_id),),
            ).fetchone()
        return self._dict(row)

    def list_deals_for_guarantor(
        self, guarantor_id: int, *, active_only: bool = False, limit: int = 50
    ) -> list[dict[str, Any]]:
        condition = "AND status IN ('active', 'dispute')" if active_only else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM deals WHERE assigned_guarantor_id=? {condition} "
                "ORDER BY id DESC LIMIT ?",
                (int(guarantor_id), int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_deal(self, deal_id: int, guarantor_id: int, working_chat_id: int) -> bool:
        """Atomically assign a pending deal to exactly one active guarantor."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            guarantor = conn.execute(
                "SELECT is_active, group_chat_id FROM guarantors WHERE user_id=?",
                (int(guarantor_id),),
            ).fetchone()
            if not guarantor or not guarantor["is_active"]:
                raise ValueError("У вас нет активных прав гаранта.")
            if guarantor["group_chat_id"] is None or int(guarantor["group_chat_id"]) != int(working_chat_id):
                raise ValueError("Сначала привяжите свою рабочую группу командой /bindchat.")
            active = conn.execute(
                "SELECT id FROM deals WHERE assigned_guarantor_id=? "
                "AND status IN ('active', 'dispute') LIMIT 1",
                (int(guarantor_id),),
            ).fetchone()
            if active:
                raise ValueError(f"Сначала завершите свою сделку #{int(active['id']):04d}.")
            cursor = conn.execute(
                "UPDATE deals SET assigned_guarantor_id=?, working_chat_id=?, "
                "fee_percent=COALESCE((SELECT value FROM guarantor_settings "
                "WHERE guarantor_id=? AND key='default_fee'), fee_percent) "
                "WHERE id=? AND status='pending' AND assigned_guarantor_id IS NULL",
                (int(guarantor_id), int(working_chat_id), int(guarantor_id), int(deal_id)),
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "INSERT INTO deal_events(deal_id, actor_id, event_type, payload_json, created_at) "
                    "VALUES (?, ?, 'deal_claimed', ?, ?)",
                    (int(deal_id), int(guarantor_id), json.dumps({"working_chat_id": int(working_chat_id)}), utc_now()),
                )
                return True
            row = conn.execute(
                "SELECT status, assigned_guarantor_id, working_chat_id FROM deals WHERE id=?",
                (int(deal_id),),
            ).fetchone()
            if row and row["status"] == "pending" and row["assigned_guarantor_id"] == int(guarantor_id) and row["working_chat_id"] == int(working_chat_id):
                return True
            if not row:
                raise ValueError("Заявка не найдена.")
            raise ValueError("Эту заявку уже принял другой гарант или она больше недоступна.")

    def reject_pending_deal(self, deal_id: int, guarantor_id: int) -> bool:
        """Reject only an unclaimed pending deal; a competing guarantor cannot cancel it."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE deals SET status='cancelled', completed_at=? "
                "WHERE id=? AND status='pending' AND assigned_guarantor_id IS NULL",
                (utc_now(), int(deal_id)),
            )
            if cursor.rowcount:
                conn.execute(
                    "INSERT INTO deal_events(deal_id, actor_id, event_type, payload_json, created_at) "
                    "VALUES (?, ?, 'request_rejected', '{}', ?)",
                    (int(deal_id), int(guarantor_id), utc_now()),
                )
                return True
            return False

    def list_pending(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM deals WHERE status = 'pending' ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def find_open_pair(self, first_user_id: int, second_user_id: int) -> dict[str, Any] | None:
        """Return the blocking request/deal, including its status and creation time."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM deals
                WHERE status IN ('awaiting_role', 'pending', 'active', 'dispute')
                  AND ((buyer_id = ? AND seller_id = ?) OR (buyer_id = ? AND seller_id = ?))
                ORDER BY id DESC LIMIT 1
                """,
                (first_user_id, second_user_id, second_user_id, first_user_id),
            ).fetchone()
        return self._dict(row)

    def has_open_pair(self, first_user_id: int, second_user_id: int) -> bool:
        return self.find_open_pair(first_user_id, second_user_id) is not None

    def list_deals_for_user(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT * FROM deals
                   WHERE requester_id = ? OR buyer_id = ? OR seller_id = ?
                   ORDER BY id DESC LIMIT ?""",
                (user_id, user_id, user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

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
            "completed_at", "assigned_guarantor_id", "working_chat_id", "queue_message_id",
            "buyer_invite_link", "seller_invite_link", "invite_links_expires_at",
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
            try:
                conn.execute(f"UPDATE deals SET {columns} WHERE id = ?", values)
            except sqlite3.IntegrityError as exc:
                if "deals_one_active_per_guarantor_idx" in str(exc) or "UNIQUE constraint failed" in str(exc):
                    raise ValueError("У этого гаранта уже есть активная сделка.") from exc
                raise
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

