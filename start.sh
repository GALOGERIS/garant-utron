#!/data/data/com.termux/files/usr/bin/bash

cd "$HOME/my_bot/UTRON_Garant_Bot_READY/01_BOT_CODE" || exit 1
mkdir -p logs

LOCAL_URL="http:$(printf '//')127.0.0.1:8081"

echo "Проверяю API..."
if curl -fsS "$LOCAL_URL/webapp/" >/dev/null 2>&1; then
    echo "API уже работает."
else
    nohup python run_exchange_api.py > logs/api.log 2>&1 &
    echo "API запускается."
fi

sleep 2

echo "Проверяю Cloudflare..."
if pgrep -f '[c]loudflared tunnel' >/dev/null; then
    echo "Cloudflare уже работает."
else
    nohup cloudflared tunnel --url "$LOCAL_URL" > logs/cloudflare.log 2>&1 &
    echo "Cloudflare запускается."
fi

echo "Проверяю Telegram-бота..."
if pgrep -f '[p]ython run.py' >/dev/null; then
    echo "Бот уже работает."
else
    nohup python run.py > logs/bot.log 2>&1 &
    echo "Бот запускается."
fi

sleep 3
echo
echo "Проверка завершена."
echo "HTTPS-адрес Cloudflare:"
grep -o 'https://[^ ]*' logs/cloudflare.log | head -n 1
echo
echo "Логи: папка logs"
