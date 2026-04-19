"""
Navigation recovery helper, restores the browser to the original URL if a
rule check causes an unexpected navigation.

Used by the dynamic rules engine to keep each check deterministic: if Tab or
a click redirects the browser, handle_navigation() reloads the original page
so subsequent checks start from a known state.
"""

from playwright.sync_api import Page
from .config import PAGE_LOAD_TIMEOUT_MS

def handle_navigation(page: Page, url_initial: str, wait_ms: int = 300) -> None:
    try:
        page.goto(url_initial, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
        page.wait_for_timeout(wait_ms)
    except Exception:
        pass
