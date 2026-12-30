"""Reject non-finite numbers in JSON bodies."""

import json
import math


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite number")
    return number


def loads(value: str | bytes, **options):
    return json.loads(value, parse_constant=_finite, parse_float=_finite, **options)
