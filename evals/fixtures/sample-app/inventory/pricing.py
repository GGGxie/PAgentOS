"""Price helpers. Amounts are integer cents."""


def apply_discount(price_cents, percent):
    """Price after a percentage discount, rounded down to whole cents."""
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return price_cents - (price_cents * percent) // 100


def round_to_dollars(cents):
    """Round an amount in cents to whole dollars, halves rounded up."""
    return (cents + 50) // 100
