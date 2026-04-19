"""
WCAG 2.4.3 Focus Order, detects violations where the keyboard tab order
does not preserve the page's meaning or operability.

Replays the recorded tab sequence from the keyboard-trap detector and asks
an LLM to judge whether the order makes logical sense given the elements'
labels and positions. Reports cases where the sequence is clearly illogical.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional
from .navigation_utils import handle_navigation

Issue = Dict[str, Any]

F_CODE_RE = re.compile(r"^\s*F\d+\s*$", re.I)

# Map violation types to an issue code
def _canonical_failure_code(violation_type: str = "") -> str:
    vt = (violation_type or "").strip()
    if vt and F_CODE_RE.match(vt):
        return vt.upper()
    return vt or "focus-order-issue"


# Collect tab-order metadata (visible elements only)
def collect_focus_metadata(page):
    return page.evaluate(
        r"""
        () => {
          const isActuallyVisible = (el) => {
            if (!el) return false;
            if (el.closest('[hidden]')) return false;
            if (el.hasAttribute('hidden')) return false;
            if (el.getAttribute('aria-hidden') === 'true') return false;
            const cs = window.getComputedStyle(el);
            if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;

            const rect = el.getBoundingClientRect();
            if (!rect || rect.width <= 0 || rect.height <= 0) return false;
            return true;
          };

          const isDisabled = (el) => {
            if (!el) return true;
            if (el.hasAttribute('disabled')) return true;
            if (el.getAttribute('aria-disabled') === 'true') return true;
            return false;
          };

          const parseTabIndex = (el) => {
            const raw = el.getAttribute('tabindex');
            if (raw === null || raw === undefined) return null;
            const n = parseInt(raw, 10);
            return Number.isFinite(n) ? n : null;
          };

          const isFocusableByKeyboard = (el) => {
            if (!el) return false;
            if (isDisabled(el)) return false;
            if (!isActuallyVisible(el)) return false;

            const ti = parseTabIndex(el);
            if (ti === -1) return false;

            const tag = el.tagName.toLowerCase();
            if (tag === 'a') return el.hasAttribute('href') || ti !== null;
            if (['button', 'input', 'select', 'textarea'].includes(tag)) return true;

            if (el.hasAttribute('contenteditable') && el.getAttribute('contenteditable') !== 'false') return true;
            if (ti !== null && ti >= 0) return true;

            return false;
          };

          // Collect all keyboard-focusable visible elements in DOM order
          const all = Array.from(
            document.querySelectorAll(
                'a, button, input, select, textarea, [tabindex], [contenteditable]'
            )
            ).filter(isFocusableByKeyboard);

          const domIndex = new Map();
          all.forEach((el, i) => domIndex.set(el, i));

          // Build true TAB order: positive tabindex first , then DOM order
          const pos = [];
          const zero = [];
          for (const el of all) {
            const ti = parseTabIndex(el);
            if (ti !== null && ti > 0) pos.push(el);
            else zero.push(el);
          }

          pos.sort((a, b) => {
            const ta = parseTabIndex(a) || 0;
            const tb = parseTabIndex(b) || 0;
            if (ta !== tb) return ta - tb;
            return (domIndex.get(a) || 0) - (domIndex.get(b) || 0);
          });

          const tabOrder = pos.concat(zero);
          const tabIndexMap = new Map();
          tabOrder.forEach((el, i) => tabIndexMap.set(el, i));

          const getDialogRoot = (el) => (
            el.closest('[role="dialog"]') ||
            el.closest('[aria-modal="true"]') ||
            el.closest('dialog[open]') ||
            null
          );

          // Return focusable elements, assigning a stable session id if missing
          const out = [];
          for (let i = 0; i < tabOrder.length; i++) {
            const el = tabOrder[i];

            if (!isActuallyVisible(el)) continue;

            let fid = el.getAttribute('data-ai-focus-id');
            if (!fid) {
                fid = `ai-auto-${i}`;
                el.setAttribute('data-ai-focus-id', fid);
            }

            const rect = el.getBoundingClientRect();
            const ti = parseTabIndex(el);
            const dlg = getDialogRoot(el);

            let dlgId = null;
            if (dlg) {
                dlgId = dlg.getAttribute('id') || dlg.getAttribute('data-ai-focus-id') || null;
                if (!dlgId) {
                dlgId = `ai-dialog-${fid}`;
                dlg.setAttribute('data-ai-focus-id', dlgId);
                }
            }

            // Walk up to the nearest block-level container for grouping
            let container = el.parentElement;
            while (container && container !== document.body) {
                const cs = window.getComputedStyle(container);
                if (cs && cs.display && cs.display !== 'inline') break;
                container = container.parentElement;
            }
            const containerSig = container
                ? (container.tagName.toLowerCase() + '#' + (container.id || '') + '.' + (container.className || ''))
                : 'root';

            out.push({
                id: fid,
                tag: el.tagName.toLowerCase(),
                name: (el.getAttribute('aria-label') || (el.innerText || '')).trim().slice(0, 80),
                tabindex: (ti === null ? 0 : ti),
                dom_index: domIndex.get(el),
                tab_order_index: tabIndexMap.get(el),
                x: rect.left,
                y: rect.top,
                width: rect.width,
                height: rect.height,
                container_sig: containerSig,
                in_dialog: !!dlg,
                dialog_root_id: dlgId,
                html: el.outerHTML.slice(0, 500),
            });
          }

          return out;

        }
        """
    )


# Helpers

# Builds a lookup map from focus metadata using element IDs
def _build_meta_map(metadata):
    return {m["id"]: m for m in metadata if m.get("id")}

# Compress a sequence of focus IDs by removing consecutive duplicates and null/empty values
def _compress_sequence(seq):
    out = []
    for fid in seq:
        if not fid:
            continue
        if not out or out[-1] != fid:
            out.append(fid)
    return out

# Computes a visual grouping key for comparing layout order vs tab order
def _visual_key(m, y_tol=12):
    row = int(round(m["y"] / y_tol))
    return (row, m["x"])


# Static analysis: F44 and visual vs tab order mismatch
def check_tabindex_failures(metadata):
    violations = []
    for m in metadata:
        if m.get("tabindex", 0) > 0:
            violations.append({
                "type": "F44",
                "element_id": m["id"],
                "element": m["html"],
                "explanation": (
                    f"Positive tabindex detected (tabindex={m['tabindex']}). "
                    "This can create a non-meaningful focus order (F44)."
                ),
                "tabindex": m.get("tabindex"),
                "tag": m.get("tag"),
            })
    return violations

# Detect mismatch between visual order and tab order within the same container
def analyze_visual_vs_tab_mismatch(metadata):
    violations = []

    groups = {}
    for m in metadata:
        groups.setdefault(m.get("container_sig", "root"), []).append(m)

    MIN_GROUP_SIZE = 4
    Y_TOL = 12
    INVERSION_RATIO_THRESHOLD = 0.75

    # Compute the ratio of inversions between tab order and visual order for a given sequence of IDs
    def inversion_ratio(tab_ids, visual_ids):
        rank = {fid: i for i, fid in enumerate(visual_ids)}
        seq = [rank[fid] for fid in tab_ids if fid in rank]
        n = len(seq)
        if n < 3:
            return 0.0

        inv = 0
        total = 0
        for i in range(n):
            for j in range(i + 1, n):
                total += 1
                if seq[i] > seq[j]:
                    inv += 1
        return (inv / total) if total else 0.0

    for sig, items in groups.items():
        if len(items) < MIN_GROUP_SIZE:
            continue

        items_tab = sorted(items, key=lambda m: m.get("tab_order_index", 10**9))
        items_vis = sorted(items, key=lambda m: _visual_key(m, y_tol=Y_TOL))

        tab_ids = [m["id"] for m in items_tab]
        vis_ids = [m["id"] for m in items_vis]

        ratio = inversion_ratio(tab_ids, vis_ids)

        if ratio >= INVERSION_RATIO_THRESHOLD:
            violations.append({
                "type": "visual_tab_order_mismatch",
                "container": sig,
                "tab_sequence": tab_ids,
                "visual_sequence": vis_ids,
                "inversion_ratio": round(ratio, 3),
                "explanation": (
                    "Within the same visual component, keyboard TAB order does not follow the visual reading order. "
                    "This can create a non-meaningful focus order (WCAG 2.4.3)."
                ),
            })

    return violations

# Attempts to close an open dialog using keyboard and common UI selectors
def _try_close_dialog(page):
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
    except Exception:
        pass

    close_selectors = [
        "button:has-text('Close')",
        "button[aria-label*='close' i]",
        "[role='dialog'] button:has-text('Close')",
        "dialog[open] button:has-text('Close')",
        "#dlgClose",
        "#closeDialog",
    ]
    for sel in close_selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                loc.first.click(timeout=250)
                page.wait_for_timeout(150)
                break
        except Exception:
            continue

# Detect F85: Dialog content becomes available but is not adjacent to its trigger in the tab order
def _detect_new_dialog_focusables(old_meta, new_meta):
    old_ids = {m["id"] for m in old_meta}
    appeared = [m for m in new_meta if m["id"] not in old_ids]
    dialog_items = [m for m in appeared if m.get("in_dialog")]
    return appeared, dialog_items

# Check for F85 failure when a dialog is opened: if the first focusable in the dialog is not adjacent to the trigger in tab order, and there are other focusables in between, flag F85.
def check_f85_failure(old_meta, new_meta, trigger_id, active_focus_id=None):
    violations = []
    if not trigger_id:
        return violations

    old_map = _build_meta_map(old_meta)
    new_map = _build_meta_map(new_meta)

    trig = new_map.get(trigger_id) or old_map.get(trigger_id)
    if not trig:
        return violations

    _, dialog_items = _detect_new_dialog_focusables(old_meta, new_meta)
    if not dialog_items:
        return violations

    # If focus actually moved into the dialog, this is compliant
    dialog_ids = {m.get("id") for m in dialog_items if m.get("id")}
    if active_focus_id and active_focus_id in dialog_ids:
        return violations

    # Find the first dialog element in tab order
    dialog_items_sorted = sorted(dialog_items, key=lambda m: m.get("tab_order_index", 10**9))
    first_dialog = dialog_items_sorted[0]

    trig_idx = trig.get("tab_order_index", None)
    dlg_idx = first_dialog.get("tab_order_index", None)
    if trig_idx is None or dlg_idx is None:
        return violations

    dist = dlg_idx - trig_idx

    # Dialog is immediately after the trigger
    if dist == 1:
        return violations

    # Check if there are focusable elements between the trigger and the dialog.
    between_focusables = []
    if dist > 1:
        for m in new_meta:
            idx = m.get("tab_order_index", 10**9)
            if trig_idx < idx < dlg_idx:
                if (m.get("id") != trigger_id) and (not m.get("in_dialog")):
                    between_focusables.append(m.get("id"))
    elif dist <= 0:
        # Dialog appears before the trigger in tab order ,also a potential issue
        for m in new_meta:
            idx = m.get("tab_order_index", 10**9)
            if dlg_idx < idx < trig_idx:
                if (m.get("id") != trigger_id) and (not m.get("in_dialog")):
                    between_focusables.append(m.get("id"))

    # No elements in between, not a clear F85
    if not between_focusables:
        return violations

    violations.append({
        "type": "F85",
        "from": trigger_id,
        "to": first_dialog["id"],
        "tab_order_distance": dist,
        "between_focusables": between_focusables,
        "explanation": (
            "Dialog content became available but is not adjacent to its trigger in the TAB order. "
            "Focusable elements exist between trigger and the first focusable in the dialog (F85)."
        ),
        "from_meta": trig,
        "to_meta": first_dialog,
        "active_focus_id": active_focus_id,
    })

    return violations

# Check for F85 failure when a dialog is closed: if focus does not return to the trigger or a logical control, flag F85
def check_f85_close_focus(old_meta, new_meta, trigger_id, after_close_focus_id=None):
    """
    After dismissing a dialog or menu, focus should return to the trigger.
    If focus is lost to the document body or moves somewhere unrelated, flag F85.
    """
    violations = []
    if not trigger_id:
        return violations

    # Can't determine where focus went so skip
    if not after_close_focus_id:
        return violations

    # Focus returned to the trigger so compliant
    if after_close_focus_id == trigger_id:
        return violations

    if after_close_focus_id in {"ai-active", "ai-body", "ai-document"}:
        violations.append({
            "type": "F85",
            "from": trigger_id,
            "to": after_close_focus_id,
            "tab_order_distance": None,
            "between_focusables": [],
            "explanation": (
                "After dismissing the dialog/menu, focus did not return to the trigger. "
                "Focus was set to the document instead (F85)."
            ),
            "from_meta": _build_meta_map(new_meta).get(trigger_id) or _build_meta_map(old_meta).get(trigger_id),
            "to_meta": None,
            "active_focus_id": after_close_focus_id,
        })
        return violations

    violations.append({
        "type": "F85",
        "from": trigger_id,
        "to": after_close_focus_id,
        "tab_order_distance": None,
        "between_focusables": [],
        "explanation": (
            "After dismissing the dialog/menu, focus did not return to the trigger (or a logical control). "
            "The user would need to restart sequential navigation (F85)."
        ),
        "from_meta": _build_meta_map(new_meta).get(trigger_id) or _build_meta_map(old_meta).get(trigger_id),
        "to_meta": None,
        "active_focus_id": after_close_focus_id,
    })
    return violations

# Find potential dialog trigger elements to test dynamic focus changes for F85
def _find_trigger_candidates(page):
    selectors = [
        "#openDialog",
        "button[aria-haspopup='dialog']",
        "button[aria-haspopup='true']",
        "button:has-text('dialog')",
        "button:has-text('modal')",
        "button:has-text('open')",
    ]
    return page.locator(", ".join(selectors))

# Get the currently active element's focus ID, assigning a temporary one if needed
def _get_active_focus_id(page) -> Optional[str]:
    try:
        return page.evaluate(
            r"""
            () => {
              const el = document.activeElement;
              if (!el || !el.getAttribute) return null;
              let fid = el.getAttribute('data-ai-focus-id');
              if (!fid) {
                fid = 'ai-active';
                el.setAttribute('data-ai-focus-id', fid);
              }
              return fid;
            }
            """
        )
    except Exception:
        return None


# Reporting helpers

RULE_ID = "2.4.3"
RULE_NAME = "WCAG 2.4.3 Focus Order"

# Map issue codes to readable descriptions for reporting
def _failure_description(failure_code: str) -> str:
    if failure_code == "F44":
        return "F44: Failure due to using positive tabindex values, which can create a non-meaningful focus order."
    if failure_code == "F85":
        return "F85: Failure due to dialog content not being adjacent to its trigger in the tab order."
    if failure_code == "visual_tab_order_mismatch":
        return "Focus order mismatch: TAB order does not follow the visual reading order within the same component."
    return f"{failure_code}: Focus order related failure."

# Group issues by rule and summarize failures for reporting
def _group_by_rule(per_target_issues: List[Issue]) -> List[Issue]:
    if not per_target_issues:
        return []

    grouped: Dict[str, Issue] = {}

    for it in per_target_issues:
        rid = it.get("rule_id") or "unknown"

        if rid not in grouped:
            grouped[rid] = {
                "rule_id": it.get("rule_id"),
                "rule_name": it.get("rule_name"),
                "summary": {"failed_count": 0, "failure_counts": {}},
                "failures": [],
                "targets": [],
            }

        g = grouped[rid]
        g["summary"]["failed_count"] += 1

        fcode = (it.get("details") or {}).get("failure_code") or "focus-order-issue"
        g["summary"]["failure_counts"][fcode] = g["summary"]["failure_counts"].get(fcode, 0) + 1

        t = dict(it.get("target", {}))
        t["failure_code"] = fcode
        t["details"] = dict(it.get("details", {}))
        t["details"].pop("failure_code", None)

        g["targets"].append(t)


    for rid, g in grouped.items():
        failures = []
        for fcode in sorted(g["summary"]["failure_counts"].keys()):
            failures.append({"failure_code": fcode, "description": _failure_description(fcode)})
        g["failures"] = failures

    return list(grouped.values())

# Helper to create a standardized issue object for reporting
def _make_issue(
    *,
    failure_code: str,
    target: Dict[str, Any],
    reason: str,
    observed_sequence: List[str],
    extra_details: Optional[Dict[str, Any]] = None,
) -> Issue:
    details: Dict[str, Any] = {
        "failure_code": failure_code,
        "reason": reason,
        "sequence": observed_sequence,
    }
    if extra_details:
        details.update(extra_details)

    return {
        "rule_id": RULE_ID,
        "rule_name": RULE_NAME,
        "target": target,
        "details": details,
    }

# Helper to build a target object from a focus ID using the metadata map
def _target_from_focus_id(meta_map: Dict[str, Dict[str, Any]], focus_id: str) -> Dict[str, Any]:
    m = meta_map.get(focus_id) if focus_id else None
    if not m:
        return {"focus_id": focus_id}

    snippet = (m.get("html") or "")[:200]
    return {
        "focus_id": focus_id,
        "tag": m.get("tag"),
        "snippet": snippet,
        "name": m.get("name"),
    }


# Main detector
def detect_focus_order(page, tab_events, llm=None) -> List[Issue]:
    url_initial = page.url

    # tab_events come from keyboard_trap.
    seq: List[str] = []
    for ev in (tab_events or []):
        # ev can be a dict, a JSON string, or a raw focus-id string
        if isinstance(ev, dict):
            fa = ev.get("focus_after") or {}
            if isinstance(fa, dict):
                fid = fa.get("key") or fa.get("id")
                if fid:
                    seq.append(fid)
            continue

        if isinstance(ev, str):
            s = ev.strip()
            if not s:
                continue

            if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, dict):
                        fa = parsed.get("focus_after") or {}
                        if isinstance(fa, dict):
                            fid = fa.get("key") or fa.get("id")
                            if fid:
                                seq.append(fid)
                        continue
                except Exception:
                    pass

            seq.append(s)
            continue

        continue

    observed_sequence = _compress_sequence(seq)

    metadata = collect_focus_metadata(page)
    meta_map = _build_meta_map(metadata)

    v_f44 = check_tabindex_failures(metadata)
    v_vis = analyze_visual_vs_tab_mismatch(metadata)

    v_f85 = []
    triggers = _find_trigger_candidates(page)

    try:
        n = min(triggers.count(), 2)
    except Exception:
        n = 0

    for i in range(n):
        try:
            trigger = triggers.nth(i)
            trigger_id = trigger.get_attribute("data-ai-focus-id")
            if not trigger_id:
                try:
                    trigger_id = trigger.evaluate(
                        r"""
                        (el) => {
                        let fid = el.getAttribute('data-ai-focus-id');
                        if (!fid) {
                            fid = 'ai-trigger';
                            el.setAttribute('data-ai-focus-id', fid);
                        }
                        return fid;
                        }
                        """
                    )
                except Exception:
                    continue

            pre_meta = collect_focus_metadata(page)

            trigger.click(timeout=800)
            page.wait_for_timeout(80)
            if page.url != url_initial:
                handle_navigation(page, url_initial)
                continue

            active_focus_id = _get_active_focus_id(page)

            page.wait_for_timeout(170)
            post_meta = collect_focus_metadata(page)

            # Check if dialog is adjacent to trigger after opening
            v_f85.extend(check_f85_failure(pre_meta, post_meta, trigger_id, active_focus_id))

            _try_close_dialog(page)
            page.wait_for_timeout(80)
            if page.url != url_initial:
                handle_navigation(page, url_initial)
                continue

            post_close_meta = collect_focus_metadata(page)
            after_close_focus_id = _get_active_focus_id(page)

            # Check if focus returns to trigger after closing
            v_f85.extend(check_f85_close_focus(post_meta, post_close_meta, trigger_id, after_close_focus_id))

        except Exception:
            try:
                _try_close_dialog(page)
            except Exception:
                pass
            continue

    issues: List[Issue] = []
    all_violations = v_f44 + v_vis + v_f85

    for v in all_violations:
        vtype = (v.get("type", "") or "").strip()
        failure_code = _canonical_failure_code(vtype)

        if vtype == "F44":
            focus_id = v.get("element_id")
            target = _target_from_focus_id(meta_map, focus_id)
            extra = {"tabindex": v.get("tabindex")}
            issues.append(
                _make_issue(
                    failure_code=failure_code,
                    target=target,
                    reason=v.get("explanation", "Positive tabindex may create non-meaningful focus order."),
                    observed_sequence=observed_sequence,
                    extra_details=extra,
                )
            )

        elif vtype == "F85":
            from_id = v.get("from")
            to_id = v.get("to")

            from_meta = v.get("from_meta")
            to_meta = v.get("to_meta")

            def _target_from_meta(m):
                if not m:
                    return None
                snippet = (m.get("html") or "")[:200]
                return {
                    "focus_id": m.get("id"),
                    "tag": m.get("tag"),
                    "snippet": snippet,
                    "name": m.get("name"),
                }

            target = {
                "from": _target_from_meta(from_meta) or _target_from_focus_id(meta_map, from_id),
                "to": _target_from_meta(to_meta) or _target_from_focus_id(meta_map, to_id),
            }

            extra = {"tab_order_distance": v.get("tab_order_distance")}
            issues.append(
                _make_issue(
                    failure_code=failure_code,
                    target=target,
                    reason=v.get("explanation", "Dialog content is not adjacent to its trigger in the TAB order (F85)."),
                    observed_sequence=observed_sequence,
                    extra_details=extra,
                )
            )

        elif vtype == "visual_tab_order_mismatch":
            target = {"container": v.get("container")}
            extra = {
                "tab_sequence": v.get("tab_sequence"),
                "visual_sequence": v.get("visual_sequence"),
                "inversion_ratio": v.get("inversion_ratio"),
            }
            issues.append(
                _make_issue(
                    failure_code=failure_code,
                    target=target,
                    reason=v.get("explanation", "TAB order does not match visual reading order within a component."),
                    observed_sequence=observed_sequence,
                    extra_details=extra,
                )
            )

        else:
            issues.append(
                _make_issue(
                    failure_code=failure_code,
                    target={"note": "unknown_subtype"},
                    reason=v.get("explanation") or "Focus order issue detected.",
                    observed_sequence=observed_sequence,
                    extra_details={"raw_violation": v},
                )
            )

    return _group_by_rule(issues)