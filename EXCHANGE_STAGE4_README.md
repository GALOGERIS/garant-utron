# UTRON Exchange — Stage 4

Stage 4 adds the customer receipt-upload flow and the owner dashboard to the existing Stage 3 exchange module.

## Included changes

- Customer can attach a JPG, PNG, WebP, or PDF receipt (maximum 5 MB) to a buy order.
- Receipt upload only changes the order to `payment_review`; it never confirms a bank payment.
- Owner-only dashboard appears after Telegram `initData` validation and owner ID check.
- Owner can edit market rate, buy markup, sell commission, Belarusbank payment details, receiving TON wallet, and quote lifetime without restarting the API.
- Owner can inspect all orders, download uploaded receipts, confirm actual BYN/TON receipt, reject eligible orders, enter TON transaction hashes, and mark payouts/completions.
- Customer receives Telegram bot notifications when the owner changes the order status (provided the customer has started the bot and Telegram allows the message).
- Receipt download is owner-only and uses a server-side path check.
- Existing bot handlers, `.env`, and SQLite database schema/data are not replaced.

## Safe installation on Termux

1. Stop the API process with `CTRL+C` in the Termux session where it is running. Leave the Telegram bot running if it is already running.
2. Make a fresh backup of the project folder before applying the patch.
3. Extract this ZIP into `~/my_bot` and allow it to overwrite **only** these files:
   - `UTRON_Garant_Bot_READY/01_BOT_CODE/bot/exchange_api.py`
   - `UTRON_Garant_Bot_READY/01_BOT_CODE/webapp/index.html`
   - `UTRON_Garant_Bot_READY/01_BOT_CODE/webapp/app.js`
   - `UTRON_Garant_Bot_READY/01_BOT_CODE/webapp/styles.css`
   - `UTRON_Garant_Bot_READY/01_BOT_CODE/EXCHANGE_STAGE4_README.md`
4. Do not replace `.env`, `data/garant_bot.sqlite3`, `run.py`, `storage.py`, or the existing bot folders.
5. From `~/my_bot/UTRON_Garant_Bot_READY/01_BOT_CODE`, run:

```sh
python -m compileall -q bot run.py run_exchange_api.py
python -m pytest -q
python run_exchange_api.py
```

6. In Telegram, open the Mini App from its configured Telegram Web App button/menu after HTTPS hosting is configured. A plain `http://127.0.0.1:8081` address is only local to the phone and is not a public Telegram Mini App URL.

## First configuration

Open the Mini App as the owner Telegram account (`owner_user_id` in `.env`). The owner dashboard appears at the bottom. Set:

- Market TON rate in BYN (must be a positive value)
- Buy markup (default 5%)
- Sell commission (default 5%)
- Belarusbank payment details (account/card details and recipient information)
- TON receiving wallet
- Quote lifetime (1–60 minutes)

Save the settings. The API applies them immediately; no restart is needed. Never enter a seed phrase or private key.

## Safety / launch limitations

- This is a manual-settlement exchange. No bank transfer or TON transfer is automated.
- Confirm BYN only after checking the actual bank balance/transaction, not from a screenshot.
- Confirm TON only after checking the incoming transaction on-chain.
- Do not send TON before confirmed payment; do not pay BYN before confirmed TON receipt.
- Do not accept real orders until HTTPS, Telegram Web App URL/menu configuration, payment details, rate, and receiving wallet are configured and tested end-to-end.
- The app stores the customer payout card and uploaded receipt in the existing SQLite DB/filesystem. Restrict device/server access and set a retention/deletion policy before production.
- Keep the API bound to `127.0.0.1`; use a properly configured HTTPS tunnel/reverse proxy. Never bind the API directly to the public internet.
