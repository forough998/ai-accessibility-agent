"""
WCAG 3.1.2 Language of Parts, detects text passages written in a language
different from the page's declared html[lang] that are missing their own lang
attribute.

Collects visible text nodes and declared lang elements via JavaScript, then
sends candidate passages to an LLM in batches for language classification.
Passages whose detected language differs from their inherited lang with
sufficient confidence are reported as failures. A separate gate checks the
dominant page language first to avoid cascading 3.1.1 issues into 3.1.2.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional


from .config import (
    LANG_SKIP_CONF,
    LANG_CONF_MIN,
    LANG_SHORT_TEXT_THRESHOLD,
    LANG_MEDIUM_TEXT_THRESHOLD,
    LANG_CONF_SHORT_WITH_ACC,
    LANG_CONF_SHORT_NO_ACC,
    LANG_CONF_MEDIUM_WITH_ACC,
    LANG_CONF_MEDIUM_NO_ACC,
    LANG_CONF_LONG,
    LANG_MIXED_MIN_WORDS,
    LANG_MIN_LEN_TD_TH,
    LANG_MIN_LEN_LI,
    LANG_MIN_LEN_SPAN,
    LANG_MIN_LEN_DEFAULT,
)

RULE_ID = "3.1.2"
RULE_NAME = "WCAG 3.1.2 Language of Parts"


BCP47_LIKE_RE = re.compile(
    r"^(?:[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*|(?:x|X)(?:[-_][A-Za-z0-9]{1,8})+)$"
)

# Main function
def wcag_3_1_2(page, llm) -> List[Dict[str, Any]]:
    """
    Runs the full WCAG 3.1.2 audit: collects a DOM language snapshot, validates
    declared lang attributes, then detects text passages that are missing a lang.
    Returns a list of grouped issue dicts.
    """
    snapshot = _collect_language_snapshot(page)
    default_lang = snapshot.get("default_lang") or "und"

    declared = snapshot.get("declared", [])
    candidates = snapshot.get("candidates", [])

    issues: List[Dict[str, Any]] = []
    issues.extend(_validate_declared_lang(declared, llm))

    # Gate missing-lang checks based on dominant page language to avoid cascading 3.1.1 problems into 3.1.2
    gate = _detect_dominant_page_language_once(
        llm,
        snapshot.get("page_text_sample", ""),
        default_lang=default_lang,
    )

    dom_lang = _base_lang(gate.get("language", "und"))
    dom_conf = float(gate.get("confidence", 0.0) or 0.0)
    html_lang = _base_lang(default_lang)

    # If the page has a clear dominant language that differs from the html lang, skip missing-lang checks to avoid false positives from 3.1.1 issues.
    if html_lang != "und" and dom_lang != "und" and dom_conf >= LANG_SKIP_CONF and dom_lang != html_lang:
        pass
    else:
        if html_lang != "und":
            issues.extend(_detect_missing_lang_for_parts(default_lang, candidates, llm))

    issues = _dedupe_issues(issues)
    return _group_by_rule_312(issues, url=page.url)

# Runs JS on the page to collect declared lang elements and candidate text nodes.
def _collect_language_snapshot(page) -> Dict[str, Any]:
    js = r"""
