"""Numbers from requests must be real, finite numbers (MBT-028).

float('nan'), float('inf') and the JSON constants NaN/Infinity all parse,
and every comparison with NaN is False, so a NaN quantity or limit slips
past checks such as `stock < qty` or `balance > credit_limit`.
"""
from __future__ import annotations

import math


def finite_float(value, default: float = 0.0) -> float:
    """float(value) that raises ValueError for NaN/Infinity. Empty -> default."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return float(default)
    if isinstance(value, bool):
        raise ValueError('not a number')
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('not a finite number')
    return number


def non_finite_field(data, keys) -> str:
    """First key in data whose value is a non-finite number or numeric string; '' if none."""
    if not isinstance(data, dict):
        return ''
    for key in keys:
        if key not in data or data[key] in (None, ''):
            continue
        value = data[key]
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue  # not numeric: the normal validation handles it
        if not math.isfinite(number):
            return key
    return ''


def _reject_constant(name):
    raise ValueError(f'{name} is not allowed in JSON')


def strict_json_loads(text, **kwargs):
    """json.loads that refuses the NaN/Infinity/-Infinity constants."""
    import json
    kwargs.setdefault('parse_constant', _reject_constant)
    return json.loads(text, **kwargs)
