import tempfile
import unittest
from pathlib import Path

from bot.app import GarantBot
from bot.config import Config


class FakeTelegram:
    def __init__(self, administrator_ids):
        self.administrator_ids = administrator_ids

    async def call(self, method, **params):
        if method == "getChatAdministrators":
            return [
                {"user": {"id": user_id, "is_bot": user_id == 999}}
                for user_id in self.administrator_ids
            ]
        if method == "getMe":
            return {"id": 999, "is_bot": True}
        raise AssertionError(method)


class AdminSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        config = Config(
            bot_token="test-token",
            deal_chat_id=-100123,
            guarantor_user_id=101,
            guarantor_username="utronix",
            owner_user_id=202,
            owner_username="LumenWOT",
            bot_display_name="Test",
            database_path=Path(self.temp.name) / "test.sqlite3",
            timer_update_seconds=60,
        )
        self.bot = GarantBot(config)
        self.bot.bot_user_id = 999
        self.deal = {"buyer_id": 10, "seller_id": 20}

    def tearDown(self):
        self.temp.cleanup()

    async def test_only_bot_and_guarantor_are_allowed_before_start(self):
        self.bot.telegram = FakeTelegram([999, 101])
        await self.bot.verify_exclusive_chat_admins(self.deal)

    async def test_extra_admin_blocks_start(self):
        self.bot.telegram = FakeTelegram([999, 101, 303])
        with self.assertRaisesRegex(ValueError, "ещё 1 администратор"):
            await self.bot.verify_exclusive_chat_admins(self.deal)


if __name__ == "__main__":
    unittest.main()
