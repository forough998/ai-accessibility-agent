"""
WCAG 1.4.1 Use of Color, detects cases where color is the sole means of
conveying information, indicating an action, or distinguishing a visual element.

Runs JavaScript inside a live Playwright browser to check three failure
patterns: F73 (links distinguished from surrounding text only by color),
F81 (required or error form fields indicated only by a color change), and
F13 (images that encode meaning through color not captured in their alt text).
An LLM is used as a fallback verifier for ambiguous cases.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from playwright.sync_api import Page
from langchain_openai import ChatOpenAI
from .html_utils import get_css_selector, get_stable_name
from .config import make_llm

Issue = Dict[str, Any]

RULE_NAME = "WCAG 1.4.1 Use of Color"
RULE_ID = "1.4.1"

# Priority: if an element triggers multiple signals, report it once with the strongest code
_FAILURE_PRIORITY = {
    "F13": 3,  # image uses color info not conveyed in text alternative
    "F81": 2,  # required/error conveyed only by color
    "F73": 1,  # link distinguished only by color
}

_FAILURE_DESCRIPTIONS = {
    "F73": "F73: Link is distinguished from surrounding text only by color (SC 1.4.1).",
    "F81": "F81: Required or error status is identified using color only (SC 1.4.1).",
    "F13": "F13: Image uses color to convey information not included in the text alternative (SC 1.4.1).",
}

# Used as a guard for F81: if the user is informed of required fields via nearby text, do not flag.
WARNING_KEYWORDS = [
    "fields marked with * are required",
    "fields marked with * are required.",
    "items marked with * are required",
    "* indicates a required field",
    "* denotes a required field",
]
import logging
import os

logger = logging.getLogger(__name__)
DEBUG_141 = os.getenv("A11Y_141_DEBUG", "").strip().lower() in {"1", "true", "yes", "y"}

# Debug print helper
def dprint(*args):
    if DEBUG_141:
        logger.debug(" ".join(str(a) for a in args))


# Get a short snippet of the element's text content or relevant attributes for reporting
def get_snippet(el) -> str:
    try:
        t = (el.inner_text() or "").strip()
        if not t:
            t = (el.get_attribute("aria-label") or "").strip()
        if not t:
            t = (el.get_attribute("alt") or "").strip()
        if not t:
            t = (el.get_attribute("href") or "").strip()
        return re.sub(r"\s+", " ", t)[:180]
    except Exception:
        return ""

# Ask LLM a yes/no question and return True for yes, False for no or error
def ask_llm(llm: ChatOpenAI, prompt: str) -> bool:
    try:
        res = llm.invoke(prompt).content.strip().lower()
        return res.startswith("yes")
    except Exception as e:
        dprint("[ask_llm] LLM error:", repr(e))
        return False

# If multiple failure codes are triggered for the same element, choose the one with highest priority for reporting.
def _choose_primary_code(codes: List[str]) -> str:
    if not codes:
        return "F73"
    return sorted(codes, key=lambda c: _FAILURE_PRIORITY.get(c, 0), reverse=True)[0]

# Get description for a failure code, with a default if unknown.
def _failure_description(code: str) -> str:
    return _FAILURE_DESCRIPTIONS.get(code, f"{code}: Failure signal for SC 1.4.1.")

# Group targets by rule, aggregating multiple signals for the same element into one target with sub-issues.
def _group_by_rule(targets: List[Dict[str, Any]]) -> List[Issue]:
    """Groups targets into a single rule result dict."""
    if not targets:
        return []

    out: Issue = {
        "rule_id": RULE_ID,
        "rule_name": RULE_NAME,
        "summary": {"failed_count": 0, "failure_counts": {}},
        "failures": [],
        "targets": [],
    }

    for t in targets:
        fcode = t.get("failure_code") or "F73"
        out["summary"]["failed_count"] += 1
        out["summary"]["failure_counts"][fcode] = out["summary"]["failure_counts"].get(fcode, 0) + 1
        out["targets"].append(t)

    out["failures"] = [
        {"failure_code": c, "description": _failure_description(c)}
        for c in sorted(out["summary"]["failure_counts"].keys())
    ]
    return [out]

# Main function
def wcag_1_4_1(page: Page, llm: Optional[ChatOpenAI] = None) -> List[Issue]:
    """
    WCAG 1.4.1 Use of Color, GROUPED reporting (agent_combined style)

    Detects:
    - F73: link distinguished only by color (rule-based)
    - F81: required/error fields identified only by color (LLM-based, with hard guards)
    - F13: image conveys information by color, alt missing that info (LLM-based)

    Reporting:
    - One rule object at top, targets listed under it.
    - Dedup per element: each element appears at most once even if multiple checks trigger.
      If multiple trigger, keep ONE target with strongest failure_code,
      and put all evidence under details.sub_issues.
    """
    if DEBUG_141:
        page.on("console", lambda msg: logger.debug("BROWSER: %s", msg.text))

    # Ensure LLM exists before doing any LLM-based checks, to avoid partial results if LLM fails later
    if llm is None:
        llm = make_llm()

    try:
        page_url = page.url
    except Exception:
        page_url = None

    # collector keyed by element to avoid duplicate reporting
    by_key: Dict[str, Dict[str, Any]] = {}

    # Helper to create a unique key for an element based on focus_id, selector, and stable name
    def _make_key(focus_id: Optional[str], selector: str, stable_name: str) -> str:
        # Avoid collisions: always combine
        return f"{focus_id or ''}||{selector or ''}||{stable_name}"

    # Ensure an entry exists for the given element, and return its key. If it already exists, do not overwrite.
    def ensure_entry(*, focus_id: Optional[str], selector: str, element: str, snippet: str) -> str:
        key = _make_key(focus_id, selector, element)
        if key not in by_key:
            by_key[key] = {
                "focus_id": focus_id,
                "selector": selector,
                "element": element,
                "snippet": snippet,
                "codes": [],
                "sub_issues": [],
                "page_url": page_url,
            }
        return key

    # Helper to add a failure signal to an element's record, ensuring we keep all signals in sub_issues and choose the strongest code for reporting.
    def add_signal(
        *,
        key: str,
        failure_code: str,
        reason: str,
        detection: str,
        decision_basis: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        rec = by_key[key]
        if failure_code not in rec["codes"]:
            rec["codes"].append(failure_code)

        details = {
            "failure_code": failure_code,
            "reason": reason,
            "detection": detection,
            "decision_basis": decision_basis,
        }
        if extra:
            details.update(extra)

        rec["sub_issues"].append(details)
    
    # F81: detect visible error blocks that rely on red text
    def _detect_f81() -> None:
        if not llm:
            return

        f81_hit = False

        # visible error blocks
        visible_errs = page.query_selector_all(".error, [role='alert'], [aria-live='assertive']")
        for err in visible_errs:
            try:
                is_visible = err.evaluate(
                    """el => {
                        const s = window.getComputedStyle(el);
                        return s && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
                    }"""
                )
                if not is_visible:
                    continue

                text = (err.inner_text() or "").strip()
                if not text:
                    continue

                is_red = err.evaluate(
                    """el => {
                        const c = window.getComputedStyle(el).color;
                        const m = c.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/i);
                        if (!m) return false;
                        const r = parseInt(m[1],10), g = parseInt(m[2],10), b = parseInt(m[3],10);
                        return r >= 150 && g < 80 && b < 80;
                    }"""
                )
                if not is_red:
                    continue

                key = ensure_entry(
                    focus_id=err.get_attribute("data-ai-focus-id") or None,
                    selector=get_css_selector(err),
                    element=get_stable_name(err),
                    snippet=get_snippet(err),
                )

                add_signal(
                    key=key,
                    failure_code="F81",
                    reason="Error/required indication appears to rely on color styling (F81).",
                    detection="rule",
                    decision_basis="visible_error_block_red_text",
                    extra={"error_text": text[:200]},
                )
                f81_hit = True
            except Exception:
                continue
        
        # collect candidate error controls
        error_controls = page.query_selector_all(
            "input[aria-invalid='true'], select[aria-invalid='true'], textarea[aria-invalid='true'], "
            "input.error, select.error, textarea.error, "
            ".error input, .error select, .error textarea, "
            ".invalid input, .invalid select, .invalid textarea, "
            ".has-error input, .has-error select, .has-error textarea"
        )

        # if no explicit aria-invalid or error class, look for red borders/outlines on form controls as a fallback
        if not error_controls:
            all_controls = page.query_selector_all("input, select, textarea")
            error_controls = [
                c for c in all_controls
                if page.evaluate(
                    """(el) => {
                        const s = window.getComputedStyle(el);
                        const bc = (s.borderColor || '').toLowerCase();
                        const oc = (s.outlineColor || '').toLowerCase();
                        const redish = (x) =>
                            x.includes('rgb(255') || x.includes('rgb(204') ||
                            x.includes('#f00') || x.includes('#ff0000') ||
                            x.includes('red');
                        return redish(bc) || redish(oc);
                    }""",
                    c
                )
            ]

        # error controls
        for ctrl in error_controls:
            try:
                describedby = (ctrl.get_attribute("aria-describedby") or "").strip()
                if describedby:
                    described = any(
                        (node := page.query_selector(f"#{ref}")) and (node.inner_text() or "").strip()
                        for ref in describedby.split()
                    )
                    if described:
                        continue

                # must have nearby error text
                has_nearby_error = ctrl.evaluate(
                    """
                    el => {
                        const root = el.closest('div, fieldset, section') || el.parentElement;
                        if (!root) return false;
                        const t = (root.innerText || '').toLowerCase();
                        return t.includes('error') || t.includes('invalid') || t.includes('required');
                    }
                    """
                )
                if not has_nearby_error:
                    continue

                key = ensure_entry(
                    focus_id=ctrl.get_attribute("data-ai-focus-id") or None,
                    selector=get_css_selector(ctrl),
                    element=get_stable_name(ctrl),
                    snippet=get_snippet(ctrl),
                )

                add_signal(
                    key=key,
                    failure_code="F81",
                    reason="Error is indicated using color only, without a non-color cue (F81).",
                    detection="rule",
                    decision_basis="control_with_color_error_no_textual_binding",
                )
                f81_hit = True
            except Exception:
                continue


        # required labels
        labels = page.query_selector_all("form label")
        
        for label in labels:
            is_form_control = label.evaluate("""
                el => {
                    const forId = el.getAttribute('for');
                    if (!forId) return false;
                    const ctrl = document.getElementById(forId);
                    if (!ctrl) return false;
                    return ['INPUT','SELECT','TEXTAREA'].includes(ctrl.tagName);
                }
            """)

            if not is_form_control:
                continue

            try:
                text = (label.inner_text() or "").strip()
                if not text:
                    continue

                text_l = text.lower()

                # explicit cue
                if "*" in text or "required" in text_l:
                    continue
                
                # detect visually required pattern
                is_redish = label.evaluate(
                    """
                    el => {
                        const c = window.getComputedStyle(el).color || "";
                        const m = c.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/i);
                        if (!m) return false;
                        const r = parseInt(m[1],10),
                            g = parseInt(m[2],10),
                            b = parseInt(m[3],10);
                        return r >= 150 && g < 100 && b < 100;
                    }
                    """
                )

                if not is_redish:
                    continue
                #required/aria-required on associated control
                required_ok = label.evaluate(
                    """
                    el => {
                        let ctrl = null;
                        const forId = el.getAttribute('for');
                        if (forId) ctrl = document.getElementById(forId);
                        if (!ctrl) ctrl = el.querySelector('input, select, textarea');
                        if (!ctrl) return false;
                        return ctrl.hasAttribute('required') || (ctrl.getAttribute('aria-required') === 'true');
                    }
                    """
                )
                if required_ok:
                    continue

                #nearby/global warning text
                nearby_text = label.evaluate(
                    """
                    el => {
                        const root = el.closest('section') || el.parentElement || document.body;
                        return (root.innerText || '').toLowerCase();
                    }
                    """
                )
                if any(k in nearby_text for k in WARNING_KEYWORDS):
                    continue

                color = page.evaluate("(el) => window.getComputedStyle(el).color", label)

                prompt = f"""
    You are evaluating WCAG 1.4.1 (Use of Color), Failure F81.

    A label likely marks a required field but has no explicit non-color cue:
    - Label text: "{text}"
    - Computed text color: {color}

    Question:
    Is the required status conveyed only by color (no asterisk, no '(required)', no required/aria-required, no other cue)?

    Answer YES or NO.
    """.strip()

                if ask_llm(llm, prompt):
                    key = ensure_entry(
                        focus_id=label.get_attribute("data-ai-focus-id") or None,
                        selector=get_css_selector(label),
                        element=get_stable_name(label),
                        snippet=get_snippet(label),
                    )
                    add_signal(
                        key=key,
                        failure_code="F81",
                        reason="Required field is identified using color only (F81).",
                        detection="llm",
                        decision_basis="semantic_required_status_by_color",
                        extra={"label_text": text[:200], "computed_color": color},
                    )
                    f81_hit = True

            except Exception:
                continue
        if f81_hit:
            return

        try:
            err_nodes = page.query_selector_all(
                ".error, .invalid, .has-error, [role='alert'], [aria-live='assertive'], [aria-live='polite']"
            )
            if not err_nodes:
                return

            html = page.content()
            html_l = html.lower()

            has_submit_logic = (
                "addeventlistener('submit'" in html_l
                or 'addeventlistener("submit"' in html_l
                or "onsubmit" in html_l
            )
            if not has_submit_logic:
                return

            for err in err_nodes[:4]:
                text = (err.inner_text() or "").strip()
                if not text:
                    continue

                style = err.evaluate(
                    """el => {
                        const s = window.getComputedStyle(el);
                        return { display:s.display, visibility:s.visibility, opacity:s.opacity,
                                color:s.color, fontWeight:s.fontWeight, textDecorationLine:s.textDecorationLine,
                                backgroundColor:s.backgroundColor, borderLeftWidth:s.borderLeftWidth,
                                borderTopWidth:s.borderTopWidth, borderRightWidth:s.borderRightWidth,
                                borderBottomWidth:s.borderBottomWidth };
                    }"""
                )

                has_non_color_cue = err.evaluate(
                    """el => {
                        const s = window.getComputedStyle(el);
                        const bold = parseInt(s.fontWeight || '400') >= 600;
                        const underline = (s.textDecorationLine || '').includes('underline');
                        const hasBorder =
                            (s.borderLeftWidth !== '0px') || (s.borderTopWidth !== '0px') ||
                            (s.borderRightWidth !== '0px') || (s.borderBottomWidth !== '0px');
                        const hasIcon = !!el.querySelector('img, svg, i, [class*="icon"]');
                        const t = (el.innerText || '').trim().toLowerCase();
                        const hasPrefix = t.startsWith('error') || t.startsWith('invalid');
                        return bold || underline || hasBorder || hasIcon || hasPrefix;
                    }"""
                )
                if has_non_color_cue:
                    continue

                prompt = f"""
    You are evaluating WCAG 1.4.1 (Use of Color), Failure F81.

    Found an error-related element in a form.
    Text: "{text[:200]}"
    Computed style: {style}

    Did NOT detect non-color cues (bold/underline/border/icon/"Error:" prefix).
    The page seems to include submit/validation logic.

    Question:
    Is the error/required status conveyed ONLY by color?

    Answer YES or NO.
    """.strip()

                if ask_llm(llm, prompt):
                    key = ensure_entry(
                        focus_id=err.get_attribute("data-ai-focus-id") or None,
                        selector=get_css_selector(err),
                        element=get_stable_name(err),
                        snippet=get_snippet(err),
                    )
                    add_signal(
                        key=key,
                        failure_code="F81",
                        reason="Likely color-only error signaling inferred from CSS/JS patterns (F81).",
                        detection="llm",
                        decision_basis="static_inference_css_js_no_interaction",
                        extra={"error_text": text[:200], "computed_style": style},
                    )
                    break

        except Exception as e:
            dprint("[wcag_1_4_1] F81 static fallback ERROR:", repr(e))

    _detect_f81()

    # F73: link distinguished only by color
    def _detect_f73() -> None:
        links = page.query_selector_all("a")
        for link in links:
            try:
                focus_id = link.get_attribute("data-ai-focus-id") or None
                selector = get_css_selector(link)
                stable_name = get_stable_name(link)
                snippet = get_snippet(link)
                key = ensure_entry(focus_id=focus_id, selector=selector, element=stable_name, snippet=snippet)

                is_f73 = page.evaluate(r"""
