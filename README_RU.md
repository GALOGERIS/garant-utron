# UTRONIX v001 — Telegram Mini App starter

Это первая запускаемая основа: Telegram-бот + Web App + локальный API + SQLite.
Интерфейс собран на основе реальных CSS-компонентов `web/index.html` из предоставленного
LUMTRIX MARKET v011: та же мобильная ширина, палитра, карточки, hero, нижняя навигация,
профиль, поля, модальные окна и визуальная система. Брендинг и содержимое заменены на UTRONIX.

## Что уже есть
- Главная и каталог девяти режимов: Rolls, Arena, Surf, Upgrade, Mines, Tower, Wheel, NFT Chest, Castle.
- Игры открываются в бесплатном демо-режиме с условными UTX-очками.
- Telegram Web App SDK: разворачивание окна и отображение Telegram-профиля.
- API с проверкой подписи `initData` Telegram (когда `DEMO_AUTH=0`).
- SQLite: ручные заявки на пополнение/вывод и журнал админских решений.
- Админские API-методы ограничены `ADMIN_IDS`, повторная обработка заявки блокируется.
- Токен и ID админов берутся из `.env`, не из HTML.

## Важно для этой сборки
Реальные денежные ставки, зачисление TON на игровой баланс и отправка TON отключены.
Тестовые формы только создают записи заявок; отметка администратором меняет статус,
но не подписывает и не отправляет транзакцию. Перед production нужны проверка лицензии
для конкретной юрисдикции, возрастные/KYC/AML-процессы, лимиты и responsible-gambling
контроли, аудит безопасности, проверка TON-платежей и защита от повторных транзакций.

## Запуск на Android / Termux
1. Распакуй архив в `~/UTRONIX`.
2. Установи зависимости:
   `pkg update && pkg install python -y`
   `pip install -r requirements.txt`
3. Скопируй `.env.example` в `.env` и заполни `BOT_TOKEN`, `WEBAPP_URL`, `ADMIN_IDS`.
4. Запусти API: `python server.py`
5. Во втором окне Termux запусти бота: `python bot.py`
6. Для Telegram Web App нужен постоянный HTTPS URL. На первом этапе можно использовать
   поддерживаемый HTTPS-туннель; затем лучше подключить постоянный домен.

## Локальный просмотр
`DEMO_AUTH=1` позволяет открыть страницу без Telegram. Это только режим разработки.
Перед публикацией установи `DEMO_AUTH=0` и проверь вход из Telegram.

## API
- `GET /api/health`
- `GET /api/me`
- `GET /api/wallet/requests`
- `POST /api/wallet/request` — JSON: `{"kind":"deposit","amount":1.5,"details":"test"}`
- `GET /api/admin/requests` — только ADMIN_IDS
- `POST /api/admin/request/ID` — JSON: `{"action":"reviewed","note":"..."}`

Все запросы API, кроме health, принимают заголовок `X-Telegram-Init-Data`.
В текущем HTML формы пока демонстрационные и используют локальный список; следующим этапом
подключим их к API и добавим админ-экран непосредственно в Web App.
