import unittest
from decimal import Decimal

from bot.money import MoneyError, calculate, format_amount, parse_amount_command, parse_decimal


class MoneyTests(unittest.TestCase):
    def test_byn_calculation(self):
        fee, payout = calculate(Decimal("34"), Decimal("5"), "BYN")
        self.assertEqual(fee, Decimal("1.70"))
        self.assertEqual(payout, Decimal("32.30"))
        self.assertEqual(format_amount(payout, "BYN"), "32.30 BYN")

    def test_ton_calculation_keeps_precision(self):
        fee, payout = calculate(Decimal("1.234567891"), Decimal("2.5"), "TON")
        self.assertEqual(fee, Decimal("0.030864197"))
        self.assertEqual(payout, Decimal("1.203703694"))

    def test_comma_and_alias(self):
        amount, currency = parse_amount_command("12,50 тон")
        self.assertEqual(amount, Decimal("12.500000000"))
        self.assertEqual(currency, "TON")

    def test_invalid_percent(self):
        with self.assertRaises(MoneyError):
            calculate(Decimal("100"), Decimal("101"), "BYN")

    def test_non_finite_number_rejected(self):
        with self.assertRaises(MoneyError):
            parse_decimal("NaN")

    def test_unsupported_currency_rejected(self):
        with self.assertRaisesRegex(MoneyError, "только BYN и TON"):
            parse_amount_command("500 USD")


if __name__ == "__main__":
    unittest.main()

