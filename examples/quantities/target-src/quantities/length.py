"""Parse a written length into metres."""
import re

UNITS = {"m": 1.0, "km": 1000.0, "cm": 0.01}


def parse_length(text):
    match = re.fullmatch(r"\s*([0-9.]+)\s+([a-z]+)\s*", text)
    if not match:
        raise ValueError(f"not a length: {text!r}")
    value, unit = match.groups()
    if unit not in UNITS:
        raise ValueError(f"unknown unit: {unit!r}")
    return float(value) * UNITS[unit]


def format_length(metres):
    if metres >= 1000:
        return f"{metres / 1000:g} km"
    return f"{metres:g} m"
