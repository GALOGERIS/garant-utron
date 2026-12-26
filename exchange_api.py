"""HTTP API for the UTRON Telegram TON Exchange Mini App (aiohttp)."""
from __future__ import annotations
import json, logging, mimetypes, os, secrets
from pathlib import Path
from aiohttp import web
from .exchange import ExchangeError, ExchangeStore, verify_telegram_init_data

LOG = logging.getLogger(__name__)
MAX_RECEIPT = 5 * 1024 * 1024


def create_app(*, bot_token: str, owner_id: int, database_path: Path | str,
               webapp_dir: Path | str, receipt_dir: Path | str,
               telegram_api=None) -> web.Application:
    store = ExchangeStore(database_path)
    receipts = Path(receipt_dir); receipts.mkdir(parents=True, exist_ok=True)
    static = Path(webapp_dir)
    app = web.Application(client_max_size=MAX_RECEIPT + 65536)
    app["exchange_store"] = store
    app["owner_id"] = int(owner_id)

    def user(request):
        raw = request.headers.get("X-Telegram-Init-Data", "")
        data = verify_telegram_init_data(raw, bot_token)
        try:
            return int(data["user"]["id"])
        except (KeyError, TypeError, ValueError):
            raise ExchangeError("Не удалось определить Telegram-пользователя")

    async def notify_owner(text):
        if telegram_api:
            try: await telegram_api("sendMessage", {"chat_id": owner_id, "text": text})
            except Exception: LOG.exception("Owner notification failed")

    async def public_config(request):
        s = store.get_settings()
        return web.json_response({"market_rate_byn": s["market_rate_byn"]})

    async def quote(request):
        uid = user(request); body = await request.json()
        q = store.quote(str(body.get("side", "")), body.get("ton_amount"))
        return web.json_response(q.as_dict())

    async def create_order(request):
        uid = user(request); body = await request.json()
        s = store.get_settings()
        side = str(body.get("side", ""))
        if side == "buy" and not s["bank_payment_details"].strip():
            raise ExchangeError("Администратор ещё не настроил реквизиты для оплаты")
        if side == "sell" and not s["ton_receiving_wallet"].strip():
            raise ExchangeError("Администратор ещё не настроил TON-кошелёк для приёма")
        order = store.create_order(uid, side, body.get("ton_amount"),
            ton_wallet=body.get("ton_wallet"), payout_card=body.get("payout_card"))
        result = {"id": order["id"], "side": order["side"], "status": order["status"],
                  "ton_amount": order["ton_amount"], "total_byn": order["total_byn"],
                  "unit_rate_byn": order["unit_rate_byn"]}
        if order["side"] == "buy": result["payment_details"] = s["bank_payment_details"]
        else: result["ton_receiving_wallet"] = s["ton_receiving_wallet"]
        await notify_owner(f"Новая заявка TON №{order['id']}\nТип: {order['side']}\nTON: {order['ton_amount']}\nСумма: {order['total_byn']} BYN\nПользователь: {uid}")
        return web.json_response(result, status=201)

    async def mine(request):
        uid = user(request)
        orders = store.list_user_orders(uid)
        for o in orders: o.pop("payout_card", None); o.pop("receipt_path", None)
        return web.json_response({"orders": orders})

    async def upload_receipt(request):
        uid = user(request); reader = await request.multipart(); order_id = None; saved = None
        route_order_id = int(request.match_info["order_id"])
        async for part in reader:
            if part.name == "order_id":
                order_id = int((await part.text()).strip())
            elif part.name == "receipt":
                content_type = part.headers.get("Content-Type", "").split(";", 1)[0].lower()
                data = await part.read(decode=False)
                if not data or len(data) > MAX_RECEIPT:
                    raise ExchangeError("Файл пустой или больше 5 МБ")
                if content_type == "application/pdf" and data.startswith(b"%PDF-"):
                    suffix = ".pdf"
                elif content_type == "image/jpeg" and data.startswith(b"\xff\xd8\xff"):
                    suffix = ".jpg"
                elif content_type == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
                    suffix = ".png"
                elif content_type == "image/webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                    suffix = ".webp"
                else:
                    raise ExchangeError("Принимается корректное изображение JPG, PNG, WebP или PDF")
                saved = receipts / f"{secrets.token_hex(16)}{suffix}"
                saved.write_bytes(data)
        if order_id != route_order_id or not saved:
            if saved: saved.unlink(missing_ok=True)
            raise ExchangeError("Нужны корректные order_id и файл receipt")
        try:
            order = store.attach_receipt(order_id, uid, str(saved))
        except Exception:
            saved.unlink(missing_ok=True)
            raise
        await notify_owner(f"Пользователь приложил чек к заявке №{order_id}. Проверьте фактическое поступление BYN в банке; чек сам по себе не подтверждает оплату.")
        return web.json_response({"ok": True, "status": order["status"]})

    async def admin_receipt(request):
        uid = user(request)
        if uid != owner_id: raise ExchangeError("Недостаточно прав")
        order = store.get_order(int(request.match_info["order_id"]))
        if not order or not order.get("receipt_path"):
            raise ExchangeError("Чек не найден")
        path = Path(order["receipt_path"]).resolve()
        root = receipts.resolve()
        if path.parent != root or not path.is_file():
            raise ExchangeError("Файл чека недоступен")
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return web.FileResponse(path, headers={
            "Content-Type": content_type,
            "Content-Disposition": f'attachment; filename="receipt-{order["id"]}{path.suffix}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        })

    async def admin_orders(request):
        uid = user(request)
        if uid != owner_id: raise ExchangeError("Недостаточно прав")
        return web.json_response({"orders": store.list_admin_orders(uid, owner_id)})

    async def admin_settings(request):
        uid = user(request)
        if uid != owner_id: raise ExchangeError("Недостаточно прав")
        if request.method == "GET":
            return web.json_response(store.get_settings())
        body = await request.json()
        key, value = body.get("key"), body.get("value")
        store.set_setting(key, value, uid, owner_id)
        return web.json_response({"ok": True, "settings": store.get_settings()})

    async def admin_action(request):
        uid = user(request)
        if uid != owner_id: raise ExchangeError("Недостаточно прав")
        body = await request.json()
        result = store.admin_transition(int(body["order_id"]), str(body["action"]), uid, owner_id,
            chain_tx_hash=body.get("chain_tx_hash"), note=body.get("note"))
        if telegram_api:
            status_text = {
                "payment_confirmed": "Оплата BYN подтверждена. Ожидайте отправки TON.",
                "completed": "Ваша заявка на обмен TON завершена.",
                "rejected": "Ваша заявка отклонена. Свяжитесь с поддержкой для уточнения.",
                "ton_confirmed": "Поступление TON подтверждено. Ожидайте выплату BYN.",
                "payout_sent": "Выплата BYN отправлена. Ожидается завершение заявки.",
            }.get(result["status"], "Статус вашей заявки обновлён.")
            if result.get("chain_tx_hash"):
                status_text += f"\nTX Hash: {result['chain_tx_hash']}"
            try: await telegram_api("sendMessage", {"chat_id": result["telegram_user_id"], "text": f"Заявка №{result['id']}: {status_text}"})
            except Exception: LOG.exception("Customer notification failed")
        return web.json_response({"ok": True, "order": result})

    @web.middleware
    async def errors(request, handler):
        try: return await handler(request)
        except ExchangeError as exc: return web.json_response({"error": str(exc)}, status=400)
        except (ValueError, KeyError, json.JSONDecodeError): return web.json_response({"error": "Некорректный запрос"}, status=400)

    app.middlewares.append(errors)
    app.router.add_get('/api/exchange/public-config', public_config)
    app.router.add_post('/api/exchange/quote', quote)
    app.router.add_post('/api/exchange/orders', create_order)
    app.router.add_get('/api/exchange/orders/mine', mine)
    app.router.add_post('/api/exchange/orders/{order_id}/receipt', upload_receipt)
    app.router.add_get('/api/exchange/admin/orders/{order_id}/receipt', admin_receipt)
    app.router.add_get('/api/exchange/admin/orders', admin_orders)
    app.router.add_get('/api/exchange/admin/settings', admin_settings)
    app.router.add_post('/api/exchange/admin/settings', admin_settings)
    app.router.add_post('/api/exchange/admin/action', admin_action)
    app.router.add_get('/', lambda r: web.HTTPFound('/webapp/'))
    app.router.add_get('/webapp/', lambda r: web.FileResponse(static / 'index.html'))
    app.router.add_static('/webapp/', static, show_index=False)
    return app
