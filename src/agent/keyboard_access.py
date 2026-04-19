"""
WCAG 2.1.1 Keyboard, detects interactive elements that are operable by
mouse but not reachable or activatable by keyboard alone.

Scans the rendered DOM for elements with onclick handlers or role=button that
are not natively focusable and lack a tabindex, then attempts to interact
with each via keyboard events to confirm whether keyboard access is blocked.
"""

from __future__ import annotations

from typing import Any, Dict, List

from .navigation_utils import handle_navigation
from .html_utils import get_css_selector, get_stable_name

Issue = Dict[str, Any]

RELOAD_TIMEOUT_MS = 180000

# Reporting helpers

# Failure code explanations
def _failure_description(fcode: str) -> str:
    if fcode == "F54":
        return (
            "F54: Failure of Success Criterion 2.1.1 due to using only pointing-device-specific "
            "event handlers (including gesture) for a function."
        )
    if fcode == "F42":
        return (
            "F42: Failure of Success Criteria 1.3.1, 2.1.1, 2.1.3, or 4.1.2 when emulating links "
            "without proper semantics / keyboard support."
        )
    return f"{fcode}: Failure code for this Success Criterion."

# Grouping results by rule, and counting failure types
def _group_by_rule(raw_results: List[Dict[str, Any]]) -> List[Issue]:
    if not raw_results:
        return []

    RULE_ID = "2.1.1"
    RULE_NAME = "WCAG 2.1.1 Keyboard"

    out: Issue = {
        "rule_id": RULE_ID,
        "rule_name": RULE_NAME,
        "summary": {"failed_count": 0, "failure_counts": {}},
        "failures": [],
        "targets": [],
    }

    for r in raw_results:
        fcode = (r.get("details") or {}).get("failure_code") or "F54"
        out["summary"]["failed_count"] += 1
        out["summary"]["failure_counts"][fcode] = out["summary"]["failure_counts"].get(fcode, 0) + 1

        tgt = dict(r.get("target") or {})
        tgt["failure_code"] = fcode
        tgt["details"] = r.get("details") or {}
        out["targets"].append(tgt)

    out["failures"] = [
        {"failure_code": fcode, "description": _failure_description(fcode)}
        for fcode in sorted(out["summary"]["failure_counts"].keys())
    ]
    return [out]



# Heuristic to detect link emulation patterns that are likely keyboard inaccessible
def _is_link_emulation(meta: Dict[str, Any]) -> bool:
    """
    Returns True only for clear link emulation patterns.
    """
    try:
        tag = (meta.get("tag") or "").lower()
        role = (meta.get("role") or "").lower()
        href = meta.get("href")
        has_onclick = bool(meta.get("hasOnclick"))

        onclick_attr = (meta.get("onclickAttr") or "").lower()
        navigationish = (
            "location.href" in onclick_attr
            or "window.location" in onclick_attr
            or "location=" in onclick_attr
        )

        # role=link alone is not sufficient evidence, it could be correctly implemented
        # with tabindex and keydown handlers, so we do not treat it as emulation.
        if tag == "a":
            if (not href) and has_onclick and navigationish:
                return True
            return False

        if has_onclick and navigationish:
            return True

        return False
    except Exception:
        return False

# Heuristics to skip elements that are not visible to the user, for better precision in operability checks
def _is_visible_user_facing(el) -> bool:
    """
    Returns True only for elements that are visible to the user.
    Excludes hidden inputs, elements with display:none or visibility:hidden,
    zero-size elements, and fully transparent elements (opacity 0).
    """
    try:
        return bool(
            el.evaluate(
                """
                el => {
                  const st = window.getComputedStyle(el);
                  if (st.display === 'none' || st.visibility === 'hidden') return false;

                  // hidden input
                  const tag = el.tagName.toLowerCase();
                  if (tag === 'input' && (el.getAttribute('type') || '').toLowerCase() === 'hidden') return false;

                  const r = el.getBoundingClientRect();
                  if (!r) return false;
                  if (r.width <= 0 || r.height <= 0) return false;

                  // skip fully transparent elements
                  const opacity = parseFloat(st.opacity || '1');
                  if (opacity === 0) return false;

                  return true;
                }
                """
            )
        )
    except Exception:
        return False

