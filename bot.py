#!/usr/bin/env python3
import os, asyncio
from dotenv import load_dotenv
load_dotenv()
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, WebAppInfo, ReplyKeyboardMarkup, KeyboardButton

TOKEN=os.getenv("BOT_TOKEN","").strip()
WEBAPP_URL=os.getenv("WEBAPP_URL","").strip()
if not TOKEN: raise SystemExit("Укажи BOT_TOKEN в .env")
if not WEBAPP_URL.startswith("https://"): raise SystemExit("WEBAPP_URL должен быть HTTPS-адресом")

dp=Dispatcher()
@dp.message(CommandStart())
async def start(message: Message):
    kb=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Открыть UTRONIX",web_app=WebAppInfo(url=WEBAPP_URL))]],resize_keyboard=True)
    await message.answer("Добро пожаловать в UTRONIX. Открой игровую платформу кнопкой ниже.",reply_markup=kb)

async def main():
    bot=Bot(TOKEN)
    await dp.start_polling(bot)
if __name__=="__main__": asyncio.run(main())
