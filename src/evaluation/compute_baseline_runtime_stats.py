""" This script processes the baseline timing results from axe-core and Lighthouse runs,
    computes summary statistics, and saves the results to a JSON file.
    It also tracks how many runs had valid timing data and which folders were skipped due to missing or malformed timing files."""

import json
import logging
from pathlib import Path
from statistics import mean

logger = logging.getLogger(__name__)

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
RUNS_DIR = _BASE_DIR / "data" / "runs"
OUTPUT_FILE = RUNS_DIR / "runtime_baselines_summary.json"

# Safely convert a value to an integer if it's a number, otherwise return None
def _safe_int(x):
    return int(x) if isinstance(x, (int, float)) else None

# Collect timing data from all runs, returning lists of timings for axe-core and Lighthouse, as well as statistics about the runs.
def collect_baseline_timings():
    axe_times = []
    lh_times = []

    stats = {
        "runs_total": 0,
        "runs_with_timing_file": 0,
        "axe": {"ok_runs": 0, "failed_runs": 0},
        "lighthouse": {"ok_runs": 0, "failed_runs": 0},
        "skipped_folders": [],
    }

    run_dirs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()])
    stats["runs_total"] = len(run_dirs)

    for run_dir in run_dirs:
        timing_path = run_dir / "baseline_timing.json"
        if not timing_path.exists():
            stats["skipped_folders"].append(run_dir.name)
            continue

        stats["runs_with_timing_file"] += 1

        try:
            data = json.loads(timing_path.read_text(encoding="utf-8"))
        except Exception:
            # malformed json
            stats["skipped_folders"].append(run_dir.name)
            continue

        axe = data.get("axe", {})
        lh = data.get("lighthouse", {})

        # Axe
        if axe.get("ok") is True and axe.get("duration_ms") is not None:
            ms = _safe_int(axe.get("duration_ms"))
            if ms is not None:
                axe_times.append(ms)
                stats["axe"]["ok_runs"] += 1
            else:
                stats["axe"]["failed_runs"] += 1
        else:
            stats["axe"]["failed_runs"] += 1

        # Lighthouse
        if lh.get("ok") is True and lh.get("duration_ms") is not None:
            ms = _safe_int(lh.get("duration_ms"))
            if ms is not None:
                lh_times.append(ms)
                stats["lighthouse"]["ok_runs"] += 1
            else:
                stats["lighthouse"]["failed_runs"] += 1
        else:
            stats["lighthouse"]["failed_runs"] += 1

    return axe_times, lh_times, stats

# Compute summary statistics (average, min, max) for a list of times. If the list is empty, return None for all stats.
def compute_summary(times):
    if not times:
        return {"average": None, "min": None, "max": None}

    return {
        "average": int(round(mean(times))),
        "min": int(min(times)),
        "max": int(max(times)),
    }

# Main function to orchestrate the collection of timings, computation of statistics, and saving the summary to a JSON file.
def main():
    axe_times, lh_times, stats = collect_baseline_timings()

    summary = {
        "number_of_runs_total": stats["runs_total"],
        "number_of_runs_with_timing_file": stats["runs_with_timing_file"],
        "axe": {
            "count_used": len(axe_times),
            "ok_runs": stats["axe"]["ok_runs"],
            "failed_runs": stats["axe"]["failed_runs"],
            "time_ms": compute_summary(axe_times),
        },
        "lighthouse": {
            "count_used": len(lh_times),
            "ok_runs": stats["lighthouse"]["ok_runs"],
            "failed_runs": stats["lighthouse"]["failed_runs"],
            "time_ms": compute_summary(lh_times),
        },
        "skipped_folders_missing_or_invalid_timing": stats["skipped_folders"],
    }

    OUTPUT_FILE.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    logger.info("[OK] Baseline runtime summary saved to %s", OUTPUT_FILE)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main()