# Heuristic to skip role=tab elements inside a tablist, which commonly use the roving tabindex pattern and should not be flagged as inaccessible
def _is_aria_tab_roving_pattern(el) -> bool:
    """
    Returns True if the element is a role=tab inside a tablist, which uses the
    roving tabindex pattern (only one tab in the list is in the tab order at a
    time). These should not be flagged as keyboard inaccessible.
    """
    try:
        return bool(
            el.evaluate(
                """
                el => {
                  const role = (el.getAttribute('role') || '').toLowerCase();
                  if (role !== 'tab') return false;

                  const parent = el.parentElement;
                  if (!parent) return false;

                  const pr = (parent.getAttribute('role') || '').toLowerCase();
                  if (pr === 'tablist') return true;

                  // the tab element may be wrapped in another elements
                  let p = parent;
                  for (let i=0; i<3 && p; i++) {
                    const r = (p.getAttribute('role') || '').toLowerCase();
                    if (r === 'tablist') return true;
                    p = p.parentElement;
                  }
                  return false;
                }
                """
            )
        )
    except Exception:
        return False

# Page-level checks for common patterns of keyboard inaccessibility, to catch issues that may not be directly on interactive elements
def _find_scrollable_not_keyboard_accessible(page) -> List[Dict[str, Any]]:
    """
    Scrollable container exists but is NOT in sequential focus navigation
    AND has no focusable descendants.
    Conservative: only flags if clearly visible + scrollable + no focusables.
    """
    try:
        return page.evaluate(
            """
            () => {
              const isVisible = (el) => {
                const st = window.getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden') return false;
                const r = el.getBoundingClientRect();
                return !!(r.width && r.height);
              };

              const isFocusable = (el) => {
                if (el.hasAttribute('disabled')) return false;
                const ti = el.getAttribute('tabindex');
                if (ti !== null && String(ti).trim() === '-1') return false;

                const tag = el.tagName.toLowerCase();
                if (el.tabIndex >= 0) return true;
                if (tag === 'a') return !!el.getAttribute('href');
                if (['button','input','select','textarea'].includes(tag)) return true;
                if (el.getAttribute('contenteditable') === 'true') return true;
                return false;
              };

              const hasFocusableDesc = (el) => {
                const sel = 'a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"]), [contenteditable="true"]';
                const nodes = Array.from(el.querySelectorAll(sel));
                return nodes.some(n => isVisible(n) && isFocusable(n));
              };

              const isScrollable = (el) => {
                const st = window.getComputedStyle(el);
                const oy = st.overflowY;
                const ox = st.overflowX;

                const scrollY = (oy === 'auto' || oy === 'scroll') && (el.scrollHeight > el.clientHeight + 2);
                const scrollX = (ox === 'auto' || ox === 'scroll') && (el.scrollWidth > el.clientWidth + 2);
                return scrollY || scrollX;
              };

              const buildSelector = (el) => {
                if (el.id) return '#' + CSS.escape(el.id);
                const parts = [];
                let e = el;
                let depth = 0;
                while (e && e.nodeType === 1 && depth < 5) {
                  let n = e.tagName.toLowerCase();
                  const p = e.parentElement;
                  if (!p) { parts.unshift(n); break; }
                  const siblings = Array.from(p.children).filter(x => x.tagName === e.tagName);
                  if (siblings.length > 1) n += `:nth-of-type(${siblings.indexOf(e)+1})`;
                  parts.unshift(n);
                  e = p;
                  depth++;
                }
                return parts.join(' > ');
              };

              const candidates = Array.from(document.querySelectorAll('section, div, main, article, aside, nav, ul, ol, table'));
              const out = [];

              for (const el of candidates) {
                if (!isVisible(el)) continue;
                if (!isScrollable(el)) continue;

                const focusableSelf = isFocusable(el);
                const focusableInside = hasFocusableDesc(el);

                // Only flag if this container has its own internal scroll area,
                // not just because the overall page is scrollable.

                const pageScrollable = document.documentElement.scrollHeight > window.innerHeight;

                if (!focusableSelf && !focusableInside) {
                    if (!pageScrollable || el.scrollHeight > window.innerHeight) {
                        out.push({
                        tag: el.tagName.toLowerCase(),
                        selector: buildSelector(el),
                        snippet: (el.innerText || '').trim().slice(0, 120),
                        });
                    }
                }
              }
              return out;
            }
            """
        )
    except Exception:
        return []

