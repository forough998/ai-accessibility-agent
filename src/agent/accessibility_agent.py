"""
Core orchestrator of the accessibility audit pipeline.

Fetches a page's rendered HTML, uses an LLM (PLANNING_MODEL) to propose an
initial ordered plan of WCAG checks, then enters a loop: each
iteration scores remaining tools by blending the planner's static priority
with a live LLM relevance score, executes the highest-ranked tool, and saves
its JSON report. The loop ends when all eligible tools have run or the step
cap is reached, after which a global analyzer summarises all findings.
"""
from __future__ import annotations

import logging
import os
import json
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

from langchain_openai import ChatOpenAI

from .non_text_content import wcag_1_1_1
from .dynamic_rules_tool import wcag_dynamic
from .tools import analyze_results, save_json_report
from .html_utils import fetch_rendered_html
from .use_of_color import wcag_1_4_1
from .language_of_parts import wcag_3_1_2

from .tools import resolve_path
from .timing import now_s, iso_now
from .config import (
    PLANNING_MODEL,
    PLANNING_TOKEN_BUDGET,
    SCORE_WEIGHT_PLANNER,
    SCORE_WEIGHT_LLM,
    PAGE_LOAD_TIMEOUT_MS,
    PAGE_SETTLE_MS,
    LONG_DOM_THRESHOLD,
    REPORT_NON_TEXT_CONTENT,
    REPORT_USE_OF_COLOR,
    REPORT_LANGUAGE_OF_PARTS,
    REPORT_DYNAMIC,
    REPORT_TIMING,
    make_llm,
)

ALLOWED_TOOLS = [
    "wcag_1_1_1",
    "wcag_1_4_1",
    "wcag_3_1_2",
    "wcag_dynamic",
    "finish",
]


import tiktoken
from bs4 import BeautifulSoup, Comment