() => {
  const MAX_DECLARED = 250;
  const MAX_CANDIDATES = 400;

  const norm = (s) => (s || "")
      .replace(/\s+/g, " ")
      .replace(/\u00A0/g, " ")
      .trim();

  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    if (!rect) return false;
    if (rect.width < 2 || rect.height < 2) return false;
    if (rect.bottom < 0 || rect.right < 0) return false;
    return true;
  };

  const getInheritedLang = (el) => {
    let cur = el;
    while (cur) {
      if (cur.nodeType === 1 && cur.getAttribute) {
        const v = norm(cur.getAttribute("lang"));
        if (v) return v;
      }
      cur = cur.parentElement;
    }
    const root = document.documentElement;
    const rootLang = root ? norm(root.getAttribute("lang")) : "";
    return rootLang || "";
  };

    const getOwnLangRaw = (el) => {
    if (!el || !el.getAttribute) return null;
    const v = el.getAttribute("lang");
    return v === null ? null : v;
    };

  const getOwnLang = (el) => {
    if (!el || !el.getAttribute) return "";
    return norm(el.getAttribute("lang"));
  };

  const buildSelector = (el) => {
    if (!el || el.nodeType !== 1) return "";
    if (el.id) return `${el.tagName.toLowerCase()}#${CSS.escape(el.id)}`;

    const attrCandidates = ["data-testid", "data-test", "name", "aria-label", "role"];
    for (const a of attrCandidates) {
      const v = el.getAttribute(a);
      if (v && v.length < 80) {
        return `${el.tagName.toLowerCase()}[${a}="${CSS.escape(v)}"]`;
      }
    }

    let parts = [];
    let cur = el;
    for (let depth = 0; cur && depth < 4; depth++) {
      let part = cur.tagName.toLowerCase();
      const parent = cur.parentElement;
      if (!parent) {
        parts.unshift(part);
        break;
      }
      const siblings = Array.from(parent.children).filter(x => x.tagName === cur.tagName);
      if (siblings.length > 1) {
        const idx = siblings.indexOf(cur) + 1;
        part += `:nth-of-type(${idx})`;
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(" > ");
  };

  const takeText = (el) => {
    const t = norm(el.innerText || el.textContent || "");
    return t;
  };

  const nearestLangElement = (node) => {
    let cur = node;
    while (cur) {
      if (cur.nodeType === 1 && cur.getAttribute) {
        const v = norm(cur.getAttribute("lang"));
        if (v) return cur;
      }
      cur = cur.parentElement;
    }
    return null;
  };

  const norm1 = (s) => (s || "")
  .replace(/\s+/g, " ")
  .replace(/\u00A0/g, " ")
  .trim();

const getAccTextFromEl = (el) => {
  let out = [];

  const aria = norm1(el.getAttribute?.("aria-label"));
  if (aria) out.push(aria);

  const title = norm1(el.getAttribute?.("title"));
  if (title) out.push(title);

  if (el.tagName && el.tagName.toLowerCase() === "img") {
    const alt = norm1(el.getAttribute("alt"));
    if (alt) out.push(alt);
  }

  const labelledby = norm1(el.getAttribute?.("aria-labelledby"));
  if (labelledby) {
    for (const id of labelledby.split(/\s+/).filter(Boolean)) {
      const ref = document.getElementById(id);
      if (ref) {
        const t = norm1(ref.textContent || "");
        if (t) out.push(t);
      }
    }
  }

  return out.join(" ").trim();
};

const collectAccTextUnder = (root) => {
  let chunks = [];
  const rootAcc = getAccTextFromEl(root);
  if (rootAcc) chunks.push(rootAcc);

  const all = Array.from(root.querySelectorAll("*"));
  for (const el of all) {
    const t = getAccTextFromEl(el);
    if (t) chunks.push(t);
  }

  return chunks.join(" ").replace(/\s+/g, " ").trim();
};

  const collectAccText = (root) => {
    const fromLabelledBy = (el) => {
      const ids = norm1(el.getAttribute("aria-labelledby"));
      if (!ids) return "";
      let out = [];
      for (const id of ids.split(/\s+/)) {
        const ref = document.getElementById(id);
        if (!ref) continue;
        const t = norm1(ref.textContent || "");
        if (t) out.push(t);
      }
      return out.join(" ");
    };

    let parts = [];

    // imgs: alt / aria-label / title / aria-labelledby
    const imgs = Array.from(root.querySelectorAll("img"));
    for (const img of imgs) {
      const alt = norm1(img.getAttribute("alt"));
      const ariaLabel = norm1(img.getAttribute("aria-label"));
      const title = norm1(img.getAttribute("title"));
      const labelled = fromLabelledBy(img);
      const acc = alt || ariaLabel || title || labelled;
      if (acc) parts.push(acc);
    }

    // generic aria-label / title on any element inside
    const labelledEls = Array.from(root.querySelectorAll("[aria-label],[title]"));
    for (const el of labelledEls) {
      const ariaLabel = norm1(el.getAttribute("aria-label"));
      const title = norm1(el.getAttribute("title"));
      const acc = ariaLabel || title;
      if (acc) parts.push(acc);
    }

    return norm1(parts.join(" "));
  };

  const affectsTextOrAccName = (langEl) => {
    try {
      // direct text nodes
      const walker = document.createTreeWalker(langEl, NodeFilter.SHOW_TEXT, null);
      let n;
      while ((n = walker.nextNode())) {
        const t = norm(n.nodeValue || "");
        if (!t) continue;
        const nearest = nearestLangElement(n.parentElement);
        if (nearest === langEl) return true;
      }

      // any accessible text (alt/aria-label/title/aria-labelledby)
      const accText = collectAccText(langEl);
      if (accText) return true;

    } catch (e) {
      return true;
    }
    return false;
  };

  const defaultLang = norm(document.documentElement?.getAttribute("lang")) || "";
  const pageTextSample = norm((document.body?.innerText || document.body?.textContent || "")).slice(0, 2000);

  // Declared lang elements
  const declaredEls = Array.from(document.querySelectorAll("[lang]"))
    .filter(el => el && el.nodeType === 1)
    .filter(el => el.tagName.toLowerCase() !== "html")
    .slice(0, MAX_DECLARED);

  const declared = declaredEls.map(el => {
    const text = takeText(el);
    const acc_text = collectAccTextUnder(el);
    return {
      selector: buildSelector(el),
      text: text.slice(0, 500),
      acc_text: acc_text.slice(0, 500),
      declared_lang_raw: getOwnLangRaw(el),
      declared_lang: getOwnLang(el),
      inherited_lang: getInheritedLang(el) || defaultLang || "",
      tag: el.tagName.toLowerCase(),
      affects_text: affectsTextOrAccName(el)
    };
  });

  // Candidate elements without their own lang and without descendant lang (to avoid false positives from nested lang)
  const TEXT_TAGS = new Set([
    "p","span","li","a","button","label","legend","em","strong","small", "b","i",
    "blockquote","q","td","th","h1","h2","h3","h4","h5","h6"
  ]);

  const all = Array.from(document.querySelectorAll("body *"))
  .filter(el => el && el.nodeType === 1)
  .filter(el => !["script","style","noscript","svg","canvas"].includes(el.tagName.toLowerCase()));

  const candidates = [];
const seenTexts = new Set();

for (const el of all) {
  if (candidates.length >= MAX_CANDIDATES) break;

  const tag = el.tagName.toLowerCase();
  if (!TEXT_TAGS.has(tag)) continue;

  if (getOwnLang(el)) continue;

  if (el.querySelector && el.querySelector("[lang]")) continue;

  const text = takeText(el);
  if (!text) continue;

  // Allow shorter text inside table cells
if (text.length < 20 && !["b","i","td","th"].includes(tag)) continue;
  if (text.length > 600) continue;

  if (/https?:\/\/|www\./i.test(text)) continue;
  if (/[{}`<>]{3,}/.test(text)) continue;

 // skip if a parent text element would already cover this node
let cur = el.parentElement;
let shouldSkip = false;

while (cur) {
  const parentTag = cur.tagName?.toLowerCase();
  if (!parentTag) break;

  if (TEXT_TAGS.has(parentTag) && !["td","th","tr","table"].includes(parentTag)) {
    const parentText = takeText(cur);

    if (
      parentText &&
      parentText.length >= 20 &&
      parentText.length <= 600 &&
      !cur.querySelector("[lang]") &&
      !getOwnLang(cur)
    ) {
      shouldSkip = true;
      break;
    }
  }

  cur = cur.parentElement;
}

if (shouldSkip) continue;


  // skip duplicate text snippets across the page
  const normalized = text.toLowerCase().replace(/\s+/g, " ").trim();
  if (seenTexts.has(normalized)) continue;
  seenTexts.add(normalized);

  candidates.push({
    selector: buildSelector(el),
    text: text.slice(0, 600),
    declared_lang: "",
    inherited_lang: getInheritedLang(el) || defaultLang || "",
    tag
  });
}

  return {
    default_lang: defaultLang,
    page_text_sample: pageTextSample,
    declared,
    candidates
  };
}
"""
    return page.evaluate(js)

# LLM classification
def _llm_classify_languages(
    llm,
    items: List[Dict[str, Any]],
    task: str,
    default_lang: Optional[str] = None,
) -> List[Dict[str, Any]]:

    if not items:
        return []

    BATCH_SIZE = 40
    all_outputs: List[Dict[str, Any]] = []

    for start in range(0, len(items), BATCH_SIZE):
        batch = items[start:start + BATCH_SIZE]

        packed = [{
            "id": i,
            "text": (((it.get("text") or "").strip() + " " +
                      (it.get("acc_text") or "").strip()).strip())[:600]
        } for i, it in enumerate(batch)]

        default_lang_note = (
            f'Default/inherited language context may be "{default_lang}".'
            if default_lang else ""
        )

        prompt = f"""
You are a highly accurate language identification assistant for web accessibility auditing (WCAG 3.1.2).

Context:
- Task: {task}
- {default_lang_note}

Rules:
1) Output BCP47-like tags (e.g., "en", "de", "fr", "it", "es", "zh-Hant").
2) If unclear or mostly names/brands, output "und" with low confidence.
3) Treat single loanwords as surrounding language unless clearly a phrase.
4) Set mixed=true only when substantial parts are in different languages.
5) Do NOT add explanations.
6) Output ONLY valid JSON.

Input items:
{json.dumps(packed, ensure_ascii=False)}

Return JSON:
{{
  "results": [
    {{
      "id": 0,
      "language": "en",
      "confidence": 0.0,
      "mixed": false,
      "mixed_languages": [],
      "notes": ""
    }}
  ]
}}
""".strip()

        try:
            raw = llm.invoke(prompt).content.strip()

            # Extract JSON safely
            start_idx = raw.find("{")
            end_idx = raw.rfind("}")
            if start_idx == -1 or end_idx == -1:
                raise ValueError("No JSON object found in LLM output")

            json_text = raw[start_idx:end_idx + 1]
            data = json.loads(json_text)

            results = data.get("results", [])
            by_id = {
                r.get("id"): r
                for r in results
                if isinstance(r, dict)
            }

        except Exception:
            by_id = {}

        for i in range(len(batch)):
            r = by_id.get(i, {})
            all_outputs.append({
                "language": _norm_lang(r.get("language")),
                "confidence": _norm_conf(r.get("confidence")),
                "mixed": bool(r.get("mixed", False)),
                "mixed_languages": [
                    _norm_lang(x)
                    for x in (r.get("mixed_languages") or [])
                    if x
                ],
                "notes": (r.get("notes") or "").strip()
            })

    return all_outputs

# Normalization helpers
def _norm_lang(lang: Any) -> str:
    if not isinstance(lang, str):
        return "und"
    s = lang.strip().replace("_", "-")
    return s if s else "und"

# Confidence normalization: ensure it's a float between 0 and 1, default to 0 on failure
def _norm_conf(c: Any) -> float:
    try:
        v = float(c)
        if v < 0:
            return 0.0
        if v > 1:
            return 1.0
        return v
    except Exception:
        return 0.0

# Language tag base extraction (e.g., "en" from "en-US")
def _base_lang(tag: str) -> str:
    if not tag:
        return "und"
    return tag.split("-")[0].lower()

# Single-shot dominant language detection for the page to gate missing-lang checks
def _detect_dominant_page_language_once(
    llm,
    page_text_sample: str,
    default_lang: str,
) -> Dict[str, Any]:
    sample = (page_text_sample or "").strip()
    if len(sample) < 120:
        return {"language": "und", "confidence": 0.0}

    res = _llm_classify_languages(
        llm,
        [{"text": sample[:2000], "acc_text": ""}],
        task="Detect the dominant language of the entire page text.",
        default_lang=default_lang,
    )
    if not res:
        return {"language": "und", "confidence": 0.0}

    return {"language": _norm_lang(res[0].get("language")), "confidence": _norm_conf(res[0].get("confidence"))}

# Validation of declared lang attributes
def _validate_declared_lang(declared: List[Dict[str, Any]], llm) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    if not declared:
        return issues

    invalid_selectors = set()

    # invalid lang tag values (ONLY when lang actually applies to some text/acc-name)
    for it in declared:
        raw = it.get("declared_lang_raw", None)
        tag = (it.get("declared_lang") or "").strip()

        # whitespace-only lang should always fail, even if affects_text is misdetected
        if (raw is not None) and isinstance(raw, str) and (raw != "") and (tag == ""):
            selector = it.get("selector", "")
            invalid_selectors.add(selector)
            issues.append(_issue(
                selector=selector,
                snippet=it.get("text", ""),
                reason=f'Element has a "lang" attribute but the language tag is only whitespace: "{raw}".',
                expected_lang="valid BCP47 tag",
                detected_lang=raw,
                confidence=None,
                recommendation='Use a valid BCP47 language tag in the "lang" attribute (e.g., "en", "fr").',
                technique_refs=["ACT: Element with lang attribute has valid language tag", "H58"],
                failure_code="invalid-lang-tag",
            ))
            continue

        affects = bool(it.get("affects_text", False))
        if not affects:
            continue

        if not tag:
            continue

        if not BCP47_LIKE_RE.match(tag):
            selector = it.get("selector", "")
            invalid_selectors.add(selector)
            issues.append(_issue(
                selector=selector,
                snippet=it.get("text", ""),
                reason=f'Element has a "lang" attribute but the language tag looks invalid: "{tag}".',
                expected_lang="valid BCP47 tag",
                detected_lang=tag,
                confidence=None,
                recommendation='Use a valid BCP47 language tag in the "lang" attribute (e.g., "en", "it", "de", "zh-Hant", "x-private").',
                technique_refs=["ACT: Element with lang attribute has valid language tag", "H58"],
                failure_code="invalid-lang-tag",
            ))
        else:
            _ = it.get("selector", "")

    MIN_LEN = 8
    subset = [
        it for it in declared
        if bool(it.get("affects_text", False))
        and len((it.get("text") or "").strip()) >= MIN_LEN
    ]

    if not subset:
        return issues

    subset_text_only = [{**it, "acc_text": ""} for it in subset]

    classifications = _llm_classify_languages(
        llm,
        subset_text_only,
        task="Validate that elements with a lang attribute match the actual language of their visible text.",
    )

    for it, cl in zip(subset, classifications):
        selector = it.get("selector", "")
        declared_tag = (it.get("declared_lang") or "").strip()
        if not declared_tag:
            continue

        if selector in invalid_selectors:
            continue

        detected = cl["language"]
        conf = cl["confidence"]

        # Use combined length of visible text and accessible name to determine confidence thresholds, and whether to trust acc_text at all (if very short, likely just a name/brand that should not override visible text)
        combined = ((it.get("text") or "").strip() + " " + (it.get("acc_text") or "").strip()).strip()
        text_len = len(combined)
        use_acc = bool((it.get("acc_text") or "").strip())
        if text_len < LANG_SHORT_TEXT_THRESHOLD:
            min_conf = LANG_CONF_SHORT_WITH_ACC if use_acc else LANG_CONF_SHORT_NO_ACC
        elif text_len < LANG_MEDIUM_TEXT_THRESHOLD:
            min_conf = LANG_CONF_MEDIUM_WITH_ACC if use_acc else LANG_CONF_MEDIUM_NO_ACC
        else:
            min_conf = LANG_CONF_LONG

        if detected == "und" or conf < min_conf:
            continue

        if cl["mixed"]:
            mixed_langs = cl["mixed_languages"] or []
            declared_base = _base_lang(declared_tag)
            mixed_bases = {_base_lang(x) for x in mixed_langs if x and x != "und"}

            if declared_base in mixed_bases:
                continue

            visible_text = (it.get("text") or "").strip()
            if len(visible_text.split()) < LANG_MIXED_MIN_WORDS:
                continue

            issues.append(_issue(
                selector=selector,
                snippet=visible_text,
                reason='The element content appears to be mixed-language; a single lang value may be insufficient.',
                expected_lang=declared_tag,
                detected_lang="mixed:" + ",".join(mixed_langs),
                confidence=conf,
                recommendation='Wrap foreign phrases in nested elements with their own lang attribute.',
                technique_refs=["H58"],
                failure_code="mixed-content",
            ))
            continue

        if _base_lang(declared_tag) != _base_lang(detected):
            issues.append(_issue(
                selector=selector,
                snippet=it.get("text", ""),
                reason=f'Text language appears to be "{detected}" but element declares lang="{declared_tag}".',
                expected_lang=declared_tag,
                detected_lang=detected,
                confidence=conf,
                recommendation='Update the "lang" attribute to match the actual language of the content, or isolate the foreign-language phrase with its own lang (e.g., <span lang="..">).',
                technique_refs=["ACT: HTML element language subtag matches language", "H58"],
                failure_code="declared-mismatch",
            ))

    return issues

# Detection of missing lang for parts of the page
def _detect_missing_lang_for_parts(
    default_lang: str,
    candidates: List[Dict[str, Any]],
    llm,
) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    if not candidates:
        return issues

    classifications = _llm_classify_languages(
        llm,
        candidates,
        task="Detect the actual language of each text passage.",
        default_lang=default_lang,
    )


    # Keep conservative tag whitelist
    REPORT_TAGS = {"p", "li", "td", "th", "blockquote", "q", "span"}
    

    for it, cl in zip(candidates, classifications):
        detected = _norm_lang(cl.get("language"))
        conf = float(cl.get("confidence", 0.0) or 0.0)

        if detected == "und" or conf < LANG_CONF_MIN:
            continue

        tag = (it.get("tag") or "").lower().strip()
        if tag not in REPORT_TAGS:
            continue

        text = (it.get("text") or "").strip()
        if not text:
            continue

        # Set minimum text length thresholds based on tag, allowing shorter text in certain tags like table cells and list items
        if tag in {"td", "th"}:
            min_len = LANG_MIN_LEN_TD_TH
        elif tag == "li":
            min_len = LANG_MIN_LEN_LI
        elif tag == "span":
            min_len = LANG_MIN_LEN_SPAN
        else:
            min_len = LANG_MIN_LEN_DEFAULT

        if len(text.strip()) < min_len:
            continue


        # Surrounding language = inherited_lang if present, else fallback
        inherited = (it.get("inherited_lang") or "").strip()
        if not inherited:
            continue

        surrounding = _base_lang(inherited)
        # Navigation link handling
        if tag == "a":
            # Skip if same language as page
            if _base_lang(detected) == surrounding:
                continue

        # Mixed-language handling:
        if bool(cl.get("mixed", False)):
            mixed_langs = [x for x in (cl.get("mixed_languages") or []) if x and x != "und"]
            mixed_bases = {_base_lang(x) for x in mixed_langs if _base_lang(x) != "und"}

            # foreign = anything not equal to surrounding
            foreign = sorted([b for b in mixed_bases if b != surrounding])

            if not foreign:
                continue

            issues.append(_issue(
                selector=it.get("selector", ""),
                snippet=text,
                reason=f'Text appears to contain foreign-language parts ({",".join(foreign)}) within surrounding "{surrounding}" content but has no per-part lang markup.',
                expected_lang=surrounding,
                detected_lang="mixed:" + ",".join(foreign),
                confidence=conf,
                recommendation=f'Wrap the foreign phrase(s) in nested elements, e.g., <span lang="{foreign[0]}">…</span>.',
                technique_refs=["H58"],
                failure_code="missing-lang-mixed",
            ))
            continue

        # Non-mixed: simple mismatch against surrounding
        if _base_lang(detected) == surrounding:
            continue

        issues.append(_issue(
            selector=it.get("selector", ""),
            snippet=text,
            reason=f'Text appears to be "{_base_lang(detected)}" within surrounding "{surrounding}" content but has no explicit lang attribute.',
            expected_lang=surrounding,
            detected_lang=_base_lang(detected),
            confidence=conf,
            recommendation=f'Wrap the foreign-language phrase in <span lang="{_base_lang(detected)}">…</span>.',
            technique_refs=["H58"],
            failure_code="missing-lang",
        ))

    return issues


# Issue construction and grouping
def _issue(
    selector: str,
    snippet: str,
    reason: str,
    expected_lang: str,
    detected_lang: str,
    confidence: Optional[float],
    recommendation: str,
    technique_refs: List[str],
    failure_code: str,
) -> Dict[str, Any]:
    details: Dict[str, Any] = {
        "reason": reason,
        "detection": "llm",
        "decision_basis": "llm_language_detection",
        "expected_lang": expected_lang,
        "detected_lang": detected_lang,
        "recommendation": recommendation,
        "technique_refs": technique_refs,
    }
    if confidence is not None:
        details["confidence"] = confidence

    return {
        "rule_name": RULE_NAME,
        "rule_id": RULE_ID,
        "failure_code": failure_code,
        "target": {
            "element": selector or "(unknown selector)",
            "snippet": (snippet or "")[:240],
        },
        "details": details,
    }

# Failure description mapping for grouping
def _failure_description_312(code: str) -> str:
    mapping = {
        "missing-lang": 'Missing lang for a foreign-language passage (SC 3.1.2).',
        "missing-lang-mixed": 'Mixed-language passage without proper per-part lang markup (SC 3.1.2).',
        "declared-mismatch": 'Declared lang does not match detected language of the text (SC 3.1.2).',
        "mixed-content": 'Declared lang is present but content is mixed; needs per-part markup (SC 3.1.2).',
        "invalid-lang-tag": 'Invalid language tag in lang attribute (SC 3.1.2).',
        "unknown-primary": 'Language tag uses an unknown primary language subtag for this rule (SC 3.1.2).',
    }
    return mapping.get(code, f"{code}: Language of parts issue.")

# Grouping issues by rule for final output
def _group_by_rule_312(per_element_issues: List[Dict[str, Any]], url: str = "") -> List[Dict[str, Any]]:
    if not per_element_issues:
        return []

    out: Dict[str, Any] = {
        "rule_id": RULE_ID,
        "rule_name": RULE_NAME,
        "summary": {"failed_count": 0, "failure_counts": {}},
        "failures": [],
        "targets": [],
    }

    for it in per_element_issues:
        failure_code = (it.get("failure_code") or "").strip() or "unknown"
        out["summary"]["failed_count"] += 1
        out["summary"]["failure_counts"][failure_code] = out["summary"]["failure_counts"].get(failure_code, 0) + 1

        tgt = it.get("target") or {}
        details = it.get("details") or {}

        selector = tgt.get("element")
        out["targets"].append({
            "selector": selector,
            "tag": tgt.get("tag", ""),
            "url": url,
            "failure_code": failure_code,
            "snippet": tgt.get("snippet"),
            "details": {
                "failure_code": failure_code,
                **(details if isinstance(details, dict) else {}),
            },
        })

    out["failures"] = [
        {"failure_code": code, "description": _failure_description_312(code)}
        for code in sorted(out["summary"]["failure_counts"].keys())
    ]

    return [out]

# Deduplication of issues to avoid noise from overlapping detections
def _dedupe_issues(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out = []
    for it in issues:
        key = (
            it.get("rule_id"),
            it.get("target", {}).get("element"),
            it.get("details", {}).get("reason"),
            it.get("details", {}).get("detected_lang"),
            it.get("details", {}).get("expected_lang"),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    
    invalid_selectors = {
        it.get("target", {}).get("element", "")
        for it in out
        if it.get("failure_code") == "invalid-lang-tag"
    }
    if invalid_selectors:
        out = [
            it for it in out
            if not (
                it.get("failure_code") == "missing-lang"
                and any(
                    (it.get("target", {}).get("element") or "").startswith(sel + " ")
                    for sel in invalid_selectors
                    if sel
                )
            )
        ]

    return out