# Check for iframes that are removed from tab order but contain interactive content, which is a common pattern that leads to keyboard inaccessibility
def _find_iframe_not_focusable_with_interactive_content(page) -> List[Dict[str, Any]]:
    """
    iframe is removed from tab order (tabindex="-1")
    BUT inside the frame there are focusable/interactive elements.
    Conservative: only same-origin frames we can inspect.
    """
    out: List[Dict[str, Any]] = []
    try:
        frames = page.frames
    except Exception:
        return out

    for fr in frames:
        if fr == page.main_frame:
            continue

        try:
            fe = fr.frame_element()
        except Exception:
            continue

        try:
            tabindex = fe.get_attribute("tabindex")
            not_focusable = (tabindex is not None and str(tabindex).strip() == "-1")
            if not not_focusable:
                continue

            has_focusables = fr.evaluate(
                """
                () => {
                  const isVisible = (el) => {
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return false;
                    const r = el.getBoundingClientRect();
                    return !!(r.width || r.height);
                  };

                  const sel = 'a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"]), [contenteditable="true"]';
                  const nodes = Array.from(document.querySelectorAll(sel));
                  return nodes.some(n => isVisible(n));
                }
                """
            )

            if has_focusables:
                out.append(
                    {
                        "tag": "iframe",
                        "selector": get_css_selector(fe),
                        "snippet": (fe.get_attribute("src") or fe.get_attribute("name") or "iframe")[:120],
                    }
                )
        except Exception:
            continue

    return out

# Activation spy utilities for runtime checks
def _install_activation_spy(page) -> None:
    """
    Captures activation-like signals without relying on DOM length:
      - click events (capturing)
      - submit events
      - keydown Enter/Space
      - focus changes
    """
    page.evaluate(
        """
        () => {
          if (window.__aiActSpyInstalled) return;
          window.__aiActSpyInstalled = true;

          window.__aiAct = {
            mouseClick: false,
            kbKey: false,
            kbClick: false,
            submit: false,
            lastKey: null,
            lastTargetTag: null,
          };

          document.addEventListener('click', (e) => {
            window.__aiAct.mouseClick = true;
          }, true);

          document.addEventListener('submit', (e) => {
            window.__aiAct.submit = true;
          }, true);

          document.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              window.__aiAct.kbKey = true;
              window.__aiAct.lastKey = e.key;
            }
          }, true);

          let lastKeyTs = 0;
          document.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') lastKeyTs = Date.now();
          }, true);

          document.addEventListener('click', (e) => {
            const dt = Date.now() - lastKeyTs;
            if (dt >= 0 && dt <= 350) {
              window.__aiAct.kbClick = true;
            }
          }, true);
        }
        """
    )

# Reset the activation spy state before each test to get cleaner signals
def _reset_activation_spy(page) -> None:
    page.evaluate(
        """
        () => {
          if (!window.__aiAct) return;
          window.__aiAct.mouseClick = false;
          window.__aiAct.kbKey = false;
          window.__aiAct.kbClick = false;
          window.__aiAct.submit = false;
          window.__aiAct.lastKey = null;
        }
        """
    )

# Read the activation spy state after interactions to determine if activation-like signals were observed
def _read_activation_spy(page) -> Dict[str, Any]:
    try:
        return page.evaluate("() => window.__aiAct ? window.__aiAct : {}")
    except Exception:
        return {}

# Heuristic to detect significant DOM changes that may indicate activation, without relying on URL changes alone
def _dom_signature(page) -> int:
    try:
        return page.evaluate("() => document.body.innerHTML.length")
    except Exception:
        return 0

