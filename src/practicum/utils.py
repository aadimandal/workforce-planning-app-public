"""Shared formatting helpers for the workspace."""

import re

import pandas as pd


_UNPADDED_DIRECTIVE = re.compile(r"%%|%-[Id]")


def strftime_portable(value, pattern):
    """Format a date or datetime with unpadded hours and days on any platform."""
    if pd.isna(value):
        return None

    def expand(match):
        token = match.group()
        if token == "%-I":
            return str(getattr(value, "hour", 0) % 12 or 12)
        if token == "%-d":
            return str(value.day)
        return token

    return value.strftime(_UNPADDED_DIRECTIVE.sub(expand, pattern))