(el) => {

  const parent = el.parentElement;
  if (!parent) return false;

  const s = window.getComputedStyle(el);
  const ps = window.getComputedStyle(parent);

  
  // Visibility
  if (
    s.display === 'none' ||
    s.visibility === 'hidden' ||
    s.opacity === '0' ||
    el.offsetParent === null
  ) return false;

  
  // Must be inline-level
  if (!(s.display === 'inline' || s.display === 'inline-block'))
      return false;

  
  // Must not wrap layout elements
  if (el.querySelector('div, section, article, img, button') !== null)
      return false;
  
  // Detect running text container (semantic, not tag-based)
  let container = el.closest('p, li');

  // fallback: find closest block-level ancestor with sentence-like text
  if (!container) {
      let current = el.parentElement;
      while (current) {
          const style = window.getComputedStyle(current);
          const text = (current.innerText || "").trim();

          if (
              style.display === 'block' &&
              text.length > 30 &&
              text.includes(" ")
          ) {
              container = current;
              break;
          }

          current = current.parentElement;
      }
  }

  if (!container) return false;

  const fullText = (container.innerText || "").trim();
  if (fullText.length < 20) return false;

  const clone = container.cloneNode(true);
  clone.querySelectorAll("a").forEach(a => a.remove());

  const nonLinkText = (clone.innerText || "").trim();
  if (nonLinkText.length < 10) return false;
                                   

// Ensure link is inside running text
const parentNode = el.parentNode;
if (!parentNode) return false;

const siblings = Array.from(parentNode.childNodes);

const hasTextSibling = siblings.some(node =>
    node !== el &&
    node.nodeType === Node.TEXT_NODE
);

if (!hasTextSibling) {
    return false;
}
                                

  
  // Exclude container links
  const linkRect = el.getBoundingClientRect();
  const containerRect = container.getBoundingClientRect();

  if (containerRect.width > 0 &&
      linkRect.width / containerRect.width > 0.7)
      return false;

  if ((s.textDecorationLine || '').includes('underline'))
      return false;
  
  if (
    s.fontWeight !== ps.fontWeight ||
    s.fontStyle !== ps.fontStyle ||
    s.textTransform !== ps.textTransform ||
    s.letterSpacing !== ps.letterSpacing ||
    s.borderBottomWidth !== '0px'
  )
      return false;

  
  // Contrast check
  
  function parseRgb(str){
    const m = str.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/i);
    if(!m) return null;
    return [parseInt(m[1]), parseInt(m[2]), parseInt(m[3])];
  }

  function luminance(r,g,b){
    const a=[r,g,b].map(v=>{
      v/=255;
      return v<=0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055,2.4);
    });
    return 0.2126*a[0]+0.7152*a[1]+0.0722*a[2];
  }

  function contrast(rgb1,rgb2){
    const L1=luminance(...rgb1);
    const L2=luminance(...rgb2);
    return (Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);
  }

  const linkRgb = parseRgb(s.color);
  const parentRgb = parseRgb(ps.color);

  if (!linkRgb || !parentRgb)
      return false;

  const ratio = contrast(linkRgb, parentRgb);

  if (ratio >= 3)
      return false;

  return true;
}""", link)

                if is_f73:
                    add_signal(
                        key=key,
                        failure_code="F73",
                        reason="Link is distinguished from surrounding text only by color (F73).",
                        detection="static",
                        decision_basis="link_vs_parent_style_comparison",
                    )
            except Exception:
                continue

    _detect_f73()

    # F13: image conveys info by color with inadequate alt text
    def _detect_f13() -> None:
        if not llm:
            return
        images = page.query_selector_all("img")

        for img in images:
            try:
                page.wait_for_function(
                    "(el) => el.complete === true",
                    arg=img,
                    timeout=300
                )
            except Exception:
                pass

        for img in images:
            try:
                alt = (img.get_attribute("alt") or "").strip()
                src = (img.get_attribute("src") or "").lower()

                if not src:
                    continue

                # skip decorative images
                if img.get_attribute("role") == "presentation":
                    continue

                # skip clickable cards with text
                is_clickable_card = img.evaluate("""
                    el => {
                        const a = el.closest('a');
                        if (!a) return false;
                        const hasText = (a.innerText || '').trim().length > 0;
                        const singleImg = a.querySelectorAll('img').length === 1;
                        return hasText && singleImg;
                    }
                """)
                if is_clickable_card:
                    continue

                # skip photo formats (unlikely to have color-coded data)
                if any(ext in src for ext in ['.jpg', '.jpeg', '.webp']):
                    continue

                # check for data visualization

                is_data_viz = img.evaluate("""
                el => {
                    const alt = (el.getAttribute('alt') || '').toLowerCase();
                    const fig = el.closest('figure');
                    if (!fig) return false;

                    const figText = (fig.innerText || '').toLowerCase();

                    const chartKeywords = ['chart', 'graph', 'plot', 'bars', 'legend', 'data', 'percentage'];
                    const colorKeywords = ['red', 'blue', 'green', 'orange', 'yellow', 'purple', 'color', 'colour'];

                    const hasChart = chartKeywords.some(k => alt.includes(k) || figText.includes(k));
                    const hasColor = colorKeywords.some(k => alt.includes(k) || figText.includes(k));

                    return hasChart && hasColor;
                }
                """)

                if not is_data_viz:
                    continue
                
                # skip small images (like icons)
                size = img.evaluate("""
                el => {
                    const nw = el.naturalWidth || 0;
                    const nh = el.naturalHeight || 0;

                    // layout size fallback
                    const r = el.getBoundingClientRect();
                    const lw = Math.round(r.width || 0);
                    const lh = Math.round(r.height || 0);

                    return { nw, nh, lw, lh };
                }
                """)

                # Use natural size if available, otherwise layout size
                w = size["nw"] if size["nw"] > 0 else size["lw"]
                h = size["nh"] if size["nh"] > 0 else size["lh"]

                if w > 0 and h > 0:
                    if w < 80 or h < 80:
                        continue

           
                # extract surrounding context
                context = img.evaluate("""
                el => {
                    const fig = el.closest('figure');
                    let text = '';

                    if (fig) {
                        text += (fig.innerText || '');
                    }

                    const prev = el.previousElementSibling;
                    if (prev) text += ' ' + (prev.innerText || '');

                    const parent = el.parentElement;
                    if (parent) text += ' ' + (parent.innerText || '');

                    return text.slice(0, 500);
                }
                """)

                # ask LLM if alt text is missing the meaning conveyed by color
                prompt = f"""
                You are evaluating WCAG 1.4.1 (Failure F13).

                This image is a data visualization where color conveys meaning.

                Alt text:
                "{alt}"

                Nearby context:
                "{context}"

                Important:
                The alt text must convey the SAME information as the visual.

                - If specific items (e.g., names, categories) are distinguishable visually,
                they must also appear in the alt text.
                - Saying "red means below quota" is NOT enough if it doesn't say WHO is below quota.

                Question:
                Does the alt text FAIL to convey the full meaning communicated by color?

                Answer YES or NO.
                """.strip()

                if ask_llm(llm, prompt):
                    key = ensure_entry(
                        focus_id=img.get_attribute("data-ai-focus-id") or None,
                        selector=get_css_selector(img),
                        element=get_stable_name(img),
                        snippet=get_snippet(img),
                    )

                    add_signal(
                        key=key,
                        failure_code="F13",
                        reason="Image uses color to convey information not included in the text alternative (F13).",
                        detection="llm",
                        decision_basis="strict_structural_color_semantic_check",
                        extra={"alt": alt[:200], "src": src[:200]},
                    )

            except Exception:
                continue

    _detect_f13()

    # build one target per element and group into rule result
    targets: List[Dict[str, Any]] = []
    for rec in by_key.values():
        if not rec["codes"]:
            continue

        primary = _choose_primary_code(rec["codes"])
        primary_detail = next((d for d in rec["sub_issues"] if d.get("failure_code") == primary), None) or {}

        details: Dict[str, Any] = {
            "failure_code": primary,
            "reason": primary_detail.get("reason", ""),
            "detection": primary_detail.get("detection", ""),
            "decision_basis": primary_detail.get("decision_basis", ""),
            "sub_issues": rec["sub_issues"],
        }

        targets.append(
            {
                "focus_id": rec["focus_id"],
                "selector": rec["selector"],
                "element": rec["element"],
                "snippet": rec["snippet"],
                "tag": rec["element"].split("[")[0] if "[" in rec.get("element", "") else "",
                "failure_code": primary,
                "details": details,
                "url": rec.get("page_url"),
            }
        )

    return _group_by_rule(targets)
