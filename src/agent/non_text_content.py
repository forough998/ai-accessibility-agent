"""
WCAG 1.1.1 Non-text Content, checks that all non-text elements have an
equivalent text alternative.

Uses static HTML analysis (BeautifulSoup) to detect missing or placeholder
alt attributes, decorative images incorrectly marked, linked images without
usable alt text, CSS background images, and ASCII/Unicode art blocks. For
images with an accessible name, an optional GPT-4o vision layer checks
whether the alt text is functionally equivalent to the image's purpose. Also
checks F67 (long descriptions that are not equivalent) using the vision model.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)
import re
import json
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from .html_utils import fetch_rendered_html, get_context_snippet
from .vision_tools import describe_image_with_gpt
from .config import make_llm

from urllib.parse import urljoin

load_dotenv()

Issue = Dict[str, Any]

RULE_ID = "1.1.1"
RULE_NAME = "WCAG 1.1.1 Non-text Content"

DEBUG = os.getenv("A11Y_DEBUG", "").strip().lower() in {"1", "true", "yes", "y"}
F67_DEBUG = os.getenv("A11Y_F67_DEBUG", "").strip().lower() in {"1", "true", "yes", "y"}

ACT_EVAL_MODE = os.getenv("ACT_EVAL_MODE", "").strip().lower() in {"1", "true", "yes", "y"}

ACT_ALLOWED_111 = {
    "ACT:23a2a8",
    "ACT:qt1vmo",
    "ACT:7d6734",
    "ACT:8fc3b6",
    "ACT:e88epe",
}

# Utilities

INFO_HINTS = {"logo", "icon", "chart", "graph", "diagram", "captcha"}

# Heuristic to guess if an image might be informative (vs purely decorative) based on alt/title/src containing certain keywords.
def _looks_informative(img, src_abs: Optional[str]) -> bool:
    alt = (img.get("alt") or "").lower()
    title = (img.get("title") or "").lower()
    s = f"{src_abs or ''} {alt} {title}".lower()
    return any(k in s for k in INFO_HINTS)

# Try to resolve relative URLs against the page URL. If maybe_relative is None or empty, returns None.
def resolve_url(page_url: str, maybe_relative: Optional[str]) -> Optional[str]:
    if not maybe_relative:
        return None
    return urljoin(page_url, maybe_relative)

# Debugging helpers
def _dbg(msg: str):
    if DEBUG:
        logger.debug(msg)

def _dbg_f67(msg: str):
    if DEBUG or F67_DEBUG:
        logger.debug(msg)

# Normalization helpers
def normalize(src: str) -> str:
    return (src or "").replace("https://", "").replace("http://", "").strip()

# Safe JSON extraction from text, returns None if no valid JSON object found or on error.
def safe_json(text: str) -> Optional[dict]:
    """Extract the first JSON object from a string. Conservative."""
    try:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
    except Exception:
        return None
    return None

# Short snippet for debugging/evidence, safely converting to string and truncating.
def _short_snippet(x: Any, limit: int = 250) -> str:
    try:
        return str(x)[:limit]
    except Exception:
        return "<unavailable>"

# Extract tag name and src attribute if available.
def _tag_and_src(tag_node) -> Tuple[str, Optional[str]]:
    tag = getattr(tag_node, "name", "unknown")
    src = None
    try:
        src = tag_node.get("src")
    except Exception:
        src = None
    return tag, src

# Convert various context types into a readable string for LLM input.
def _ctx_to_text(ctx: Any) -> str:
    if ctx is None:
        return ""
    if isinstance(ctx, str):
        return ctx
    try:
        return json.dumps(ctx, ensure_ascii=False)
    except Exception:
        return str(ctx)

# Heuristic to rewrite Wikimedia image URLs to bypass hotlinking blocks, by using the Special:FilePath URL which often works without CORS issues.
def _rewrite_wikimedia_url(src: str) -> Optional[str]:
    if not isinstance(src, str):
        return None
    if "upload.wikimedia.org" not in src:
        return None

    m = re.search(r"/thumb/[^/]+/[^/]+/([^/]+\.(?:jpg|jpeg|png|gif|svg|webp))/", src, re.I)
    if not m:
        return None

    filename = m.group(1)
    return f"https://commons.wikimedia.org/wiki/Special:FilePath/{filename}"

# Stable issue codes
F_CODE_RE = re.compile(r"^\s*(F\d+)\b", re.I)
AI_CODE_RE = re.compile(r"^\s*AI\s*:\s*(.+)$", re.I)
ACT_CODE_RE = re.compile(r"^\s*ACT\s*:\s*([0-9a-z]{4,})\b", re.I)

# Convert verbose rule labels into stable comparable failure_code.
def _canonical_failure_code(rule_like: str) -> str:
    s = (rule_like or "").strip()

    m = F_CODE_RE.match(s)
    if m:
        return m.group(1).upper()

    m = ACT_CODE_RE.match(s)
    if m:
        return f"ACT:{m.group(1).lower()}"

    m = AI_CODE_RE.match(s)
    if m:
        tail = m.group(1).strip()
        tail = re.sub(r"[^A-Za-z0-9]+", " ", tail).strip()
        tail = "".join(part[:1].upper() + part[1:] for part in tail.split())
        return f"AI:{tail}" if tail else "AI:Issue"

    return s or "ISSUE"

# If an element triggers multiple signals, report only the highest priority one
_FAILURE_PRIORITY = {
    "F30": 100,
    "F65": 90,
    "F13": 85,
    "ACT:8fc3b6": 88,
    "F67": 80,
    "F39": 60,
    "F38": 55,
    "F3": 50,
    "F71": 40,
    "F72": 40,
    "AI:IrrelevantAlt": 20,
    "AI:InaccurateAltText": 20,
    "AI:AltImageMismatch": 20,
    "AI:AltQualityIssue": 10,
}

def _css_selector_bs(node) -> str:
    """
    Best-effort CSS selector from BeautifulSoup node:
    - uses id if available
    - otherwise tag + nth-of-type path (limited depth)
    - NEVER includes '[document]' (bs4 root)
    """
    try:
        if not node or not getattr(node, "name", None):
            return ""
        if node.has_attr("id"):
            return f"#{node['id']}"

        parts: List[str] = []
        cur = node
        depth = 0
        while cur and getattr(cur, "name", None) and depth < 8:
            name = cur.name

            if name in {"[document]"}:
                break

            parent = getattr(cur, "parent", None)
            if parent and getattr(parent, "find_all", None) and getattr(parent, "name", None) not in {None, "[document]"}:
                sibs = [c for c in parent.find_all(name, recursive=False)]
                if len(sibs) > 1 and cur in sibs:
                    idx = sibs.index(cur) + 1
                    name = f"{name}:nth-of-type({idx})"

            parts.append(name)

            if name == "html":
                break

            cur = parent if getattr(parent, "name", None) else None
            depth += 1

        sel = " > ".join(reversed(parts))
        sel = sel.replace("[document] > ", "").replace("[document]", "")
        return sel.strip()
    except Exception:
        return ""

# Stable label for an element, using tag and a truncated combination of id/name/alt/text content, for easier debugging and issue correlation without relying on fragile selectors.
def _stable_label_bs(node) -> str:
    try:
        tag = getattr(node, "name", "unknown")
        ident = ""
        if node and hasattr(node, "get"):
            ident = node.get("id") or node.get("name") or node.get("alt") or ""
        if not ident and hasattr(node, "get_text"):
            ident = node.get_text(" ", strip=True) or ""
        ident = re.sub(r"\s+", " ", ident).strip()[:60] or "element"
        return f"{tag}[{ident}]"
    except Exception:
        return "unknown-element"

# Heuristic to guess if an image is likely decorative based on role/aria-hidden/alt and hints in class/id/src.
def _is_decorative_hint(node) -> bool:
    """Heuristic: guess decorative intent."""
    if not node or not getattr(node, "get", None):
        return False

    cls = " ".join(node.get("class") or []).lower()
    _id = (node.get("id") or "").lower()
    role = (node.get("role") or "").lower()
    aria_hidden = (node.get("aria-hidden") or "").lower()
    src = (node.get("src") or "").lower()

    if role in {"presentation", "none"} or aria_hidden == "true":
        return True

    hint_words = ["decor", "decorative", "spacer", "separator", "divider", "ornament", "bg", "background"]
    if any(w in cls for w in hint_words) or any(w in _id for w in hint_words):
        return True

    if any(w in src for w in ["spacer", "transparent", "pixel", "blank", "placeholder"]):
        return True

    try:
        w = int(node.get("width") or 0)
        h = int(node.get("height") or 0)
        if (w and h) and (w <= 2 or h <= 2):
            return True
    except Exception:
        pass

    return False

# Gather evidence about an image's purpose (decorative vs informative) so the
# alt-quality decision is made from context, not from the picture alone:
# link context, caption, nearby text, and whether the same image is used
# elsewhere with an alt. Used by the AI quality layer to avoid flagging
# decorative/redundant images while still catching genuinely informative ones.
def _image_purpose_evidence(soup, img, all_imgs) -> Dict[str, Any]:
    ev: Dict[str, Any] = {}

    parent_link = img.find_parent(["a", "button"])
    ev["in_link"] = parent_link is not None
    ev["link_text"] = ""
    ev["link_href"] = ""
    if parent_link is not None:
        ev["link_text"] = re.sub(r"\s+", " ", parent_link.get_text(" ", strip=True)).strip()[:120]
        ev["link_href"] = (parent_link.get("href") or "")[:200]

    # caption: <figcaption> in an enclosing <figure>, or aria-describedby text
    caption = ""
    try:
        fig = img.find_parent("figure")
        if fig is not None:
            figcap = fig.find("figcaption")
            if figcap is not None:
                caption = figcap.get_text(" ", strip=True)
    except Exception:
        caption = ""
    if not caption:
        descby = (img.get("aria-describedby") or "").strip()
        if descby:
            parts = []
            for _id in re.split(r"\s+", descby):
                if not _id:
                    continue
                try:
                    el = soup.select_one(f"#{_id}")
                except Exception:
                    el = None
                if el:
                    parts.append(el.get_text(" ", strip=True))
            caption = " ".join(parts)
    ev["caption"] = re.sub(r"\s+", " ", caption).strip()[:200]

    # Nearest section heading: walk up (skipping page-level landmarks) to the
    # closest ancestor that contains a heading, and take its text. This captures
    # the feature/section title an image illustrates even when the title is a
    # sibling of the image rather than a direct ancestor.
    section_heading = ""
    cur = getattr(img, "parent", None)
    depth = 0
    while cur is not None and depth < 6:
        name = (getattr(cur, "name", "") or "").lower()
        if name in {"body", "html", "main", "[document]"}:
            break
        try:
            h = cur.find(["h1", "h2", "h3", "h4", "h5", "h6"])
        except Exception:
            h = None
        if h is not None:
            section_heading = re.sub(r"\s+", " ", h.get_text(" ", strip=True)).strip()
            break
        cur = getattr(cur, "parent", None)
        depth += 1
    ev["section_heading"] = section_heading[:150]

    # Nearby text: closest ancestor (skipping page-level landmarks) that carries
    # text. We allow the enclosing CONTENT BLOCK - e.g. an accordion/feature
    # item that holds a heading + description + the image in separate columns -
    # so the descriptive text is found even when it is a sibling of the image,
    # not an ancestor. We still ignore very large containers (a whole section or
    # page is not "nearby" text), so unrelated text cannot wrongly look like a
    # text alternative and suppress a real violation.
    nearby = ""
    cur = getattr(img, "parent", None)
    depth = 0
    while cur is not None and depth < 6:
        name = (getattr(cur, "name", "") or "").lower()
        if name in {"body", "html", "main", "[document]"}:
            break
        try:
            t = re.sub(r"\s+", " ", cur.get_text(" ", strip=True)).strip()
        except Exception:
            t = ""
        if t:
            if len(t) <= 800:
                nearby = t
            break  # first text-bearing container decides; if too large, treat as no nearby text
        cur = getattr(cur, "parent", None)
        depth += 1
    ev["nearby_text"] = nearby[:500]

    # same image used elsewhere with a non-empty alt -> suggests it is informative
    raw_src = img.get("src")
    same_src_has_alt = False
    if raw_src:
        for other in all_imgs:
            if other is img:
                continue
            try:
                if other.get("src") == raw_src and (other.get("alt") or "").strip():
                    same_src_has_alt = True
                    break
            except Exception:
                continue
    ev["same_src_has_alt"] = same_src_has_alt

    return ev

# Heuristic to guess if an alt text is a non-descriptive placeholder, based on length, generic words, filename patterns, etc.
def _is_placeholder_alt(alt: str) -> bool:
    if not alt:
        return False

    a = alt.strip().lower()

    if len(a.split()) >= 2:
        return False

    generic = {
        "image","photo","picture","graphic","img","pic","thumbnail"
    }

    if a in generic:
        return True

    if re.search(r"\.(png|jpg|jpeg|gif|svg|webp)$", a):
        return True

    if re.fullmatch(r"(image|img|photo)[-_]?\d+", a):
        return True

    if len(a) <= 2:
        return True

    return False

# Heuristic to determine if an element is hidden from assistive technologies, based on style/display/visibility/hidden attribute and optionally treating aria-hidden as hidden.
def _is_hidden(node, *, treat_aria_hidden_as_hidden: bool = True) -> bool:
    if not node or not getattr(node, "get", None):
        return False

    if treat_aria_hidden_as_hidden:
        if (node.get("aria-hidden") or "").strip().lower() == "true":
            return True

    style = (node.get("style") or "").lower()
    if "display:none" in style or "display: none" in style or "visibility:hidden" in style or "visibility: hidden" in style:
        return True

    if node.get("hidden") is not None:
        return True

    return False

# Extract text content from nodes referenced by aria-labelledby, concatenating them with spaces.
def _text_from_idrefs(soup: BeautifulSoup, idrefs: str) -> str:
    parts = []
    for _id in re.split(r"\s+", (idrefs or "").strip()):
        if not _id:
            continue
        el = soup.select_one(f"#{_id}")
        if el:
            t = el.get_text(" ", strip=True)
            if t:
                parts.append(t)
    return " ".join(parts).strip()

# Conservative accessible-name approximation.
def _accessible_name_for_node(soup: BeautifulSoup, node) -> str:
    """
    Conservative accessible-name approximation:
    - aria-label
    - aria-labelledby (text of referenced nodes)
    - title
    - alt (for img / area / input[type=image])
    - (for object) fallback text inside <object>...</object>
    """
    if not node or not getattr(node, "get", None):
        return ""

    aria_label = (node.get("aria-label") or "").strip()
    if aria_label:
        return aria_label

    labelledby = (node.get("aria-labelledby") or "").strip()
    if labelledby:
        txt = _text_from_idrefs(soup, labelledby)
        if txt:
            return txt

    title = (node.get("title") or "").strip()
    if title:
        return title

    name = getattr(node, "name", "").lower()
    if name == "svg" and (node.get("role") or "").strip().lower() == "img":
        t = node.find("title")
        if t:
            return t.get_text(" ", strip=True)

    # alt is the accessible name for these
    if name in {"img", "area"}:
        alt = node.get("alt")
        if alt is not None:
            return str(alt).strip()

    if name == "input" and (node.get("type") or "").lower() == "image":
        alt = node.get("alt")
        if alt is not None:
            return str(alt).strip()

    if name == "object":
        fallback = node.get_text(" ", strip=True)
        if fallback:
            return fallback

    return ""

def _img_accessible_name(soup: BeautifulSoup, img) -> str:
    """
    Minimal accessible-name approximation for <img>:
    1) aria-label
    2) aria-labelledby
    3) alt (even if empty string counts as empty)
    4) title
    """
    # aria-label / aria-labelledby / title are handled here
    name = _accessible_name_for_node(soup, img).strip()
    if name:
        return name

    alt = img.get("alt")
    if alt is not None:
        return str(alt).strip()

    return ""

def _looks_like_media_url(u: str) -> bool:
    u = (u or "").lower()
    return any(u.endswith(ext) for ext in [
        ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
        ".mp3", ".wav", ".ogg",
        ".mp4", ".webm", ".mov"
    ])

def _is_media_object(obj) -> bool:
    t = (obj.get("type") or "").lower().strip()
    if t.startswith("image/") or t.startswith("audio/") or t.startswith("video/"):
        return True
    data = (obj.get("data") or "").strip()
    if data and _looks_like_media_url(data):
        return True
    return False

# Class/id fragments that mark a CSS background as decorative (icons, sprites,
# logos, design elements). These are the dominant use of CSS background images
# and are not informative, so F3 should not flag them.
_F3_DECOR_HINTS = (
    "icon", "sprite", "logo", "badge", "flag", "avatar", "thumb",
    "bg", "background", "decor", "ornament", "divider", "separator",
    "spacer", "pattern", "gradient", "card", "arrow", "chevron", "bullet",
)

# True if inline CSS width/height/background-size indicate an icon-sized box.
def _css_box_is_small(style: str, threshold: int = 64) -> bool:
    if not style:
        return False
    vals: List[float] = []
    for prop in ("width", "height", "background-size"):
        for m in re.finditer(rf"{prop}\s*:\s*([0-9.]+)\s*px", style, re.I):
            try:
                vals.append(float(m.group(1)))
            except Exception:
                pass
    return bool(vals) and max(vals) <= threshold

# Main check
def wcag_1_1_1(url: str) -> List[Issue]:
    
    html = fetch_rendered_html(url)
    soup = BeautifulSoup(html, "html.parser")
    imgs = soup.find_all("img")
    input_imgs = soup.find_all("input", {"type": "image"})
    area_imgs = soup.find_all("area")
    all_imgs = list(imgs) + list(input_imgs) + list(area_imgs)

    # collect issues per element, deduplicating by element key
    by_key: Dict[str, Dict[str, Any]] = {}

    def _element_key(*, node, target_tag: str, target_src: Optional[str], snippet: str) -> str:
        selector = _css_selector_bs(node) if node is not None else ""
        if selector:
            return f"selector::{selector}"
        if target_src:
            return f"{target_tag}::src::{normalize(target_src)}"
        return f"{target_tag}::snippet::{(snippet or '')[:120]}"

    # LLM setup
    api_key = os.getenv("OPENAI_API_KEY") or ""
    llm: Optional[ChatOpenAI] = None
    if api_key.strip():
        try:
            llm = make_llm(api_key)
        except Exception as e:
            _dbg(f"[A11Y_DEBUG] ChatOpenAI init failed: {e}")
            llm = None

    # cost control
    seen_ai_src: set = set()

    def get_vision(src: str, context: Any = "") -> str:
        if not api_key.strip():
            return "[Error: Missing OPENAI_API_KEY]"

        ctx_text = _ctx_to_text(context)

        v = "[Error: Vision unavailable]"
        tried: List[str] = []

        for attempt_src in [src, _rewrite_wikimedia_url(src)]:
            if not attempt_src or attempt_src in tried:
                continue
            tried.append(attempt_src)

            for _ in range(2):
                v = describe_image_with_gpt(attempt_src, api_key, context=ctx_text)
                if "[Error" not in v and len(v.split()) >= 4:
                    return v

        return v

    def add_issue(
        *,
        rule_label: str,
        target_tag: str,
        target_src: Optional[str],
        snippet: str,
        reason: str,
        node=None,
        evidence: Optional[Dict[str, Any]] = None,
        detection: Optional[str] = None,
        decision_basis: Optional[str] = None,
    ):
        failure_code = _canonical_failure_code(rule_label)
        if ACT_EVAL_MODE and failure_code not in ACT_ALLOWED_111:
            return
        selector = _css_selector_bs(node) if node is not None else ""
        stable_name = _stable_label_bs(node) if node is not None else ""

        key = _element_key(node=node, target_tag=target_tag, target_src=target_src, snippet=snippet)

        if key not in by_key:
            by_key[key] = {
                "url": url,
                "tag": target_tag,
                "src": target_src,
                "snippet": (snippet or "")[:200],
                "selector": selector,
                "element": stable_name,
                "codes": [],
                "sub_issues": [],
            }

        rec = by_key[key]

        if failure_code not in rec["codes"]:
            rec["codes"].append(failure_code)

        # Avoid duplicate sub-issues
        for s in rec["sub_issues"]:
            if s.get("failure_code") == failure_code and s.get("label") == rule_label:
                return

        sub = {
            "failure_code": failure_code,
            "reason": reason,
            "label": rule_label,
            "detection": detection or ("llm" if failure_code.startswith("AI:") else "static"),
            "decision_basis": decision_basis
            or ("ai_quality_layer" if failure_code.startswith("AI:") else "heuristic_rule"),
        }
        if evidence:
            sub.update(evidence)

        rec["sub_issues"].append(sub)

    # ACT:23a2a8, image has non-empty accessible name
    act_images = list(all_imgs)
    if ACT_EVAL_MODE:
        # include explicit SVG images
        act_images += [s for s in soup.find_all("svg") if (s.get("role") or "").strip().lower() == "img"]

    for node in act_images:
        if _is_hidden(node):
            continue

        role = (node.get("role") or "").lower().strip()
        if role in {"presentation", "none"}:
            continue
        # <img alt=""> is decorative, skip here, covered by e88epe
        if getattr(node, "name", "").lower() == "img":
            alt = node.get("alt")
            if alt is not None and str(alt).strip() == "":
                continue


        acc_name = _accessible_name_for_node(soup, node)
        if not acc_name.strip():
            name = getattr(node, "name", "").lower()

            # Decorative images with empty alt pass 23a2a8 (handled by e88epe/F38/F39)
            if name == "img":
                alt = node.get("alt")
                if alt is not None and str(alt) == "":
                    continue

                role = (node.get("role") or "").strip().lower()
                aria_hidden = (node.get("aria-hidden") or "").strip().lower()
                if role in {"presentation", "none"} or aria_hidden == "true":
                    continue

            tag, src = _tag_and_src(node)
            if tag == "img" and (src is None or str(src).strip() == ""):
                continue
            add_issue(
                rule_label="ACT:23a2a8 Image Has No Accessible Name",
                target_tag=tag,
                target_src=src,
                snippet=_short_snippet(node, 350),
                reason="Image-like element has an empty accessible name (aria-label/aria-labelledby/title missing, and alt is missing or empty).",
                node=node,
                evidence={
                    "alt": node.get("alt"),
                    "title": node.get("title"),
                    "aria_label": node.get("aria-label"),
                    "aria_labelledby": node.get("aria-labelledby"),
                },
                detection="static",
                decision_basis="act_rule_23a2a8_heuristic",
            )

    # ACT:qt1vmo: image accessible name is descriptive
    for node in all_imgs:
        if _is_hidden(node):
            continue

        role = (node.get("role") or "").lower().strip()
        if role in {"presentation", "none"}:
            continue

        name = _accessible_name_for_node(soup, node).strip()
        if not name:
            continue

        tag, raw_src = _tag_and_src(node)
        src_abs = resolve_url(url, raw_src)

        if _is_placeholder_alt(name):
            add_issue(
                rule_label="ACT:qt1vmo Accessible Name Not Descriptive",
                target_tag=tag,
                target_src=src_abs,
                snippet=_short_snippet(node, 350),
                reason="Accessible name exists but is placeholder/too short OR mismatches the image context (heuristic).",
                node=node,
                evidence={"computed_name": name, "src_raw": raw_src, "src_abs": src_abs},
                detection="static",
                decision_basis="act_rule_qt1vmo_simple_heuristic",
            )

    for obj in soup.find_all("object"):
        if _is_hidden(obj):
            continue
        if not _is_media_object(obj):
            continue

        acc_name = _accessible_name_for_node(soup, obj)
        if not acc_name:
            data = obj.get("data")
            add_issue(
                rule_label="ACT:8fc3b6 Object Without Accessible Name",
                target_tag="object",
                target_src=data,
                snippet=_short_snippet(obj, 350),
                reason="Object embeds non-text content (image/audio/video) but has an empty accessible name (no title/aria-label/aria-labelledby and no useful fallback text).",
                node=obj,
                evidence={
                    "data": data,
                    "type": obj.get("type"),
                    "aria_label": obj.get("aria-label"),
                    "aria_labelledby": obj.get("aria-labelledby"),
                    "title": obj.get("title"),
                    "fallback_text": obj.get_text(" ", strip=True)[:200],
                },
                detection="static",
                decision_basis="act_rule_8fc3b6_heuristic",
            )

    for emb in soup.find_all("embed"):
        if _is_hidden(emb):
            continue

        src = (emb.get("src") or "").strip()
        t = (emb.get("type") or "").lower().strip()

        is_media = (
            (t.startswith("image/") or t.startswith("audio/") or t.startswith("video/"))
            or _looks_like_media_url(src)
        )
        if not is_media:
            continue

        acc_name = _accessible_name_for_node(soup, emb)
        if not acc_name:
            add_issue(
                rule_label="ACT:8fc3b6 Embed Without Accessible Name",
                target_tag="embed",
                target_src=src,
                snippet=_short_snippet(emb, 350),
                reason="Embed renders non-text content (image/audio/video) but has an empty accessible name (no title/aria-label/aria-labelledby).",
                node=emb,
                evidence={
                    "src": src,
                    "type": emb.get("type"),
                    "aria_label": emb.get("aria-label"),
                    "aria_labelledby": emb.get("aria-labelledby"),
                    "title": emb.get("title"),
                },
                detection="static",
                decision_basis="act_rule_8fc3b6_heuristic",
            )

    # ACT:7d6734: explicit SVG image must have a non-empty accessible name
    for svg in soup.find_all("svg"):
        if _is_hidden(svg):
            continue

        role = (svg.get("role") or "").strip().lower()
        aria_label = (svg.get("aria-label") or "").strip()
        aria_labelledby = (svg.get("aria-labelledby") or "").strip()

        if role != "img":
            continue

        # accessible name via aria-label / aria-labelledby / <title>
        name = ""
        if aria_label:
            name = aria_label
        elif aria_labelledby:
            name = _text_from_idrefs(soup, aria_labelledby)
        else:
            t = svg.find("title")
            if t:
                name = t.get_text(" ", strip=True)

        if not name.strip():
            add_issue(
                rule_label="ACT:7d6734 SVG Without Accessible Name",
                target_tag="svg",
                target_src=None,
                snippet=_short_snippet(svg, 350),
                reason="SVG with role='img' has an empty accessible name (no aria-label/aria-labelledby and no <title>).",
                node=svg,
                evidence={
                    "role": svg.get("role"),
                    "aria_label": svg.get("aria-label"),
                    "aria_labelledby": svg.get("aria-labelledby"),
                    "has_title": bool(svg.find("title")),
                },
                detection="static",
                decision_basis="act_rule_7d6734_heuristic",
            )

    # ACT:e88epe: image excluded from the accessibility tree must be truly decorative

    for node in all_imgs:
        if getattr(node, "name", "").lower() != "img":
            continue

        if _is_hidden(node, treat_aria_hidden_as_hidden=False):
            continue

        role = (node.get("role") or "").strip().lower()
        aria_hidden = (node.get("aria-hidden") or "").strip().lower()

        alt = node.get("alt")
        alt_s = "" if alt is None else str(alt).strip()

        raw_src = node.get("src")
        src_abs = resolve_url(url, raw_src)

        excluded = (
            (aria_hidden == "true")
            or (role in {"presentation", "none"})
            or (alt is not None and alt_s == "")
        )
        if not excluded:
            continue

        acc_name = _accessible_name_for_node(soup, node).strip()

        # pass if truly decorative
        looks_info = _looks_informative(node, src_abs)
        ok_decorative = ((role in {"presentation", "none"}) or (aria_hidden == "true") or (alt is not None and alt_s == "")) and (acc_name == "") and (not looks_info)
        if ok_decorative:
            continue

        # not purely decorative, report failure
        tag, _ = _tag_and_src(node)
        add_issue(
            rule_label="ACT:e88epe Image Not In A11y Tree But Not Decorative",
            target_tag=tag,
            target_src=src_abs,
            snippet=_short_snippet(node, 300),
            reason="Image is excluded from the accessibility tree but is not purely decorative (missing null alt, exposes an accessible name, or looks informative).",
            node=node,
            evidence={
                "src_raw": raw_src,
                "src_abs": src_abs,
                "alt": alt,
                "alt_s": alt_s,
                "computed_name": acc_name,
                "looks_informative": looks_info,
                "role": node.get("role"),
                "aria_hidden": node.get("aria-hidden"),
                "title": node.get("title"),
                "aria_label": node.get("aria-label"),
                "aria_labelledby": node.get("aria-labelledby"),
            },
            detection="static",
            decision_basis="act_rule_e88epe_heuristic",
        )

    # F3: CSS background-image used for meaningful information
    for el in soup.find_all(style=True):

        style = el.get("style") or ""
        m = re.search(r"background-image\s*:\s*url\((.*?)\)", style, re.I)
        if not m:
            continue

        role = (el.get("role") or "").strip().lower()
        aria_hidden = (el.get("aria-hidden") or "").strip().lower()

        if role in {"presentation", "none"} or aria_hidden == "true":
            continue

        # interactive container
        if el.find_parent(["a", "button"]):
            continue

        # accessible text exists
        acc_name = _accessible_name_for_node(soup, el)
        if acc_name.strip():
            continue

        text = el.get_text(" ", strip=True)
        if text:
            continue

        # Skip likely-decorative CSS backgrounds: icons, sprites, logos and other
        # design elements are the dominant use of CSS background images and are
        # not informative. Flagging them caused most F3 false positives (e.g. the
        # payment-card icons). Only backgrounds that are plausibly content remain.
        cls_id = (" ".join(el.get("class") or []) + " " + (el.get("id") or "")).lower()
        if any(h in cls_id for h in _F3_DECOR_HINTS):
            continue
        if _css_box_is_small(style):
            continue

        add_issue(
            rule_label="F3: CSS Image Without Alt",
            target_tag=getattr(el, "name", "unknown"),
            target_src=None,
            snippet=_short_snippet(el, 250),
            reason="Image is included via CSS background-image, which has no native text alternative mechanism.",
            node=el,
            evidence={"style": style[:300]},
            detection="static",
            decision_basis="heuristic_rule",
        )

    # F30: linked image without usable alt, or placeholder/filename alt
    for img in all_imgs:
        if getattr(img, "name", "") != "img":
            continue
        if _is_hidden(img):
            continue

        parent_a = img.find_parent("a")

        if not parent_a:
            continue

        link_text = (
            parent_a.get_text(" ", strip=True)
            or parent_a.get("aria-label")
            or parent_a.get("title")
        )

        if link_text:
            continue

        name = _img_accessible_name(soup, img)
        alt = img.get("alt")

        tag, src = _tag_and_src(img)

        if name == "":
            add_issue(
                rule_label="F30: Image Link Without Alt",
                target_tag=tag,
                target_src=src,
                snippet=_short_snippet(img, 300),
                reason="Linked image does not provide a usable text alternative (empty accessible name).",
                node=img,
                evidence={
                    "alt": alt,
                    "computed_name": name,
                    "aria_label": img.get("aria-label"),
                    "aria_labelledby": img.get("aria-labelledby"),
                    "title": img.get("title"),
                    "parent_link_snippet": _short_snippet(parent_a, 250),
                },
            )
        elif _is_placeholder_alt(name):
            add_issue(
                rule_label="F30: Placeholder Alt Text",
                target_tag=tag,
                target_src=src,
                snippet=_short_snippet(img, 300),
                reason="Accessible name is generic/placeholder/filename and is not a functional alternative for a linked image.",
                node=img,
                evidence={
                    "alt": alt,
                    "computed_name": name,
                    "aria_label": img.get("aria-label"),
                    "aria_labelledby": img.get("aria-labelledby"),
                    "title": img.get("title"),
                    "parent_link_snippet": _short_snippet(parent_a, 250),
                },
            )

    # Decorative images: F38 (missing alt) vs F39 (non-empty alt)
    for img in all_imgs:
        if getattr(img, "name", "") != "img":
            continue
        if _is_hidden(img):
            continue

        if not _is_decorative_hint(img):
            continue

        alt = img.get("alt")
        tag, src = _tag_and_src(img)

        role = (img.get("role") or "").strip().lower()
        aria_hidden = (img.get("aria-hidden") or "").strip().lower()
        if role in {"presentation", "none"} or aria_hidden == "true":
            continue
        if alt is None:
            add_issue(
                rule_label="F38: Decorative Image Not Marked To Be Ignored",
                target_tag=tag,
                target_src=src,
                snippet=_short_snippet(img, 300),
                reason="Image appears decorative but is not marked with a null alt (alt=\"\") so assistive technologies may announce it.",
                node=img,
                evidence={"alt": alt, "role": img.get("role") or "", "aria_hidden": img.get("aria-hidden") or ""},
            )
            continue

        if str(alt).strip() != "":
            add_issue(
                rule_label="F39: Decorative Image Should Have Null Alt",
                target_tag=tag,
                target_src=src,
                snippet=_short_snippet(img, 300),
                reason="Decorative images should have a null alt (alt=\"\") so they are ignored by assistive technologies.",
                node=img,
                evidence={"alt": alt},
            )
            continue

    # F65: missing alt attribute on meaningful images
    for node in all_imgs:
        if _is_hidden(node):
            continue

        name = getattr(node, "name", "")

        if name == "img":
            if _is_decorative_hint(node):
                continue
            if node.find_parent("a"):
                continue

        alt = node.get("alt")

        acc_name = _accessible_name_for_node(soup, node)
        if alt is None and not acc_name.strip():
            tag, src = _tag_and_src(node)
            add_issue(
                rule_label="F65: Missing Alt Attribute",
                target_tag=tag,
                target_src=src,
                snippet=_short_snippet(node, 300),
                reason="Non-text content is missing an alt attribute (text alternative).",
                node=node,
                evidence={"src": src, "alt": alt},
            )

    # F67: long description exists but is not equivalent (LLM check)
    def _find_longdesc_text_for_img(img) -> Tuple[Optional[str], Dict[str, Any]]:
        evidence: Dict[str, Any] = {}

        longdesc = img.get("longdesc")
        if longdesc:
            evidence["longdesc_attr"] = longdesc
            if isinstance(longdesc, str) and longdesc.startswith("#"):
                target = soup.select_one(longdesc)
                if target:
                    txt = target.get_text(" ", strip=True)
                    if txt:
                        evidence["longdesc_source"] = "longdesc_fragment"
                        return txt, evidence
            evidence["longdesc_source"] = "longdesc_unresolved"
            return None, evidence

        descby = (img.get("aria-describedby") or "").strip()
        if descby:
            ids = [i for i in re.split(r"\s+", descby) if i]
            parts = []
            for _id in ids:
                el = soup.select_one(f"#{_id}")
                if el:
                    t = el.get_text(" ", strip=True)
                    if t:
                        parts.append(t)
            if parts:
                evidence["aria_describedby_ids"] = ids
                evidence["longdesc_source"] = "aria-describedby"
                return " ".join(parts), evidence

        parent = img.parent
        if parent:
            for a in parent.find_all("a"):
                lt = a.get_text(" ", strip=True).lower()
                if any(p in lt for p in ["long description", "description", "details", "more details", "full description"]):
                    href = a.get("href")
                    evidence["nearby_desc_link_text"] = a.get_text(" ", strip=True)
                    evidence["nearby_desc_link_href"] = href
                    if href and isinstance(href, str) and href.startswith("#"):
                        target = soup.select_one(href)
                        if target:
                            txt = target.get_text(" ", strip=True)
                            if txt:
                                evidence["longdesc_source"] = "nearby_link_fragment"
                                return txt, evidence
                    evidence["longdesc_source"] = "nearby_link_unresolved"
                    return None, evidence

        return None, {}

    if llm:
        for img in imgs:
            raw_src = img.get("src")
            src = resolve_url(url, raw_src)
            if not src or not src.startswith("http"):
                continue

            longdesc_text, ev = _find_longdesc_text_for_img(img)
            if not longdesc_text:
                # F67 debug: show why it skipped
                if F67_DEBUG and (img.get("aria-describedby") or img.get("longdesc")):
                    _dbg_f67(f"[F67][SKIP] No longdesc text resolved. selector={_css_selector_bs(img)} ev={ev}")
                continue

            alt_short = (img.get("alt") or "").strip()

            # Vision (with context)
            ctx_raw = get_context_snippet(img)
            _dbg_f67(f"[F67][CTX_TYPE] {type(ctx_raw)}")
            vision = get_vision(src, context=ctx_raw)
            if "[Error" in vision:
                _dbg_f67(
                    f"[F67][SKIP] Vision error. selector={_css_selector_bs(img)} src={src} err={vision} ev={ev}"
                )
                continue

            prompt = f"""
