"""Selling-price and margin checks used before a product is saved."""
from __future__ import annotations


def _number(value):
    if value in (None, ''):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def margin_percent(price, cost) -> float | None:
    sell = _number(price)
    buy = _number(cost)
    if sell is None or buy is None or sell == 0:
        return None
    return round(((sell - buy) / sell) * 100.0, 2)


def price_warnings(price, cost) -> list[dict]:
    sell = _number(price)
    buy = _number(cost)
    warnings = []
    if sell is None:
        return warnings
    if sell <= 0:
        warnings.append({
            'code': 'zero_selling_price',
            'message': 'Selling price is zero. The till will sell this item for nothing.',
        })
    if buy is not None and sell < buy:
        warnings.append({
            'code': 'negative_margin',
            'message': 'Selling price is below the buying price. This item loses money.',
        })
    return warnings


def confirm_required(price, cost) -> bool:
    return bool(price_warnings(price, cost))
