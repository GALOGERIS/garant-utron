import tempfile
import unittest
from pathlib import Path

from bot.app import GarantBot
from bot.config import Config
from bot.messages import render_status


class RoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(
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
        self.bot = GarantBot(self.config)

    def tearDown(self):
        self.temp.cleanup()

    def test_guarantor_and_hidden_owner_have_control(self):
        self.assertTrue(self.bot.is_operator(101))
        self.assertTrue(self.bot.is_operator(202))
        self.assertFalse(self.bot.is_operator(303))
        self.assertFalse(self.bot.is_owner(101))
        self.assertTrue(self.bot.is_owner(202))

    def test_hidden_owner_is_absent_from_public_status(self):
        deal = {
            "id": 1,
            "status": "active",
            "buyer_id": 10,
            "seller_id": 20,
            "amount": "100.00",
            "currency": "BYN",
            "fee_percent": "5",
            "fee_amount": "5.00",
            "payout_amount": "95.00",
            "buyer_terms_confirmed": 1,
            "seller_terms_confirmed": 1,
            "started_at": None,
            "completed_at": None,
        }
        text = render_status(deal, None, None, self.config.guarantor_username)
        self.assertIn("@utronix", text)
        self.assertNotIn("LumenWOT", text)


if __name__ == "__main__":
    unittest.main()