You are checking WCAG Failure F67 for SC 1.1.1:
"A long description is provided, but it does NOT serve the same purpose or does NOT present the same information."

CONTEXT: "{_ctx_to_text(ctx_raw)}"

IMAGE VISUAL SUMMARY: "{vision}"
SHORT TEXT ALTERNATIVE (alt): "{alt_short}"
LONG DESCRIPTION TEXT: "{longdesc_text}"

Return JSON ONLY:
{{
  "is_failure": true/false,
  "reason": "1-2 sentences",
  "missing_or_wrong": ["missing_key_info" | "irrelevant_info" | "wrong_purpose" | "not_equivalent" | "none"]
}}
""".strip()

            try:
                _dbg_f67(f"[F67][RUN] selector={_css_selector_bs(img)} src={src}")
                _dbg_f67(f"[F67][INFO] alt='{alt_short}' longdesc_len={len(longdesc_text)} ev={ev}")
                _dbg_f67(f"[F67][VISION] {vision[:220]}")

                res = llm.invoke(prompt)
                raw = getattr(res, "content", "") or ""
                data = safe_json(raw)

                if not data:
                    _dbg_f67(f"[F67][PARSE_FAIL] raw_head={raw[:260]!r}")
                    continue

                _dbg_f67(f"[F67][JSON] {json.dumps(data, ensure_ascii=False)[:400]}")

                if data.get("is_failure"):
                    tag, _ = _tag_and_src(img)
                    add_issue(
                        rule_label="F67: Long Description Not Equivalent",
                        target_tag=tag,
                        target_src=src,
                        snippet=_short_snippet(img, 300),
                        reason=data.get("reason", "Long description is not equivalent to the image purpose/info."),
                        node=img,
                        evidence={
                            "alt": alt_short,
                            "vision": vision,
                            "longdesc_text": longdesc_text[:800],
                            "f67_judgment": data,
                            **ev,
                        },
                        detection="llm",
                        decision_basis="semantic_judgment",
                    )
            except Exception as e:
                _dbg_f67(f"[F67][ERROR] selector={_css_selector_bs(img)} err={e} ev={ev}")

    # F71: Unicode art blocks
    for block in re.findall(r"[█▓▒■□▪▫◼◻▲△⬛⬜◆◇]{3,}", soup.get_text()):
        add_issue(
            rule_label="F71: Unicode Art Without Alt",
            target_tag="text",
            target_src=None,
            snippet=block,
            reason="Unicode art used as an image without a text alternative.",
            evidence={"block": block[:200]},
        )

    # F72: ASCII art blocks
    for block in re.findall(r"(?:[ ._/\|\\-]{2,}\n){2,}", html):
        if not block.strip():
            continue
        add_issue(
            rule_label="F72: ASCII Art Without Alt",
            target_tag="text",
            target_src=None,
            snippet=block,
            reason="ASCII art used as an image without a text alternative.",
            evidence={"block": block[:200]},
        )

    # AI quality layer
    if llm:
        for img in imgs:
            alt = (img.get("alt") or "").strip()
            raw_src = img.get("src")
            src = resolve_url(url, raw_src)

            if not src or not src.startswith("http"):
                continue

            # skip placeholder (already F30)
            if _is_placeholder_alt(alt):
                continue

            # Author-declared decorative (role=presentation/none, aria-hidden,
            # decorative class/id/src, tiny size). These are not an alt-quality
            # issue, and the deterministic checks already treat them as
            # decorative, so the AI layer must be consistent and skip them.
            if _is_decorative_hint(img):
                if DEBUG:
                    print(f"[AI-TRACE] skip-decorative src=...{src[-45:]}")
                continue

            # cost control per src
            src_key = normalize(src)
            if src_key in seen_ai_src:
                continue
            seen_ai_src.add(src_key)

            context_text = get_context_snippet(img) or ""
            purpose_ev = _image_purpose_evidence(soup, img, all_imgs)
            vision = get_vision(src, context=context_text)
            if "[Error" in vision:
                if DEBUG:
                    print(f"[AI-TRACE] skip-vision-error src=...{src[-45:]}")
                continue

            prompt = f"""
