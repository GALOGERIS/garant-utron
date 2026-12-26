from __future__ import annotations

import getpass
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


CHAT_USERNAME = "gramtonplay"
GUARANTOR_USERNAME = "utronix"
OWNER_USERNAME = "LumenWOT"


class SetupError(RuntimeError):
    pass


def api_call(token: str, method: str, **params: Any) -> Any:
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(params, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError) as exc:
        raise SetupError(f"Нет связи с Telegram: {exc}") from exc
    if not result.get("ok"):
        raise SetupError(str(result.get("description") or "Telegram отклонил запрос"))
    return result.get("result")


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def get_token(existing: dict[str, str]) -> str:
    token = existing.get("BOT_TOKEN", "").strip()
    if token and "PASTE_" not in token:
        try:
            me = api_call(token, "getMe")
            print(f"\n✅ Найден сохранённый бот: @{me.get('username', 'unknown')}")
            return token
        except SetupError:
            print("\n⚠️ Сохранённый токен больше не работает. Вставьте новый.")
    while True:
        token = getpass.getpass("\nВставьте токен от официального @BotFather: ").strip()
        try:
            me = api_call(token, "getMe")
            print(f"✅ Токен принят. Бот: @{me.get('username', 'unknown')}")
            return token
        except SetupError as exc:
            print(f"❌ Токен не принят: {exc}")


def resolve_group(token: str) -> int:
    while True:
        try:
            chat = api_call(token, "getChat", chat_id=f"@{CHAT_USERNAME}")
            chat_id = int(chat["id"])
            print(f"✅ Чат @{CHAT_USERNAME} найден: {chat_id}")
            return chat_id
        except (SetupError, KeyError, ValueError) as exc:
            print(
                f"\n⚠️ Пока не могу открыть @{CHAT_USERNAME}: {exc}\n"
                "Добавьте бота в этот чат администратором, затем нажмите Enter."
            )
            input()


def discover_people(token: str, existing: dict[str, str]) -> tuple[int, int]:
    guarantor_id = int(existing.get("GUARANTOR_USER_ID", "0") or 0)
    owner_id = int(existing.get("OWNER_USER_ID", "0") or 0)
    if guarantor_id and owner_id:
        print("✅ ID гаранта и скрытого владельца уже сохранены.")
        return guarantor_id, owner_id

    api_call(token, "deleteWebhook", drop_pending_updates=False)
    print(
        "\nНужно один раз связать роли с неизменяемыми Telegram ID.\n"
        f"1. @{GUARANTOR_USERNAME} открывает личный чат с новым ботом и отправляет /start.\n"
        f"2. @{OWNER_USERNAME} делает то же самое.\n"
        "Окно можно оставить открытым — программа сама увидит оба сообщения.\n"
    )
    offset: int | None = None
    while not (guarantor_id and owner_id):
        params: dict[str, Any] = {"timeout": 25, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        updates = api_call(token, "getUpdates", **params)
        for update in updates:
            offset = int(update["update_id"]) + 1
            message = update.get("message") or {}
            sender = message.get("from") or {}
            chat = message.get("chat") or {}
            username = str(sender.get("username") or "")
            text = str(message.get("text") or "").split("@", 1)[0].strip().lower()
            if chat.get("type") != "private" or text != "/start":
                continue
            if username.casefold() == GUARANTOR_USERNAME.casefold() and not guarantor_id:
                guarantor_id = int(sender["id"])
                print(f"✅ Гарант @{GUARANTOR_USERNAME} подключён.")
            if username.casefold() == OWNER_USERNAME.casefold() and not owner_id:
                owner_id = int(sender["id"])
                print(f"✅ Скрытый владелец @{OWNER_USERNAME} подключён.")
    return guarantor_id, owner_id


def save_settings(path: Path, token: str, chat_id: int, guarantor_id: int, owner_id: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = f"""# Закрытые настройки. Не публиковать и не пересылать посторонним.
BOT_TOKEN={token}
DEAL_CHAT_ID={chat_id}
GUARANTOR_USER_ID={guarantor_id}
GUARANTOR_USERNAME={GUARANTOR_USERNAME}
OWNER_USER_ID={owner_id}
OWNER_USERNAME={OWNER_USERNAME}
BOT_DISPLAY_NAME=UTRON Garant Bot
DATABASE_PATH=data/garant_bot.sqlite3
TIMER_UPDATE_SECONDS=60
REMINDER_MINUTES=10
STALLED_MINUTES=60
"""
    path.write_text(content, encoding="utf-8")


def main() -> int:
    root = Path(__file__).resolve().parent
    configured_path = os.getenv("BOT_ENV_FILE", "").strip()
    env_path = Path(configured_path) if configured_path else root / ".env"
    if not env_path.is_absolute():
        env_path = root / env_path
    existing = read_env(env_path)
    print("=" * 58)
    print("  ПЕРВЫЙ ЗАПУСК UTRON GARANT BOT")
    print("=" * 58)
    try:
        token = get_token(existing)
        chat_id = int(existing.get("DEAL_CHAT_ID", "0") or 0) or resolve_group(token)
        guarantor_id, owner_id = discover_people(token, existing)
        save_settings(env_path, token, chat_id, guarantor_id, owner_id)
    except (SetupError, KeyboardInterrupt) as exc:
        print(f"\n❌ Настройка остановлена: {exc}")
        return 1
    print(f"\n✅ Настройка завершена. Закрытый файл сохранён: {env_path}")
    print("Теперь запускается основной бот.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
