from __future__ import annotations
from .stars import process_stars_messages
import asyncio
import html
import json
import logging
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Awaitable

from .config import Config
from .keyboards import (
    admin_deal_keyboard,
    final_keyboard,
    payment_keyboard,
    pending_keyboard,
    public_deal_keyboard,
    role_keyboard,
)
from .messages import (
    duration_text,
    mention,
    next_action_text,
    render_admin_panel,
    render_payment,
    render_pending,
    render_status,
)
from .money import MoneyError, calculate, parse_amount_command, parse_decimal
from .storage import Storage, utc_now
from .telegram import TelegramClient, TelegramError


LOG = logging.getLogger("garant_bot")
DEAL_RE = re.compile(r"(?:^|\s)сделка\s+с\s+@([A-Za-z0-9_]{5,32})(?:\s|$)", re.IGNORECASE)
AVAILABILITY_RE = re.compile(r"^\s*(?:работает\s+ли\s+гарант|гарант\s+работает\??)\s*[?!.,]*\s*$", re.IGNORECASE)

OPEN_PERMISSIONS = {
    "can_send_messages": True,
    "can_send_audios": True,
    "can_send_documents": True,
    "can_send_photos": True,
    "can_send_videos": True,
    "can_send_video_notes": True,
    "can_send_voice_notes": True,
    "can_send_polls": True,
    "can_send_other_messages": True,
    "can_add_web_page_previews": True,
    "can_change_info": False,
    "can_invite_users": True,
    "can_pin_messages": False,
    "can_manage_topics": False,
}

CLOSED_PERMISSIONS = {
    key: False
    for key in OPEN_PERMISSIONS
}

ADMIN_RIGHTS = {
    "is_anonymous": False,
    "can_manage_chat": True,
    "can_delete_messages": False,
    "can_manage_video_chats": False,
    "can_restrict_members": False,
    "can_promote_members": False,
    "can_change_info": False,
    "can_invite_users": False,
    "can_post_stories": False,
    "can_edit_stories": False,
    "can_delete_stories": False,
    "can_pin_messages": False,
    "can_manage_topics": False,
    "can_manage_tags": False,
    "can_send_welcome_messages": False,
}

DEMOTE_RIGHTS = {key: False for key in ADMIN_RIGHTS}


def command_and_args(text: str) -> tuple[str, str]:
    first, _, rest = text.strip().partition(" ")
    return first.split("@", 1)[0].lower(), rest.strip()


def mask_value(value: str | None, visible: int = 4) -> str:
    if not value:
        return "не задано"
    compact = value.replace(" ", "")
    if len(compact) <= visible * 2:
        return "•" * max(4, len(compact))
    return compact[:visible] + "…" + compact[-visible:]