You are evaluating WCAG 2.2 Success Criterion 1.1.1 (Non-text Content).
A text alternative must serve the EQUIVALENT PURPOSE of the image in its context.

EVIDENCE:
- ALT TEXT: "{alt}"   (an empty alt means the author marked the image as decorative)
- IMAGE FUNCTION SUMMARY (from vision): {vision}
- Inside a link/button: {purpose_ev.get("in_link")}   link text: "{purpose_ev.get("link_text", "")}"
- Link destination (href): "{purpose_ev.get("link_href", "")}"
- Caption / described-by text: "{purpose_ev.get("caption", "")}"
- Section heading the image sits under: "{purpose_ev.get("section_heading", "")}"
- Nearby text on the page: "{purpose_ev.get("nearby_text", "")}"
- Same image used elsewhere with alt text: {purpose_ev.get("same_src_has_alt")}
- Surrounding HTML: {context_text}

HOW TO DECIDE (judge functional equivalence - what the image is FOR - not visual detail):

- If the image is INSIDE A LINK OR BUTTON:
    The image's alt text IS the link's accessible name (label). An image-only
    link is normal - its alt provides the label, so the link does NOT need any
    other text. Judge ONLY whether the alt names the link's PURPOSE/DESTINATION;
    do NOT judge it against what the photo visually shows.
    * If the alt is NON-EMPTY, the link IS labeled -> NOT a failure, as long as
      the alt plausibly names the destination. A product name or a category name
      is fine. Examples that are all ACCEPTABLE: alt "Women" linking to a watches
      category; alt "RayNeo AR Glasses ..." linking to that product page.
      Do NOT flag a non-empty alt for "not conveying the destination", for
      describing the product, or because the link has no other text.
    * Report a FAILURE ONLY if:
        - the alt is EMPTY and there is no link text or aria-label (the link is
          genuinely unlabeled), OR
        - the alt names something clearly UNRELATED to where the link goes.

