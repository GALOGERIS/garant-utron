"""Owner-operated TON exchange domain layer.

This module intentionally does not send TON or BYN. It records orders and
requires an explicit owner action after off-chain/on-chain verification.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .storage import utc_now

DEFAULT_RECEIVING_WALLET = "UQAR6FdIynscc8yqnIFTFYLrQLD6_oBg3JjuRpmlxa5eQ7Fb"
CENT = Decimal("0.01")


class ExchangeError(ValueError):
    """A safe, user-facing exchange validation or state error."""


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ExchangeError(f"Некорректное значение: {field}") from exc
    if not result.is_finite():
        raise ExchangeError(f"Некорректное значение: {field}")
    return result


def _money(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def _amount(value: Any) -> Decimal:
    amount = _decimal(value, "количество TON")
    if amount <= 0 or amount > Decimal("1000000"):
        raise ExchangeError("Количество TON должно быть больше 0 и не более 1 000 000")
    return amount.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Quote:
    side: str
    ton_amount: str
    market_rate: str
    adjustment_percent: str
    unit_rate: str
    total_byn: str
    expires_at: str

    def as_dict(self) -> dict[str, str]:
        return {
            "side": self.side,
            "ton_amount": self.ton_amount,
            "market_rate": self.market_rate,
            "adjustment_percent": self.adjustment_percent,
            "unit_rate": self.unit_rate,
            "total_byn": self.total_byn,
            "expires_at": self.expires_at,
            "currency": "BYN",
        }


class ExchangeStore:
    """Exchange tables in a dedicated namespace within the bot's SQLite DB."""

    SETTING_DEFAULTS = {
        "market_rate_byn": "",
        "buy_markup_percent": "5",
        "sell_commission_percent": "5",
        "bank_payment_details": "",
        "ton_receiving_wallet": DEFAULT_RECEIVING_WALLET,
        "quote_ttl_minutes": "10",
    }

    def __init__(self, database_path: Path | str):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=15)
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
                CREATE TABLE IF NOT EXISTS exchange_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exchange_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_user_id INTEGER NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('buy','sell')),
                    status TEXT NOT NULL,
                    ton_amount TEXT NOT NULL,
                    market_rate_byn TEXT NOT NULL,
                    adjustment_percent TEXT NOT NULL,
                    unit_rate_byn TEXT NOT NULL,
                    total_byn TEXT NOT NULL,
                    ton_wallet TEXT,
                    payout_card TEXT,
                    receipt_path TEXT,
                    chain_tx_hash TEXT,
                    admin_note TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    verified_at TEXT,
                    completed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS exchange_orders_user_idx
                    ON exchange_orders(telegram_user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS exchange_orders_status_idx
                    ON exchange_orders(status, created_at);
                """
            )
            for key, value in self.SETTING_DEFAULTS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO exchange_settings(key,value,updated_at) VALUES(?,?,?)",
                    (key, value, utc_now()),
                )

    def get_settings(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key,value FROM exchange_settings").fetchall()
        result = dict(self.SETTING_DEFAULTS)
        result.update({str(row["key"]): str(row["value"]) for row in rows})
        return result

    def set_setting(self, key: str, value: Any, actor_id: int, owner_id: int) -> None:
        if int(actor_id) != int(owner_id):
            raise ExchangeError("Недостаточно прав")
        if key not in self.SETTING_DEFAULTS:
            raise ExchangeError("Неизвестная настройка")
        text = str(value).strip()
        if key in {"buy_markup_percent", "sell_commission_percent"}:
            number = _decimal(text, key)
            if number < 0 or number > 100:
                raise ExchangeError("Процент должен быть от 0 до 100")
            text = _money(number)
        elif key == "market_rate_byn":
            if text:
                number = _decimal(text, key)
                if number <= 0 or number > 100000:
                    raise ExchangeError("Курс должен быть положительным числом")
                text = _money(number)
        elif key == "quote_ttl_minutes":
            try:
                minutes = int(text)
            except ValueError as exc:
                raise ExchangeError("Срок котировки должен быть целым числом") from exc
            if not 1 <= minutes <= 60:
                raise ExchangeError("Срок котировки: от 1 до 60 минут")
            text = str(minutes)
        elif key in {"bank_payment_details", "ton_receiving_wallet"}:
            if len(text) > 2000:
                raise ExchangeError("Слишком длинное значение")
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO exchange_settings(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (key, text, utc_now()),
            )

    def quote(self, side: str, ton_amount: Any, now: datetime | None = None) -> Quote:
        if side not in {"buy", "sell"}:
            raise ExchangeError("Неизвестное направление обмена")
        amount = _amount(ton_amount)
        settings = self.get_settings()
        if not settings["market_rate_byn"]:
            raise ExchangeError("Курс TON пока не настроен администратором")
        market = _decimal(settings["market_rate_byn"], "курс TON")
        key = "buy_markup_percent" if side == "buy" else "sell_commission_percent"
        adjustment = _decimal(settings[key], key)
        factor = (Decimal("1") + adjustment / 100) if side == "buy" else (Decimal("1") - adjustment / 100)
        unit = (market * factor).quantize(CENT, rounding=ROUND_HALF_UP)
        total = (amount * unit).quantize(CENT, rounding=ROUND_HALF_UP)
        current = now or datetime.now(timezone.utc)
        ttl = int(settings["quote_ttl_minutes"])
        expires = (current + timedelta(minutes=ttl)).astimezone(timezone.utc).isoformat(timespec="seconds")
        return Quote(side, str(amount), _money(market), _money(adjustment), _money(unit), _money(total), expires)

    def create_order(
        self,
        telegram_user_id: int,
        side: str,
        ton_amount: Any,
        *,
        ton_wallet: str | None = None,
        payout_card: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        quote = self.quote(side, ton_amount, now=now)
        if side == "buy":
            wallet = (ton_wallet or "").strip()
            if not 20 <= len(wallet) <= 80 or not re.fullmatch(r"[A-Za-z0-9_-]+", wallet):
                raise ExchangeError("Укажите корректный TON-кошелёк для получения TON")
            payout_card_value = None
            status = "awaiting_payment"
        else:
            card = (payout_card or "").strip()
            digits = re.sub(r"\D", "", card)
            if not 13 <= len(digits) <= 19:
                raise ExchangeError("Укажите корректный номер карты для выплаты")
            wallet = None
            payout_card_value = card
            status = "awaiting_ton"
        created = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
        with self.connect() as conn:
            cur = conn.execute(
                """INSERT INTO exchange_orders(
                    telegram_user_id,side,status,ton_amount,market_rate_byn,adjustment_percent,
                    unit_rate_byn,total_byn,ton_wallet,payout_card,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (int(telegram_user_id), side, status, quote.ton_amount, quote.market_rate,
                 quote.adjustment_percent, quote.unit_rate, quote.total_byn, wallet,
                 payout_card_value, created, created),
            )
            order_id = int(cur.lastrowid)
        return self.get_order(order_id)  # type: ignore[return-value]

    def get_order(self, order_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM exchange_orders WHERE id=?", (int(order_id),)).fetchone()
        return dict(row) if row else None

    def list_user_orders(self, telegram_user_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM exchange_orders WHERE telegram_user_id=? ORDER BY id DESC LIMIT ?",
                (int(telegram_user_id), max(1, min(int(limit), 100))),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_admin_orders(self, actor_id: int, owner_id: int, limit: int = 100) -> list[dict[str, Any]]:
        if int(actor_id) != int(owner_id):
            raise ExchangeError("Недостаточно прав")
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM exchange_orders ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def attach_receipt(self, order_id: int, telegram_user_id: int, receipt_path: str) -> dict[str, Any]:
        if not receipt_path or len(receipt_path) > 500:
            raise ExchangeError("Некорректный файл чека")
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE exchange_orders SET receipt_path=?,status='payment_review',updated_at=? "
                "WHERE id=? AND telegram_user_id=? AND side='buy' AND status='awaiting_payment'",
                (receipt_path, utc_now(), int(order_id), int(telegram_user_id)),
            )
            if cur.rowcount != 1:
                raise ExchangeError("Заявка не найдена или чек уже отправлен")
        return self.get_order(order_id)  # type: ignore[return-value]

    def admin_transition(
        self, order_id: int, action: str, actor_id: int, owner_id: int,
        *, chain_tx_hash: str | None = None, note: str | None = None,
    ) -> dict[str, Any]:
        if int(actor_id) != int(owner_id):
            raise ExchangeError("Недостаточно прав")
        order = self.get_order(order_id)
        if not order:
            raise ExchangeError("Заявка не найдена")
        side, status = order["side"], order["status"]
        transitions = {
            ("buy", "payment_review", "confirm_payment"): ("payment_confirmed", True, False),
            ("buy", "payment_review", "reject"): ("rejected", False, False),
            ("buy", "payment_confirmed", "mark_sent"): ("completed", False, True),
            ("sell", "awaiting_ton", "confirm_ton"): ("ton_confirmed", True, False),
            ("sell", "ton_confirmed", "mark_payout_sent"): ("payout_sent", False, False),
            ("sell", "payout_sent", "complete"): ("completed", False, True),
            ("sell", "awaiting_ton", "reject"): ("rejected", False, False),
        }
        target = transitions.get((side, status, action))
        if not target:
            raise ExchangeError("Это действие недоступно на текущем этапе заявки")
        new_status, verified, completed = target
        if side == "buy" and action == "mark_sent" and not chain_tx_hash:
            raise ExchangeError("Укажите хеш транзакции отправки TON")
        if side == "sell" and action == "confirm_ton" and not chain_tx_hash:
            raise ExchangeError("Укажите хеш входящей TON-транзакции")
        with self.connect() as conn:
            conn.execute(
                """UPDATE exchange_orders SET status=?,chain_tx_hash=COALESCE(?,chain_tx_hash),
                   admin_note=COALESCE(?,admin_note),verified_at=CASE WHEN ? THEN ? ELSE verified_at END,
                   completed_at=CASE WHEN ? THEN ? ELSE completed_at END,updated_at=? WHERE id=?""",
                (new_status, chain_tx_hash, note, int(verified), utc_now(), int(completed),
                 utc_now(), utc_now(), int(order_id)),
            )
        return self.get_order(order_id)  # type: ignore[return-value]


def verify_telegram_init_data(init_data: str, bot_token: str, *, max_age_seconds: int = 86400,
                              now: int | None = None) -> dict[str, Any]:
    """Validate Telegram Mini App initData using Telegram's documented HMAC scheme."""
    import hashlib
    import hmac
    import time
    from urllib.parse import parse_qsl

    if not init_data or len(init_data) > 8192 or not bot_token:
        raise ExchangeError("Не удалось подтвердить Telegram-сессию")
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        received_hash = pairs.pop("hash")
        auth_date = int(pairs["auth_date"])
    except (ValueError, KeyError) as exc:
        raise ExchangeError("Некорректные данные Telegram-сессии") from exc
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise ExchangeError("Подпись Telegram-сессии не прошла проверку")
    current = int(time.time()) if now is None else int(now)
    if auth_date > current + 60 or current - auth_date > max_age_seconds:
        raise ExchangeError("Срок действия Telegram-сессии истёк")
    try:
        user = json.loads(pairs["user"])
        user_id = int(user["id"])
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ExchangeError("В Telegram-сессии отсутствуют данные пользователя") from exc
    return {"user": user, "user_id": user_id, "auth_date": auth_date}
