import unittest

from bot.keyboards import admin_deal_keyboard, public_deal_keyboard
from bot.messages import stage_info


def deal(**changes):
    value = {
        "id": 7,
        "status": "active",
        "amount": "100.00",
        "currency": "BYN",
        "buyer_terms_confirmed": 0,
        "seller_terms_confirmed": 0,
        "payment_details_shown_at": None,
        "buyer_payment_sent_at": None,
        "paid_at": None,
        "seller_transfer_confirmed": 0,
        "buyer_receipt_confirmed": 0,
        "seller_paid_at": None,
    }
    value.update(changes)
    return value


class WorkflowTests(unittest.TestCase):
    def button_texts(self, markup):
        return [button["text"] for row in markup["inline_keyboard"] for button in row]

    def test_public_keyboard_only_shows_current_action(self):
        texts = self.button_texts(public_deal_keyboard(deal()))
        self.assertIn("✅ Подтвердить условия", texts)
        self.assertNotIn("📦 Товар передан", texts)

        waiting = deal(
            buyer_terms_confirmed=1,
            seller_terms_confirmed=1,
            payment_details_shown_at="2026-01-01T00:00:00+00:00",
        )
        texts = self.button_texts(public_deal_keyboard(waiting))
        self.assertIn("💳 Я оплатил и отправил чек", texts)
        self.assertNotIn("✅ Товар получен", texts)

    def test_stage_progression(self):
        self.assertEqual(stage_info(deal())[0], "1/6")
        self.assertEqual(stage_info(deal(
            buyer_terms_confirmed=1,
            seller_terms_confirmed=1,
            payment_details_shown_at="x",
            buyer_payment_sent_at="x",
            paid_at="x",
            seller_transfer_confirmed=1,
        ))[0], "5/6")
        self.assertEqual(stage_info(deal(
            buyer_terms_confirmed=1,
            seller_terms_confirmed=1,
            payment_details_shown_at="x",
            buyer_payment_sent_at="x",
            paid_at="x",
            seller_transfer_confirmed=1,
            buyer_receipt_confirmed=1,
            seller_paid_at="x",
        )), ("6/6", "Готово к завершению"))

    def test_dispute_freezes_public_and_admin_actions(self):
        frozen = deal(status="dispute")
        self.assertEqual(
            self.button_texts(public_deal_keyboard(frozen)),
            ["⚠️ Спор рассматривает гарант"],
        )
        self.assertEqual(
            self.button_texts(admin_deal_keyboard(frozen)),
            ["▶️ Возобновить сделку", "❌ Отменить"],
        )


if __name__ == "__main__":
    unittest.main()