- Else if ALT TEXT is empty:
    An empty alt marks the image as decorative; decide whether that is correct
    using the IMAGE FUNCTION SUMMARY and the nearby text.
    * Report a FAILURE if the image contains readable content a user would miss
      - text, numbers, a chart / graph / infographic, or a specific data value
      or status - AND that content is NOT provided by the caption, the section
      heading, or the nearby text. (Example: the image's content is "Q3 revenue
      up 42%" and no nearby text states that -> FAILURE.)
    * NOT a failure if the image is purely illustrative or decorative, OR if the
      caption, section heading, or nearby text already conveys what it shows
      (e.g. a product screenshot shown next to text that describes that feature).

- Else (ALT TEXT is non-empty and the image is not inside a link):
    Report a FAILURE only if the alt clearly misrepresents the image's function
    or is completely unrelated to it.
    Do NOT fail an accurate alt for being long, for omitting visual details, or
    for omitting marketing text. Generic but functionally correct alt is fine.

Return JSON ONLY:
{{
  "is_failure": true/false,
  "issue_type": "irrelevant|misleading|none",
  "reason": "1-2 short sentences explaining the decision based on functional equivalence."
}}
""".strip()

            try:
                res = llm.invoke(prompt)
                data = safe_json(getattr(res, "content", "") or "")
                if DEBUG:
                    print(f"[AI-TRACE] decided is_failure="
                          f"{data.get('is_failure') if data else None} "
                          f"alt={alt[:25]!r} in_link={purpose_ev.get('in_link')} "
                          f"src=...{src[-45:]}")
                if data and data.get("is_failure"):
                    rule_map = {
                        "irrelevant": "AI: Irrelevant Alt",
                        "inaccurate": "AI: Inaccurate Alt Text",
                        "mismatch": "AI: Alt-Image Mismatch",
                        "none": "AI: Alt Quality Issue",
                    }
                    rule_label = rule_map.get(data.get("issue_type", ""), "AI: Alt Quality Issue")

                    tag, _ = _tag_and_src(img)
                    add_issue(
                        rule_label=rule_label,
                        target_tag=tag,
                        target_src=src,
                        snippet=src,
                        reason=data.get("reason", "AI identified an alt-quality issue."),
                        node=img,
                        evidence={
                            "issue_type": data.get("issue_type"),
                            "alt": alt,
                            "context": context_text,
                            "vision": vision,
                            "purpose_evidence": purpose_ev,
                            "ai_raw": data,
                        },
                        detection="llm",
                        decision_basis="ai_quality_layer",
                    )
            except Exception as e:
                _dbg(f"[A11Y_DEBUG] AI quality layer error: {e}")

    # Build grouped output, one entry per element, sub_issues holds all failures
    def _choose_primary(codes: List[str]) -> str:
        if not codes:
            return "ISSUE"
        return sorted(codes, key=lambda c: _FAILURE_PRIORITY.get(c, 0), reverse=True)[0]

    failure_counts: Dict[str, int] = {}
    targets: List[Dict[str, Any]] = []

    for rec in by_key.values():
        codes = rec.get("codes", [])
        if not codes:
            continue

        primary = _choose_primary(codes)
        failure_counts[primary] = failure_counts.get(primary, 0) + 1

        primary_detail = next((s for s in rec["sub_issues"] if s.get("failure_code") == primary), None) or {}

        targets.append(
            {
                "focus_id": None,
                "selector": rec.get("selector", "") or "",
                "element": rec.get("element", "") or "",
                "snippet": rec.get("snippet", "") or "",
                "failure_code": primary,
                "details": {
                    "failure_code": primary,
                    "reason": primary_detail.get("reason", ""),
                    "detection": primary_detail.get("detection", "static"),
                    "decision_basis": primary_detail.get("decision_basis", "heuristic_rule"),
                    "sub_issues": rec.get("sub_issues", []),
                },
                "url": rec.get("url"),
                "tag": rec.get("tag"),
                "src": rec.get("src"),
            }
        )

    if not targets:
        return []

    return [
        {
            "rule_id": RULE_ID,
            "rule_name": RULE_NAME,
            "summary": {"failed_count": len(targets), "failure_counts": failure_counts},
            "failures": [
                {"failure_code": c, "description": f"{c}: Failure signal for SC {RULE_ID}."}
                for c in sorted(failure_counts.keys())
            ],
            "targets": targets,
        }
    ]