# LLM-based validation of potential violations, to reduce false positives from heuristic signals
def _llm_validate_violation(llm, context: Dict[str, Any]) -> bool:
    if llm is None:
        return True

    prompt = f"""
You are validating a potential WCAG 2.1.1 (Keyboard) violation.

Decide if this is a REAL_VIOLATION or FALSE_POSITIVE.

Return exactly one token:
REAL_VIOLATION
or
FALSE_POSITIVE

Context (JSON-like):
{context}
""".strip()

    try:
        resp = llm.invoke(prompt)
        txt = (getattr(resp, "content", "") or "").strip().upper()
        if "REAL_VIOLATION" == txt:
            return True
        if "FALSE_POSITIVE" == txt:
            return False
        # unclear, skip to avoid FP
        return False
    except Exception:
        # LLM failed, skip to avoid FP
        return False

# Main detection function
def detect_keyboard(page, llm=None) -> List[Issue]:
    raw_results: List[Dict[str, Any]] = []
    url_initial = page.url

    #  page-level checks first
    scroll_bad = _find_scrollable_not_keyboard_accessible(page)
    for item in scroll_bad:
        raw_results.append(
            {
                "target": {"element": f"{item.get('tag','element')}[scrollable]", "focus_id": None, "selector": item.get("selector", "")},
                "details": {
                    "failure_code": "F54",
                    "reason": "Scrollable region is not reachable by keyboard (not focusable and no focusable descendants).",
                    "detection": "static",
                    "decision_basis": "scrollable_not_in_tab_order",
                    "tag": item.get("tag"),
                    "snippet": item.get("snippet"),
                },
            }
        )

    iframe_bad = _find_iframe_not_focusable_with_interactive_content(page)
    for item in iframe_bad:
        raw_results.append(
            {
                "target": {"element": "iframe[not-focusable]", "focus_id": None, "selector": item.get("selector", "")},
                "details": {
                    "failure_code": "F54",
                    "reason": "Iframe is removed from the tab order (tabindex=-1) but contains interactive content, so keyboard users cannot reach it.",
                    "detection": "static",
                    "decision_basis": "iframe_not_focusable_interactive_content",
                    "tag": item.get("tag"),
                    "snippet": item.get("snippet"),
                },
            }
        )

    _install_activation_spy(page)

    interactive_selector = (
    "a, button, input, select, textarea, "
    "[onclick], [role='button'], [role='link'], [role='tab']"
    )


    # Limit to the first 40 interactive elements to keep runtime bounded.
    all_interactive = page.query_selector_all(interactive_selector)[:40]

    for i in range(len(all_interactive)):
        try:
            # soft stabilize
            page.wait_for_timeout(400)

            # re-query each loop in case DOM changes
            el = page.query_selector_all(interactive_selector)[i]
            if el is None:
                continue

            selector = get_css_selector(el)
            if not selector:
                continue

            stable_name = get_stable_name(el)
            focus_id = el.get_attribute("data-ai-focus-id") or None

            meta = el.evaluate(
                """el => {
                    const tag = el.tagName.toLowerCase();
                    const role = (el.getAttribute('role') || '').toLowerCase();
                    const type = (el.getAttribute('type') || '').toLowerCase();
                    const disabled = !!el.disabled || el.getAttribute('aria-disabled') === 'true';
                    const href = el.getAttribute('href');
                    const hasOnclick = typeof el.onclick === 'function' || el.hasAttribute('onclick');
                    const onclickAttr = el.getAttribute('onclick') || '';
                    const hasTouch = el.hasAttribute('ontouchstart');
                    const hasPointer = el.hasAttribute('onpointerdown') || el.hasAttribute('onmousedown');
                    const hasKeyAttr = el.hasAttribute('onkeydown') || el.hasAttribute('onkeyup') || el.hasAttribute('onkeypress');
                    const tabindexAttr = el.getAttribute('tabindex');
                    return { tag, role, type, disabled, href, hasOnclick, onclickAttr, hasTouch, hasPointer, hasKeyAttr, tabindexAttr, tabIndex: el.tabIndex };
                }"""
            )

            tag = meta["tag"]
            role = meta["role"]
            itype = meta["type"]
            disabled = bool(meta["disabled"])

            if disabled:
                continue

            # skip elements that are not visible to the user
            if not _is_visible_user_facing(el):
                continue

            # skip role=tab elements inside a tablist (roving tabindex pattern)
            if _is_aria_tab_roving_pattern(el):
                continue

            # reachability
            tabindex_attr = meta.get("tabindexAttr")
            looks_interactive = (
                bool(meta.get("hasOnclick"))
                or bool(meta.get("hasTouch"))
                or bool(meta.get("hasPointer"))
                or (
                    role in {"button", "link"}
                    and (tabindex_attr is not None and str(tabindex_attr).strip() != "-1")
                )
            )

            # focusability
            is_focusable = el.evaluate(
                """el => {
                    if (el.hasAttribute('disabled')) return false;
                    const ti = el.getAttribute('tabindex');
                    if (ti !== null && String(ti).trim() === '-1') return false;

                    if (el.tabIndex >= 0) return true;

                    const tag = el.tagName.toLowerCase();
                    if (tag === 'a') return !!el.getAttribute('href');
                    if (['button','input','select','textarea'].includes(tag)) return !el.disabled;
                    if (el.getAttribute('contenteditable') === 'true') return true;

                    return false;
                }"""
            )

            if looks_interactive and not is_focusable:
                # wrapper check: if has focusable descendants, skip
                has_focusable_desc = el.evaluate(
                    """
                    el => {
                      const isVisible = (n) => {
                        const st = window.getComputedStyle(n);
                        if (st.display === 'none' || st.visibility === 'hidden') return false;
                        const r = n.getBoundingClientRect();
                        return !!(r.width || r.height);
                      };
                      const sel = 'a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"]), [contenteditable="true"]';
                      const nodes = Array.from(el.querySelectorAll(sel));
                      return nodes.some(n => isVisible(n) && n.tabIndex >= 0);
                    }
                    """
                )
                if has_focusable_desc:
                    continue

                is_f42 = _is_link_emulation(meta)
                failure_code = "F42" if is_f42 else "F54"
                reason = (
                    "Emulated link/control is not reachable via keyboard (missing focusability/semantics)."
                    if failure_code == "F42"
                    else "Interactive element is not reachable via keyboard (not in tab order)."
                )

                raw_results.append(
                    {
                        "target": {"element": stable_name, "focus_id": focus_id, "selector": selector},
                        "details": {
                            "failure_code": failure_code,
                            "reason": reason,
                            "detection": "static",
                            "decision_basis": "reachability",
                            "tag": tag,
                            "role": role,
                            "has_onclick": bool(meta.get("hasOnclick")),
                            "has_touch": bool(meta.get("hasTouch")),
                            "has_pointer": bool(meta.get("hasPointer")),
                            "has_key_attr": bool(meta.get("hasKeyAttr")),
                        },
                    }
                )
                continue

            # skip most text inputs for operability
            if tag == "input" and itype in {"text", "search", "email", "password", "url", "tel", "number"}:
                continue
            if tag in {"select", "textarea"}:
                continue
            
            # skip elements that are likely keyboard operable based on strong signals, to reduce false positives in operability checks
            is_native_link = (tag == "a" and bool(meta.get("href")))

            if is_native_link and not (
                meta.get("hasOnclick") or
                meta.get("hasPointer") or
                meta.get("hasTouch")
            ):
                continue

            if tag == "a" and meta.get("href"):
                continue

            # Native <button> elements are keyboard operable by default;
            # only runtime-test them when custom JS overrides their behaviour.
            is_native_button = (tag == "button")

            should_test_activation = (
                (role in {"button", "link"})
                or bool(meta.get("hasOnclick"))
                or bool(meta.get("hasPointer"))
                or bool(meta.get("hasTouch"))
            )

            if is_native_button and not (
                meta.get("hasOnclick")
                or meta.get("hasPointer")
                or meta.get("hasTouch")
            ):
                continue
            
            # An ARIA button with a non-negative tabIndex is already keyboard reachable;
            # no need to runtime-test it.
            if role == "button":
                tab_index = meta.get("tabIndex")
                if tab_index is not None and int(tab_index) >= 0:
                    continue
            if not should_test_activation:
                continue

            # report ONLY if mouse shows activation but keyboard shows none.
            url_before = page.url
            dom_before_mouse = _dom_signature(page)

            # Mouse
            _reset_activation_spy(page)
            try:
                el.click()
                page.wait_for_timeout(250)
            except Exception:
                continue

            mouse_sig = _read_activation_spy(page)
            mouse_url_changed = page.url != url_before
            dom_after_mouse = _dom_signature(page)
            mouse_dom_changed = dom_after_mouse != dom_before_mouse
            mouse_activated = (
                mouse_sig.get("mouseClick") or mouse_sig.get("submit")
                or mouse_url_changed or mouse_dom_changed
            )

            if not mouse_activated:
                continue

            # Restore baseline before KB test
            try:
                if page.url != url_initial:
                    handle_navigation(page, url_initial)
                else:
                    page.goto(url_initial, wait_until="domcontentloaded", timeout=RELOAD_TIMEOUT_MS)
                page.wait_for_timeout(400)
            except Exception:
                continue

            el = page.query_selector(selector)
            if el is None:
                continue

            url_before_kb = page.url
            dom_before_kb = _dom_signature(page)
            _reset_activation_spy(page)

            # Keyboard: try to focus and press Enter/Space, then check for activation signals
            try:
                el.focus()
                page.wait_for_timeout(30)
            except Exception:
                continue

            try:
                page.keyboard.press("Enter")
                page.wait_for_timeout(250)
                page.keyboard.press(" ")
                page.wait_for_timeout(300)
            except Exception:
                pass

            kb_sig = _read_activation_spy(page)
            kb_url_changed = page.url != url_before_kb

            dom_after_kb = _dom_signature(page)
            kb_dom_changed = dom_after_kb != dom_before_kb

            kb_activated = (
                kb_sig.get("kbClick") or kb_sig.get("submit")
                or kb_url_changed or kb_dom_changed
            )

            if mouse_activated and not kb_activated:
                ctx = {
                    "rule": "WCAG 2.1.1",
                    "element": {
                        "stable_name": stable_name,
                        "selector": selector,
                        "tag": tag,
                        "role": role,
                        "type": itype,
                        "tabIndex": meta.get("tabIndex"),
                        "tabindexAttr": meta.get("tabindexAttr"),
                        "href": meta.get("href"),
                        "hasOnclick": meta.get("hasOnclick"),
                        "hasTouch": meta.get("hasTouch"),
                        "hasPointer": meta.get("hasPointer"),
                        "hasKeyAttr": meta.get("hasKeyAttr"),
                    },
                    "mouse": {
                        "spy": mouse_sig,
                        "url_changed": mouse_url_changed,
                    },
                    "keyboard": {
                        "spy": kb_sig,
                        "url_changed": kb_url_changed,
                    },
                    "note": "Mouse shows activation-like signals, keyboard does not show activation signals.",
                }

                if not _llm_validate_violation(llm, ctx):
                    continue

                raw_results.append(
                    {
                        "target": {"element": stable_name, "focus_id": focus_id, "selector": selector},
                        "details": {
                            "failure_code": "F54",
                            "reason": "Element appears operable via mouse but not via keyboard (Enter/Space produced no activation signals).",
                            "detection": "runtime",
                            "decision_basis": "operability_event_signals",
                            "tag": tag,
                            "role": role,
                            "mouse_signals": {"spy": mouse_sig, "url_changed": mouse_url_changed},
                            "kb_signals": {"spy": kb_sig, "url_changed": kb_url_changed},
                        },
                    }
                )

            # Restore baseline before next loop iteration
            try:
                if page.url != url_initial:
                    handle_navigation(page, url_initial)
            except Exception:
                pass

        except Exception:
            continue

    return _group_by_rule(raw_results)
