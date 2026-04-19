""" Central configuration for the accessibility agent.
    All tuneable constants live here so they can be adjusted in one place."""

import os

# ---------------------------------------------------------------------------
# LLM / API
# ---------------------------------------------------------------------------

# Primary model used for planning, scoring, and most rule checks.
# gpt-4o gives the best accuracy for accessibility reasoning tasks.
LLM_MODEL = "gpt-4o"

# Lighter model used for focus-visible verification, where a binary
# yes/no judgment is sufficient and cost matters more than depth.
LLM_VERIFIER_MODEL = "gpt-4o-mini"

# Temperature 0 = deterministic output; important for rule-based auditing
# so that the same page always produces the same verdict.
LLM_TEMPERATURE = 0

# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

# Model used by the planner.
PLANNING_MODEL = LLM_MODEL

# Max tokens fed to the planner from the raw HTML.
# Keeps prompt cost low while still giving enough structure to plan well.
PLANNING_TOKEN_BUDGET = 1500

# Weights for combining the planner's static priority score with the LLM's
# live relevance score when selecting the next tool to run.
# alpha + beta must equal 1.0.
# 0.6/0.4 was chosen empirically: the planner's structural signal is more
# reliable than the LLM's soft score on short observations.
SCORE_WEIGHT_PLANNER = 0.6
SCORE_WEIGHT_LLM = 0.4

# ---------------------------------------------------------------------------
# Page loading (Playwright)
# ---------------------------------------------------------------------------

# Hard timeout for a full page load (domcontentloaded).
# 3 minutes accommodates slow or JS-heavy pages.
PAGE_LOAD_TIMEOUT_MS = 180_000

# Short pause after navigation to let JS frameworks settle before auditing.
PAGE_SETTLE_MS = 1_500

# Timeouts for the dynamic-rules engine's initial page load strategy.
# It first waits for network idle (more complete), then falls back to
# domcontentloaded, then a bare load, each with its own budget.
DYNAMIC_NETWORKIDLE_TIMEOUT_MS = 60_000
DYNAMIC_DOMCONTENTLOADED_TIMEOUT_MS = 30_000
DYNAMIC_BARE_TIMEOUT_MS = 30_000

# Extra settle time after the initial dynamic-rules load, to let SPAs render.
DYNAMIC_INITIAL_SETTLE_MS = 3_000

# Settle time after each per-rule page reset inside the dynamic engine.
DYNAMIC_RESET_SETTLE_MS = 1_500

# ---------------------------------------------------------------------------
# DOM size heuristic
# ---------------------------------------------------------------------------

# HTML strings longer than this are flagged as "long DOM" in page features,
# which helps the planner skip expensive checks on giant pages when needed.
LONG_DOM_THRESHOLD = 60_000

# ---------------------------------------------------------------------------
# Focus Visible (WCAG 2.4.7)
# ---------------------------------------------------------------------------

# Maximum number of Tab key presses per page. Prevents infinite loops on
# pages with many focusable elements; 40 is enough to sample a typical form.
FOCUS_MAX_TABS = 40

# Padding added around each element's bounding box when capturing the
# "context screenshot" used to detect focus rings drawn on parent elements.
# 180/120 px captures typical card/list-item focus rings without pulling in
# unrelated parts of the page.
FOCUS_CONTEXT_PAD_X = 180
FOCUS_CONTEXT_PAD_Y = 120

# Maximum size of the context screenshot, to keep memory usage bounded.
FOCUS_CONTEXT_MAX_W = 1_200
FOCUS_CONTEXT_MAX_H = 420

# Milliseconds to wait after Shift+Tab before taking the "unfocused" baseline
# screenshot. 40 ms is enough for CSS transitions to settle without being slow.
FOCUS_REFOCUS_SETTLE_MS = 40

# Milliseconds to wait after the initial focus() call before sampling CSS.
FOCUS_SETTLE_DELAY_MS = 120

# Additional milliseconds to wait after the early sample, to detect focus
# indicators that appear only after a short animation delay.
FOCUS_PERSISTENCE_DELAY_MS = 160

# Milliseconds after Tab press before taking the first "focused" screenshot.
# Slightly shorter than SETTLE_DELAY_MS so we catch early-appearing indicators.
FOCUS_EARLY_SAMPLE_MS = 80

