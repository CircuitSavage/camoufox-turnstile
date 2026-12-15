"""camoufox-turnstile: solve Cloudflare Turnstile in Camoufox via Peak.

Read the sitekey, solve through the Peak API, inject the token, keep scraping.
"""

from .peak import PeakError, request_token
from .solver import (
    existing_token,
    inject_token,
    read_sitekey,
    sitekey_from_src,
    solve_turnstile,
    watch_turnstile,
)

__all__ = [
    "solve_turnstile",
    "watch_turnstile",
    "read_sitekey",
    "sitekey_from_src",
    "existing_token",
    "inject_token",
    "request_token",
    "PeakError",
]

__version__ = "0.1.4"
