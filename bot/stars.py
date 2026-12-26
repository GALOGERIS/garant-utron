from __future__ import annotations

import html
import logging
import random
import re
import time
import os
from decimal import Decimal, InvalidOperation
from typing import Any

LOG = logging.getLogger("garant_bot")
ADMIN_CHAT_ID = os.getenv("STARS_ADMIN_CHAT_ID", "@ordergramton").strip() or "@ordergramton"
INTERNAL_TON_RATE = Decimal(os.getenv("INTERNAL_TON_RATE", "4"))

# State is scoped by both user and private chat. It is intentionally separate
# from the guarantor-deal workflow.
_user_states: dict[tuple[int, int], dict[str, Any]] = {}
_processed_requests: dict[str, float] = {}


def _positive_decimal(value: str) -> Decimal:
    try:
        amount = Decimal(value.strip().replace(",", "."))
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("Введите число, например 1 или 2.5.") from exc
    if not amount.is_finite() or amount <= 0 or amount > Decimal("100000000"):
        raise ValueError("Количество должно быть больше нуля и не превышать 100 000 000 TON.")
    return amount.normalize()


def _fmt(value: Decimal) -> str:
    return format(value, "f")


def _command(text: str) -> str:
    first = text.strip().split(maxsplit=1)[0].lower() if text.strip() else ""
    return first.split("@", 1)[0]


def _is_operator(bot: Any, user_id: int) -> bool:
    checker = getattr(bot, "is_operator", None)
    return bool(checker and checker(user_id))


