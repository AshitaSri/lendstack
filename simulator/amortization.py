"""Loan math: the fixed monthly payment, and how each payment splits into interest + principal.

"Amortization" = paying a loan off in equal monthly payments. Early payments are mostly
interest; later ones are mostly principal. Money uses Decimal (exact), never float.
"""

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def to_cents(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def monthly_payment(principal: Decimal, annual_rate: Decimal, term_months: int) -> Decimal:
    """Standard formula: payment = P * r / (1 - (1 + r)^-n), with r = monthly rate."""
    r = annual_rate / 12
    return to_cents(principal * r / (1 - (1 + r) ** -term_months))


def split_payment(
    balance: Decimal, annual_rate: Decimal, payment: Decimal, is_final: bool = False
) -> tuple[Decimal, Decimal]:
    """Return (interest, principal) for one monthly payment on the current balance.

    Interest = one month of interest on what is still owed; the rest pays down the balance.
    The final installment pays off whatever is left (rounding can leave a few cents).
    """
    interest = to_cents(balance * annual_rate / 12)
    principal = balance if is_final else min(payment - interest, balance)
    return interest, principal
