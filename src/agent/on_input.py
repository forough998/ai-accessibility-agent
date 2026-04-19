"""
WCAG 3.2.2 On Input, detects automatic context changes triggered by
changing a form control's value, before any submit button is pressed.

Finds input elements (text fields, selects, checkboxes) and simulates value
changes via keyboard events. If the page navigates, submits a form, or opens
a new window in response, without an explicit submit action, the element
is flagged as a failure (F36/F37).
"""

from __future__ import annotations

import re
from .config import PAGE_LOAD_TIMEOUT_MS
from typing import Any, Dict, List, Optional
from .navigation_utils import handle_navigation
from .html_utils import get_css_selector, get_stable_name

Issue = Dict[str, Any]

RULE_NAME = "WCAG 3.2.2 On Input"
RULE_ID = "3.2.2"

# Patterns indicating dangerous behavior (F36 / F37)
DANGEROUS_INPUT_PATTERNS = [
    r"location\s*\.",
    r"window\.location",
    r"submit\s*\(",
    r"form\.submit",
    r"window\.open",
]

WARNING_KEYWORDS = [
    "will reload",
    "will refresh",
    "will redirect",
    "opens in new",
    "new window",
    "automatically",
    "submit automatically",
]

# Priority: if an element triggers multiple signals, report it once with the strongest code
_FAILURE_PRIORITY = {
    "F36": 4,                 # critical navigation/submit on input
    "F37": 3,                 # new window/tab on input
    "static-oninput-code": 1, # risky inline code
}


def get_snippet(el) -> str:
    try:
        t = (el.inner_text() or "").strip()
        if not t:
            t = (el.get_attribute("aria-label") or "").strip()
        if not t:
            t = (el.get_attribute("placeholder") or "").strip()
        if not t:
            t = (el.get_attribute("name") or "").strip()
        return re.sub(r"\s+", " ", t)[:180]
    except Exception:
        return ""


# Prior warning exception
def has_prior_warning(el, page) -> bool:
    # checks label, aria-describedby, and nearby text for warning keywords
    try:
        el_id = el.get_attribute("id")

        # 1) Associated <label>
        label_text = ""
        if el_id:
            label = page.query_selector(f"label[for='{el_id}']")
            if label:
                label_text += (label.inner_text() or "").lower()

        # 2) aria-describedby
        describedby = el.get_attribute("aria-describedby")
        if describedby:
            for ref in describedby.split():
                node = page.query_selector(f"#{ref}")
                if node:
                    label_text += " " + ((node.inner_text() or "").lower())

        # 3) Nearby text (same parent)
        parent_text = el.evaluate(
            """el => el.parentElement ? (el.parentElement.innerText || '').toLowerCase() : ''"""
        )

        combined = f"{label_text} {parent_text}"
        return any(k in combined for k in WARNING_KEYWORDS)

    except Exception:
        return False

# Helpers
def _choose_primary_code(codes: List[str]) -> str:
    if not codes:
        return "static-oninput-code"
    return sorted(codes, key=lambda c: _FAILURE_PRIORITY.get(c, 0), reverse=True)[0]


# Grouped reporting
def _failure_description(code: str) -> str:
    if code == "F36":
        return "F36: Automatic navigation or form submission occurs on input without prior warning (SC 3.2.2)."
    if code == "F37":
        return "F37: A new window or tab opens on input without prior warning (SC 3.2.2)."
    if code == "static-oninput-code":
        return "Inline onchange/oninput handler suggests automatic context change without prior warning (SC 3.2.2)."
    return f"{code}: Issue under SC 3.2.2."


def _group_by_rule(raw_issues: List[Issue]) -> List[Issue]:
    if not raw_issues:
        return []

    failure_counts: Dict[str, int] = {}
    targets: List[Dict[str, Any]] = []

    for issue in raw_issues:
        target = issue.get("target", {})
        details = issue.get("details", {})

        fcode = (
            target.get("failure_code")
            or details.get("failure_code")
            or "unknown"
        )

        failure_counts[fcode] = failure_counts.get(fcode, 0) + 1

        # Normalize target entry
        targets.append({
            "focus_id": target.get("focus_id"),
            "selector": target.get("selector"),
            "element": target.get("element"),
            "snippet": target.get("snippet"),
            "failure_code": fcode,
            "details": details,
        })

    grouped: Issue = {
        "rule_id": RULE_ID,
        "rule_name": RULE_NAME,
        "summary": {
            "failed_count": len(targets),
            "failure_counts": failure_counts,
        },
        "failures": [
            {
                "failure_code": code,
                "description": _failure_description(code),
            }
            for code in sorted(failure_counts.keys())
        ],
        "targets": targets,
    }

    return [grouped]

