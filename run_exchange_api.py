"""Run Mini App API alongside the existing bot as a separate process."""
import asyncio, os
from pathlib import Path
from aiohttp import web
from bot.config import Config
from bot.exchange_api import create_app
from bot.telegram import TelegramClient

ROOT = Path(__file__).resolve().parent
config = Config.load(ROOT)
client = TelegramClient(config.bot_token)
async def telegram_api(method, payload):
    return await client.call(method, **payload)

app = create_app(bot_token=config.bot_token, owner_id=config.owner_user_id,
    database_path=config.database_path, webapp_dir=ROOT / 'webapp',
    receipt_dir=ROOT / 'data' / 'exchange_receipts', telegram_api=telegram_api)

if __name__ == '__main__':
    web.run_app(app, host=os.getenv('EXCHANGE_HOST', '127.0.0.1'),
                port=int(os.getenv('EXCHANGE_PORT', '8081')))