class GarantBot:
    def __init__(self, config: Config):
        self.config = config
        self.storage = Storage(config.database_path)
        # Preserve the V4 single-guarantor configuration during the V002 migration.
        if self.storage.get_guarantor(config.guarantor_user_id) is None:
            self.storage.grant_guarantor(config.guarantor_user_id, config.owner_user_id)
        # Legacy shared settings belong only to the original owner. New guarantors
        # start with an empty private profile and must configure their own details.
        self.storage.migrate_legacy_settings_to_guarantor(config.owner_user_id)
        self.telegram = TelegramClient(config.bot_token)
        self.offset: int | None = None
        self.last_timer_update = 0.0
        self.bot_user_id: int | None = None

    def is_operator(self, user_id: int) -> bool:
        return self.is_owner(user_id) or self.storage.is_guarantor(user_id)

    def is_owner(self, user_id: int) -> bool:
        return user_id == self.config.owner_user_id

    async def run(self) -> None:
        await self.telegram.call("deleteWebhook", drop_pending_updates=False)
        me = await self.telegram.call("getMe")
        self.bot_user_id = int(me["id"])
        LOG.info("Бот @%s запущен", me.get("username", "unknown"))
        while True:
            try:
                updates = await self.telegram.get_updates(self.offset)
                for update in updates:
                    self.offset = int(update["update_id"]) + 1
                    try:
                        await self.handle_update(update)
                    except Exception:
                        LOG.exception("Ошибка обработки update_id=%s", update.get("update_id"))
                await self.refresh_timer_if_needed()
            except TelegramError as exc:
                LOG.warning("Связь с Telegram: %s", exc)
                await asyncio.sleep(3)

    async def handle_update(self, update: dict[str, Any]) -> None:
        if "pre_checkout_query" in update:
            query = update["pre_checkout_query"]
            await process_stars_messages(self, update, None, int((query.get("from") or {}).get("id", 0)), "")
        elif "message" in update:
            await self.handle_message(update["message"])
        elif "callback_query" in update:
            query = update["callback_query"]
            cb_message = query.get("message") or {}
            cb_chat = cb_message.get("chat") or {}
            user_id = int((query.get("from") or {}).get("id", 0))
            if await process_stars_messages(self, update, cb_chat.get("id"), user_id, ""):
                return
            await self.handle_callback(query)

    async def handle_message(self, message: dict[str, Any]) -> None:
        sender = message.get("from")
        if not sender or sender.get("is_bot"):
            return
        self.storage.register_user(sender)
        chat = message.get("chat", {})
        chat_id = int(chat["id"])
        user_id = int(sender["id"])

        text = (message.get("text") or "").strip()
        if await process_stars_messages(self, message, chat_id, user_id, text):
            return
        text = (message.get("text") or "").strip()
        if chat.get("type") == "private":
            await self.handle_private(message, text)
            return
        command, args = command_and_args(text)
        if command == "/bindchat":
            if chat.get("type") not in {"group", "supergroup"}:
                await self.telegram.send_message(chat_id, "⚠️ Привязать можно только группу или супергруппу Telegram.")
                return
            await self.bind_current_chat(chat_id, user_id)
            return
        if command == "/unbindchat":
            record = self.storage.get_guarantor(user_id)
            if not record or not record["is_active"]:
                await self.telegram.send_message(chat_id, "⚠️ Команда доступна только действующему гаранту.")
            elif record["group_chat_id"] != chat_id:
                await self.telegram.send_message(chat_id, "⚠️ Эта группа не привязана к вашему аккаунту гаранта.")
            elif self.storage.unbind_guarantor_chat(user_id):
                await self.telegram.send_message(chat_id, "✅ Эта группа отвязана от вашего аккаунта гаранта.")
            else:
                await self.telegram.send_message(chat_id, "Эта группа не была привязана к вам.")
            return
        if command == "/mychat":
            await self.show_guarantor_chat(chat_id, user_id)
            return
        if chat_id != self.config.deal_chat_id:
            return
        if not text:
            return
        user_id = int(sender["id"])
        command, args = command_and_args(text)
        if command == "/mydeals":
            await self.show_my_deals(chat_id, user_id)
        elif command == "/cancel_request":
            await self.cancel_request(chat_id, user_id, args)
        elif command == "/deal":
            await self.create_deal_from_reply(message)
        elif command == "/amount":
            await self.set_amount(user_id, args)
        elif command == "/commission":
            await self.set_commission(user_id, args)
        elif command == "/status":
            await self.send_active_status()
        elif command == "/paid":
            await self.run_command(chat_id, self.mark_paid(user_id))
        elif command == "/seller_paid":
            await self.run_command(chat_id, self.mark_seller_paid(user_id))
        elif command == "/complete" or (text.casefold() == "завершить"):
            await self.run_command(chat_id, self.complete_deal(user_id))
        elif command == "/cancel":
            await self.cancel_deal(user_id, "cancelled_by_operator")
        elif command == "/resume":
            deal = self.storage.get_active_deal()
            if self.is_operator(user_id) and deal and deal["status"] == "dispute":
                await self.run_command(chat_id, self.resume_deal(deal["id"], user_id))
            elif self.is_operator(user_id):
                await self.telegram.send_message(chat_id, "Приостановленной сделки нет.")
        elif command == "/unlock":
            await self.emergency_unlock(user_id)
        elif command == "/whoami":
            await self.telegram.send_message(chat_id, f"Ваш Telegram ID: <code>{user_id}</code>")
        else:
            match = DEAL_RE.search(text)
            if match:
                await self.create_deal_by_username(message, match.group(1))
            elif AVAILABILITY_RE.match(text):
                await self.answer_availability(message)

    async def handle_private(self, message: dict[str, Any], text: str) -> None:
        user_id = int(message["from"]["id"])
        chat_id = int(message["chat"]["id"])
        menu_actions = {
            "📋 мои сделки": "/mydeals",
            "🛡 пульт гаранта": "/panel",
            "⚙️ настройки": "/settings",
            "❓ помощь": "/help",
            "🏠 главное меню": "/start",
        }
        normalized_text = (text or "").strip().casefold()
        if normalized_text in menu_actions:
            text = menu_actions[normalized_text]
        command, args = command_and_args(text)
        if command == "/whoami":
            await self.telegram.send_message(chat_id, f"Ваш Telegram ID: <code>{user_id}</code>")
            return
        if command == "/start":
            if self.is_operator(user_id):
                role = "скрытый владелец" if self.is_owner(user_id) else "гарант"
                keyboard = {
                    "keyboard": [
                        [{"text": "📋 Мои сделки"}, {"text": "🛡 Пульт гаранта"}],
                        [{"text": "⚙️ Настройки"}, {"text": "❓ Помощь"}],
                        [{"text": "🏠 Главное меню"}],
                    ],
                    "resize_keyboard": True,
                    "is_persistent": True,
                    "input_field_placeholder": "Выберите действие",
                }
                await self.telegram.send_message(
                    chat_id,
                    f"🛡 <b>UTRON Garant Bot</b>\\nПанель управления доступна. Ваша роль: <b>{role}</b>.\\n"
                    "Выберите действие на клавиатуре. Основные операции доступны кнопками.",
                    reply_markup=keyboard,
                )
            else:
                keyboard = {
                    "keyboard": [
                        [{"text": "📋 Мои сделки"}, {"text": "❓ Помощь"}],
                    ],
                    "resize_keyboard": True,
                    "is_persistent": True,
                    "input_field_placeholder": "Выберите действие",
                }
                await self.telegram.send_message(
                    chat_id,
                    "🤝 <b>UTRON Garant Bot</b>\\n"
                    "Бот сопровождает сделки в официальном гарантском чате.\\n"
                    "Создайте заявку в общем чате командой <code>/deal</code> "
                    "ответом на сообщение второго участника или напишите <code>сделка с @username</code>. "
                    "Здесь можно посмотреть свои заявки и получить помощь.",
                    reply_markup=keyboard,
                )
            return
        if command == "/help":
            help_text = (
                "❓ <b>Помощь по UTRON Garant Bot</b>\\n\\n"
                "В общем чате: ответьте на сообщение второго участника командой <code>/deal</code> "
                "или напишите <code>сделка с @username</code>. Затем выберите роль покупателя или продавца.\\n\\n"
                "В личном чате: <code>/mydeals</code> — ваши заявки; "
                "<code>/cancel_request ID</code> — отменить ожидающую заявку; "
                "<code>/buy_ton</code> и <code>/sell_ton</code> — заявки TON; "
                "<code>/buy_stars</code> — счёт Telegram Stars.\\n"
                "Текущий этап сделки и нужная кнопка отображаются в общей карточке."
            )
            if self.is_operator(user_id):
                help_text += (
                    "\\n\\n<b>Команды гаранта</b>\\n"
                    "<code>/panel</code> — пульт; <code>/settings</code> — настройки; "
                    "<code>/amount 500 BYN</code> — сумма; <code>/commission 5</code> — комиссия; "
                    "<code>/paid</code> — деньги получены; <code>/seller_paid</code> — выплата продавцу; "
                    "<code>/complete</code> — завершить; <code>/resume</code> — возобновить спор; "
                    "<code>/unlock</code> — аварийное восстановление чата."
                )
            await self.telegram.send_message(chat_id, help_text)
            return
        if command == "/mydeals":
            await self.show_my_deals(chat_id, user_id)
            return
        if command == "/cancel_request":
            await self.cancel_request(chat_id, user_id, args)
            return
        if command in {"/grant", "/revoke"}:
            if not self.is_owner(user_id):
                await self.telegram.send_message(chat_id, "⚠️ Управлять гарантами может только основатель.")
                return
            if not re.fullmatch(r"\d{5,20}", args):
                await self.telegram.send_message(chat_id, f"Использование: {command} TELEGRAM_ID\nУкажите числовой Telegram ID, не username.")
                return
            target_id = int(args)
            if target_id == self.config.owner_user_id:
                await self.telegram.send_message(chat_id, "Основателю не требуется выдавать или отзывать права гаранта.")
                return
            if command == "/grant":
                self.storage.grant_guarantor(target_id, user_id)
                await self.telegram.send_message(chat_id, f"✅ Пользователю <code>{target_id}</code> выданы права гаранта.")
            else:
                if self.storage.revoke_guarantor(target_id):
                    await self.telegram.send_message(chat_id, f"✅ Права гаранта у <code>{target_id}</code> отозваны.")
                else:
                    await self.telegram.send_message(chat_id, "У этого ID нет активных прав гаранта.")
            return
        if command == "/mychat":
            await self.show_guarantor_chat(chat_id, user_id)
            return
        if command in {"/bindchat", "/unbindchat"}:
            await self.telegram.send_message(chat_id, "Эту команду нужно выполнить непосредственно в своей рабочей группе.")
            return
        if not self.is_operator(user_id):
            await self.telegram.send_message(chat_id, "⚠️ Доступ к настройкам закрыт.")
            return
        if command == "/amount":
            await self.set_amount(user_id, args)
        elif command == "/commission":
            await self.set_commission(user_id, args)
        elif command == "/paid":
            await self.run_command(chat_id, self.mark_paid(user_id))
        elif command == "/seller_paid":
            await self.run_command(chat_id, self.mark_seller_paid(user_id))
        elif command == "/complete":
            await self.run_command(chat_id, self.complete_deal(user_id))
        elif command == "/cancel":
            await self.cancel_deal(user_id, "cancelled_by_operator")
        elif command == "/resume":
            deal = self.storage.get_active_deal()
            if deal and deal["status"] == "dispute":
                await self.run_command(chat_id, self.resume_deal(deal["id"], user_id))
            else:
                await self.telegram.send_message(chat_id, "Приостановленной сделки нет.")
        elif command == "/unlock":
            await self.emergency_unlock(user_id)
        elif command in {"/panel", "/status"}:
            deal = self.storage.get_active_deal()
            if deal:
                await self.send_admin_panel(deal, force_new=True, chat_id=chat_id)
            else:
                await self.telegram.send_message(chat_id, "Активной сделки нет.")
        elif command == "/settings":
            settings = self.storage.all_guarantor_settings(user_id)
            await self.telegram.send_message(
                chat_id,
                "⚙️ <b>Ваши личные настройки гаранта</b>\n\n"
                f"Карта Беларусбанка: <code>{mask_value(settings.get('belarusbank_card'))}</code>\n"
                f"TON-кошелёк: <code>{mask_value(settings.get('ton_wallet'), 6)}</code>\n"
                f"Комиссия по умолчанию: <b>{html.escape(settings.get('default_fee', '5'))}%</b>\n"
                f"Отзывы: <b>{html.escape(settings.get('review_url', 'не задано'))}</b>\n"
                f"Чат сделок: <b>{html.escape(settings.get('chat_url', 'не задано'))}</b>\n"
                f"Канал: <b>{html.escape(settings.get('channel_url', 'не задано'))}</b>",
            )
        elif command == "/set_card":
            digits = re.sub(r"\D", "", args)
            if not 16 <= len(digits) <= 19:
                await self.telegram.send_message(chat_id, "⚠️ Укажите номер карты из 16–19 цифр.")
                return
            grouped = " ".join(digits[index:index + 4] for index in range(0, len(digits), 4))
            self.storage.set_guarantor_setting(user_id, "belarusbank_card", grouped)
            await self.telegram.send_message(chat_id, "✅ Карта Беларусбанка сохранена.")
        elif command == "/set_ton_wallet":
            wallet = args.strip()
            if not re.fullmatch(r"(?:[EU]Q[A-Za-z0-9_-]{46}|-?\d:[0-9a-fA-F]{64})", wallet):
                await self.telegram.send_message(chat_id, "⚠️ TON-адрес выглядит некорректно.")
                return
            self.storage.set_guarantor_setting(user_id, "ton_wallet", wallet)
            await self.telegram.send_message(chat_id, "✅ TON-кошелёк сохранён.")
        elif command == "/set_default_fee":
            try:
                percent = parse_decimal(args, allow_zero=True)
                if percent > 100:
                    raise MoneyError("Комиссия должна быть от 0 до 100%")
            except MoneyError as exc:
                await self.telegram.send_message(chat_id, f"⚠️ {html.escape(str(exc))}")
                return
            self.storage.set_guarantor_setting(user_id, "default_fee", format(percent, "f"))
            await self.telegram.send_message(chat_id, f"✅ Комиссия по умолчанию: <b>{percent}%</b>.")
        elif command in {"/set_review_url", "/set_chat_url", "/set_channel_url"}:
            await self.set_url(chat_id, user_id, command, args)

    async def bind_current_chat(self, chat_id: int, user_id: int) -> None:
        if not self.storage.is_guarantor(user_id):
            await self.telegram.send_message(chat_id, "⚠️ Привязать группу может только действующий гарант.")
            return
        try:
            self.storage.bind_guarantor_chat(user_id, chat_id)
        except ValueError as exc:
            await self.telegram.send_message(chat_id, f"⚠️ {html.escape(str(exc))}")
            return
        await self.telegram.send_message(chat_id, f"✅ Группа привязана к гаранту <code>{user_id}</code>.")

    async def show_guarantor_chat(self, chat_id: int, user_id: int) -> None:
        record = self.storage.get_guarantor(user_id)
        if not record or not record["is_active"]:
            await self.telegram.send_message(chat_id, "⚠️ У вас нет активных прав гаранта.")
        elif record["group_chat_id"] is None:
            await self.telegram.send_message(chat_id, "Рабочая группа пока не привязана. Выполните /bindchat внутри своей группы.")
        else:
            await self.telegram.send_message(chat_id, f"Ваша рабочая группа: <code>{record['group_chat_id']}</code>.")

    async def set_url(self, chat_id: int, actor_id: int, command: str, value: str) -> None:
        if not re.fullmatch(r"(?:https://|tg://)\S+", value):
            await self.telegram.send_message(chat_id, "⚠️ Ссылка должна начинаться с https:// или tg://")
            return
        mapping = {
            "/set_review_url": "review_url",
            "/set_chat_url": "chat_url",
            "/set_channel_url": "channel_url",
        }
        # A guarantor can edit only their own profile.
        self.storage.set_guarantor_setting(actor_id, mapping[command], value)
        await self.telegram.send_message(chat_id, "✅ Ссылка сохранена в вашем профиле гаранта.")

    async def run_command(self, chat_id: int, operation: Awaitable[None]) -> None:
        try:
            await operation
        except (ValueError, MoneyError) as exc:
            await self.telegram.send_message(chat_id, f"⚠️ {html.escape(str(exc))}")

    async def show_my_deals(self, chat_id: int, user_id: int) -> None:
        deals = self.storage.list_deals_for_user(user_id, limit=10)
        if not deals:
            await self.telegram.send_message(chat_id, "У вас пока нет заявок и сделок.")
            return
        labels = {
            "awaiting_role": "ожидает выбора роли",
            "pending": "ожидает гаранта",
            "active": "активная",
            "dispute": "спор",
            "cancelled": "отменена",
            "completed": "завершена",
            "rejected": "отклонена",
        }
        lines = ["📋 <b>Ваши последние заявки и сделки:</b>"]
        for deal in deals:
            status = labels.get(str(deal["status"]), str(deal["status"]))
            lines.append(
                f"• <b>#{int(deal['id']):04d}</b> — {status} — "
                f"<code>{html.escape(str(deal['created_at']))}</code>"
            )
        lines.append("\nОтменить свою незавершённую заявку: <code>/cancel_request ID</code>")
        await self.telegram.send_message(chat_id, "\n".join(lines))

    async def cancel_request(self, chat_id: int, actor_id: int, raw_id: str) -> None:
        try:
            deal_id = int(raw_id.strip())
        except (ValueError, AttributeError):
            await self.telegram.send_message(chat_id, "Использование: /cancel_request ID")
            return
        deal = self.storage.get_deal(deal_id)
        if not deal:
            await self.telegram.send_message(chat_id, f"Заявка #{deal_id:04d} не найдена.")
            return
        if actor_id != int(deal["requester_id"]) and not self.is_operator(actor_id):
            await self.telegram.send_message(chat_id, "⚠️ Отменить эту заявку может только её инициатор или гарант.")
            return
        if deal["status"] not in {"awaiting_role", "pending"}:
            await self.telegram.send_message(
                chat_id,
                "⚠️ Можно отменить только заявку до начала сделки. Активная сделка или спор не отменены.",
            )
            return
        self.storage.update_deal(deal_id, status="cancelled", completed_at=utc_now())
        self.storage.add_event(deal_id, actor_id, "request_cancelled_manually")
        await self.telegram.send_message(chat_id, f"✅ Заявка #{deal_id:04d} отменена. История сохранена.")

    async def create_deal_from_reply(self, message: dict[str, Any]) -> None:
        reply = message.get("reply_to_message") or {}
        counterparty = reply.get("from")
        if not counterparty or counterparty.get("is_bot"):
            await self.telegram.send_message(
                self.config.deal_chat_id,
                "Ответьте командой /deal на сообщение второго участника сделки.",
                reply_to_message_id=message.get("message_id"),
            )
            return
        self.storage.register_user(counterparty)
        await self.create_deal(message, int(counterparty["id"]))

    async def create_deal_by_username(self, message: dict[str, Any], username: str) -> None:
        user = self.storage.find_user_by_username(username)
        if not user:
            await self.telegram.send_message(
                self.config.deal_chat_id,
                "Я ещё не знаю этого пользователя. Ответьте командой /deal на любое его сообщение.",
                reply_to_message_id=message.get("message_id"),
            )
            return
        await self.create_deal(message, int(user["user_id"]))

    async def create_deal(self, message: dict[str, Any], counterparty_id: int) -> None:
        requester_id = int(message["from"]["id"])
        if requester_id == counterparty_id:
            await self.telegram.send_message(self.config.deal_chat_id, "⚠️ Нельзя создать сделку с самим собой.")
            return
        blocking = self.storage.find_open_pair(requester_id, counterparty_id)
        if blocking:
            labels = {
                "awaiting_role": "ожидает выбора роли (сделка ещё не началась)",
                "pending": "ожидает решения гаранта",
                "active": "активная сделка",
                "dispute": "сделка на споре",
            }
            status_label = labels.get(str(blocking["status"]), str(blocking["status"]))
            await self.telegram.send_message(
                self.config.deal_chat_id,
                f"⚠️ Уже есть заявка <b>#{int(blocking['id']):04d}</b>: {status_label}.\n"
                f"Создана: <code>{html.escape(str(blocking['created_at']))}</code>.\n"
                "Посмотреть свои заявки: /mydeals. Устаревшую заявку можно отменить: /cancel_request ID.",
                reply_to_message_id=message.get("message_id"),
            )
            return
        if self.storage.pending_count_for(requester_id) >= 3:
            await self.telegram.send_message(
                self.config.deal_chat_id,
                "⚠️ У вас уже три заявки в очереди. Дождитесь решения гаранта.",
                reply_to_message_id=message.get("message_id"),
            )
            return
        deal = self.storage.create_deal(requester_id, requester_id, counterparty_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            f"👤 <b>Заявка #{deal['id']:04d}</b>\n\n"
            f"@{html.escape(message['from'].get('username') or str(requester_id))}, "
            "укажите свою роль в этой сделке. Нажать кнопку может только инициатор заявки.",
            role_keyboard(deal["id"]),
            reply_to_message_id=message.get("message_id"),
        )

    async def choose_role(self, deal_id: int, user_id: int, role: str) -> None:
        deal = self.require_deal(deal_id, "awaiting_role")
        if user_id != deal["requester_id"]:
            raise ValueError("Роль может выбрать только инициатор заявки")
        if role == "cancel":
            self.storage.update_deal(deal_id, status="cancelled", completed_at=utc_now())
            self.storage.add_event(deal_id, user_id, "request_cancelled_by_requester")
            await self.telegram.send_message(
                self.config.deal_chat_id,
                f"❌ <b>Заявка #{deal_id:04d} отменена инициатором.</b>",
            )
            return
        fields: dict[str, Any] = {"status": "pending"}
        if role == "seller":
            fields.update(buyer_id=deal["seller_id"], seller_id=deal["buyer_id"])
        elif role != "buyer":
            raise ValueError("Неизвестная роль")
        deal = self.storage.update_deal(deal_id, **fields)
        self.storage.add_event(deal_id, user_id, "role_selected", {"role": role})
        await self.publish_pending(deal)

    async def publish_pending(self, deal: dict[str, Any]) -> None:
        buyer = self.storage.get_user(deal["buyer_id"])
        seller = self.storage.get_user(deal["seller_id"])
        pending_text = render_pending(deal, buyer, seller, self.config.guarantor_username)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            pending_text,
            pending_keyboard(deal["id"]),
        )
        try:
            await self.telegram.send_message(
                self.config.guarantor_user_id,
                "🔔 <b>Новая заявка в гарантском чате</b>\n\n" + pending_text,
                pending_keyboard(deal["id"]),
            )
        except TelegramError as exc:
            LOG.warning("Не удалось отправить личное уведомление гаранту: %s", exc.description)

    async def answer_availability(self, message: dict[str, Any]) -> None:
        active = self.storage.get_active_deal()
        pending_count = len(self.storage.list_pending())
        if active:
            state = (
                f"Сейчас проводится <b>сделка #{active['id']:04d}</b>. "
                f"Новые заявки попадут в очередь: <b>{pending_count}</b>."
            )
        else:
            state = f"Активной сделки сейчас нет. Заявок в очереди: <b>{pending_count}</b>."
        await self.telegram.send_message(
            self.config.deal_chat_id,
            f"✅ Гарант <b>@{html.escape(self.config.guarantor_username)}</b> получил уведомление.\n"
            f"{state}\n\n"
            "Для создания заявки напишите <code>сделка с @username</code> или ответьте "
            "командой /deal на сообщение второго участника.",
            reply_to_message_id=message.get("message_id"),
        )

    async def handle_callback(self, query: dict[str, Any]) -> None:
        sender = query.get("from") or {}
        if not sender:
            return
        self.storage.register_user(sender)
        user_id = int(sender["id"])
        data = str(query.get("data") or "")
        parts = data.split(":")
        try:
            if data == "noop":
                await self.answer_callback(query, "Ожидайте действия указанного участника.")
                return
            if len(parts) == 3 and parts[0] == "role":
                await self.choose_role(int(parts[2]), user_id, parts[1])
            elif len(parts) == 3 and parts[0] == "deal":
                action, deal_id = parts[1], int(parts[2])
                if action in {"approve", "reject", "swap", "paid", "sellerpaid", "complete", "dispute", "resume", "cancel"} and not self.is_operator(user_id):
                    await self.answer_callback(query, "Действие доступно только гаранту.", alert=True)
                    return
                if action == "approve":
                    await self.start_deal(deal_id, user_id)
                elif action == "reject":
                    rejected = self.require_deal(deal_id, "pending")
                    self.storage.update_deal(deal_id, status="cancelled", completed_at=utc_now())
                    self.storage.add_event(deal_id, user_id, "request_rejected")
                    await self.telegram.send_message(
                        self.config.deal_chat_id,
                        f"❌ <b>Заявка #{deal_id:04d} отклонена гарантом.</b>",
                    )
                    for participant_id in {int(rejected["buyer_id"]), int(rejected["seller_id"])}:
                        try:
                            await self.telegram.send_message(
                                participant_id,
                                f"❌ Заявка на сделку #{deal_id:04d} отклонена гарантом.",
                            )
                        except TelegramError as exc:
                            LOG.info("Не удалось уведомить участника %s об отказе: %s", participant_id, exc.description)
                elif action == "swap":
                    await self.swap_roles(deal_id, user_id)
                elif action == "paid":
                    await self.mark_paid(user_id, deal_id)
                elif action == "sellerpaid":
                    await self.mark_seller_paid(user_id, deal_id)
                elif action == "complete":
                    await self.complete_deal(user_id, deal_id)
                elif action == "dispute":
                    await self.open_dispute(deal_id, user_id)
                elif action == "resume":
                    await self.resume_deal(deal_id, user_id)
                elif action == "cancel":
                    await self.cancel_deal(user_id, "cancelled_by_operator")
            elif len(parts) == 3 and parts[0] == "fee":
                if not self.is_operator(user_id):
                    await self.answer_callback(query, "Только гарант может менять комиссию.", alert=True)
                    return
                await self.apply_commission(int(parts[2]), Decimal(parts[1]), user_id)
            elif len(parts) == 3 and parts[0] == "override":
                if not self.is_operator(user_id):
                    await self.answer_callback(query, "Только гарант может подтвердить этап вручную.", alert=True)
                    return
                await self.admin_override(int(parts[2]), parts[1], user_id)
            elif len(parts) == 3 and parts[0] == "terms" and parts[1] == "confirm":
                await self.confirm_terms(int(parts[2]), user_id)
            elif len(parts) == 3 and parts[0] == "payment" and parts[1] == "show":
                if not self.is_operator(user_id):
                    await self.answer_callback(query, "Только гарант может выдать реквизиты.", alert=True)
                    return
                await self.show_payment(int(parts[2]), user_id)
            elif len(parts) == 3 and parts[0] == "buyer" and parts[1] == "paid":
                await self.buyer_reported_payment(int(parts[2]), user_id)
            elif len(parts) == 3 and parts[0] == "seller" and parts[1] == "transferred":
                await self.seller_transferred(int(parts[2]), user_id)
            elif len(parts) == 3 and parts[0] == "buyer" and parts[1] == "received":
                await self.buyer_received(int(parts[2]), user_id)
            elif len(parts) == 3 and parts[0] == "dispute" and parts[1] == "open":
                await self.participant_dispute(int(parts[2]), user_id)
            await self.answer_callback(query, "Готово")
        except (KeyError, ValueError, MoneyError, TelegramError) as exc:
            await self.answer_callback(query, str(exc), alert=True)

    async def answer_callback(self, query: dict[str, Any], text: str, alert: bool = False) -> None:
        try:
            await self.telegram.call(
                "answerCallbackQuery",
                callback_query_id=query["id"],
                text=text[:200],
                show_alert=alert,
            )
        except TelegramError:
            pass

    async def swap_roles(self, deal_id: int, actor_id: int) -> None:
        deal = self.require_deal(deal_id, "pending")
        deal = self.storage.update_deal(
            deal_id,
            buyer_id=deal["seller_id"],
            seller_id=deal["buyer_id"],
        )
        self.storage.add_event(deal_id, actor_id, "roles_swapped")
        await self.telegram.send_message(
            self.config.deal_chat_id,
            render_pending(
                deal,
                self.storage.get_user(deal["buyer_id"]),
                self.storage.get_user(deal["seller_id"]),
                self.config.guarantor_username,
            ),
            pending_keyboard(deal_id),
        )

    def require_deal(self, deal_id: int, *statuses: str) -> dict[str, Any]:
        deal = self.storage.get_deal(deal_id)
        if not deal:
            raise ValueError("Сделка не найдена")
        if statuses and deal["status"] not in statuses:
            raise ValueError("Действие уже недоступно для этой сделки")
        return deal

    async def start_deal(self, deal_id: int, actor_id: int) -> None:
        deal = self.require_deal(deal_id, "pending")
        active = self.storage.get_active_deal()
        if active:
            raise ValueError(f"Сначала завершите сделку #{active['id']:04d}")
        await self.verify_exclusive_chat_admins(deal)
        chat = await self.telegram.call("getChat", chat_id=self.config.deal_chat_id)
        previous_permissions = chat.get("permissions") or OPEN_PERMISSIONS
        buyer_member = await self.telegram.call(
            "getChatMember", chat_id=self.config.deal_chat_id, user_id=deal["buyer_id"]
        )
        seller_member = await self.telegram.call(
            "getChatMember", chat_id=self.config.deal_chat_id, user_id=deal["seller_id"]
        )
        buyer_was_admin = buyer_member.get("status") in {"administrator", "creator"}
        seller_was_admin = seller_member.get("status") in {"administrator", "creator"}
        promoted: list[int] = []
        try:
            for user_id, was_admin in (
                (deal["buyer_id"], buyer_was_admin),
                (deal["seller_id"], seller_was_admin),
            ):
                if not was_admin:
                    await self.telegram.call(
                        "promoteChatMember",
                        chat_id=self.config.deal_chat_id,
                        user_id=user_id,
                        **ADMIN_RIGHTS,
                    )
                    promoted.append(user_id)
                    await self.telegram.call(
                        "setChatAdministratorCustomTitle",
                        chat_id=self.config.deal_chat_id,
                        user_id=user_id,
                        custom_title="Участник сделки",
                    )
            await self.telegram.call(
                "setChatPermissions",
                chat_id=self.config.deal_chat_id,
                permissions=CLOSED_PERMISSIONS,
                use_independent_chat_permissions=True,
            )
        except Exception:
            for promoted_id in promoted:
                try:
                    await self.telegram.call(
                        "promoteChatMember",
                        chat_id=self.config.deal_chat_id,
                        user_id=promoted_id,
                        **DEMOTE_RIGHTS,
                    )
                except TelegramError:
                    LOG.exception("Не удалось откатить временные права user_id=%s", promoted_id)
            raise
        deal = self.storage.update_deal(
            deal_id,
            status="active",
            started_at=utc_now(),
            buyer_was_admin=int(buyer_was_admin),
            seller_was_admin=int(seller_was_admin),
            previous_permissions_json=json.dumps(previous_permissions, ensure_ascii=False),
            stage_updated_at=utc_now(),
            last_reminder_at=None,
        )
        self.storage.add_event(deal_id, actor_id, "deal_started")
        buyer = self.storage.get_user(deal["buyer_id"])
        seller = self.storage.get_user(deal["seller_id"])
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "🚀 <b>Сделка официально началась!</b>\n\n"
            f"Покупатель: <b>{mention(buyer, deal['buyer_id'])}</b>\n"
            f"Продавец: <b>{mention(seller, deal['seller_id'])}</b>\n"
            f"Гарант: <b>@{html.escape(self.config.guarantor_username)}</b>\n\n"
            "🛡 <b>Чат временно закрыт:</b> писать могут только участники сделки, гарант и бот.\n"
            "Зафиксируйте в чате товар, состояние, сумму, сроки передачи и другие условия.",
        )
        status_message = await self.telegram.send_message(
            self.config.deal_chat_id,
            render_status(deal, buyer, seller, self.config.guarantor_username),
            public_deal_keyboard(deal),
        )
        deal = self.storage.update_deal(deal_id, status_message_id=status_message["message_id"])
        await self.telegram.call(
            "pinChatMessage",
            chat_id=self.config.deal_chat_id,
            message_id=status_message["message_id"],
            disable_notification=True,
        )
        await self.send_admin_panel(deal, force_new=True)

    async def verify_exclusive_chat_admins(self, deal: dict[str, Any]) -> None:
        if self.bot_user_id is None:
            me = await self.telegram.call("getMe")
            self.bot_user_id = int(me["id"])
        administrators = await self.telegram.call(
            "getChatAdministrators",
            chat_id=self.config.deal_chat_id,
        )
        admin_ids = {
            int(item["user"]["id"])
            for item in administrators
            if item.get("user") and item["user"].get("id") is not None
        }
        if self.bot_user_id not in admin_ids:
            raise ValueError("Сначала выдайте боту права администратора чата")
        if self.config.guarantor_user_id not in admin_ids:
            raise ValueError("Гарант @utronix должен быть администратором чата")
        allowed = {
            self.bot_user_id,
            self.config.guarantor_user_id,
        }
        unexpected = admin_ids - allowed
        if unexpected:
            raise ValueError(
                f"Сделка не запущена: ещё {len(unexpected)} администратор(а) смогут писать в закрытом чате"
            )

    async def set_amount(self, actor_id: int, args: str) -> None:
        if not self.is_operator(actor_id):
            return
        deal = self.storage.get_active_deal()
        if not deal:
            await self.telegram.send_message(self.config.deal_chat_id, "Активной сделки нет.")
            return
        if deal.get("paid_at"):
            await self.telegram.send_message(
                self.config.deal_chat_id,
                "⚠️ Деньги уже подтверждены гарантом. Сумму сделки менять нельзя.",
            )
            return
        try:
            amount, currency = parse_amount_command(args)
        except MoneyError as exc:
            await self.telegram.send_message(self.config.deal_chat_id, f"⚠️ {html.escape(str(exc))}")
            return
        settings_owner = int(deal.get("assigned_guarantor_id") or self.config.owner_user_id)
        percent = Decimal(deal.get("fee_percent") or self.storage.get_guarantor_setting(settings_owner, "default_fee", "5"))
        fee, payout = calculate(amount, percent, currency)
        await self.revoke_payment_message(deal)
        self.advance_deal(
            deal["id"],
            amount=str(amount),
            currency=currency,
            payment_method="belarusbank_card" if currency == "BYN" else "ton_wallet",
            fee_amount=str(fee),
            payout_amount=str(payout),
            buyer_terms_confirmed=0,
            seller_terms_confirmed=0,
            payment_details_shown_at=None,
            payment_message_id=None,
            buyer_payment_sent_at=None,
        )
        self.storage.add_event(deal["id"], actor_id, "amount_changed", {"amount": str(amount), "currency": currency})
        await self.refresh_status(deal["id"])
        await self.refresh_admin_panel(deal["id"])
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "✅ <b>Сумма и расчёт обновлены.</b> Участникам нужно подтвердить условия заново.",
        )

    async def set_commission(self, actor_id: int, args: str) -> None:
        if not self.is_operator(actor_id):
            return
        deal = self.storage.get_active_deal()
        if not deal:
            await self.telegram.send_message(self.config.deal_chat_id, "Активной сделки нет.")
            return
        try:
            percent = parse_decimal(args, allow_zero=True)
            if percent > 100:
                raise MoneyError("Комиссия должна быть от 0 до 100%")
        except MoneyError as exc:
            await self.telegram.send_message(self.config.deal_chat_id, f"⚠️ {html.escape(str(exc))}")
            return
        try:
            await self.apply_commission(deal["id"], percent, actor_id)
        except ValueError as exc:
            await self.telegram.send_message(self.config.deal_chat_id, f"⚠️ {html.escape(str(exc))}")

    async def apply_commission(self, deal_id: int, percent: Decimal, actor_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        if deal.get("paid_at"):
            raise ValueError("После подтверждения денег комиссию менять нельзя")
        fields: dict[str, Any] = {
            "fee_percent": format(percent, "f"),
            "buyer_terms_confirmed": 0,
            "seller_terms_confirmed": 0,
            "payment_details_shown_at": None,
            "buyer_payment_sent_at": None,
        }
        if deal.get("amount") and deal.get("currency"):
            fee, payout = calculate(Decimal(deal["amount"]), percent, deal["currency"])
            fields.update(fee_amount=str(fee), payout_amount=str(payout))
        await self.revoke_payment_message(deal)
        fields["payment_message_id"] = None
        self.advance_deal(deal_id, **fields)
        self.storage.add_event(deal_id, actor_id, "commission_changed", {"percent": str(percent)})
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            f"🛡 Комиссия сделки изменена на <b>{percent}%</b>. Оба участника должны подтвердить расчёт заново.",
        )

    async def confirm_terms(self, deal_id: int, user_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        if not deal.get("amount") or not deal.get("currency"):
            raise ValueError("Сначала гарант должен указать сумму и валюту")
        if user_id == deal["buyer_id"]:
            if deal["buyer_terms_confirmed"]:
                raise ValueError("Покупатель уже подтвердил условия")
            deal = self.advance_deal(deal_id, buyer_terms_confirmed=1)
            role = "покупатель"
        elif user_id == deal["seller_id"]:
            if deal["seller_terms_confirmed"]:
                raise ValueError("Продавец уже подтвердил условия")
            deal = self.advance_deal(deal_id, seller_terms_confirmed=1)
            role = "продавец"
        else:
            raise ValueError("Подтвердить условия могут только участники сделки")
        self.storage.add_event(deal_id, user_id, "terms_confirmed", {"role": role})
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        if deal["buyer_terms_confirmed"] and deal["seller_terms_confirmed"]:
            await self.telegram.send_message(
                self.config.deal_chat_id,
                "✅ <b>Оба участника подтвердили условия сделки.</b>",
            )

    async def show_payment(self, deal_id: int, actor_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        assigned = deal.get("assigned_guarantor_id")
        if not self.is_owner(actor_id) and assigned != actor_id:
            raise ValueError("Выдавать реквизиты может только владелец или гарант, которому назначена эта сделка")
        if not deal["buyer_terms_confirmed"] or not deal["seller_terms_confirmed"]:
            raise ValueError("Сначала оба участника должны подтвердить условия")
        if not deal.get("amount") or not deal.get("currency"):
            raise ValueError("Гарант ещё не указал сумму")
        if deal.get("payment_details_shown_at"):
            raise ValueError("Реквизиты уже выданы")
        setting_key = "belarusbank_card" if deal["currency"] == "BYN" else "ton_wallet"
        settings_owner = int(deal.get("assigned_guarantor_id") or self.config.owner_user_id)
        requisites = self.storage.get_guarantor_setting(settings_owner, setting_key)
        if not requisites:
            raise ValueError("Гарант ещё не настроил реквизиты для этой валюты")
        label = "📋 Копировать карту" if deal["currency"] == "BYN" else "📋 Копировать TON-адрес"
        payment_message = await self.telegram.send_message(
            self.config.deal_chat_id,
            render_payment(deal, requisites),
            payment_keyboard(requisites, label),
        )
        deal = self.advance_deal(
            deal_id,
            payment_details_shown_at=utc_now(),
            payment_message_id=payment_message["message_id"],
        )
        self.storage.add_event(deal_id, actor_id, "payment_details_shown", {"currency": deal["currency"]})
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)

    async def buyer_reported_payment(self, deal_id: int, user_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        if user_id != deal["buyer_id"]:
            raise ValueError("Подтвердить оплату может только покупатель")
        if not deal.get("payment_details_shown_at"):
            raise ValueError("Гарант ещё не выдал реквизиты")
        if deal.get("buyer_payment_sent_at"):
            raise ValueError("Оплата уже отмечена")
        self.advance_deal(deal_id, buyer_payment_sent_at=utc_now())
        self.storage.add_event(deal_id, user_id, "buyer_reported_payment")
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "💳 <b>Покупатель сообщил об оплате.</b> Если чек ещё не отправлен, приложите его в чат. "
            "Гарант сверит поступление и подтвердит следующий этап.",
        )

    async def mark_paid(self, actor_id: int, deal_id: int | None = None) -> None:
        if not self.is_operator(actor_id):
            return
        deal = self.storage.get_deal(deal_id) if deal_id else self.storage.get_active_deal()
        if not deal or deal["status"] != "active":
            raise ValueError("Активная сделка не найдена")
        if not deal.get("amount"):
            raise ValueError("Сумма сделки не задана")
        if not deal.get("buyer_payment_sent_at"):
            raise ValueError("Сначала покупатель должен сообщить об оплате и отправить чек")
        if deal.get("paid_at"):
            raise ValueError("Получение денег уже подтверждено")
        self.advance_deal(deal["id"], paid_at=utc_now())
        self.storage.add_event(deal["id"], actor_id, "payment_received")
        await self.refresh_status(deal["id"])
        await self.refresh_admin_panel(deal["id"])
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "💰 <b>Гарант подтвердил получение полной суммы.</b>\n"
            "Продавец может передавать товар строго по зафиксированным условиям.",
        )

    async def seller_transferred(self, deal_id: int, user_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        if user_id != deal["seller_id"]:
            raise ValueError("Подтвердить передачу может только продавец")
        if not deal.get("paid_at"):
            raise ValueError("Дождитесь подтверждения оплаты гарантом")
        if deal.get("seller_transfer_confirmed"):
            raise ValueError("Передача уже подтверждена")
        self.advance_deal(deal_id, seller_transfer_confirmed=1)
        self.storage.add_event(deal_id, user_id, "seller_transferred")
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "📦 <b>Продавец подтвердил передачу товара.</b> Покупателю нужно проверить товар и нажать «Товар получен».",
        )

    async def buyer_received(self, deal_id: int, user_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        if user_id != deal["buyer_id"]:
            raise ValueError("Подтвердить получение может только покупатель")
        if not deal.get("seller_transfer_confirmed"):
            raise ValueError("Продавец ещё не подтвердил передачу товара")
        if deal.get("buyer_receipt_confirmed"):
            raise ValueError("Получение уже подтверждено")
        self.advance_deal(deal_id, buyer_receipt_confirmed=1)
        self.storage.add_event(deal_id, user_id, "buyer_received")
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "✅ <b>Покупатель подтвердил получение товара.</b> Гарант переводит продавцу рассчитанную сумму.",
        )

    async def mark_seller_paid(self, actor_id: int, deal_id: int | None = None) -> None:
        if not self.is_operator(actor_id):
            return
        deal = self.storage.get_deal(deal_id) if deal_id else self.storage.get_active_deal()
        if not deal or deal["status"] != "active":
            raise ValueError("Активная сделка не найдена")
        if not deal.get("buyer_receipt_confirmed"):
            raise ValueError("Сначала покупатель должен подтвердить получение товара")
        if deal.get("seller_paid_at"):
            raise ValueError("Выплата продавцу уже подтверждена")
        self.advance_deal(deal["id"], seller_paid_at=utc_now())
        self.storage.add_event(deal["id"], actor_id, "seller_paid")
        await self.refresh_status(deal["id"])
        await self.refresh_admin_panel(deal["id"])
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "💸 <b>Гарант подтвердил выплату продавцу.</b> Сделка готова к завершению.",
        )

    async def participant_dispute(self, deal_id: int, user_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        if user_id not in {deal["buyer_id"], deal["seller_id"]} and not self.is_operator(user_id):
            raise ValueError("Открыть спор могут только участники сделки")
        await self.open_dispute(deal_id, user_id)

    def advance_deal(self, deal_id: int, **fields: Any) -> dict[str, Any]:
        fields["stage_updated_at"] = utc_now()
        fields["last_reminder_at"] = None
        return self.storage.update_deal(deal_id, **fields)

    async def revoke_payment_message(self, deal: dict[str, Any]) -> None:
        message_id = deal.get("payment_message_id")
        if not message_id:
            return
        try:
            await self.telegram.edit_message(
                self.config.deal_chat_id,
                int(message_id),
                "⚠️ <b>Эти реквизиты отозваны.</b>\nСумма, валюта или комиссия изменены. "
                "Не переводите средства до нового сообщения гаранта.",
                {"inline_keyboard": []},
            )
        except TelegramError as exc:
            LOG.warning("Не удалось пометить старые реквизиты отозванными: %s", exc.description)
            await self.telegram.send_message(
                self.config.deal_chat_id,
                "⚠️ <b>Предыдущие реквизиты больше не действуют.</b> Ожидайте новый расчёт и новое сообщение гаранта.",
                reply_to_message_id=int(message_id),
            )

    async def admin_override(self, deal_id: int, action: str, actor_id: int) -> None:
        deal = self.require_deal(deal_id, "active")
        labels = {
            "buyer_terms": "согласие покупателя с условиями",
            "seller_terms": "согласие продавца с условиями",
            "buyer_paid": "сообщение покупателя об оплате",
            "seller_transfer": "передачу товара продавцом",
            "buyer_received": "получение товара покупателем",
        }
        if action not in labels:
            raise ValueError("Неизвестное ручное подтверждение")
        if action in {"buyer_terms", "seller_terms"} and not deal.get("amount"):
            raise ValueError("Сначала укажите сумму и валюту сделки")
        if action == "buyer_terms":
            if deal.get("buyer_terms_confirmed"):
                raise ValueError("Согласие покупателя уже подтверждено")
            fields = {"buyer_terms_confirmed": 1}
        elif action == "seller_terms":
            if deal.get("seller_terms_confirmed"):
                raise ValueError("Согласие продавца уже подтверждено")
            fields = {"seller_terms_confirmed": 1}
        elif action == "buyer_paid":
            if not deal.get("payment_details_shown_at"):
                raise ValueError("Сначала выдайте реквизиты")
            if deal.get("buyer_payment_sent_at"):
                raise ValueError("Оплата покупателя уже отмечена")
            fields = {"buyer_payment_sent_at": utc_now()}
        elif action == "seller_transfer":
            if not deal.get("paid_at"):
                raise ValueError("Сначала подтвердите получение денег")
            if deal.get("seller_transfer_confirmed"):
                raise ValueError("Передача товара уже подтверждена")
            fields = {"seller_transfer_confirmed": 1}
        else:
            if not deal.get("seller_transfer_confirmed"):
                raise ValueError("Сначала подтвердите передачу товара")
            if deal.get("buyer_receipt_confirmed"):
                raise ValueError("Получение товара уже подтверждено")
            fields = {"buyer_receipt_confirmed": 1}
        self.advance_deal(deal_id, **fields)
        self.storage.add_event(deal_id, actor_id, f"admin_override_{action}")
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            f"🛡 <b>Гарант вручную подтвердил {labels[action]}.</b> Действие записано в журнал сделки.",
        )

    async def open_dispute(self, deal_id: int, actor_id: int) -> None:
        self.require_deal(deal_id, "active")
        self.advance_deal(deal_id, status="dispute")
        self.storage.add_event(deal_id, actor_id, "dispute_opened")
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "⚠️ <b>По сделке открыт спор.</b> Передача денег и товара приостановлена до решения гаранта.",
        )

    async def resume_deal(self, deal_id: int, actor_id: int) -> None:
        self.require_deal(deal_id, "dispute")
        self.advance_deal(deal_id, status="active")
        self.storage.add_event(deal_id, actor_id, "dispute_resolved")
        await self.refresh_status(deal_id)
        await self.refresh_admin_panel(deal_id)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "▶️ <b>Гарант закрыл спор.</b> Сделка продолжается с сохранённого этапа.",
        )

    async def complete_deal(self, actor_id: int, deal_id: int | None = None) -> None:
        if not self.is_operator(actor_id):
            return
        deal = self.storage.get_deal(deal_id) if deal_id else self.storage.get_active_deal()
        if not deal or deal["status"] != "active":
            raise ValueError("Активная сделка не найдена")
        if not deal.get("seller_paid_at"):
            raise ValueError("Сначала гарант должен подтвердить выплату продавцу")
        await self.restore_chat(deal)
        ended = utc_now()
        deal = self.storage.update_deal(deal["id"], status="completed", completed_at=ended)
        self.storage.add_event(deal["id"], actor_id, "deal_completed")
        await self.refresh_status(deal["id"])
        await self.refresh_admin_panel(deal["id"])
        settings_owner = int(deal.get("assigned_guarantor_id") or self.config.owner_user_id)
        settings = self.storage.all_guarantor_settings(settings_owner)
        await self.telegram.send_message(
            self.config.deal_chat_id,
            "🎉 <b>Сделка успешно завершена!</b>\n\n"
            f"Номер: <b>#{deal['id']:04d}</b>\n"
            f"Длительность: <b>{duration_text(deal.get('started_at'), ended)}</b>\n"
            "Средства переведены продавцу. Спасибо за сотрудничество и доверие!\n\n"
            "📣 Пожалуйста, оставьте отзыв о проведённой сделке.",
            final_keyboard(settings),
        )
        await self.notify_queue()

    async def cancel_deal(self, actor_id: int, event: str) -> None:
        if not self.is_operator(actor_id):
            return
        deal = self.storage.get_active_deal()
        if not deal:
            await self.telegram.send_message(self.config.deal_chat_id, "Активной сделки нет.")
            return
        await self.restore_chat(deal)
        self.storage.update_deal(deal["id"], status="cancelled", completed_at=utc_now())
        self.storage.add_event(deal["id"], actor_id, event)
        await self.refresh_status(deal["id"])
        await self.refresh_admin_panel(deal["id"])
        await self.telegram.send_message(
            self.config.deal_chat_id,
            f"❌ <b>Сделка #{deal['id']:04d} отменена.</b> Чат снова открыт.",
        )
        await self.notify_queue()

    async def emergency_unlock(self, actor_id: int) -> None:
        if not self.is_operator(actor_id):
            return
        await self.cancel_deal(actor_id, "emergency_unlock")

    async def restore_chat(self, deal: dict[str, Any]) -> None:
        previous = OPEN_PERMISSIONS
        if deal.get("previous_permissions_json"):
            try:
                previous = json.loads(deal["previous_permissions_json"])
            except json.JSONDecodeError:
                LOG.warning("Повреждён снимок разрешений сделки %s", deal["id"])
        await self.telegram.call(
            "setChatPermissions",
            chat_id=self.config.deal_chat_id,
            permissions=previous,
            use_independent_chat_permissions=True,
        )
        for user_id, was_admin in (
            (deal["buyer_id"], bool(deal["buyer_was_admin"])),
            (deal["seller_id"], bool(deal["seller_was_admin"])),
        ):
            if not was_admin:
                await self.telegram.call(
                    "promoteChatMember",
                    chat_id=self.config.deal_chat_id,
                    user_id=user_id,
                    **DEMOTE_RIGHTS,
                )

    async def send_active_status(self) -> None:
        deal = self.storage.get_active_deal()
        if not deal:
            await self.telegram.send_message(self.config.deal_chat_id, "Активной сделки сейчас нет.")
            return
        await self.telegram.send_message(
            self.config.deal_chat_id,
            render_status(
                deal,
                self.storage.get_user(deal["buyer_id"]),
                self.storage.get_user(deal["seller_id"]),
                self.config.guarantor_username,
            ),
            public_deal_keyboard(deal),
        )

    async def send_admin_panel(
        self,
        deal: dict[str, Any],
        *,
        force_new: bool = False,
        chat_id: int | None = None,
    ) -> None:
        target_chat_id = chat_id or self.config.guarantor_user_id
        markup = (
            admin_deal_keyboard(deal)
            if deal["status"] in {"active", "dispute"}
            else {"inline_keyboard": []}
        )
        stored_message_id = deal.get("admin_message_id") if target_chat_id == self.config.guarantor_user_id else None
        try:
            if stored_message_id and not force_new:
                await self.telegram.edit_message(
                    target_chat_id,
                    int(stored_message_id),
                    render_admin_panel(deal),
                    markup,
                )
                return
            message = await self.telegram.send_message(
                target_chat_id,
                render_admin_panel(deal),
                markup,
            )
            if target_chat_id == self.config.guarantor_user_id:
                self.storage.update_deal(deal["id"], admin_message_id=message["message_id"])
        except TelegramError as exc:
            if "message is not modified" not in exc.description.lower():
                LOG.warning("Не удалось обновить личный пульт гаранта: %s", exc.description)

    async def refresh_admin_panel(self, deal_id: int) -> None:
        deal = self.storage.get_deal(deal_id)
        if deal:
            await self.send_admin_panel(deal)

    async def refresh_status(self, deal_id: int) -> None:
        deal = self.storage.get_deal(deal_id)
        if not deal or not deal.get("status_message_id"):
            return
        try:
            await self.telegram.edit_message(
                self.config.deal_chat_id,
                int(deal["status_message_id"]),
                render_status(
                    deal,
                    self.storage.get_user(deal["buyer_id"]),
                    self.storage.get_user(deal["seller_id"]),
                    self.config.guarantor_username,
                ),
                public_deal_keyboard(deal) if deal["status"] in {"active", "dispute"} else {"inline_keyboard": []},
            )
        except TelegramError as exc:
            if "message is not modified" not in exc.description.lower():
                raise

    async def refresh_timer_if_needed(self) -> None:
        now = asyncio.get_running_loop().time()
        if now - self.last_timer_update < self.config.timer_update_seconds:
            return
        self.last_timer_update = now
        deal = self.storage.get_active_deal()
        if deal:
            await self.refresh_status(deal["id"])
            await self.check_stalled_deal(deal)

    async def check_stalled_deal(self, deal: dict[str, Any]) -> None:
        if deal["status"] != "active":
            return
        anchor_value = deal.get("stage_updated_at") or deal.get("started_at")
        if not anchor_value:
            return
        now = datetime.now(timezone.utc)
        anchor = datetime.fromisoformat(anchor_value)
        idle_seconds = (now - anchor).total_seconds()
        if idle_seconds >= self.config.stalled_minutes * 60:
            self.advance_deal(deal["id"], status="dispute")
            self.storage.add_event(deal["id"], None, "stalled_for_guarantor_review")
            await self.refresh_status(deal["id"])
            await self.refresh_admin_panel(deal["id"])
            await self.telegram.send_message(
                self.config.deal_chat_id,
                f"⏸ <b>Сделка #{deal['id']:04d} остановлена из-за бездействия.</b>\n"
                f"Этап не менялся <b>{self.config.stalled_minutes} минут</b>. "
                "Бот ничего не отменяет и не переводит автоматически — решение принимает гарант.",
                reply_to_message_id=int(deal["status_message_id"]) if deal.get("status_message_id") else None,
            )
            return
        if idle_seconds < self.config.reminder_minutes * 60:
            return
        last_value = deal.get("last_reminder_at")
        if last_value:
            last = datetime.fromisoformat(last_value)
            if (now - last).total_seconds() < self.config.reminder_minutes * 60:
                return
        self.storage.update_deal(deal["id"], last_reminder_at=utc_now())
        self.storage.add_event(deal["id"], None, "stage_reminder")
        await self.telegram.send_message(
            self.config.deal_chat_id,
            f"⏰ <b>Напоминание по сделке #{deal['id']:04d}</b>\n"
            f"{next_action_text(deal)} Если участник не может нажать кнопку, гарант подтвердит этап вручную после проверки.",
            reply_to_message_id=int(deal["status_message_id"]) if deal.get("status_message_id") else None,
        )

    async def notify_queue(self) -> None:
        pending = self.storage.list_pending()
        if pending:
            await self.telegram.send_message(
                self.config.deal_chat_id,
                f"📋 Следующая заявка в очереди: <b>сделка #{pending[0]['id']:04d}</b>. "
                f"Всего ожидают: <b>{len(pending)}</b>.",
                pending_keyboard(pending[0]["id"]),
            )


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = Config.load(root)
        asyncio.run(GarantBot(config).run())
    except KeyboardInterrupt:
        LOG.info("Бот остановлен")
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

