"""Server-owned admission limits for independent CPU API workers."""
import os
import re

DEFAULT_CAPACITY = 4
MAX_CAPACITY = 128


def validate_capacity(value):
    if type(value) is not int or not 1 <= value <= MAX_CAPACITY:
        raise ValueError("API worker capacity must be an integer from 1 to 128")
    return value


def capacity_from_env(name):
    value = os.environ.get(name, str(DEFAULT_CAPACITY))
    if not re.fullmatch(r"[0-9]{1,3}", value):
        raise ValueError("Invalid API worker capacity")
    return validate_capacity(int(value))
