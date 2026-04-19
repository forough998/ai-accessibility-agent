"""
WCAG 2.1.2 Keyboard Trap, detects focus traps where Tab/Shift+Tab cannot
move keyboard focus away from a component.

Tabs through the page repeatedly and records the sequence of focused element
IDs. A repeated cycle that visits the same set of elements without escaping
is classified as a trap and reported, along with the trapped element IDs so
that the focus-visible check can skip them.
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple
import re
from .navigation_utils import handle_navigation

Issue = Dict[str, Any]
RELOAD_TIMEOUT_MS = 180000

# Failure description
def _failure_description() -> str:
    return (
        "F10: Failure of Success Criterion 2.1.2 due to trapping focus in content "
        "without a keyboard-accessible escape mechanism."
    )

# Grouping function to aggregate raw results into structured issues
def _group_by_rule(raw_results: List[Dict[str, Any]]) -> List[Issue]:
    if not raw_results:
        return []

    out: Issue = {
        "rule_id": "2.1.2",
        "rule_name": "WCAG 2.1.2 Keyboard Trap",
        "summary": {"failed_count": 0, "failure_counts": {}},
        "failures": [],
        "targets": [],
    }

    for r in raw_results:
        f = "F10"
        out["summary"]["failed_count"] += 1
        out["summary"]["failure_counts"][f] = out["summary"]["failure_counts"].get(f, 0) + 1
        tgt = dict(r["target"])
        tgt["failure_code"] = f
        tgt["details"] = r["details"]
        out["targets"].append(tgt)

    out["failures"] = [{"failure_code": "F10", "description": _failure_description()}]
    return [out]

# Utility to capture the currently focused element's key properties for loop detection and reporting
def _snapshot_focus(page) -> Optional[Dict[str, Any]]:
    return page.evaluate(
        """() => {
          const el = document.activeElement;
          if (!el || el === document.body || el === document.documentElement) return null;
          const r = el.getBoundingClientRect();
          const id = el.id || null;
          let selector = id ? `#${CSS.escape(id)}` : el.tagName.toLowerCase();
          return {
            key: id || selector + "_" + r.x + "_" + r.y,
            tag: el.tagName.toLowerCase(),
            selector,
            snippet: (el.innerText || '').slice(0, 80),
            rect: {x:r.x,y:r.y,w:r.width,h:r.height}
          };
        }"""
    )

# Safe navigation guard
def _ensure_same_url(page, url_initial: str):
    if page.url != url_initial:
        handle_navigation(page, url_initial)

# Forward navigation (URL-locked)
def _tab_walk(page, url_initial: str, steps=40):
    ev = []
    for _ in range(steps):
        page.keyboard.press("Tab")
        page.wait_for_timeout(40)

        _ensure_same_url(page, url_initial)

        ev.append(_snapshot_focus(page))

    return [e["key"] for e in ev if e]

# Backward navigation (URL-locked)
def _shift_tab_walk(page, url_initial: str, steps=20):
    ev = []
    for _ in range(steps):
        page.keyboard.down("Shift")
        page.keyboard.press("Tab")
        page.keyboard.up("Shift")
        page.wait_for_timeout(40)

        _ensure_same_url(page, url_initial)

        ev.append(_snapshot_focus(page))

    return [e["key"] for e in ev if e]

# Loop detection
def _detect_stable_loop(keys: List[str]) -> Optional[List[str]]:
    if len(keys) < 8:
        return None
    tail = keys[-8:]
    uniq = list(dict.fromkeys(tail))
    if len(uniq) == 1:
        return uniq
    if len(uniq) == 2 and tail.count(uniq[0]) >= 3:
        return uniq
    return None

# Escape detection
def _detect_escape_shortcuts(page) -> List[str]:
    txt = (page.evaluate("() => document.body.innerText") or "").lower()
    out = []
    if re.search(r"ctrl\s*\+\s*[a-z]", txt):
        out.append("CTRL")
    if "escape" in txt:
        out.append("ESC")
    return out

# Attempt escape and check if focus moves outside the loop, with URL lock to prevent confounding from navigation
def _try_escape(page, combo: str, url_initial: str) -> Optional[str]:
    if combo == "ESC":
        page.keyboard.press("Escape")
    elif combo == "CTRL":
        page.keyboard.down("Control")
        page.keyboard.press("KeyM")
        page.keyboard.up("Control")

    page.wait_for_timeout(80)
    _ensure_same_url(page, url_initial)

    f = _snapshot_focus(page)
    return f["key"] if f else None

# Main detection function
def detect_keyboard_trap(page) -> Tuple[List[str], Optional[Issue]]:
    url_initial = page.url

    keys = _tab_walk(page, url_initial)
    loop = _detect_stable_loop(keys)
    if not loop:
        return keys, None

    # if the loop covers every focusable element on the page, it's not a trap
    all_focusable = page.evaluate("""
    () => {
    return Array.from(document.querySelectorAll(
        'a, button, input, select, textarea, [tabindex]:not([tabindex="-1"])'
    )).filter(el => !el.disabled && el.offsetParent !== null).length;
    }
    """)

    loop_set = set(loop)

    if all_focusable and all_focusable <= len(loop_set):
        return keys, None

    # forward escape
    for _ in range(6):
        page.keyboard.press("Tab")
        page.wait_for_timeout(40)
        _ensure_same_url(page, url_initial)

        f = _snapshot_focus(page)
        if not f or f["key"] not in loop_set:
            return keys, None

    # backward escape
    back_keys = _shift_tab_walk(page, url_initial)
    if len(set(back_keys)) > len(loop_set):
        return keys, None

    # instruction-based escape
    for c in _detect_escape_shortcuts(page):
        k = _try_escape(page, c, url_initial)
        if not k or k not in loop_set:
            return keys, None

    # confirmed trap
    target = _snapshot_focus(page) or {
        "key": loop[0],
        "selector": "",
        "snippet": None,
        "tag": None,
    }

    raw = [{
        "target": {
            "focus_id": target["key"],
            "selector": target["selector"],
            "tag": target["tag"],
            "snippet": target["snippet"],
            "url": url_initial,
        },
        "details": {
            "failure_code": "F10",
            "reason": "Focus is trapped in a cycling sequence with no keyboard escape mechanism.",
            "detection": "runtime",
            "decision_basis": "stable_focus_loop",
            "sequence": loop,
        }
    }]

    return keys, _group_by_rule(raw)[0]
