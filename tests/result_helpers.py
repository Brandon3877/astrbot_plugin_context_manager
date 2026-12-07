"""Decode structured result data before the language-specific plain-text footer."""
import json


def parse_result(text, *args, **kwargs):
    return json.JSONDecoder().raw_decode(text)[0]
