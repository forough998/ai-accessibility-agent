"""
WCAG 2.4.7 Focus Visible, detects keyboard-focusable elements that display
no visible focus indicator.

Tabs through the page with Playwright up to FOCUS_MAX_TABS times. For each
element it captures a before/after screenshot pair and compares them with
both a CSS-property diff and a pixel-difference metric. Elements where
neither signal detects a change are flagged as F78 failures. Ambiguous cases
(small pixel diff, no CSS change) are escalated to the LLM vision
verifier to reduce false positives.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from PIL import Image
import io
import numpy as np
from .navigation_utils import handle_navigation
from .config import (
    FOCUS_MAX_TABS as MAX_TABS,
    FOCUS_CONTEXT_PAD_X as CONTEXT_PAD_X,
    FOCUS_CONTEXT_PAD_Y as CONTEXT_PAD_Y,
    FOCUS_CONTEXT_MAX_W as CONTEXT_MAX_W,
    FOCUS_CONTEXT_MAX_H as CONTEXT_MAX_H,
    FOCUS_REFOCUS_SETTLE_MS as REFOCUS_SETTLE_MS,
    FOCUS_SETTLE_DELAY_MS as SETTLE_DELAY_MS,
    FOCUS_PERSISTENCE_DELAY_MS as PERSISTENCE_DELAY_MS,
    FOCUS_EARLY_SAMPLE_MS as EARLY_SAMPLE_MS,
    FOCUS_PIXEL_DIFF_THRESHOLD as PIXEL_DIFF_THRESHOLD,
    FOCUS_USE_LLM_VERIFIER as USE_LLM_FOCUS_VERIFIER,
    make_verifier_llm,
)

Issue = Dict[str, Any]

from langchain_openai import ChatOpenAI
import base64
import json
import os
import re
from dotenv import load_dotenv

load_dotenv()

# Focus Visible utilities
def _get_element_clip(page, el, pad_x=25, pad_y=18, max_w=500, max_h=200):
    try:
        viewport = page.viewport_size or {"width": 999999, "height": 999999}
        vw, vh = float(viewport["width"]), float(viewport["height"])
        box = el.bounding_box()
        if not box:
            return None

        x = max(0.0, float(box["x"]) - pad_x)
        y = max(0.0, float(box["y"]) - pad_y)
        w = min(float(box["width"]) + 2*pad_x, vw - x, float(max_w))
        h = min(float(box["height"]) + 2*pad_y, vh - y, float(max_h))

        if w <= 2 or h <= 2:
            return None
        return {"x": x, "y": y, "width": w, "height": h}
    except Exception:
        return None

# LLM-based focus indicator verifier for ambiguous cases    
def _verify_focus_with_llm(llm, before_img, after_img):
    before_b64 = base64.b64encode(before_img).decode("utf-8")
    after_b64  = base64.b64encode(after_img).decode("utf-8")
    response = llm.invoke([
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text":
                        "Compare the two screenshots.\n"
                        "Does the second image clearly show a visible keyboard focus indicator?\n"
                        "Respond strictly in JSON format:\n"
                        "{ \"focus_indicator\": true | false }"
                        "Return ONLY raw JSON (no markdown, no code fences)."
                },
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{before_b64}"}
                },
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{after_b64}"}
                }
            ]
        }
    ])

    try:
        raw = response.content.strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        parsed = json.loads(m.group(0) if m else raw)
        return parsed.get("focus_indicator", False)
    except Exception:
        return False

# LLM-based state lock detector for cases where focus is present but no indicator is shown, to reduce false positives on inactive/disabled elements    
def _llm_detect_state_locked(llm, html_snippet: str) -> bool:
    try:
        prompt = f"""
You are evaluating a WCAG 2.4.7 case.

The element receives keyboard focus but shows no visible focus indicator.

Determine:
Is this element currently inactive or locked because required
previous form fields are not filled?

Respond ONLY in raw JSON:
{{ "state_locked": true | false }}

