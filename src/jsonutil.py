"""Reject duplicate fields, unpaired surrogates in keys and non-finite JSON numbers."""

import json
import math
import re


class InvalidField(ValueError):
    """Only fixed messages, with no supplied key names."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if re.search(r"[\ud800-\udfff]", key):
            raise InvalidField("Unpaired surrogate in JSON key.")
        if key in result:
            raise InvalidField("Duplicate JSON field.")
        result[key] = value
    return result


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite number")
    return number


def loads(value: str | bytes):
    return json.loads(value, parse_constant=_finite, parse_float=_finite, object_pairs_hook=_unique)
