"""
Browser utilities, renders a page with Playwright to capture fully-executed
HTML and provides DOM context helpers used by multiple rule checkers.

fetch_rendered_html() launches a headless Chromium browser, navigates to the
URL, waits for JS to settle, and returns the page's HTML string. The context
helpers extract CSS selectors and surrounding text snippets for use as
evidence in issue reports.
"""

import re
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
from .config import PAGE_LOAD_TIMEOUT_MS, DYNAMIC_DOMCONTENTLOADED_TIMEOUT_MS, DYNAMIC_INITIAL_SETTLE_MS

# Shared Playwright element utilities used by multiple rule checkers

def get_css_selector(el) -> str:
    """Build a stable CSS selector for a Playwright element handle."""
    try:
        return el.evaluate(
            """
            el => {
              if (el.id) return '#' + CSS.escape(el.id);

              const parts = [];
              let e = el;
              let depth = 0;

              while (e && e.nodeType === 1 && depth < 5) {
                let name = e.tagName.toLowerCase();

                if (e.classList && e.classList.length) {
                  name += '.' + [...e.classList].slice(0,2).map(c => CSS.escape(c)).join('.');
                }

                const parent = e.parentElement;
                if (!parent) {
                  parts.unshift(name);
                  break;
                }

                const siblings = [...parent.children].filter(x => x.tagName === e.tagName);
                if (siblings.length > 1) {
                  name += `:nth-of-type(${siblings.indexOf(e) + 1})`;
                }

                parts.unshift(name);
                e = parent;
                depth++;
              }
              return parts.join(' > ');
            }
            """
        )
    except Exception:
        return ""


def get_stable_name(el) -> str:
    """Build a stable human-readable label (tag + identifier) for a Playwright element handle."""
    try:
        tag = el.evaluate("el => el.tagName.toLowerCase()")
        identifier = (
            el.get_attribute("id")
            or el.get_attribute("name")
            or el.get_attribute("aria-label")
            or (el.inner_text() or "")
            or "element"
        )
        identifier = re.sub(r"\s+", " ", (identifier or "element").strip())[:60]
        return f"{tag}[{identifier}]"
    except Exception:
        return "unknown-element"

# Loads a webpage in a headless browser and returns the fully rendered HTML
def fetch_rendered_html(url: str) -> str:
    """Render the page using Playwright and return the full HTML content."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        # Force English locale to avoid locale-dependent rendering differences
        context = browser.new_context(locale="en-US")

        page = context.new_page()
        page.set_default_navigation_timeout(PAGE_LOAD_TIMEOUT_MS)
        page.set_default_timeout(PAGE_LOAD_TIMEOUT_MS)

        # Try loading until DOM is ready; fall back to a plain load on timeout
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=DYNAMIC_DOMCONTENTLOADED_TIMEOUT_MS)
        except PlaywrightTimeoutError:
            page.goto(url, timeout=DYNAMIC_DOMCONTENTLOADED_TIMEOUT_MS)

        # Wait for JS-driven content to finish rendering
        page.wait_for_timeout(DYNAMIC_INITIAL_SETTLE_MS)

        html = page.content()
        browser.close()
        return html

# Extracts structural context from an HTML element, including its ancestor tags, CSS classes, and a truncated HTML snippet
def get_context_snippet(element):
    """Return structural context for an element: its ancestor tag path, CSS classes, and a truncated HTML snippet."""
    path, classes, parent = [], [], element
    # Walk up to 5 levels to capture the surrounding DOM structure
    for _ in range(5):
        if parent:
            tag = parent.name or ""
            cls = " ".join(parent.get("class", []))
            path.append(tag)
            if cls:
                classes.append(cls)
            parent = parent.parent
        else:
            break
    path_str = " > ".join(reversed(path))
    # Collapse whitespace and cap length to keep snippets manageable
    snippet = re.sub(r"\s+", " ", str(element.parent))[:400]
    return {"structure": path_str, "classes": classes, "html": snippet}
