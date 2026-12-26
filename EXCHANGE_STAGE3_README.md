# UTRON TON Exchange — Stage 3 backend integration

This is an additive module. The existing bot entry point and handlers are not modified.

## Install and run

From `01_BOT_CODE` install `aiohttp` if missing:

```sh
python -m pip install aiohttp
```

Start the existing bot as usual in one terminal. Start the API in another:

```sh
python run_exchange_api.py
```

By default it listens on `127.0.0.1:8081`. Put an HTTPS reverse proxy/tunnel in front of it before setting the Telegram Mini App URL. Never expose the server directly to the public internet without HTTPS and firewalling.

## Before real orders

1. Configure `market_rate_byn`, `bank_payment_details`, `buy_markup_percent=5`, `sell_commission_percent=5` and `ton_receiving_wallet` in the `exchange_settings` table using a trusted admin setup. Bank details are intentionally not returned by public-config.
2. The API shares the existing bot SQLite database. Do not run multiple copies against different DB paths.
3. Telegram `initData` is validated on every private API route. Public config contains only market rate.
4. Receipt endpoint: `POST /api/exchange/orders/{order_id}/receipt` multipart fields `order_id`, `receipt` (image/PDF, max 5 MB). It only moves the order to review; it does not confirm payment.
5. Owner endpoints: `GET /api/exchange/admin/orders`, `GET/POST /api/exchange/admin/settings`, `POST /api/exchange/admin/action`.

## Manual settlement only

Owner confirms actual bank credit before `confirm_payment`, and actual incoming TON before `confirm_ton`. Buy completion requires `mark_sent` with transaction hash. Sell payout uses `mark_payout_sent`, then `complete`. No wallet keys, automatic transfers, or seed phrases are implemented.

## Important scope

This stage supplies API routes and serves the Stage 2 static frontend. The Stage 2 UI currently does not yet expose receipt upload or owner administration screens; these routes are available for the next UI iteration. Live market-rate fetching and Telegram bot menu-button registration are not enabled yet. Do not treat this as production-ready until configured, HTTPS-hosted, and security-reviewed.
