"""Simulate fixed base-asset quantities using recorded L2 books."""

def walk(levels, quantity, fee_bps, direction):
    remaining, gross = quantity, 0.0
    for price, available in levels:
        filled = min(remaining, available)
        gross += filled * price
        remaining -= filled
        if remaining <= 1e-12:
            remaining = 0.0
            break
    fee = gross * fee_bps / 10_000
    return {"filled": quantity - remaining, "remaining": remaining, "gross_usd": gross,
            "fee_usd": fee, "net_usd": gross + fee if direction == "buy" else gross - fee}
