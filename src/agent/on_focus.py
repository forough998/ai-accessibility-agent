"""
WCAG 3.2.1 On Focus, detects context changes triggered by focus events
rather than explicit user action.

Combines static analysis (scanning for onfocus HTML attributes) with runtime
detection: tabs to each focusable element and watches for URL changes,
significant DOM mutations, or unexpected focus loss that would indicate the
page is reacting to focus by changing context without user intent.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from .navigation_utils import handle_navigation
from .html_utils import get_css_selector, get_stable_name

Issue = Dict[str, Any]

RULE_ID = "3.2.1"
RULE_NAME = "WCAG 3.2.1 On Focus"

# static patterns for detecting navigation/submit in onfocus handlers
DANGEROUS_PATTERNS = [
    r"location\s*\.",
    r"window\.location",
    r"history\.",
    r"submit\s*\(",
    r"\.submit\s*\(",
    r"window\.open",
]

_FAILURE_PRIORITY = {
    "runtime-url-change": 40,
    "runtime-dom-change": 30,
    "F55": 20,
    "static-onfocus-nav": 10,
}

RELOAD_TIMEOUT_MS = 180000


# keep only one finding per element
def _element_key(focus_id: Optional[str], selector: str, element: str) -> str:
    s = (selector or "").strip()
    if s:
        return s
    f = (focus_id or "").strip()
    if f:
        return f
    return (element or "unknown").strip() or "unknown"

def _failure_description(code: str) -> str:
    if code == "runtime-url-change":
        return "URL changed when the element received focus (context change on focus) (SC 3.2.1)."
    if code == "runtime-dom-change":
        return "Significant DOM/UI change detected after focus (context change on focus) (SC 3.2.1)."
    if code == "static-onfocus-nav":
        return "Inline onfocus handler contains navigation/submit/open patterns that may trigger a context change (SC 3.2.1)."
    if code == "F55":
        return "Focus was lost after focus event (possible scripted blur / focus handling issue) (SC 3.2.1)."
    return f"{code}: Issue under SC 3.2.1."


def _group_by_rule(deduped_targets: List[Dict[str, Any]]) -> List[Issue]:
    if not deduped_targets:
        return []

    failure_counts: Dict[str, int] = {}
    for t in deduped_targets:
        fc = t.get("failure_code") or (t.get("details") or {}).get("failure_code") or "unknown"
        failure_counts[fc] = failure_counts.get(fc, 0) + 1

    return [{
        "rule_id": RULE_ID,
        "rule_name": RULE_NAME,
        "summary": {
            "failed_count": len(deduped_targets),
            "failure_counts": failure_counts,
        },
        "failures": [
            {"failure_code": c, "description": _failure_description(c)}
            for c in sorted(failure_counts.keys())
        ],
        "targets": deduped_targets,
    }]


def detect_on_focus(page) -> List[Issue]:
    url_initial = page.url

    best_by_key: Dict[str, Dict[str, Any]] = {}

    def consider_finding(*, focus_id, selector, element, failure_code, details):
        k = _element_key(focus_id, selector, element)
        candidate = {
            "focus_id": focus_id,
            "selector": selector,
            "element": element,
            "failure_code": failure_code,
            "details": {**details, "failure_code": failure_code},
        }

        if k not in best_by_key:
            best_by_key[k] = candidate
            return

        prev = best_by_key[k]
        prev_code = prev.get("failure_code") or ""
        if _FAILURE_PRIORITY.get(failure_code, 0) > _FAILURE_PRIORITY.get(prev_code, 0):
            best_by_key[k] = candidate

    # static analysis, scan onfocus attributes
    for el in page.query_selector_all("[onfocus]"):
        try:
            onfocus_code = (el.get_attribute("onfocus") or "").lower()
            matched = [p for p in DANGEROUS_PATTERNS if re.search(p, onfocus_code)]
            if matched:
                consider_finding(
                    focus_id=el.get_attribute("data-ai-focus-id"),
                    selector=get_css_selector(el),
                    element=get_stable_name(el),
                    failure_code="static-onfocus-nav",
                    details={"detection": "static", "matched_patterns": matched},
                )
        except Exception:
            continue

    # Runtime analysis, focus each element and check for context changes
    selector_q = """
        button,
        a[href],
        input:not([type="hidden"]),
        select,
        textarea,
        [role="button"],
        [role="link"],
        [tabindex]:not([tabindex="-1"])
        """
    elements = page.query_selector_all(selector_q)

    for el in elements:
        try:
            focus_id = el.get_attribute("data-ai-focus-id")
            selector = get_css_selector(el)
            stable_name = get_stable_name(el)

            page.evaluate("sessionStorage.setItem('url_before', window.location.href)")

            page.evaluate("""
                window.__context_like_change = false;

