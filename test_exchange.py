from __future__ import annotations

import hashlib
import hmac
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from bot.exchange import ExchangeError, ExchangeStore, verify_telegram_init_data


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ExchangeStore(Path(self.tmp.name) / "test.sqlite3")
        self.owner = 123456789
        self.store.set_setting("market_rate_byn", "3.18", self.owner, self.owner)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_buy_markup_and_sell_commission_are_five_percent(self):
        settings = self.store.get_settings()
        self.assertEqual(settings["buy_markup_percent"], "5")
        self.assertEqual(settings["sell_commission_percent"], "5")

    def test_buy_quote_calculation(self):
        quote = self.store.quote("buy", "10")
        self.assertEqual(quote.unit_rate, "3.34")
        self.assertEqual(quote.total_byn, "33.40")

    def test_sell_quote_calculation(self):
        quote = self.store.quote("sell", "10")
        self.assertEqual(quote.unit_rate, "3.02")
        self.assertEqual(quote.total_byn, "30.20")

    def test_quote_fails_without_market_rate(self):
        self.store.set_setting("market_rate_byn", "", self.owner, self.owner)
        with self.assertRaises(ExchangeError):
            self.store.quote("buy", "1")

    def test_non_owner_cannot_change_settings(self):
        with self.assertRaises(ExchangeError):
            self.store.set_setting("buy_markup_percent", "10", 777, self.owner)

    def test_invalid_percentage_rejected(self):
        with self.assertRaises(ExchangeError):
            self.store.set_setting("sell_commission_percent", "101", self.owner, self.owner)

    def test_buy_order_locks_quote_and_wallet(self):
        order = self.store.create_order(42, "buy", "2", ton_wallet="UQAR6FdIynscc8yqnIFTFYLrQLD6_oBg3JjuRpmlxa5eQ7Fb")
        self.assertEqual(order["status"], "awaiting_payment")
        self.assertEqual(order["total_byn"], "6.68")
        self.assertEqual(order["market_rate_byn"], "3.18")

    def test_sell_order_locks_quote_and_card(self):
        order = self.store.create_order(42, "sell", "2", payout_card="4111 1111 1111 1111")
        self.assertEqual(order["status"], "awaiting_ton")
        self.assertEqual(order["total_byn"], "6.04")

    def test_receipt_does_not_confirm_payment(self):
        order = self.store.create_order(42, "buy", "1", ton_wallet="UQAR6FdIynscc8yqnIFTFYLrQLD6_oBg3JjuRpmlxa5eQ7Fb")
        order = self.store.attach_receipt(order["id"], 42, "private/receipt.jpg")
        self.assertEqual(order["status"], "payment_review")

    def test_only_owner_can_confirm_payment(self):
        order = self.store.create_order(42, "buy", "1", ton_wallet="UQAR6FdIynscc8yqnIFTFYLrQLD6_oBg3JjuRpmlxa5eQ7Fb")
        self.store.attach_receipt(order["id"], 42, "private/receipt.jpg")
        with self.assertRaises(ExchangeError):
            self.store.admin_transition(order["id"], "confirm_payment", 42, self.owner)

    def test_buy_cannot_be_marked_sent_before_payment_confirmed(self):
        order = self.store.create_order(42, "buy", "1", ton_wallet="UQAR6FdIynscc8yqnIFTFYLrQLD6_oBg3J3JujuRpmlxa5eQ7Fb")
        with self.assertRaises(ExchangeError):
            self.store.admin_transition(order["id"], "mark_sent", self.owner, self.owner, chain_tx_hash="abc")

    def test_buy_flow_requires_payment_review_then_tx_hash(self):
        order = self.store.create_order(42, "buy", "1", ton_wallet="UQAR6FdIynscc8yqnIFTFYLrQLD6_oBg3J3JujuRpmlxa5eQ7Fb")
        self.store.attach_receipt(order["id"], 42, "private/receipt.jpg")
        self.store.admin_transition(order["id"], "confirm_payment", self.owner, self.owner)
        with self.assertRaises(ExchangeError):
            self.store.admin_transition(order["id"], "mark_sent", self.owner, self.owner)
        done = self.store.admin_transition(order["id"], "mark_sent", self.owner, self.owner, chain_tx_hash="ton-out-hash")
        self.assertEqual(done["status"], "completed")

    def test_sell_flow_requires_incoming_tx_and_payout(self):
        order = self.store.create_order(42, "sell", "1", payout_card="4111111111111111")
        with self.assertRaises(ExchangeError):
            self.store.admin_transition(order["id"], "confirm_ton", self.owner, self.owner)
        self.store.admin_transition(order["id"], "confirm_ton", self.owner, self.owner, chain_tx_hash="ton-in-hash")
        self.assertEqual(self.store.get_order(order["id"])["status"], "ton_confirmed")
        self.store.admin_transition(order["id"], "mark_payout_sent", self.owner, self.owner)
        done = self.store.admin_transition(order["id"], "complete", self.owner, self.owner)
        self.assertEqual(done["status"], "completed")

    def test_user_order_list_isolation(self):
        self.store.create_order(42, "sell", "1", payout_card="4111111111111111")
        self.assertEqual(len(self.store.list_user_orders(42)), 1)
        self.assertEqual(self.store.list_user_orders(43), [])

    def test_admin_order_list_owner_only(self):
        with self.assertRaises(ExchangeError):
            self.store.list_admin_orders(42, self.owner)

    def test_bad_amount_rejected(self):
        with self.assertRaises(ExchangeError):
            self.store.quote("buy", "-1")

    def test_bad_direction_rejected(self):
        with self.assertRaises(ExchangeError):
            self.store.quote("exchange", "1")

    def test_expiring_quote(self):
        now = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
        quote = self.store.quote("buy", "1", now=now)
        self.assertEqual(quote.expires_at, "2026-11-09T12:10:00+00:00")

    def test_telegram_init_data_signature(self):
        token = "123456:TEST_TOKEN"
        auth_date = 1794225600
        user = json.dumps({"id": 123, "first_name": "Test"}, separators=(",", ":"))
        fields = {"auth_date": str(auth_date), "query_id": "AAE-test", "user": user}
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        fields["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        result = verify_telegram_init_data(urlencode(fields), token, now=auth_date + 10)
        self.assertEqual(result["user_id"], 123)

    def test_invalid_telegram_init_data_rejected(self):
        with self.assertRaises(ExchangeError):
            verify_telegram_init_data("auth_date=1&user=%7B%7D&hash=bad", "123:token", now=10)


if __name__ == "__main__":
    unittest.main()
