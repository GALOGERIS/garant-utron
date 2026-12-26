from __future__ import annotations

from typing import Any


def button(
    text: str,
    *,
    callback: str | None = None,
    url: str | None = None,
    style: str | None = None,
    copy_text: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"text": text}
    if callback:
        result["callback_data"] = callback
    elif url:
        result["url"] = url
    elif copy_text is not None:
        result["copy_text"] = {"text": copy_text}
    else:
        raise ValueError("Кнопке нужно действие")
    if style:
        result["style"] = style
    return result




def markup(*rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"inline_keyboard": list(rows)}


def pending_keyboard(deal_id: int) -> dict[str, Any]:
    return markup(
        [
            button("✅ Принять", callback=f"deal:approve:{deal_id}", style="success"),
            button("❌ Отклонить", callback=f"deal:reject:{deal_id}", style="danger"),
        ],
        [button("🔄 Поменять роли", callback=f"deal:swap:{deal_id}", style="primary")],
    )


def role_keyboard(deal_id: int) -> dict[str, Any]:
    return markup(
        [button("🛒 Я покупатель", callback=f"role:buyer:{deal_id}", style="primary")],
        [button("📦 Я продавец", callback=f"role:seller:{deal_id}", style="primary")],
        [button("❌ Отменить заявку", callback=f"role:cancel:{deal_id}", style="danger")],
    )


def public_deal_keyboard(deal: dict[str, Any]) -> dict[str, Any]:
    deal_id = int(deal["id"])
    rows: list[list[dict[str, Any]]] = []
    if deal.get("status") == "dispute":
        return markup([button("⚠️ Спор рассматривает гарант", callback="noop", style="danger")])
    both_terms = bool(deal["buyer_terms_confirmed"] and deal["seller_terms_confirmed"])
    if not deal.get("amount") or not deal.get("currency"):
        rows.append([button("⏳ Гарант указывает сумму", callback="noop")])
    elif not both_terms:
        rows.append([
            button("✅ Подтвердить условия", callback=f"terms:confirm:{deal_id}", style="success")
        ])
    elif not deal.get("payment_details_shown_at"):
        rows.append([button("⏳ Гарант готовит расчёт", callback="noop")])
    elif not deal.get("buyer_payment_sent_at"):
        rows.append([
            button("💳 Я оплатил и отправил чек", callback=f"buyer:paid:{deal_id}", style="success")
        ])
    elif not deal.get("paid_at"):
        rows.append([button("⏳ Гарант проверяет оплату", callback="noop")])
    elif not deal.get("seller_transfer_confirmed"):
        rows.append([
            button("📦 Товар передан", callback=f"seller:transferred:{deal_id}", style="success")
        ])
    elif not deal.get("buyer_receipt_confirmed"):
        rows.append([
            button("✅ Товар получен", callback=f"buyer:received:{deal_id}", style="success")
        ])
    elif not deal.get("seller_paid_at"):
        rows.append([button("⏳ Гарант переводит продавцу", callback="noop")])
    else:
        rows.append([button("✅ Выплата подтверждена", callback="noop", style="success")])
    rows.append([
        button("⚠️ Сообщить о проблеме", callback=f"dispute:open:{deal_id}", style="danger")
    ])
    return markup(*rows)


def admin_deal_keyboard(deal: dict[str, Any]) -> dict[str, Any]:
    deal_id = int(deal["id"])
    rows: list[list[dict[str, Any]]] = []
    if deal.get("status") == "dispute":
        return markup(
            [button("▶️ Возобновить сделку", callback=f"deal:resume:{deal_id}", style="primary")],
            [button("❌ Отменить", callback=f"deal:cancel:{deal_id}", style="danger")],
        )
    if not deal.get("paid_at"):
        rows.append([
            button("1%", callback=f"fee:1:{deal_id}", style="primary"),
            button("3%", callback=f"fee:3:{deal_id}", style="primary"),
            button("5%", callback=f"fee:5:{deal_id}", style="primary"),
            button("10%", callback=f"fee:10:{deal_id}", style="primary"),
        ])
    if deal.get("amount") and deal.get("currency") and not deal.get("buyer_terms_confirmed"):
        rows.append([
            button("🛒 Вручную: покупатель согласен", callback=f"override:buyer_terms:{deal_id}", style="primary")
        ])
    if deal.get("amount") and deal.get("currency") and not deal.get("seller_terms_confirmed"):
        rows.append([
            button("📦 Вручную: продавец согласен", callback=f"override:seller_terms:{deal_id}", style="primary")
        ])
    both_terms = bool(deal["buyer_terms_confirmed"] and deal["seller_terms_confirmed"])
    if both_terms and not deal.get("payment_details_shown_at"):
        rows.append([
            button("💳 Выдать реквизиты", callback=f"payment:show:{deal_id}", style="primary")
        ])
    if deal.get("buyer_payment_sent_at") and not deal.get("paid_at"):
        rows.append([
            button("💰 Деньги получены", callback=f"deal:paid:{deal_id}", style="success")
        ])
    elif deal.get("payment_details_shown_at") and not deal.get("paid_at"):
        rows.append([
            button("💳 Вручную: покупатель оплатил", callback=f"override:buyer_paid:{deal_id}", style="primary")
        ])
    if deal.get("paid_at") and not deal.get("seller_transfer_confirmed"):
        rows.append([
            button("📦 Вручную: товар передан", callback=f"override:seller_transfer:{deal_id}", style="primary")
        ])
    if deal.get("seller_transfer_confirmed") and not deal.get("buyer_receipt_confirmed"):
        rows.append([
            button("🛒 Вручную: товар получен", callback=f"override:buyer_received:{deal_id}", style="primary")
        ])
    if deal.get("buyer_receipt_confirmed") and not deal.get("seller_paid_at"):
        rows.append([
            button("💸 Выплачено продавцу", callback=f"deal:sellerpaid:{deal_id}", style="success")
        ])
    if deal.get("seller_paid_at"):
        rows.append([
            button("🎉 Завершить сделку", callback=f"deal:complete:{deal_id}", style="success")
        ])
    rows.append([
        button("⚠️ Открыть спор", callback=f"deal:dispute:{deal_id}", style="danger")
    ])
    rows.append([button("❌ Отменить", callback=f"deal:cancel:{deal_id}", style="danger")])
    return markup(*rows)


def payment_keyboard(value: str, label: str) -> dict[str, Any]:
    return markup([button(label, copy_text=value, style="primary")])


def final_keyboard(settings: dict[str, str]) -> dict[str, Any] | None:
    rows: list[list[dict[str, Any]]] = []
    first: list[dict[str, Any]] = []
    if settings.get("chat_url"):
        first.append(button("💬 Чат сделок", url=settings["chat_url"], style="primary"))
    if settings.get("channel_url"):
        first.append(button("📢 Канал", url=settings["channel_url"]))
    if first:
        rows.append(first)
    if settings.get("review_url"):
        rows.append([button("⭐ Отзывы о сделках", url=settings["review_url"], style="success")])
    return {"inline_keyboard": rows} if rows else None

