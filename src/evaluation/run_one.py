""" This script runs the full evaluation pipeline for a single URL, including:
 - Running the accessibility agent
 - Running axe-core and Lighthouse baselines
 - Comparing results and saving a structured report"""

import logging
import os
import json
import shutil
from datetime import datetime

logger = logging.getLogger(__name__)

from ..agent.accessibility_agent import AccessibilityAgent
from ..agent.combine_agent_reports import combine_agent_reports
from ..agent.axe_runner import run_axe
from ..agent.lighthouse_runner import run_lighthouse
from .comparator import run_comparison
from ..agent.tools import REPORT_DIR
from ..agent.timing import now_s, iso_now
from ..agent.config import AGENT_REPORT_FILES, REPORT_COMBINED

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
RUNS_DIR = os.path.join(BASE_DIR, "data", "runs")

# A helper function to create a safe slug from the URL for use in filenames.
def _safe_slug(url: str) -> str:
    s = url.replace("https://", "").replace("http://", "")
    s = s.replace("/", "_").replace("?", "_").replace("&", "_").replace("=", "_")
    return s[:80]

# Main function to run the full evaluation pipeline for a single URL.
def run_one(url: str):
    os.makedirs(RUNS_DIR, exist_ok=True)

    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    run_id = f"{ts}_{_safe_slug(url)}"
    out_dir = os.path.join(RUNS_DIR, run_id)

    agent_dir = os.path.join(out_dir, "agent")
    axe_dir = os.path.join(out_dir, "axe")
    lh_dir = os.path.join(out_dir, "lighthouse")
    cmp_dir = os.path.join(out_dir, "comparison")

    os.makedirs(agent_dir, exist_ok=True)
    os.makedirs(axe_dir, exist_ok=True)
    os.makedirs(lh_dir, exist_ok=True)
    os.makedirs(cmp_dir, exist_ok=True)

    #Save URL
    with open(os.path.join(out_dir, "url.txt"), "w", encoding="utf-8") as f:
        f.write(url.strip() + "\n")

    #Clean previous reports
    for fname in AGENT_REPORT_FILES + [REPORT_COMBINED]:
        p = os.path.join(REPORT_DIR, fname)
        if os.path.exists(p):
            os.remove(p)

    #Run agent
    agent = AccessibilityAgent(url)
    agent.run()

    #Combine agent outputs
    combine_agent_reports(REPORT_COMBINED)

    #Run baselines
    axe_out = os.path.join(axe_dir, "axe_results.json")
    lh_out = os.path.join(lh_dir, "lighthouse_results.json")

    baseline_timing = {}

    #axe-core
    axe_started_at = iso_now()
    t0 = now_s()
    axe_ok = True
    try:
        axe_json = run_axe(url, output_path=axe_out)
    except Exception:
        axe_ok = False
        axe_json = None
    t1 = now_s()

    baseline_timing["axe"] = {
        "ok": axe_ok,
        "started_at_utc": axe_started_at,
        "finished_at_utc": iso_now(),
        "duration_ms": int((t1 - t0) * 1000),
    }

    #Lighthouse
    lh_started_at = iso_now()
    t0 = now_s()
    lh_ok = True
    try:
        lh_json = run_lighthouse(url, output_path=lh_out)
    except Exception:
        lh_ok = False
        lh_json = None
    t1 = now_s()

    baseline_timing["lighthouse"] = {
        "ok": lh_ok,
        "started_at_utc": lh_started_at,
        "finished_at_utc": iso_now(),
        "duration_ms": int((t1 - t0) * 1000),
    }

    #Save baseline timing file
    with open(os.path.join(out_dir, "baseline_timing.json"), "w", encoding="utf-8") as f:
        json.dump(baseline_timing, f, indent=2)

    #Load agent combined for comparison
    agent_combined_path = os.path.join(REPORT_DIR, REPORT_COMBINED)
    with open(agent_combined_path, "r", encoding="utf-8") as f:
        agent_json = json.load(f)

    comparison = run_comparison(agent_json, axe_json, lh_json)

    with open(os.path.join(cmp_dir, "evaluation_report.json"), "w", encoding="utf-8") as f:
        json.dump(comparison, f, indent=2, ensure_ascii=False)

    #Copy agent outputs
    for fname in AGENT_REPORT_FILES + [REPORT_COMBINED]:
        src = os.path.join(REPORT_DIR, fname)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(agent_dir, fname))

    #Save metadata
    meta = {
        "run_id": run_id,
        "timestamp": ts,
        "url": url,
        "notes": "Raw outputs saved for replicability."
    }

    with open(os.path.join(out_dir, "metadata.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    logger.info("[OK] Run saved to: %s", out_dir)

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if len(sys.argv) < 2:
        print("Usage: python -m src.evaluation.run_one <url>")
        sys.exit(1)
    run_one(sys.argv[1])