# Mean absolute pixel-difference ratio required to count as a visible change.
# Calibrated on a dataset of known passing/failing pages: 0.0065 gives <2%
# false-positive rate while catching all but sub-pixel focus rings.
FOCUS_PIXEL_DIFF_THRESHOLD = 0.0065

# Whether to invoke the LLM as a second-opinion verifier on ambiguous cases
# (i.e., no CSS indicator but a small pixel diff). Disabling speeds up audits
# at the cost of slightly more false positives.
FOCUS_USE_LLM_VERIFIER = True

# ---------------------------------------------------------------------------
# Language of Parts (WCAG 3.1.2)
# ---------------------------------------------------------------------------

# Minimum LLM confidence to trust a dominant-page-language detection.
# If the detected language differs from html[lang] with >= this confidence,
# we skip missing-lang checks to avoid cascading 3.1.1 issues into 3.1.2.
LANG_SKIP_CONF = 0.90

# Minimum confidence for a per-element language classification to be reported.
LANG_CONF_MIN = 0.75

# Per-length confidence thresholds for element-level language detection.
# Short text is harder to classify, so we require higher confidence.
# Thresholds were tuned on a multilingual test corpus.
LANG_SHORT_TEXT_THRESHOLD = 40       # chars: "short" text boundary
LANG_MEDIUM_TEXT_THRESHOLD = 80      # chars: "medium" text boundary
LANG_CONF_SHORT_WITH_ACC = 0.75      # short text + accessible name available
LANG_CONF_SHORT_NO_ACC = 0.92        # short text, no accessible name (harder)
LANG_CONF_MEDIUM_WITH_ACC = 0.75
LANG_CONF_MEDIUM_NO_ACC = 0.85
LANG_CONF_LONG = 0.70                # long text is easier to classify reliably

# Minimum word count for a mixed-language element to be reported.
# Single-word foreign terms (e.g., brand names) are too ambiguous to flag.
LANG_MIXED_MIN_WORDS = 3

# Minimum character length per HTML tag type for a text passage to be
# checked. Shorter passages are too ambiguous for reliable language detection.
LANG_MIN_LEN_TD_TH = 4
LANG_MIN_LEN_LI = 4
LANG_MIN_LEN_SPAN = 8
LANG_MIN_LEN_DEFAULT = 25

# ---------------------------------------------------------------------------
# Vision / image description (WCAG 1.1.1)
# ---------------------------------------------------------------------------

# HTTP request timeout when downloading images for GPT-4o description.
IMAGE_FETCH_TIMEOUT_S = 20

# Maximum characters of surrounding page text sent as context to the vision
# model. 300 chars is enough to convey the image's role on the page without
# blowing up the prompt.
VISION_CONTEXT_MAX_CHARS = 300

# ---------------------------------------------------------------------------
# Report filenames
# ---------------------------------------------------------------------------
# All output report filenames.

REPORT_NON_TEXT_CONTENT  = "report_non_text_content.json"
REPORT_USE_OF_COLOR      = "report_use_of_color.json"
REPORT_LANGUAGE_OF_PARTS = "report_language_of_parts.json"
REPORT_DYNAMIC           = "report_dynamic.json"
REPORT_COMBINED          = "agent_combined.json"
REPORT_TIMING            = "report_timing.json"

# Ordered list used when clearing, copying, or iterating over all agent reports.
AGENT_REPORT_FILES = [
    REPORT_NON_TEXT_CONTENT,
    REPORT_USE_OF_COLOR,
    REPORT_LANGUAGE_OF_PARTS,
    REPORT_DYNAMIC,
]

# ---------------------------------------------------------------------------
# LLM factory functions
# ---------------------------------------------------------------------------
# Centralised constructors so every module gets an identically-configured
# ChatOpenAI instance without repeating model/temperature/key.

def make_llm(api_key: str | None = None):
    """Return a ChatOpenAI instance configured with the primary model."""
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        model=LLM_MODEL,
        temperature=LLM_TEMPERATURE,
        api_key=api_key or os.getenv("OPENAI_API_KEY"),
    )

def make_verifier_llm(api_key: str | None = None):
    """Return a ChatOpenAI instance configured with the lighter verifier model."""
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        model=LLM_VERIFIER_MODEL,
        temperature=LLM_TEMPERATURE,
        api_key=api_key or os.getenv("OPENAI_API_KEY"),
    )
