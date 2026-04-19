"""
Manages the execution of the accessibility agent in a background thread
and streams results to the UI via the event queue.
"""

import logging
import threading
import traceback

from ..agent.accessibility_agent import AccessibilityAgent
from .agent_state import AGENT_STATE

logger = logging.getLogger(__name__)
from ..agent.tools import REPORT_DIR
from ..agent.config import (
    REPORT_NON_TEXT_CONTENT,
    REPORT_USE_OF_COLOR,
    REPORT_LANGUAGE_OF_PARTS,
    REPORT_DYNAMIC,
    REPORT_COMBINED,
    AGENT_REPORT_FILES,
)
import os

from .stream import push
from .results_loader import load_report

# Clears all agent output files before starting a new run
def clear_reports():
    for fname in AGENT_REPORT_FILES + [REPORT_COMBINED]:
        path = os.path.join(REPORT_DIR, fname)
        if os.path.exists(path):
            os.remove(path)

# Safely loads report items, handling various formats and errors gracefully
def _safe_items(report_filename: str):
    try:
        payload = load_report(report_filename)

        if not payload:
            return []

        if isinstance(payload, dict):
            data = payload.get("data", [])
            return data if isinstance(data, list) else []

        if isinstance(payload, list):
            return payload

        return []
    except Exception:
        return []

# Main function to run the agent asynchronously and stream results
def run_agent_async(url: str):
    clear_reports()

    def _run():
        try:
            AGENT_STATE["status"] = "RUNNING"
            AGENT_STATE["url"] = url
            AGENT_STATE["error"] = None

            push("status", f"RUNNING: {url}")
            push("log", "Agent started.")

            agent = AccessibilityAgent(url)
            agent.run()

            alt = _safe_items(REPORT_NON_TEXT_CONTENT)
            clr = _safe_items(REPORT_USE_OF_COLOR)
            lng = _safe_items(REPORT_LANGUAGE_OF_PARTS)
            dyn = _safe_items(REPORT_DYNAMIC)

            push("result", "WCAG 1.1.1 (Non-text content)", {"count": len(alt), "items": alt})
            push("result", "WCAG 1.4.1 (Use of Color)", {"count": len(clr), "items": clr})
            push("result", "WCAG 3.1.2 (Language of Parts)", {"count": len(lng), "items": lng})
            push("result", "WCAG 2.x (Operable)", {"count": len(dyn), "items": dyn})

            AGENT_STATE["status"] = "DONE"
            push("status", "DONE")

        except Exception as e:
            AGENT_STATE["status"] = "FAILED"
            AGENT_STATE["error"] = str(e)

            push("status", "FAILED")
            push("error", str(e))

            logger.error("[UI] Agent execution failed\n%s", traceback.format_exc())

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