def _simplify_html(html: str) -> str:
    """Remove non-semantic content before sending to LLM planner."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        for comment in soup.find_all(
            string=lambda text: isinstance(text, Comment)
        ):
            comment.extract()
        return str(soup)
    except Exception:
        return html
    
# Shortens text to fit within a maximum token limit for the model.
def truncate_to_token_budget(text: str, max_tokens: int, model: str = "gpt-4o") -> str:
    enc = tiktoken.encoding_for_model(model)
    tokens = enc.encode(text)

    if len(tokens) <= max_tokens:
        return text

    truncated_tokens = tokens[:max_tokens]
    return enc.decode(truncated_tokens)

# Extracts basic features from HTML to help decide which checks to run.
def extract_page_features(html: str) -> dict:
    h = (html or "").lower()

    has_forms = ("<form" in h) or ("<input" in h) or ("<textarea" in h) or ("<select" in h)

    has_focusable = (
        ("<a " in h)
        or ("<button" in h)
        or ("tabindex=" in h)
        or ("role=\"button\"" in h)
        or ("role='button'" in h)
    )

    has_iframe = "<iframe" in h
    has_scroll = (
        ("overflow" in h)
        or ("overflow-x" in h)
        or ("overflow-y" in h)
        or ("scroll" in h)
    )

    has_tabindex = "tabindex" in h
    has_role_button = ('role="button"' in h) or ("role='button'" in h)
    has_onclick = "onclick" in h
    has_onfocus = "onfocus" in h

    has_images = "<img" in h
    has_svg = "<svg" in h
    has_video = "<video" in h
    has_canvas = "<canvas" in h
    has_aria_img = ('role="img"' in h) or ("role='img'" in h)
    has_object = "<object" in h

    # Matches basic latin and extended latin characters
    has_text = bool(re.search(r"[a-zA-ZÀ-ÖØ-öø-ÿ]{3,}", h))
    has_any_lang_attr = " lang=" in h

    long_dom = len(h) > LONG_DOM_THRESHOLD

    return {
        "has_forms": has_forms,
        "has_focusable": has_focusable,
        "has_iframe": has_iframe,
        "has_scroll": has_scroll,
        "has_tabindex": has_tabindex,
        "has_role_button": has_role_button,
        "has_onclick": has_onclick,
        "has_onfocus": has_onfocus,
        "has_images": has_images,
        "has_svg": has_svg,
        "has_video": has_video,
        "has_canvas": has_canvas,
        "has_aria_img": has_aria_img,
        "has_text": has_text,
        "has_any_lang_attr": has_any_lang_attr,
        "long_dom": long_dom,
        "_raw_html": h,
        "has_object": has_object,
    }

# Checks if a string matches the WCAG rule code format (e.g., 1.2.3)
def is_wcag_rule_code(s: str) -> bool:
    return bool(re.match(r"^\d+\.\d+\.\d+$", s))

# Checks if a specific tool has already been executed
def _tool_executed(tool_name: str, executed_tools: list) -> bool:
    return any((t.get("tool") == tool_name) for t in (executed_tools or []))


# Tool eligibility spec

ToolName = str

TOOL_SPEC: Dict[ToolName, Dict[str, Any]] = {
    "wcag_1_1_1": {
        "wcag": "1.1.1",
        "description": "Non-text Content",
        "hard_eligible": lambda f: bool(
            f.get("has_images")
            or f.get("has_svg")
            or f.get("has_video")
            or f.get("has_canvas")
            or f.get("has_aria_img")
            or f.get("has_object")
        )
    },
    "wcag_1_4_1": {
        "wcag": "1.4.1",
        "description": "Use of Color",
        "hard_eligible": lambda f: bool(
            f.get("has_text")
            or f.get("has_forms")
            or f.get("has_focusable")
        ),
    },
    "wcag_3_1_2": {
        "wcag": "3.1.2",
        "description": "Language of Parts",
        "hard_eligible": lambda f: bool(f.get("has_text")),
    },
    "wcag_dynamic": {
        "wcag": "dynamic",
        "description": "Dynamic interaction checks",
        "hard_eligible": lambda f: bool(
            f.get("has_focusable")
            or f.get("has_forms")
            or f.get("has_iframe")
            or f.get("has_scroll")
            or f.get("has_tabindex")
            or f.get("has_role_button")
            or f.get("has_onclick")
            or f.get("has_onfocus")
        ),
    },
}

# Uses the LLM to score how relevant each remaining tool is
def _soft_relevance_scores(llm: ChatOpenAI, observation: str, features: dict, remaining_tools: List[str]) -> Dict[str, float]:
    prompt = f"""
You are the audit controller for an accessibility agent.

Task: score which remaining tools are MOST relevant to run next for THIS page.
- Use page features and the last observation.
- Return only JSON.
- Scores must be floats in [0,1].
- Higher score => run sooner.
- Do not output any tool not listed.

Remaining tools:
{json.dumps(remaining_tools, indent=2)}

Page features:
{json.dumps(features or {}, indent=2)}

Last observation:
{observation}

