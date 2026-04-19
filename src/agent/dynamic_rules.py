"""
Dynamic WCAG rules engine, orchestrates all browser-interaction checks.

Launches a Playwright Chromium browser, loads the target page (with a
networkidle → domcontentloaded → bare fallback strategy), and sequentially
runs six detectors: keyboard access (2.1.1), keyboard trap (2.1.2), on-focus
(3.2.1), on-input (3.2.2), focus order (2.4.3), and focus visible (2.4.7).
The page is fully reset between rules to guarantee a clean starting state.
"""

from __future__ import annotations
from typing import Any, Dict, List, Set
from playwright.sync_api import sync_playwright

from .keyboard_access import detect_keyboard
from .keyboard_trap import detect_keyboard_trap
from .on_focus import detect_on_focus
from .on_input import detect_on_input
from .focus_order import detect_focus_order
from .focus_visible import detect_focus_visible
from .config import (
    DYNAMIC_NETWORKIDLE_TIMEOUT_MS,
    DYNAMIC_DOMCONTENTLOADED_TIMEOUT_MS,
    DYNAMIC_BARE_TIMEOUT_MS,
    DYNAMIC_INITIAL_SETTLE_MS,
    DYNAMIC_RESET_SETTLE_MS,
    PAGE_LOAD_TIMEOUT_MS,
)

Issue = Dict[str, Any]

# Helper to create a standardized issue when the engine fails to load the page
def _make_engine_error_issue(url: str, error: Exception) -> Issue:
    return {
        "rule_id": "ENGINE.LOAD",
        "rule_name": "Dynamic Rules Engine: Page Load Failure",
        "target": {"url": url},
        "details": {"error": str(error)},
    }

# Marks all visible and focusable elements with tracking attributes
def _mark_focusable_elements(page) -> int:
    return page.evaluate(
        """
        () => {
            const isVisible = (el) => {
                const style = window.getComputedStyle(el);
                const rect = el.getBoundingClientRect();
                if (!rect || rect.width === 0 || rect.height === 0) return false;
                if (style.visibility === 'hidden' || style.display === 'none') return false;
                return true;
            };

            const selector =
                'a[href], button, input, textarea, select, [tabindex]:not([tabindex="-1"])';

            const nodes =
                Array.from(document.querySelectorAll(selector))
                    .filter(el => !el.disabled && isVisible(el));

            nodes.forEach((el, index) => {
                el.setAttribute('data-ai-focus-id', 'focus-' + index);
                el.setAttribute('data-ai-focus-index', String(index + 1));
            });

            return nodes.length;
        }
        """
    )

# Runs dynamic WCAG rules on a page
def run_dynamic_rules(url: str, llm=None) -> List[Issue]:

    issues: List[Issue] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale="en-US",
            extra_http_headers={
                "Accept-Language": "en-US,en;q=0.9"
            }
        )
        page = context.new_page()

        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        # Initial load
        try:
            try:
                page.goto(url, wait_until="networkidle", timeout=DYNAMIC_NETWORKIDLE_TIMEOUT_MS)
            except PlaywrightTimeoutError:
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=DYNAMIC_DOMCONTENTLOADED_TIMEOUT_MS)
                except PlaywrightTimeoutError:
                    page.goto(url, timeout=DYNAMIC_BARE_TIMEOUT_MS)

            page.wait_for_timeout(DYNAMIC_INITIAL_SETTLE_MS)

        except Exception as e:
            issues.append(_make_engine_error_issue(url, e))
            browser.close()
            return issues

        # reload the page before each rule
        def reset_page():
            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
            page.wait_for_timeout(DYNAMIC_RESET_SETTLE_MS)

            _mark_focusable_elements(page)

        # 2.1.1 Keyboard
        reset_page()
        issues.extend(detect_keyboard(page, llm=llm) or [])

        # 2.1.2 Keyboard Trap
        reset_page()
        tab_events, trap_issue = detect_keyboard_trap(page)

        trapped_focus_ids: Set[str] = set()

        if trap_issue and isinstance(trap_issue, dict):
            seq = (trap_issue.get("details") or {}).get("sequence")
            if isinstance(seq, list):
                trapped_focus_ids = {x for x in seq if isinstance(x, str)}

        if trap_issue:
            issues.append(trap_issue)

        # 3.2.1 On Focus
        reset_page()
        issues.extend(detect_on_focus(page) or [])

        # 3.2.2 On Input
        reset_page()
        issues.extend(detect_on_input(page) or [])

        # 2.4.3 Focus Order
        if tab_events and not trap_issue:
            reset_page()
            issues.extend(detect_focus_order(page, tab_events, llm=llm) or [])

        # 2.4.7 Focus Visible
        reset_page()
        issues.extend(detect_focus_visible(page, trapped_focus_ids) or [])

        browser.close()

    return issues