async def process_stars_messages(
    bot_instance: Any,
    message: dict[str, Any],
    chat_id: int | str | None,
    user_id: int | None,
    text: str,
) -> bool:
    """Handle Stars payments and independent TON buy/sell requests.

    Returns True when the update belongs to this subsystem.
    """
    # Telegram sends pre_checkout_query as a top-level update, not a message.
    if "pre_checkout_query" in message:
        query = message["pre_checkout_query"]
        payload = str(query.get("invoice_payload") or "")
        match = re.fullmatch(r"inv_([0-9]+)_([0-9]+)", payload)
        valid = bool(
            match
            and int(match.group(2)) == int(query.get("from", {}).get("id", -1))
            and str(query.get("currency") or "") == "XTR"
            and 1 <= int(query.get("total_amount") or 0) <= 250000
        )
        try:
            await bot_instance.telegram.call(
                "answerPreCheckoutQuery",
                pre_checkout_query_id=query["id"],
                ok=valid,
                **({} if valid else {"error_message": "Счёт недействителен. Создайте новый запрос."}),
            )
        except Exception:
            LOG.exception("Не удалось ответить на pre_checkout_query")
        return True

    # Moderation buttons in @ordergramton.
    if "callback_query" in message:
        query = message["callback_query"]
        data = str(query.get("data") or "")
        match = re.fullmatch(r"(approve|reject)_(buy|sell)_([0-9]+)_([0-9]+)", data)
        if not match:
            return False
        action, deal_type, order_id, client_id_text = match.groups()
        actor = query.get("from") or {}
        actor_id = int(actor.get("id", 0))
        cb_message = query.get("message") or {}
        cb_chat = cb_message.get("chat") or {}
        if not _is_operator(bot_instance, actor_id):
            await bot_instance.telegram.call(
                "answerCallbackQuery", callback_query_id=query["id"],
                text="Эта кнопка доступна только гаранту.", show_alert=True,
            )
            return True
        if str(cb_chat.get("username") or "").casefold() != "ordergramton":
            await bot_instance.telegram.call(
                "answerCallbackQuery", callback_query_id=query["id"],
                text="Кнопка не из группы заявок.", show_alert=True,
            )
            return True
        client_id = int(client_id_text)
        status = "ОДОБРЕНА" if action == "approve" else "ОТКЛОНЕНА"
        decision = "одобрена" if action == "approve" else "отклонена"
        await bot_instance.telegram.send_message(
            client_id,
            f"{'✅' if action == 'approve' else '❌'} Ваша заявка №{order_id} на "
            f"{'ПОКУПКУ' if deal_type == 'buy' else 'ПРОДАЖУ'} TON {decision} гарантом.",
        )
        old_text = str(cb_message.get("text") or "Заявка")
        # editMessageText uses HTML mode to match TelegramClient.send_message.
        safe_old = html.escape(old_text[:3000])
        safe_actor = html.escape(str(actor.get("username") or actor.get("first_name") or "гарантом"))
        await bot_instance.telegram.call(
            "editMessageText",
            chat_id=cb_chat.get("id"),
            message_id=cb_message.get("message_id"),
            text=f"{safe_old}\n\n<b>{status}</b> администратором @{safe_actor}",
            parse_mode="HTML",
            reply_markup={"inline_keyboard": []},
        )
        await bot_instance.telegram.call(
            "answerCallbackQuery", callback_query_id=query["id"],
            text=f"Заявка {decision}.",
        )
        return True

    # Message-only updates below.
    if user_id is None or chat_id is None:
        return False
    raw_text = (text or "").strip()
    command = _command(raw_text)
    state_key = (int(user_id), int(chat_id)) if str(chat_id).lstrip("-").isdigit() else (int(user_id), 0)

    # A completed Telegram Stars payment is attached to a message update.
    successful_payment = message.get("successful_payment")
    if successful_payment:
        amount = int(successful_payment.get("total_amount", 0))
        currency = str(successful_payment.get("currency") or "XTR")
        payload = html.escape(str(successful_payment.get("invoice_payload") or ""))
        await bot_instance.telegram.send_message(
            int(chat_id),
            f"🎉 <b>Оплата успешна!</b> Получено <b>{amount} {html.escape(currency)}</b>.\n"
            f"Номер платежа: <code>{payload or 'не указан'}</code>",
        )
        return True

    if command == "/cancel" and state_key in _user_states:
        _user_states.pop(state_key, None)
        await bot_instance.telegram.send_message(int(chat_id), "Текущий запрос отменён.")
        return True

    if command == "/buy_stars":
        _user_states[state_key] = {"action": "buy_stars_amount"}
        await bot_instance.telegram.send_message(
            int(chat_id),
            "⭐ <b>Покупка Telegram Stars</b>\nВведите количество Stars (от 1 до 250 000).",
        )
        return True

    if command == "/buy_ton" or raw_text.casefold() == "💎 купить ton":
        _user_states[state_key] = {"action": "ton_buy_amount"}
        await bot_instance.telegram.send_message(
            int(chat_id),
            f"💎 <b>Покупка TON (GRAM) у гаранта</b>\nОриентировочный внутренний курс: "
            f"<b>{_fmt(INTERNAL_TON_RATE)} BYN</b>.\nВведите количество TON:",
        )
        return True

    if command == "/sell_ton" or raw_text.casefold() == "💸 продать ton":
        _user_states[state_key] = {"action": "ton_sell_amount"}
        await bot_instance.telegram.send_message(
            int(chat_id),
            "💸 <b>Продажа TON (GRAM) гаранту</b>\nВведите количество TON, которое хотите продать:",
        )
        return True

    state = _user_states.get(state_key)
    if not state:
        return False
    action = state.get("action")

    if action == "buy_stars_amount":
        if not raw_text.isdigit() or not 1 <= int(raw_text) <= 250000:
            await bot_instance.telegram.send_message(int(chat_id), "Введите целое число от 1 до 250 000. Или /cancel.")
            return True
        stars = int(raw_text)
        order_id = f"{int(time.time())}{random.randint(10, 99)}"
        try:
            await bot_instance.telegram.call(
                "sendInvoice", chat_id=int(chat_id), title=f"Купить {stars} Stars",
                description=f"Заявка №{order_id}", payload=f"inv_{order_id}_{user_id}",
                provider_token="", currency="XTR",
                prices=[{"label": f"{stars} Stars", "amount": stars}],
            )
        except Exception:
            LOG.exception("Не удалось создать Stars invoice")
            await bot_instance.telegram.send_message(int(chat_id), "Не удалось создать счёт. Попробуйте позже.")
        _user_states.pop(state_key, None)
        return True

    if action in {"ton_buy_amount", "ton_sell_amount"}:
        try:
            amount = _positive_decimal(raw_text)
        except ValueError as exc:
            await bot_instance.telegram.send_message(int(chat_id), html.escape(str(exc)))
            return True
        next_action = "ton_buy_rate" if action == "ton_buy_amount" else "ton_sell_rate"
        _user_states[state_key] = {"action": next_action, "amount": _fmt(amount)}
        if next_action == "ton_buy_rate":
            prompt = "Укажите желаемый курс за 1 TON (например, 5.5 USD) или напишите «наш» для базового курса."
        else:
            prompt = "Укажите желаемую цену/курс (например, 4 BYN за 1 TON)."
        await bot_instance.telegram.send_message(
            int(chat_id), f"Количество: <b>{_fmt(amount)} TON</b>.\n{prompt}",
        )
        return True

    if action in {"ton_buy_rate", "ton_sell_rate"}:
        if not raw_text or len(raw_text) > 100:
            await bot_instance.telegram.send_message(int(chat_id), "Укажите курс текстом до 100 символов.")
            return True
        amount = html.escape(str(state["amount"]))
        rate = _fmt(INTERNAL_TON_RATE) + " BYN" if action == "ton_buy_rate" and raw_text.casefold() == "наш" else raw_text
        rate_safe = html.escape(rate)
        order_id = f"{int(time.time())}{random.randint(10, 99)}"
        deal_type = "buy" if action == "ton_buy_rate" else "sell"
        label = "ПОКУПКА" if deal_type == "buy" else "ПРОДАЖА"
        await bot_instance.telegram.send_message(
            int(chat_id),
            f"✅ Заявка №<b>{order_id}</b> на <b>{label} TON</b> отправлена гаранту.\n"
            f"Объём: <b>{amount} TON</b>\nКурс/цена: <b>{rate_safe}</b>\nОжидайте решения в личном чате.",
        )
        card = (
            f"🤖 <b>ЗАЯВКА №{order_id}: {label} TON</b>\n\n"
            f"Пользователь: <a href=\"tg://user?id={int(user_id)}\">открыть диалог</a>\n"
            f"Telegram ID: <code>{int(user_id)}</code>\nОбъём: <b>{amount} TON</b>\n"
            f"Курс/цена: <b>{rate_safe}</b>"
        )
        keyboard = {"inline_keyboard": [[
            {"text": "✅ Одобрить", "callback_data": f"approve_{deal_type}_{order_id}_{int(user_id)}"},
            {"text": "❌ Отклонить", "callback_data": f"reject_{deal_type}_{order_id}_{int(user_id)}"},
        ]]}
        try:
            await bot_instance.telegram.call(
                "sendMessage", chat_id=ADMIN_CHAT_ID, text=card,
                parse_mode="HTML", reply_markup=keyboard,
                disable_web_page_preview=True,
            )
        except Exception:
            LOG.exception("Не удалось отправить заявку в %s", ADMIN_CHAT_ID)
            await bot_instance.telegram.send_message(
                int(chat_id), "⚠️ Не удалось доставить заявку в группу гаранта. Свяжитесь с поддержкой.",
            )
        _user_states.pop(state_key, None)
        return True

    _user_states.pop(state_key, None)
    return False
