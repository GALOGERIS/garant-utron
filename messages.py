from __future__ import annotations

import html
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from .money import format_amount


def mention(user: dict[str, Any] | None, fallback_id: int) -> str:
    if user and user.get("username"):
        return "@" + html.escape(str(user["username"]))
    name = html.escape(str(user.get("display_name") if user else fallback_id))
    return f'<a href="tg://user?id={fallback_id}">{name}</a>'


def duration_text(started_at: str | None, ended_at: str | None = None) -> str:
    if not started_at:
        return "00:00:00"
    started = datetime.fromisoformat(started_at)
    ended = datetime.fromisoformat(ended_at) if ended_at else datetime.now(timezone.utc)
    seconds = max(0, int((ended - started).total_seconds()))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def stage_info(deal: dict[str, Any]) -> tuple[str, str]:
    if not deal.get("amount") or not deal.get("currency"):
        return "1/6", "Сумма и условия сделки"
    if not (deal["buyer_terms_confirmed"] and deal["seller_terms_confirmed"]):
        return "1/6", "Согласование условий"
    if not deal.get("payment_details_shown_at"):
        return "2/6", "Расчёт и реквизиты"
    if not deal.get("buyer_payment_sent_at"):
        return "3/6", "Оплата покупателем"
    if not deal.get("paid_at"):
        return "3/6", "Проверка оплаты гарантом"
    if not deal.get("seller_transfer_confirmed"):
        return "4/6", "Передача товара продавцом"
    if not deal.get("buyer_receipt_confirmed"):
        return "5/6", "Проверка товара покупателем"
    if not deal.get("seller_paid_at"):
        return "6/6", "Выплата продавцу"
    return "6/6", "Готово к завершению"


def next_action_text(deal: dict[str, Any]) -> str:
    if deal.get("status") == "dispute":
        return "Гарант рассматривает спор. Участники ожидают решения."
    if not deal.get("amount") or not deal.get("currency"):
        return "Гарант указывает точную сумму и валюту: BYN или TON."
    if not (deal["buyer_terms_confirmed"] and deal["seller_terms_confirmed"]):
        return "Покупатель и продавец подтверждают зафиксированные условия."
    if not deal.get("payment_details_shown_at"):
        return "Гарант проверяет расчёт и выдаёт реквизиты."
    if not deal.get("buyer_payment_sent_at"):
        return "Покупатель переводит полную сумму гаранту и отправляет чек."
    if not deal.get("paid_at"):
        return "Гарант сверяет чек и поступление денег."
    if not deal.get("seller_transfer_confirmed"):
        return "Продавец передаёт товар по согласованным условиям."
    if not deal.get("buyer_receipt_confirmed"):
        return "Покупатель проверяет товар и подтверждает получение."
    if not deal.get("seller_paid_at"):
        return "Гарант переводит продавцу сумму за вычетом комиссии."
    return "Гарант завершает сделку и открывает чат."


def render_pending(
    deal: dict[str, Any],
    buyer: dict[str, Any] | None,
    seller: dict[str, Any] | None,
    guarantor_username: str,
) -> str:
    return (
        f"✅ <b>Запрос на сделку #{deal['id']:04d} отправлен</b>\n\n"
        f"Покупатель: <b>{mention(buyer, deal['buyer_id'])}</b>\n"
        f"Продавец: <b>{mention(seller, deal['seller_id'])}</b>\n\n"
        f"Гарант <b>@{html.escape(guarantor_username)}</b> получил уведомление и примет решение. "
        "Ожидайте подтверждения в чате."
    )


