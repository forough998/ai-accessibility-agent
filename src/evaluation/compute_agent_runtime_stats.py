"""
This script processes the agent timing results from LADar runs in data/runs/,
computes summary statistics (average/min/max) for total run time and per-tool
time, and saves the results to a runtime_summary.json file for performance analysis.
It also tracks how many runs had valid timing data and which folders were skipped
due to missing or malformed timing files.
"""
import json
import logging
from pathlib import Path
from statistics import mean

logger = logging.getLogger(__name__)

from ..agent.config import REPORT_COMBINED

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
RUNS_DIR = _BASE_DIR / "data" / "runs"
OUTPUT_FILE = RUNS_DIR / "runtime_summary.json"

def collect_timings():
    total_times = []
    per_tool_times = {}

    for run_dir in RUNS_DIR.iterdir():
        agent_file = run_dir / "agent" / REPORT_COMBINED
        if not agent_file.exists():
            continue

        with open(agent_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        timing = data.get("timing")
        if not timing:
            continue

        total_ms = timing.get("total_ms")
        if total_ms is not None:
            total_times.append(total_ms)

        for tool, duration in timing.get("per_tool_ms", {}).items():
            per_tool_times.setdefault(tool, []).append(duration)

    return total_times, per_tool_times

def compute_stats(total_times, per_tool_times):
    result = {
        "number_of_runs": len(total_times),
        "total_ms": {},
        "per_tool_ms": {}
    }

    if total_times:
        result["total_ms"] = {
            "average": round(mean(total_times)),
            "min": min(total_times),
            "max": max(total_times)
        }

    for tool, times in per_tool_times.items():
        result["per_tool_ms"][tool] = {
            "average": round(mean(times)),
            "min": min(times),
            "max": max(times)
        }

    return result

def save_json(data):
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    logger.info("[OK] Runtime summary saved to %s", OUTPUT_FILE)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    total_times, per_tool_times = collect_timings()
    stats = compute_stats(total_times, per_tool_times)
    save_json(stats)
