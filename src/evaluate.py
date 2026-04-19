"""
Evaluation script comparing agent results against axe-core and Lighthouse baselines.
"""

import json
import logging
import sys
import os

logger = logging.getLogger(__name__)

from .agent.axe_runner import run_axe
from .agent.lighthouse_runner import run_lighthouse
from .evaluation.comparator import run_comparison
from .agent.config import REPORT_COMBINED

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "data", "reports"))

AGENT_REPORT = os.path.join(REPORT_DIR, REPORT_COMBINED)
EVAL_REPORT = os.path.join(REPORT_DIR, "evaluation_report.json")

# Load agent combined report, run baselines, compare results, and save evaluation report
def run_evaluation(url: str):
    with open(AGENT_REPORT, "r") as f:
        agent_json = json.load(f)

    axe_json = run_axe(url)
    lighthouse_json = run_lighthouse(url)

    comparison = run_comparison(agent_json, axe_json, lighthouse_json)

    with open(EVAL_REPORT, "w") as f:
        json.dump(comparison, f, indent=2)

    logger.info("Evaluation report saved to %s", EVAL_REPORT)
    logger.info(comparison)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if len(sys.argv) < 2:
        print("Usage: python evaluate.py <URL>")
        sys.exit(1)

    run_evaluation(sys.argv[1])
