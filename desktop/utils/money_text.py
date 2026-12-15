"""Typed money amounts (3.1.116).

People type amounts the way they write them: 1500, 1,500, 1,500.50, KES 500
or KSh 500. float() refuses the comma and the currency, so a write-off said
"Enter the amount" even though one was typed. This accepts those forms and
refuses anything ambiguous (for example 1,00) so a wrong amount is never
guessed.
"""
import re

_AMOUNT = re.compile(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?')
_CURRENCY = re.compile(r'^(?:kes|ksh|kshs|sh)\.?\s*', re.IGNORECASE)


def parse_typed_amount(text) -> float | None:
    """The amount in text, or None when it is not a plain amount. Empty text is 0."""
    value = str(text or '').strip()
    if not value:
        return 0.0
    value = _CURRENCY.sub('', value).replace(' ', '')
    if not _AMOUNT.fullmatch(value):
        return None
    return float(value.replace(',', ''))