# Main detection function
def detect_on_input(page) -> List[Issue]:
    issues: List[Issue] = []
    try:
        page.add_init_script(r"""
        (() => {
            window.__ai_ctx = window.__ai_ctx || { formSubmitted: 0, openedWindows: 0 };
            const origSubmit = HTMLFormElement.prototype.submit;
            HTMLFormElement.prototype.submit = function() {
            try { window.__ai_ctx.formSubmitted++; } catch(e) {}
            return origSubmit.apply(this, arguments);
            };
            const origOpen = window.open;
            window.open = function() {
            try { window.__ai_ctx.openedWindows++; } catch(e) {}
            return origOpen.apply(this, arguments);
            };
        })();
        """)
    except Exception:
        pass

    url_initial = page.url
    input_selector = (
    "select, "
    "input[type='text'], input:not([type]), "
    "textarea, "
    "input[type='checkbox'], input[type='radio']"
    )

    by_key: Dict[str, Dict[str, Any]] = {}

    def element_key(focus_id: Optional[str], selector: str, stable_name: str) -> str:
        # Prefer selector, fall back if missing.
        return selector or focus_id or stable_name

    def ensure_rec(el) -> Optional[str]:
        try:
            focus_id = el.get_attribute("data-ai-focus-id") or None
            selector = get_css_selector(el)
            stable_name = get_stable_name(el)
            snippet = get_snippet(el)

            key = element_key(focus_id, selector, stable_name)
            if key not in by_key:
                by_key[key] = {
                    "focus_id": focus_id,
                    "selector": selector,
                    "element": stable_name,
                    "snippet": snippet,
                    "codes": [],
                    "sub_issues": [],
                    "any_critical": False,
                }
            return key
        except Exception:
            return None

    def add_signal(
        key: str,
        failure_code: str,
        impact: str,
        reason: str,
        detection: str,
        decision_basis: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        rec = by_key[key]
        if failure_code not in rec["codes"]:
            rec["codes"].append(failure_code)
        if impact == "critical":
            rec["any_critical"] = True

        details = {
            "failure_code": failure_code,
            "reason": reason,
            "detection": detection,
            "decision_basis": decision_basis,
        }
        if extra:
            details.update(extra)
        rec["sub_issues"].append(details)

    # Static analysis
    try:
        all_inputs = page.query_selector_all(input_selector)
    except Exception:
        all_inputs = []

    for el in all_inputs:
        try:
            # Exception: if user is warned, we skip reporting for this element entirely
            if has_prior_warning(el, page):
                continue

            key = ensure_rec(el)
            if not key:
                continue

            code = (
                (el.get_attribute("onchange") or "") + " " +
                (el.get_attribute("oninput") or "") + " " +
                (el.get_attribute("onclick") or "")
            ).strip()
            normalized = code.lower()
            if not normalized:
                continue

            matched = [pat for pat in DANGEROUS_INPUT_PATTERNS if re.search(pat, normalized)]
            if matched:
                add_signal(
                    key=key,
                    failure_code="static-oninput-code",
                    impact="serious",
                    reason="Static detection suggests automatic context change on input without prior warning (SC 3.2.2).",
                    detection="static",
                    decision_basis="onchange_oninput_handler",
                    extra={"code": code[:500], "matched_patterns": matched},
                )
        except Exception:
            continue

    # Runtime analysis
    runtime_candidates = []

    for idx, el in enumerate(all_inputs):
        try:
            tag = (el.evaluate("el => el.tagName.toLowerCase()") or "").lower()
            itype = (el.get_attribute("type") or "").lower() if tag == "input" else ""

            has_inline_handler = bool(
                el.get_attribute("onchange") or 
                el.get_attribute("oninput") or
                el.get_attribute("onclick")
            )

            if (
                tag == "select"
                or (tag == "input" and itype in {"checkbox", "radio"})
                or has_inline_handler
            ):
                runtime_candidates.append(idx)
        except Exception:
            continue

    count = len(runtime_candidates)

    for i in range(count):
        try:
            page.goto(url_initial, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
            page.wait_for_timeout(150)

            # re-acquire element after navigation
            inputs = page.query_selector_all(input_selector)
            idx = runtime_candidates[i]

            if idx >= len(inputs):
                continue

            el = inputs[idx]
            if not el:
                continue

            # Exception: if warned, skip reporting
            if has_prior_warning(el, page):
                continue

            key = ensure_rec(el)
            if not key:
                continue

            # Setup mutation tracking + url snapshot
            page.evaluate(
                """
                window.__dom_mutations = [];
                if (window.__dom_obs) window.__dom_obs.disconnect();
                window.__dom_obs = new MutationObserver(m => window.__dom_mutations.push(...m));
                window.__dom_obs.observe(document.body, { childList: true, subtree: true });
                sessionStorage.setItem('url_before', window.location.href);
                """
            )

            ctx_before = page.evaluate(
                "() => window.__ai_ctx || {formSubmitted:0, openedWindows:0}"
            )

            tag = (el.evaluate("el => el.tagName.toLowerCase()") or "").lower()
            itype = (el.get_attribute("type") or "").lower() if tag == "input" else ""

            opened_new_page = False

            # interact with the element
            if tag == "select" or (tag == "input" and itype in {"radio", "checkbox"}):
                try:
                    with page.context.expect_page(timeout=600) as pinfo:
                        if tag == "select":
                            page.evaluate(
                                """
                                el => {
                                    if (el && el.options && el.options.length > 1) {
                                        el.selectedIndex = 1;
                                        el.dispatchEvent(new Event('change', { bubbles: true }));
                                    } else {
                                        el.dispatchEvent(new Event('change', { bubbles: true }));
                                    }
                                }
                                """,
                                el,
                            )
                        else:
                            el.click()
                    _ = pinfo.value
                    opened_new_page = True
                except Exception:
                    opened_new_page = False

            elif tag == "input" and itype in {"text", ""}:
                el.click()
                el.fill("123")
                page.keyboard.press("Tab")

            elif tag == "textarea":
                el.click()
                el.fill("123")
                page.keyboard.press("Tab")

            else:
                try:
                    el.click()
                except Exception:
                    pass

            if opened_new_page:
                add_signal(
                    key=key,
                    failure_code="F37",
                    impact="serious",
                    reason="A new window/tab opened on input without prior warning (SC 3.2.2).",
                    detection="runtime",
                    decision_basis="new_window_on_input",
                )

            page.wait_for_timeout(250)

            ctx_after = page.evaluate(
                "() => window.__ai_ctx || {formSubmitted:0, openedWindows:0}"
            )
            # F37: window.open called
            if ctx_after.get("openedWindows", 0) > ctx_before.get("openedWindows", 0):
                add_signal(
                    key=key,
                    failure_code="F37",
                    impact="serious",
                    reason="A new window/tab opened on input without prior warning (SC 3.2.2).",
                    detection="runtime",
                    decision_basis="window_open_on_input",
                    extra={
                        "openedWindows_before": ctx_before.get("openedWindows", 0),
                        "openedWindows_after": ctx_after.get("openedWindows", 0),
                    },
                )
                handle_navigation(page, url_initial)

            # F36: form.submit
            if ctx_after.get("formSubmitted", 0) > ctx_before.get("formSubmitted", 0):
                add_signal(
                    key=key,
                    failure_code="F36",
                    impact="critical",
                    reason="Automatic form submission happened on input without prior warning (SC 3.2.2).",
                    detection="runtime",
                    decision_basis="form_submit_on_input",
                )
                handle_navigation(page, url_initial)
                continue

            # F36: URL change
            res = page.evaluate(
                """
                () => ({
                    url_before: sessionStorage.getItem('url_before'),
                    url_after: window.location.href,
                    url_changed: sessionStorage.getItem('url_before') !== window.location.href
                })
                """
            )

            if res.get("url_changed"):
                url_before = res.get("url_before") or ""
                url_after = res.get("url_after") or ""

                # only query params changed
                try:
                    from urllib.parse import urlparse

                    parsed_before = urlparse(url_before)
                    parsed_after = urlparse(url_after)

                    same_path = (
                        parsed_before.scheme == parsed_after.scheme and
                        parsed_before.netloc == parsed_after.netloc and
                        parsed_before.path == parsed_after.path
                    )

                    only_query_changed = (
                        same_path and
                        parsed_before.query != parsed_after.query
                    )

                except Exception:
                    only_query_changed = False

                # skip sorting-style query param changes
                if only_query_changed and tag == "select":
                    continue

                # real navigation violation
                add_signal(
                    key=key,
                    failure_code="F36",
                    impact="critical",
                    reason="Automatic navigation/submission happened on input without prior warning (SC 3.2.2).",
                    detection="runtime",
                    decision_basis="url_change_on_input",
                    extra={
                        "url_before": url_before,
                        "url_after": url_after,
                    },
                )
                handle_navigation(page, url_initial)
                continue

        except Exception:
            continue

    # One issue per element
    for rec in by_key.values():
        if not rec["codes"]:
            continue

        primary = _choose_primary_code(rec["codes"])

        # pick primary fields from sub_issues if present
        primary_issue = next((d for d in rec["sub_issues"] if d.get("failure_code") == primary), None) or {}

        details: Dict[str, Any] = {
            "failure_code": primary,
            "reason": primary_issue.get("reason", ""),
            "detection": primary_issue.get("detection", ""),
            "decision_basis": primary_issue.get("decision_basis", ""),
            "sub_issues": rec["sub_issues"],
        }

        issues.append(
            {
                "rule_name": RULE_NAME,
                "rule_id": RULE_ID,
                "target": {
                    "focus_id": rec["focus_id"],
                    "selector": rec["selector"],
                    "element": rec["element"],
                    "snippet": rec["snippet"],
                    "failure_code": primary,
                },
                "details": details,
            }
        )

    return _group_by_rule(issues)