Return ONLY JSON:
{{
  "thought": "one short sentence",
  "scores": {{
    {", ".join([f'"{t}": 0.0' for t in remaining_tools])}
  }}
}}
"""
    try:
        res = llm.invoke(prompt).content.strip()
        json_text = res[res.find("{"): res.rfind("}") + 1]
        data = json.loads(json_text)
        scores = data.get("scores", {}) or {}

        out: Dict[str, float] = {}
        for t in remaining_tools:
            try:
                v = float(scores.get(t, 0.0))
            except Exception:
                v = 0.0
            if v < 0.0:
                v = 0.0
            if v > 1.0:
                v = 1.0
            out[t] = v
        return out
    except Exception:
        return {t: 0.0 for t in remaining_tools}


# Main agent class that manages the accessibility audit process
class AccessibilityAgent:
    # Initializes the agent with the URL, tools, and model
    def __init__(self, url: str):
        self.features: Dict[str, Any] = {}
        self.planned_steps: List[Dict[str, Any]] = []
        self.url = url
        self.max_steps = len(ALLOWED_TOOLS) - 1  # exclude finish
        self.run_timing = None
        self.step_timings: List[Dict[str, Any]] = []

        self.tools = {
            "wcag_1_1_1": wcag_1_1_1,
            "wcag_1_4_1": wcag_1_4_1,
            "wcag_3_1_2": wcag_3_1_2,
            "wcag_dynamic": wcag_dynamic,
        }

        self.llm = make_llm()

    # Combines all generated reports into a final summary
    def _run_global_analyzer(self, _ignored):
        summary = []
        report_files = [
            REPORT_NON_TEXT_CONTENT,
            REPORT_USE_OF_COLOR,
            REPORT_LANGUAGE_OF_PARTS,
            REPORT_DYNAMIC,
        ]

        for report in report_files:
            path = resolve_path(report)
            if not os.path.exists(path):
                continue

            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue

            if isinstance(data, list) and len(data) == 0:
                continue

            if isinstance(data, list) and len(data) > 0:
                if any(item.get("execution_status") == "failed" for item in data):
                    summary.append(f"=== {report} ===")
                    summary.append("Execution failed for this rule.")
                    continue

            summary.append(f"=== {report} ===")
            summary.append(analyze_results(report))

        return "\n".join(summary).strip()

    # Creates an initial ordered plan of which WCAG tools to run
    def plan(self, html_content: str) -> dict:
        simplified = _simplify_html(html_content)
        html_prefix = truncate_to_token_budget(
            simplified,
            max_tokens=PLANNING_TOKEN_BUDGET,
            model=PLANNING_MODEL
        )

        prompt = f"""
    You are an autonomous accessibility auditing agent.

    AVAILABLE TOOLS:
    - wcag_1_1_1
    - wcag_1_4_1
    - wcag_3_1_2
    - wcag_dynamic
    - finish

    RULES:
    1) ONLY choose tools from the allowed list.
    2) NEVER invent tool names.
    3) Based on the HTML, propose an initial plan: an ordered list of tools to try first.
    4) For each chosen tool, include a "priority" in [0,1] (higher = more urgent).

    HTML (truncated):
    {html_prefix}

    Return ONLY JSON:
    {{
    "thought": "one short sentence",
    "plan": [
        {{"tool": "wcag_1_4_1", "priority": 0.7}},
        {{"tool": "wcag_dynamic", "priority": 0.6}}
    ]
    }}
    """
        res = self.llm.invoke(prompt).content.strip()

        try:
            json_text = res[res.find("{"): res.rfind("}") + 1]
            data = json.loads(json_text)

            valid_plan: List[Dict[str, Any]] = []
            for item in data.get("plan", []) or []:
                t = (item.get("tool") or "").strip()
                if t in ALLOWED_TOOLS and t != "finish":
                    pr = item.get("priority", None)
                    try:
                        pr_f = float(pr) if pr is not None else None
                    except Exception:
                        pr_f = None
                    if pr_f is not None:
                        if pr_f < 0.0:
                            pr_f = 0.0
                        if pr_f > 1.0:
                            pr_f = 1.0
                        valid_plan.append({"tool": t, "priority": pr_f})
                    else:
                        valid_plan.append({"tool": t})
            data["plan"] = valid_plan
            return data

        except Exception:
            logger.warning("[Agent] LLM plan parsing failed, using default fallback plan.")
            return {
                "thought": "Fallback plan due to parsing error.",
                "plan": [
                    {"tool": "wcag_1_4_1", "priority": 0.6},
                    {"tool": "wcag_dynamic", "priority": 0.5},
                    {"tool": "wcag_1_1_1", "priority": 0.4},
                    {"tool": "wcag_3_1_2", "priority": 0.3},
                ],
            }

    # Selects the next best tool to run based on rules, plan, and LLM scores
    def validate(self, observation: str, executed_tools: list) -> dict:
        """
        Decide which tool to run next.

        Hard eligibility is determined by rule-based checks only.
        The planner's priorities and the LLM's soft relevance scores
        are then combined to rank the eligible tools.
        Finish is only returned when no eligible tools remain.
        """

        features = getattr(self, "features", {}) or {}

        # Tools not yet executed
        remaining_all = [
            t for t in ALLOWED_TOOLS
            if t != "finish" and not _tool_executed(t, executed_tools)
        ]

        # Filter to tools that can meaningfully apply to this page
        hard_eligible = []
        for t in remaining_all:
            spec = TOOL_SPEC.get(t)
            if not spec:
                continue
            try:
                if bool(spec["hard_eligible"](features)):
                    hard_eligible.append(t)
            except Exception:
                hard_eligible.append(t)  # keep on error to avoid false negatives

        if not hard_eligible:
            return {
                "thought": "No remaining hard-eligible tools; finishing.",
                "next_action": "finish",
            }

        planner_priority = {
            s["tool"]: float(s.get("priority", 0.0))
            for s in (self.planned_steps or [])
        }

        llm_scores = _soft_relevance_scores(
            self.llm,
            observation,
            features,
            hard_eligible
        )

        alpha = SCORE_WEIGHT_PLANNER
        beta = SCORE_WEIGHT_LLM

        ranked = []

        for t in hard_eligible:
            plan_score = float(planner_priority.get(t, 0.0))
            llm_score = float(llm_scores.get(t, 0.0))

            final_score = alpha * plan_score + beta * llm_score
            ranked.append((t, final_score, plan_score, llm_score))

        ranked.sort(key=lambda x: x[1], reverse=True)

        chosen, final_score, plan_score, llm_score = ranked[0]

        return {
            "thought": (
                f"Chose {chosen} | "
                f"final={round(final_score,3)} "
                f"(planner={round(plan_score,3)}, "
                f"llm={round(llm_score,3)})"
            ),
            "next_action": chosen,
        }

    # Executes a selected WCAG tool and saves its results
    def run_tool(self, tool_name: str):
        if tool_name not in self.tools:
            return f"Unknown tool: {tool_name}"

        t0 = now_s()
        ok = True
        err = None

        logger.info("[Agent] Running tool: %s", tool_name)
        tool = self.tools[tool_name]

        try:
            if tool_name == "wcag_1_1_1":
                result = tool(self.url)
                save_json_report(result, REPORT_NON_TEXT_CONTENT)
                return f"{len(result)} Non-text content issues found."

            if tool_name == "wcag_1_4_1":
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)

                    context = browser.new_context(
                        locale="en-US"
                    )

                    page = context.new_page()
                    page.goto(self.url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
                    page.wait_for_timeout(PAGE_SETTLE_MS)
                    result = tool(page, llm=self.llm)
                    browser.close()
                save_json_report(result, REPORT_USE_OF_COLOR)
                return f"{len(result)} Use of Color issues found."

            if tool_name == "wcag_3_1_2":
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)

                    context = browser.new_context(
                        locale="en-US"
                    )

                    page = context.new_page()
                    page.goto(self.url, wait_until="domcontentloaded", timeout=PAGE_LOAD_TIMEOUT_MS)
                    page.wait_for_timeout(PAGE_SETTLE_MS)
                    result = tool(page, llm=self.llm)
                    browser.close()
                save_json_report(result, REPORT_LANGUAGE_OF_PARTS)
                return f"{len(result)} Language of Parts issues found."

            if tool_name == "wcag_dynamic":
                results = tool(self.url, llm=self.llm)
                if not results:
                    return "Passed all dynamic WCAG rules, no issues found."
                summary_lines = ["Dynamic WCAG Failures Detected:"]
                for issue in results:
                    rule_name = issue.get("rule_name", "Unknown Rule")
                    rule_id = issue.get("rule_id", "")
                    summary_lines.append(f"   - {rule_name} (SC {rule_id})")
                return "\n".join(summary_lines)

            return f"Executed tool: {tool_name}"

        except Exception as e:
            ok = False
            err = str(e)
            logger.error("[Agent] Tool %s failed: %s", tool_name, e)

            rule_map = {
                "wcag_1_1_1": "1.1.1",
                "wcag_1_4_1": "1.4.1",
                "wcag_3_1_2": "3.1.2",
                "wcag_dynamic": "dynamic"
            }

            failed_report = [{
                "rule_id": rule_map.get(tool_name, "unknown"),
                "rule_name": tool_name,
                "execution_status": "failed",
                "error": err
            }]

            # Save a report so the aggregator picks it up
            report_file_map = {
                "wcag_1_1_1": REPORT_NON_TEXT_CONTENT,
                "wcag_1_4_1": REPORT_USE_OF_COLOR,
                "wcag_3_1_2": REPORT_LANGUAGE_OF_PARTS,
                "wcag_dynamic": REPORT_DYNAMIC,
            }

            report_path = report_file_map.get(tool_name)
            if report_path:
                save_json_report(failed_report, report_path)

            return f"Tool {tool_name} failed."


        finally:
            t1 = now_s()
            self.step_timings.append(
                {
                    "tool": tool_name,
                    "start_s": t0,
                    "end_s": t1,
                    "duration_ms": int((t1 - t0) * 1000),
                    "ok": ok,
                    "error": err,
                }
            )

    # Main execution loop that runs the full accessibility audit workflow
    def run(self):
        logger.info("[Agent] Starting audit for %s", self.url)
        run_start_s = now_s()
        run_started_at = iso_now()
        self.step_timings = []

        html = fetch_rendered_html(self.url)

        plan = self.plan(html)
        logger.info("[Agent] Initial Thought: %s", plan.get('thought', ''))

        self.features = extract_page_features(html)
        self.planned_steps = plan.get("plan", []) or []

        executed_tools: List[Dict[str, Any]] = []
        observation = "start"
        finished_normally = False

        for step in range(1, self.max_steps + 1):
            logger.info("[Agent] --- Step %d ---", step)

            validation = self.validate(observation, executed_tools)
            next_action = validation.get("next_action", "finish")

            logger.info("[Agent] Selected action: %s", next_action)

            if next_action == "finish":
                finished_normally = True
                logger.info("[Agent] Finished.")
                break

            observation = self.run_tool(next_action)
            logger.info("[Agent] Tool Result: %s", observation)

            executed_tools.append({"tool": next_action, "observation": observation})

            # remove executed tool from planned steps
            self.planned_steps = [s for s in self.planned_steps if (s.get("tool") != next_action)]

        if not finished_normally:
            remaining = [
                t for t in ALLOWED_TOOLS
                if t != "finish"
                and (t in TOOL_SPEC)
                and (not _tool_executed(t, executed_tools))
                and bool(TOOL_SPEC[t]["hard_eligible"](self.features))
            ]
            if remaining:
                logger.warning("[Agent] Step cap reached with remaining hard-eligible tools: %s", remaining)

        logger.info("[Agent] Running final global analysis...")
        final_summary = self._run_global_analyzer(None)
        logger.info(final_summary)

        run_end_s = now_s()
        self.run_timing = {
            "url": self.url,
            "started_at_utc": run_started_at,
            "finished_at_utc": iso_now(),
            "total_ms": int((run_end_s - run_start_s) * 1000),
            "steps": self.step_timings,
            "incomplete": (not finished_normally),
        }

        had_failure = any(
            step.get("ok") is False
            for step in self.step_timings
        )

        self.run_timing["execution_failure"] = had_failure

        if had_failure:
            self.run_timing["incomplete"] = True

        save_json_report(self.run_timing, REPORT_TIMING)

        logger.info("[Agent] Total time: %d ms", self.run_timing['total_ms'])
        logger.info("[Agent] Done.")