def render_status(
    deal: dict[str, Any],
    buyer: dict[str, Any] | None,
    seller: dict[str, Any] | None,
    guarantor_username: str,
) -> str:
    status_names = {
        "active": "🟢 Активна",
        "dispute": "⚠️ Открыт спор",
        "completed": "✅ Завершена",
        "cancelled": "❌ Отменена",
    }
    amount = "не задана"
    fee = "не рассчитана"
    payout = "не рассчитана"
    if deal.get("amount") and deal.get("currency"):
        amount = format_amount(Decimal(deal["amount"]), deal["currency"])
    if deal.get("fee_amount") and deal.get("currency"):
        fee = format_amount(Decimal(deal["fee_amount"]), deal["currency"])
    if deal.get("payout_amount") and deal.get("currency"):
        payout = format_amount(Decimal(deal["payout_amount"]), deal["currency"])
    percent = deal.get("fee_percent") or "не задан"
    stage_number, stage_name = stage_info(deal)
    return (
        f"🛡 <b>Сделка #{deal['id']:04d}</b>\n"
        f"Статус: <b>{status_names.get(deal['status'], deal['status'])}</b>\n"
        f"⏱ Длительность: <b>{duration_text(deal.get('started_at'), deal.get('completed_at'))}</b>\n\n"
        f"Этап: <b>{stage_number} — {stage_name}</b>\n\n"
        f"👉 <b>Сейчас:</b> {next_action_text(deal)}\n\n"
        f"Покупатель: <b>{mention(buyer, deal['buyer_id'])}</b>\n"
        f"Продавец: <b>{mention(seller, deal['seller_id'])}</b>\n"
        f"Гарант: <b>@{html.escape(guarantor_username)}</b>\n\n"
        f"💰 Получено от покупателя: <b>{amount}</b>\n"
        f"🛡 Комиссия: <b>{html.escape(str(percent))}% — {fee}</b>\n"
        f"✅ Продавцу: <b>{payout}</b>\n\n"
        "<b>Контроль этапов</b>\n"
        f"1. Условия: покупатель {'✅' if deal['buyer_terms_confirmed'] else '⏳'} "
        f"продавец {'✅' if deal['seller_terms_confirmed'] else '⏳'}\n"
        f"2. Реквизиты выданы: {'✅' if deal.get('payment_details_shown_at') else '⏳'}\n"
        f"3. Покупатель сообщил об оплате: {'✅' if deal.get('buyer_payment_sent_at') else '⏳'}\n"
        f"   Гарант получил деньги: {'✅' if deal.get('paid_at') else '⏳'}\n"
        f"4. Продавец передал товар: {'✅' if deal.get('seller_transfer_confirmed') else '⏳'}\n"
        f"5. Покупатель получил товар: {'✅' if deal.get('buyer_receipt_confirmed') else '⏳'}\n"
        f"6. Гарант выплатил продавцу: {'✅' if deal.get('seller_paid_at') else '⏳'}"
    )


def render_admin_panel(deal: dict[str, Any]) -> str:
    stage_number, stage_name = stage_info(deal)
    return (
        f"🛡 <b>Пульт гаранта — сделка #{deal['id']:04d}</b>\n\n"
        f"Текущий этап: <b>{stage_number} — {stage_name}</b>\n"
        f"Сумма: <b>{html.escape(str(deal.get('amount') or 'не задана'))} "
        f"{html.escape(str(deal.get('currency') or ''))}</b>\n"
        f"Комиссия: <b>{html.escape(str(deal.get('fee_percent') or 'не задана'))}%</b>\n\n"
        "Управляйте сделкой кнопками ниже. Произвольную сумму задайте командой "
        "<code>/amount 500 BYN</code> или <code>/amount 20 TON</code>, комиссию — "
        "<code>/commission 7.5</code>. До подтверждения денег команда /amount исправляет "
        "и сумму, и валюту. Кнопки «Вручную» используйте только после проверки сообщений или доказательств."
    )


def render_payment(deal: dict[str, Any], requisites: str) -> str:
    if not deal.get("amount") or not deal.get("currency"):
        raise ValueError("Сумма сделки не задана")
    amount = format_amount(Decimal(deal["amount"]), deal["currency"])
    return (
        "💳 <b>Реквизиты гаранта</b>\n\n"
        f"К оплате покупателем: <b>{amount}</b>\n"
        f"Реквизиты: <code>{html.escape(requisites)}</code>\n\n"
        "⚠️ Переводите средства только по реквизитам из этого сообщения. "
        "После перевода отправьте чек в чат."
    )

