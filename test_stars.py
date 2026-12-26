import asyncio
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace

from bot import stars
from bot.app import GarantBot


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.messages = []

    async def call(self, method, **kwargs):
        self.calls.append((method, kwargs))
        return {"message_id": 123}

    async def send_message(self, chat_id, text, reply_markup=None, reply_to_message_id=None):
        self.messages.append((chat_id, text, reply_markup))
        return {"message_id": 456}


class FakeBot:
    def __init__(self):
        self.telegram = FakeTelegram()
        self.operators = {100, 200}

    def is_operator(self, user_id):
        return user_id in self.operators


class StarsTests(unittest.TestCase):
    def setUp(self):
        stars._user_states.clear()
        stars._processed_requests.clear()
        self.bot = FakeBot()

    def run_async(self, coro):
        return asyncio.run(coro)

    def message(self, user_id, chat_id, text, message_id):
        return {
            "message_id": message_id,
            "from": {"id": user_id, "first_name": "Tester"},
            "chat": {"id": chat_id, "type": "private"},
            "text": text,
        }

    def test_buy_ton_flow_sends_moderation_card(self):
        self.run_async(stars.process_stars_messages(self.bot, self.message(10, 10, "/buy_ton", 1), 10, 10, "/buy_ton"))
        self.run_async(stars.process_stars_messages(self.bot, self.message(10, 10, "2.5", 2), 10, 10, "2.5"))
        self.run_async(stars.process_stars_messages(self.bot, self.message(10, 10, "наш", 3), 10, 10, "наш"))
        sent = [call for call in self.bot.telegram.calls if call[0] == "sendMessage"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1]["chat_id"], "@ordergramton")
        self.assertIn("ПОКУПКА TON", sent[0][1]["text"])
        self.assertIn("2.5 TON", sent[0][1]["text"])

    def test_sell_ton_flow_sends_moderation_card(self):
        self.run_async(stars.process_stars_messages(self.bot, self.message(11, 11, "/sell_ton", 1), 11, 11, "/sell_ton"))
        self.run_async(stars.process_stars_messages(self.bot, self.message(11, 11, "3", 2), 11, 11, "3"))
        self.run_async(stars.process_stars_messages(self.bot, self.message(11, 11, "4 BYN", 3), 11, 11, "4 BYN"))
        sent = [call for call in self.bot.telegram.calls if call[0] == "sendMessage"]
        self.assertEqual(len(sent), 1)
        self.assertIn("ПРОДАЖА TON", sent[0][1]["text"])

    def test_stars_invoice_and_precheckout(self):
        self.run_async(stars.process_stars_messages(self.bot, self.message(12, 12, "/buy_stars", 1), 12, 12, "/buy_stars"))
        self.run_async(stars.process_stars_messages(self.bot, self.message(12, 12, "50", 2), 12, 12, "50"))
        invoice = [call for call in self.bot.telegram.calls if call[0] == "sendInvoice"]
        self.assertEqual(len(invoice), 1)
        self.assertEqual(invoice[0][1]["currency"], "XTR")
        self.assertEqual(invoice[0][1]["prices"][0]["amount"], 50)
        payload = invoice[0][1]["payload"]
        self.run_async(stars.process_stars_messages(
            self.bot,
            {"pre_checkout_query": {"id": "pc1", "invoice_payload": payload, "from": {"id": 12}, "currency": "XTR", "total_amount": 50}},
            None, 12, "",
        ))
        answer = [call for call in self.bot.telegram.calls if call[0] == "answerPreCheckoutQuery"]
        self.assertTrue(answer[0][1]["ok"])

    def test_stars_payment_confirmation(self):
        msg = self.message(12, 12, "", 5)
        msg["successful_payment"] = {"total_amount": 50, "currency": "XTR", "invoice_payload": "inv_123_12"}
        handled = self.run_async(stars.process_stars_messages(self.bot, msg, 12, 12, ""))
        self.assertTrue(handled)
        self.assertIn("50 XTR", self.bot.telegram.messages[-1][1])

    def test_only_operator_can_moderate_ton_request(self):
        query = {
            "id": "cb1", "data": "approve_buy_123_999",
            "from": {"id": 100, "username": "utronix"},
            "message": {"message_id": 77, "chat": {"id": -100123, "username": "ordergramton"}, "text": "Card"},
        }
        handled = self.run_async(stars.process_stars_messages(self.bot, {"callback_query": query}, -100123, 100, ""))
        self.assertTrue(handled)
        self.assertEqual(self.bot.telegram.messages[-1][0], 999)

        query["from"]["id"] = 9999
        self.run_async(stars.process_stars_messages(self.bot, {"callback_query": query}, -100123, 9999, ""))
        last_call = self.bot.telegram.calls[-1]
        self.assertEqual(last_call[0], "answerCallbackQuery")
        self.assertTrue(last_call[1]["show_alert"])

    def test_garantbot_routes_stars_callback_before_deal_callback(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = SimpleNamespace(
                database_path=Path(tmp) / "test.sqlite3",
                guarantor_user_id=100,
                owner_user_id=200,
                guarantor_username="utronix",
                deal_chat_id=-1001,
                bot_token="test-token",
            )
            app = GarantBot(config)
            app.telegram = self.bot.telegram
            query = {
                "id": "cb2", "data": "approve_sell_321_777",
                "from": {"id": 100, "username": "utronix"},
                "message": {"message_id": 88, "chat": {"id": -100123, "username": "ordergramton"}, "text": "Sale"},
            }
            self.run_async(app.handle_update({"callback_query": query}))
            self.assertEqual(self.bot.telegram.messages[-1][0], 777)

    def test_precheckout_is_routed_from_top_level_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = SimpleNamespace(
                database_path=Path(tmp) / "test.sqlite3",
                guarantor_user_id=100,
                owner_user_id=200,
                guarantor_username="utronix",
                deal_chat_id=-1001,
                bot_token="test-token",
            )
            app = GarantBot(config)
            app.telegram = self.bot.telegram
            update = {"pre_checkout_query": {
                "id": "pc2", "invoice_payload": "inv_123_12", "from": {"id": 12}, "currency": "XTR", "total_amount": 50,
            }}
            self.run_async(app.handle_update(update))
            self.assertEqual(self.bot.telegram.calls[-1][0], "answerPreCheckoutQuery")
            self.assertTrue(self.bot.telegram.calls[-1][1]["ok"])


if __name__ == "__main__":
    unittest.main()
