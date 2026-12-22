"""Phone numbers are stored as digits only, with the country code."""
import re

from fastapi import HTTPException


def digits(phone: str) -> str:
    return "".join(c for c in phone if c in "0123456789")


def mask(text: str) -> str:
    """Hide all but the last four digits of anything that looks like a phone number."""
    return re.sub(r"\d{8,15}", lambda m: "•••" + m[0][-4:], text)


def normalize(phone: str) -> str:
    number = digits(phone)
    if not 8 <= len(number) <= 15:
        raise HTTPException(status_code=422, detail="phone must have 8 to 15 digits")
    return number