if (window._obs) window._obs.disconnect();

window._obs = new MutationObserver(muts => {
  for (const m of muts) {
    for (const n of m.addedNodes || []) {
      if (n.nodeType !== 1) continue;

      const role = n.getAttribute && n.getAttribute('role');
      const modal = n.getAttribute && n.getAttribute('aria-modal');

      // Only treat as context change if it's explicitly modal, to avoid false positives from incidental DOM changes.
      const isExplicitModal =
        modal === 'true' ||
        (n.tagName === 'DIALOG' && n.hasAttribute('open')) ||
        ((role === 'dialog' || role === 'alertdialog') && modal === 'true');

      if (isExplicitModal) {
        window.__context_like_change = true;
      }
    }
  }
});

window._obs.observe(document.body, { childList: true, subtree: true });
                """)

            # Skip hidden / non-user-visible
            visible = el.evaluate("""
            el => {
            const st = window.getComputedStyle(el);
            if (st.display === 'none' || st.visibility === 'hidden') return false;
            const r = el.getBoundingClientRect();
            if (!r || r.width <= 0 || r.height <= 0) return false;
            return true;
            }
            """)

            if not visible:
                continue

            el.focus()
            page.wait_for_timeout(300)

            check = page.evaluate(
                """
                () => {
                    const before = sessionStorage.getItem('url_before');
                    const after = window.location.href;
                    return {
                        has_url_changed: before !== after,
                        context_like_change: !!window.__context_like_change,
                        context_like_dom: (
                            window.__context_like_change ||
                            !!document.querySelector('[aria-modal="true"]') ||
                            !!document.querySelector('dialog[open]')
                        )
                    }
                }
                """
            )
            is_lost = page.evaluate("""
                (el) => {
                    const ae = document.activeElement;
                    if (!ae)
                        return true;
                    if (ae === document.body || ae === document.documentElement) {
                        if (!document.contains(el))
                            return false;
                        return true;
                    }

                    return false;
                }
                """, el)

            if check["has_url_changed"]:
                consider_finding(
                    focus_id=focus_id,
                    selector=selector,
                    element=stable_name,
                    failure_code="runtime-url-change",
                    details={"detection": "runtime"},
                )

                handle_navigation(page, url_initial)
                continue

            # Flag a DOM context change only when the mutation observer detected a newly added modal, to avoid false positives from incidental DOM changes
            if check["context_like_change"] and not check["has_url_changed"]:
                consider_finding(
                    focus_id=focus_id,
                    selector=selector,
                    element=stable_name,
                    failure_code="runtime-dom-change",
                    details={"detection": "runtime-focus-relocation"},
                )

            if is_lost and not check["context_like_dom"] and not check["has_url_changed"]:
                consider_finding(
                    focus_id=focus_id,
                    selector=selector,
                    element=stable_name,
                    failure_code="F55",
                    details={"detection": "runtime"},
                )

        except Exception:
            continue

    return _group_by_rule(list(best_by_key.values()))
