from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Config:
    bot_token: str
    deal_chat_id: int
    guarantor_user_id: int
    guarantor_username: str
    owner_user_id: int
    owner_username: str
    bot_display_name: str
    database_path: Path
    timer_update_seconds: int
    reminder_minutes: int = 10
    stalled_minutes: int = 60

    @classmethod
    def load(cls, root: Path) -> "Config":
        env_value = os.getenv("BOT_ENV_FILE", "").strip()
        env_path = Path(env_value) if env_value else root / ".env"
        if not env_path.is_absolute():
            env_path = root / env_path
        _load_dotenv(env_path)
        token = os.getenv("BOT_TOKEN", "").strip()
        chat_id = os.getenv("DEAL_CHAT_ID", "").strip()
        guarantor_id = os.getenv("GUARANTOR_USER_ID", "").strip()
        owner_id = os.getenv("OWNER_USER_ID", "").strip()
        missing = [
            name
            for name, value in (
                ("BOT_TOKEN", token),
                ("DEAL_CHAT_ID", chat_id),
                ("GUARANTOR_USER_ID", guarantor_id),
                ("OWNER_USER_ID", owner_id),
            )
            if not value
        ]
        if missing:
            raise RuntimeError("Не заполнены настройки: " + ", ".join(missing))
        try:
            parsed_chat_id = int(chat_id)
            parsed_guarantor_id = int(guarantor_id)
            parsed_owner_id = int(owner_id)
        except ValueError as exc:
            raise RuntimeError(
                "DEAL_CHAT_ID, GUARANTOR_USER_ID и OWNER_USER_ID должны быть числами"
            ) from exc
        db_value = os.getenv("DATABASE_PATH", "data/garant_bot.sqlite3")
        db_path = Path(db_value)
        if not db_path.is_absolute():
            db_path = root / db_path
        return cls(
            bot_token=token,
            deal_chat_id=parsed_chat_id,
            guarantor_user_id=parsed_guarantor_id,
            # В этой сборке публичное имя гаранта фиксировано: в сообщениях показываем
            # только @utronix, даже если в старом .env осталась склеенная строка.
            guarantor_username="utronix",
            owner_user_id=parsed_owner_id,
            owner_username=os.getenv("OWNER_USERNAME", "LumenWOT").lstrip("@"),
            bot_display_name=os.getenv("BOT_DISPLAY_NAME", "Гарант-сервис"),
            database_path=db_path,
            timer_update_seconds=max(30, int(os.getenv("TIMER_UPDATE_SECONDS", "60"))),
            reminder_minutes=max(1, int(os.getenv("REMINDER_MINUTES", "10"))),
            stalled_minutes=max(5, int(os.getenv("STALLED_MINUTES", "60"))),
        )

