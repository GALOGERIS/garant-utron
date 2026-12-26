from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


SUPPORTED_CURRENCIES = {"BYN", "TON"}
_CURRENCY_PLACES = {"BYN": Decimal("0.01"), "TON": Decimal("0.000000001")}


class MoneyError(ValueError):
    pass


def parse_decimal(value: str, *, allow_zero: bool = False) -> Decimal:
    normalized = value.strip().replace(" ", "").replace(",", ".")
    try:
        number = Decimal(normalized)
    except InvalidOperation as exc:
        raise MoneyError("Некорректное число") from exc
    if not number.is_finite() or number < 0 or (number == 0 and not allow_zero):
        raise MoneyError("Число должно быть больше нуля")
    return number


def normalize_currency(value: str) -> str:
    currency = value.strip().upper()
    aliases = {
        "БЕЛ": "BYN",
        "БЕЛ.РУБ": "BYN",
        "БЕЛРУБ": "BYN",
        "РУБ": "BYN",
        "ТОН": "TON",
    }
    currency = aliases.get(currency, currency)
    if currency not in SUPPORTED_CURRENCIES:
        raise MoneyError("Поддерживаются только BYN и TON")
    return currency


def quantize(value: Decimal, currency: str) -> Decimal:
    return value.quantize(_CURRENCY_PLACES[normalize_currency(currency)], rounding=ROUND_HALF_UP)


def calculate(amount: Decimal, percent: Decimal, currency: str) -> tuple[Decimal, Decimal]:
    if percent < 0 or percent > 100:
        raise MoneyError("Комиссия должна быть от 0 до 100%")
    fee = quantize(amount * percent / Decimal("100"), currency)
    payout = quantize(amount - fee, currency)
    return fee, payout


def format_amount(value: Decimal | str, currency: str) -> str:
    currency = normalize_currency(currency)
    number = quantize(Decimal(str(value)), currency)
    if currency == "BYN":
        text = f"{number:.2f}"
    else:
        text = format(number, "f").rstrip("0").rstrip(".") or "0"
    return f"{text} {currency}"


def parse_amount_command(text: str) -> tuple[Decimal, str]:
    parts = text.strip().split()
    if len(parts) != 2:
        raise MoneyError("Используйте формат: 500 BYN или 20 TON")
    amount = parse_decimal(parts[0])
    currency = normalize_currency(parts[1])
    return quantize(amount, currency), currency