HTML:
{html_snippet}
"""
        response = llm.invoke(prompt)

        raw = response.content.strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        parsed = json.loads(m.group(0) if m else raw)

        return bool(parsed.get("state_locked", False))

    except Exception:
        return False

# Main function to detect focus visible issues 
def detect_focus_visible(page, trapped_focus_ids: Set[str]) -> List[Issue]:
    api_key = os.getenv("OPENAI_API_KEY") or ""
    llm = None
    if api_key.strip():
        try:
            llm = make_verifier_llm(api_key)
        except Exception:
            llm = None

    any_focusable = page.query_selector("[data-ai-focus-id]")
    if not any_focusable:
        return []

    per_element_issues: List[Issue] = []
    seen: Set[str] = set()

    url_initial = page.url

    # Try to ensure keyboard tabbing starts on-page
    try:
        any_focusable.focus()
        page.wait_for_timeout(SETTLE_DELAY_MS)
    except Exception:
        pass

    for _ in range(MAX_TABS):
        if page.url != url_initial:
            handle_navigation(page, url_initial)
            continue

        page.keyboard.press("Tab")
        page.wait_for_timeout(EARLY_SAMPLE_MS)

        if page.url != url_initial:
            handle_navigation(page, url_initial)
            continue

        el = page.evaluate_handle("() => document.activeElement").as_element()
        if not el:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        focus_id = el.get_attribute("data-ai-focus-id")
        if not focus_id or focus_id in seen:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        # skip trapped
        if focus_id in trapped_focus_ids:
            seen.add(focus_id)
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        seen.add(focus_id)

        # Stable identifiers
        human_index = el.get_attribute("data-ai-focus-index")
        selector = _best_effort_selector(el, focus_id)
        snippet = _best_effort_snippet(el)

        # Context region around the element (captures parent/sibling focus rings)
        context_clip = _get_context_clip(page, el)

        # If we can't screenshot a context region, skip
        if not context_clip:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue
        # Element-tight region (for underline / thin indicators)
        element_clip = _get_element_clip(page, el)
        

        # Shift+Tab away to get a true unfocused baseline, then Tab back
        try:
            page.keyboard.press("Shift+Tab")
            page.wait_for_timeout(REFOCUS_SETTLE_MS)
        except Exception:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        # Can't take a valid baseline if Shift+Tab didn't move focus away
        try:
            active_fid = page.evaluate(
                "() => document.activeElement && document.activeElement.getAttribute && document.activeElement.getAttribute('data-ai-focus-id')"
            )
        except Exception:
            active_fid = None

        if active_fid == focus_id:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        try:
            el_unfocused = page.query_selector(f'[data-ai-focus-id="{focus_id}"]')
        except Exception:
            el_unfocused = None

        if not el_unfocused:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        # Re-acquire handle in case the DOM changed
        try:
            el_unfocused = page.query_selector(f'[data-ai-focus-id="{focus_id}"]')
        except Exception:
            el_unfocused = None

        if not el_unfocused:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        before_css = _get_computed_focus_css(el_unfocused)
        before_css = {
            "outlineWidth": before_css.get("outlineWidth", "0px"),
            "outlineStyle": before_css.get("outlineStyle", "none"),
            "outlineColor": before_css.get("outlineColor", "rgba(0, 0, 0, 0)"),
            "borderWidth": before_css.get("borderWidth", "0px"),
            "borderColor": before_css.get("borderColor", "rgba(0, 0, 0, 0)"),
            "boxShadow": before_css.get("boxShadow", "none"),
            "backgroundColor": before_css.get("backgroundColor", "rgba(0, 0, 0, 0)"),
        }

        before_ctx_img = _screenshot_clip(page, context_clip)
        before_el_img = _screenshot_clip(page, element_clip) if element_clip else None

        # Tab back to trigger :focus-visible
        try:
            page.keyboard.press("Tab")
            page.wait_for_timeout(REFOCUS_SETTLE_MS)
        except Exception:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        # Verify focus returned to the expected element
        try:
            active_fid = page.evaluate(
                "() => document.activeElement && document.activeElement.getAttribute && document.activeElement.getAttribute('data-ai-focus-id')"
            )
        except Exception:
            active_fid = None

        if active_fid != focus_id:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        try:
            el = page.query_selector(f'[data-ai-focus-id="{focus_id}"]')
        except Exception:
            el = None

        if not el:
            _wait_remaining_settle(page, EARLY_SAMPLE_MS)
            continue

        # Early focused state
        after_css = _get_computed_focus_css(el)
        after_ctx_img = _screenshot_clip(page, context_clip)
        after_el_img = _screenshot_clip(page, element_clip) if element_clip else None

        _wait_remaining_settle(page, EARLY_SAMPLE_MS)

        if page.url != url_initial:
            handle_navigation(page, url_initial)
            continue

        # Persistent focused state
        page.wait_for_timeout(PERSISTENCE_DELAY_MS)
        persist_css = _get_computed_focus_css(el)
        persist_ctx_img = _screenshot_clip(page, context_clip)
        persist_el_img = _screenshot_clip(page, element_clip) if element_clip else None

        css_indicator_now = _css_indicator_present_delta(before_css, after_css)
        css_indicator_persists = _css_indicator_present_delta(before_css, persist_css)

        focus_ctx_diff = 0.0
        persist_ctx_diff = 0.0

        if before_ctx_img is not None and after_ctx_img is not None:
            focus_ctx_diff = _pixel_diff(before_ctx_img, after_ctx_img)
        if before_ctx_img is not None and persist_ctx_img is not None:
            persist_ctx_diff = _pixel_diff(before_ctx_img, persist_ctx_img)
        focus_el_diff = 0.0
        persist_el_diff = 0.0

        if before_el_img is not None and after_el_img is not None:
            focus_el_diff = _pixel_diff(before_el_img, after_el_img)

        if before_el_img is not None and persist_el_img is not None:
            persist_el_diff = _pixel_diff(before_el_img, persist_el_img)

        visual_indicator_now = max(focus_ctx_diff, focus_el_diff) >= PIXEL_DIFF_THRESHOLD
        visual_indicator_persists = max(persist_ctx_diff, persist_el_diff) >= PIXEL_DIFF_THRESHOLD

        indicator_now = bool(css_indicator_now or visual_indicator_now)
        indicator_persists = bool(css_indicator_persists or visual_indicator_persists)

        # Skip tiny / non-perceivable elements (likely invisible anchors)
        try:
            box = el.bounding_box()
            if not box or box.get("width", 0) < 8 or box.get("height", 0) < 8:
                continue

            style = el.evaluate("""
                el => {
                    const cs = window.getComputedStyle(el);
                    return {
                        opacity: cs.opacity,
                        visibility: cs.visibility,
                        display: cs.display
                    };
                }
            """)

            if (
                style.get("opacity") == "0" or
                style.get("visibility") == "hidden" or
                style.get("display") == "none"
            ):
                continue

        except Exception:
            continue
        failure_code, reason = _classify_failure_ultra_conservative(
            indicator_now=indicator_now,
            indicator_persists=indicator_persists,
            css_indicator_now=css_indicator_now,
            css_indicator_persists=css_indicator_persists,
            focus_ctx_diff=focus_ctx_diff,
            persist_ctx_diff=persist_ctx_diff,
            pixel_threshold=PIXEL_DIFF_THRESHOLD,
        )

        if failure_code:

            AMBIG_LOW = 0.0005
            AMBIG_HIGH = PIXEL_DIFF_THRESHOLD

            is_strong_negative = (
                not css_indicator_now
                and not css_indicator_persists
                and persist_ctx_diff < AMBIG_LOW
            )

            is_ambiguous = (
                not css_indicator_now
                and not css_indicator_persists
                and AMBIG_LOW <= persist_ctx_diff < AMBIG_HIGH
            )

            if is_strong_negative:
                pass

            elif (
                is_ambiguous
                and USE_LLM_FOCUS_VERIFIER
                and llm
                and before_ctx_img
                and after_ctx_img
            ):
                llm_says_visible = _verify_focus_with_llm(llm, before_ctx_img, after_ctx_img)

                if llm_says_visible:
                    continue

                # Also suppress if the element is logically inactive (like waiting on a prerequisite form field)
                if (
                    USE_LLM_FOCUS_VERIFIER
                    and llm
                    and not css_indicator_now
                    and not css_indicator_persists
                ):
                    try:
                        html_snippet = el.evaluate("el => el.outerHTML.slice(0, 1000)")
                        state_locked = _llm_detect_state_locked(llm, html_snippet)

                        if state_locked:
                            continue

                    except Exception:
                        pass
            
            per_element_issues.append({
                "rule_id": "2.4.7",
                "rule_name": "WCAG 2.4.7 Focus Visible",
                "target": {
                    "focus_id": focus_id,
                    "selector": selector,
                    "snippet": snippet,
                    "human_index": human_index,
                    "tag": after_css.get("tag"),
                    "name": after_css.get("name"),
                },
                "details": {
                    "failure_code": failure_code,
                    "detection": "runtime",
                    "reason": reason,
                    "decision_basis": "css_or_visual",
                    "pixel_diff_role": "debug",
                    "css_before": before_css,
                    "css_after": after_css,
                    "css_persist": persist_css,
                    "pixel_threshold": PIXEL_DIFF_THRESHOLD,
                    "settle_delay_ms": SETTLE_DELAY_MS,
                    "early_sample_ms": EARLY_SAMPLE_MS,
                    "persistence_delay_ms": PERSISTENCE_DELAY_MS,
                    "focus_ctx_diff": round(float(focus_ctx_diff), 4),
                    "persist_ctx_diff": round(float(persist_ctx_diff), 4),
                    "context_clip": context_clip,
                }
            })

    return _group_by_rule(per_element_issues)


def _group_by_rule(per_element_issues: List[Issue]) -> List[Issue]:
    if not per_element_issues:
        return []

    grouped: Dict[str, Issue] = {}

    for it in per_element_issues:
        rid = it.get("rule_id") or "unknown"
        if rid not in grouped:
            grouped[rid] = {
                "rule_id": it.get("rule_id"),
                "rule_name": it.get("rule_name"),
                "summary": {
                    "failed_count": 0,
                    "failure_counts": {}
                },
                "failures": [],
                "targets": []
            }

        g = grouped[rid]
        g["summary"]["failed_count"] += 1

        fcode = (it.get("details") or {}).get("failure_code") or "F78"
        g["summary"]["failure_counts"][fcode] = g["summary"]["failure_counts"].get(fcode, 0) + 1

        t = dict(it.get("target", {}))
        t["failure_code"] = fcode

        # Keep per-element detail payload for debugging and analysis
        t["details"] = {
            "reason": (it.get("details") or {}).get("reason"),
            "detection": (it.get("details") or {}).get("detection"),
            "decision_basis": (it.get("details") or {}).get("decision_basis"),
            "pixel_diff_role": (it.get("details") or {}).get("pixel_diff_role"),
            "css_before": (it.get("details") or {}).get("css_before"),
            "css_after": (it.get("details") or {}).get("css_after"),
            "css_persist": (it.get("details") or {}).get("css_persist"),
            "focus_ctx_diff": (it.get("details") or {}).get("focus_ctx_diff"),
            "persist_ctx_diff": (it.get("details") or {}).get("persist_ctx_diff"),
            "pixel_threshold": (it.get("details") or {}).get("pixel_threshold"),
            "settle_delay_ms": (it.get("details") or {}).get("settle_delay_ms"),
            "early_sample_ms": (it.get("details") or {}).get("early_sample_ms"),
            "persistence_delay_ms": (it.get("details") or {}).get("persistence_delay_ms"),
        }

        g["targets"].append(t)

    # Build deduplicated failures list with descriptions
    for rid, g in grouped.items():
        failures = []
        for fcode in sorted(g["summary"]["failure_counts"].keys()):
            failures.append({
                "failure_code": fcode,
                "description": _failure_description(fcode),
            })
        g["failures"] = failures

    return list(grouped.values())

# Failure code descriptions
def _failure_description(fcode: str) -> str:
    if fcode == "F78":
        return (
            "F78: Failure of Success Criterion 1.4.11, 2.4.7 and 2.4.13 "
            "due to styling element outlines and borders in a way that removes or renders "
            "non-visible the visual focus indicator."
        )
    return f"{fcode}: Failure code for this Success Criterion."

# Failure classification logic
def _classify_failure_ultra_conservative(
    *,
    indicator_now: bool,
    indicator_persists: bool,
    css_indicator_now: bool,
    css_indicator_persists: bool,
    focus_ctx_diff: float,
    persist_ctx_diff: float,
    pixel_threshold: float,
) -> Tuple[Optional[str], Optional[str]]:
    """Returns F78 only when no focus indicator is detected at either entry or persistence check."""
    if (not indicator_now) and (not indicator_persists):
        return "F78", "No perceivable focus indicator (CSS+visual negative at entry and persistence)"
    return None, None

# Timing helper to ensure we wait at least SETTLE_DELAY_MS before sampling if an early exit condition is met
def _wait_remaining_settle(page, already_waited_ms: int) -> None:
    remaining = max(0, SETTLE_DELAY_MS - already_waited_ms)
    if remaining:
        page.wait_for_timeout(remaining)

# CSS diff analysis to detect presence of focus indicators based on common styling patterns
def _css_indicator_present_delta(before_css: dict, after_css: dict) -> bool:
    """
    Returns True if the CSS diff between before/after shows a plausible focus indicator.
    A False result does not immediately mean failure, visual diff may still pass it.
    """
    def meaningful_color(c: str) -> bool:
        if not c:
            return False
        c = c.strip().lower()
        return c not in ("transparent", "rgba(0, 0, 0, 0)")

    def changed(v1, v2) -> bool:
        return (v1 or "").strip() != (v2 or "").strip()

    ow = (after_css.get("outlineWidth") or "").strip().lower()
    os = (after_css.get("outlineStyle") or "").strip().lower()

    if os == "auto":
        return True

    if os not in ("", "none") and ow not in ("", "0px"):
        return True

    # box-shadow must change and be non-none
    bs_after = (after_css.get("boxShadow") or "").strip().lower()
    bs_before = (before_css.get("boxShadow") or "").strip().lower()
    if bs_after and bs_after != "none" and changed(bs_before, bs_after):
        return True

    # border must change and have non-zero width
    bw_after = (after_css.get("borderWidth") or "").strip().lower()
    bc_after = (after_css.get("borderColor") or "").strip().lower()
    bw_before = (before_css.get("borderWidth") or "").strip().lower()
    bc_before = (before_css.get("borderColor") or "").strip().lower()

    if bw_after not in ("", "0px"):
        if changed(bw_before, bw_after) or (meaningful_color(bc_after) and changed(bc_before, bc_after)):
            return True

    # background must change to a non-transparent color
    bg_after = (after_css.get("backgroundColor") or "").strip().lower()
    bg_before = (before_css.get("backgroundColor") or "").strip().lower()
    if changed(bg_before, bg_after) and meaningful_color(bg_after):
        return True

    return False

# Helper to extract relevant computed CSS properties for focus indicator detection
def _get_computed_focus_css(el):
    return el.evaluate("""
    el => {
        const cs = window.getComputedStyle(el);
        return {
            tag: el.tagName.toLowerCase(),
            name: el.getAttribute('aria-label') || (el.innerText || '').trim().slice(0, 80),
            outlineWidth: cs.outlineWidth,
            outlineStyle: cs.outlineStyle,
            outlineColor: cs.outlineColor,
            borderWidth: cs.borderWidth,
            borderColor: cs.borderColor,
            boxShadow: cs.boxShadow,
            backgroundColor: cs.backgroundColor
        };
    }
    """)



# helpers

# Attempt to build a stable CSS selector for the element
def _best_effort_selector(el, focus_id: Optional[str]) -> Optional[str]:
    try:
        if focus_id:
            return f'[data-ai-focus-id="{focus_id}"]'
        el_id = el.get_attribute("id")
        if el_id:
            return f"#{el_id}"
        name = el.get_attribute("name")
        tag = el.evaluate("el => el.tagName.toLowerCase()")
        if name and tag:
            return f'{tag}[name="{name}"]'
        return tag
    except Exception:
        return None

# Attempt to extract a text snippet for the element
def _best_effort_snippet(el) -> Optional[str]:
    try:
        txt = (el.inner_text() or "").strip().replace("\n", " ")
        if txt:
            return txt[:120]
        ph = (el.get_attribute("placeholder") or "").strip()
        if ph:
            return ph[:120]
        aria = (el.get_attribute("aria-label") or "").strip()
        if aria:
            return aria[:120]
        return None
    except Exception:
        return None


# Context clip / screenshot helpers

# For focus indicators drawn on ancestors (common in lists/cards), try to find a clip region that captures the visible indicator
def _get_context_clip(page, el) -> Optional[Dict[str, float]]:
    """
    Returns a clip region that is likely to include the *actual* focus indicator.
    Many sites draw focus on an ancestor via :focus-within (card/list-item),
    so we try a few ancestor boxes and pick the most suitable one.
    """
    try:
        viewport = page.viewport_size
        if not viewport:
            vw, vh = page.evaluate("() => [window.innerWidth || 0, window.innerHeight || 0]")
            viewport = {"width": int(vw) if vw else 999999, "height": int(vh) if vh else 999999}

        vw = float(viewport.get("width", 999999))
        vh = float(viewport.get("height", 999999))

        # Collect element box and up to 6 ancestor boxes to find the best clip region
        boxes = el.evaluate("""
        (el) => {
          const out = [];
          const pushBox = (node) => {
            if (!node) return;
            const r = node.getBoundingClientRect();
            out.push({ x:r.x, y:r.y, w:r.width, h:r.height });
          };

          pushBox(el);

          let cur = el.parentElement;
          for (let i = 0; i < 6; i++) {
            if (!cur) break;
            pushBox(cur);
            cur = cur.parentElement;
          }
          return out;
        }
        """)

        if not boxes:
            return None

        # Pick the largest candidate box that doesn't cover the whole viewport
        best = None
        best_area = -1.0

        for b in boxes:
            w = float(b.get("w", 0.0))
            h = float(b.get("h", 0.0))
            area = w * h
            if area <= 0:
                continue

            # Skip boxes that cover essentially the whole page
            if w > 0.95 * vw and h > 0.95 * vh:
                continue

            if area > best_area:
                best_area = area
                best = b

        # Fall back to the element's own box if all ancestors were too large
        if best is None:
            best = boxes[0]

        x0 = float(best["x"])
        y0 = float(best["y"])
        w0 = float(best["w"])
        h0 = float(best["h"])

        x = x0 - CONTEXT_PAD_X
        y = y0 - CONTEXT_PAD_Y
        w = w0 + 2 * CONTEXT_PAD_X
        h = h0 + 2 * CONTEXT_PAD_Y

        x = max(0.0, x)
        y = max(0.0, y)
        w = min(w, vw - x)
        h = min(h, vh - y)
        w = min(w, float(CONTEXT_MAX_W))
        h = min(h, float(CONTEXT_MAX_H))

        if w <= 2 or h <= 2:
            return None

        return {"x": x, "y": y, "width": w, "height": h}

    except Exception:
        return None

# Helper to screenshot a clip region, returns None on failure
def _screenshot_clip(page, clip: Optional[Dict[str, float]]):
    if not clip:
        return None
    try:
        return page.screenshot(clip=clip)
    except Exception:
        return None

# Compute a pixel diff metric between two screenshots; returns 0.0 on failure or if either image is None
def _pixel_diff(img1, img2) -> float:
    if img1 is None or img2 is None:
        return 0.0

    try:
        i1 = np.array(Image.open(io.BytesIO(img1)).convert("L"))
        i2 = np.array(Image.open(io.BytesIO(img2)).convert("L"))
    except Exception:
        return 0.0

    h = min(i1.shape[0], i2.shape[0])
    w = min(i1.shape[1], i2.shape[1])
    if h <= 0 or w <= 0:
        return 0.0

    a = i1[:h, :w].astype(np.int16)
    b = i2[:h, :w].astype(np.int16)
    diff = np.abs(a - b)

    # Ratio of pixels that changed significantly across the whole image
    global_mask = diff > 18
    global_ratio = global_mask.sum() / global_mask.size

    # Bottom 12% band, more sensitive to underline-style focus indicators
    band_h = max(6, int(0.12 * h))
    band = diff[h - band_h : h, :]
    band_mask = band > 18
    band_ratio = band_mask.sum() / band_mask.size

    return float(max(global_ratio, band_ratio))
