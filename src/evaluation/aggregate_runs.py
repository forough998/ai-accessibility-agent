""" Aggregate evaluation_report.json files from multiple
    runs into a single summary JSON."""

from __future__ import annotations
import json
import logging
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
_DEFAULT_RUNS_DIR = str(_BASE_DIR / "data" / "runs")
_DEFAULT_OUT = str(_BASE_DIR / "data" / "runs_aggregated.json")

def _safe_read_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))

# Writes JSON to a file, ensuring the parent directory exists. Overwrites if file already exists.
def _safe_write_json(p: Path, data: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

# Walks data/runs/*/comparison/evaluation_report.json and aggregates totals per WCAG SC.
def aggregate_runs(runs_dir: Path) -> Dict[str, Any]:
    runs_dir = runs_dir.resolve()
    files = sorted(Path(runs_dir).glob("*/comparison/evaluation_report.json"))

    totals_by_sc: Dict[str, Dict[str, Any]] = {}
    processed = 0
    skipped: List[Dict[str, str]] = []

    for fp in files:
        try:
            data = _safe_read_json(fp)
        except Exception as e:
            skipped.append({"file": str(fp), "reason": f"json_read_error: {e}"})
            continue

        per_group = (data or {}).get("per_group", {})
        if not isinstance(per_group, dict) or not per_group:
            skipped.append({"file": str(fp), "reason": "missing_or_invalid_per_group"})
            continue

        for group_name, group_obj in per_group.items():
            if not isinstance(group_obj, dict):
                continue

            sc = (group_obj.get("wcag_rule_code") or "").strip()
            sc_name = (group_obj.get("wcag_rule_name") or "").strip()
            summary = group_obj.get("summary") or {}

            if not sc:
                continue

            agent_total = int((summary.get("agent_total") or 0))
            axe_total = int((summary.get("axe_total") or 0))
            lh_auto_total = int((summary.get("lighthouse_failed_auto_total") or 0))
            lh_manual = summary.get("lighthouse_manual_audits_in_report") or []
            if not isinstance(lh_manual, list):
                lh_manual = []

            if sc not in totals_by_sc:
                totals_by_sc[sc] = {
                    "wcag_rule_code": sc,
                    "wcag_rule_name": sc_name,
                    "summary": {
                        "agent_total": 0,
                        "axe_total": 0,
                        "lighthouse_failed_auto_total": 0,
                        "lighthouse_manual_audits_in_report": [],
                    },
                    "_debug": {
                        "groups_seen": set(),
                        "files_counted": 0,
                        "manual_ids_set": set(),
                    },
                }

            entry = totals_by_sc[sc]
            entry["wcag_rule_name"] = entry["wcag_rule_name"] or sc_name

            entry["summary"]["agent_total"] += agent_total
            entry["summary"]["axe_total"] += axe_total
            entry["summary"]["lighthouse_failed_auto_total"] += lh_auto_total

            entry["_debug"]["groups_seen"].add(group_name)
            entry["_debug"]["files_counted"] += 1
            for mid in lh_manual:
                if isinstance(mid, str) and mid.strip():
                    entry["_debug"]["manual_ids_set"].add(mid.strip())

        processed += 1

    # finalize manual list + cleanup debug sets into json-friendly types
    for sc, entry in totals_by_sc.items():
        manual_ids = sorted(entry["_debug"]["manual_ids_set"])
        entry["summary"]["lighthouse_manual_audits_in_report"] = manual_ids
        entry["_debug"]["groups_seen"] = sorted(entry["_debug"]["groups_seen"])
        entry["_debug"]["manual_ids_set"] = None

    # Sort totals_by_sc by SC code in natural order (e.g. 1.1.1 before 2.1.1)
    def _sc_key(s: str):
        parts = s.split(".")
        out = []
        for x in parts:
            try:
                out.append(int(x))
            except Exception:
                out.append(9999)
        return out

    ordered = dict(sorted(totals_by_sc.items(), key=lambda kv: _sc_key(kv[0])))

    return {
        "runs_dir": str(runs_dir),
        "processed_evaluation_reports": processed,
        "skipped": skipped,
        "totals_by_sc": ordered,
    }

# Command-line interface to aggregate runs and save output JSON.
def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "runs_dir",
        nargs="?",
        default=_DEFAULT_RUNS_DIR,
        help="Path to runs directory (default: <project_root>/data/runs)",
    )
    parser.add_argument(
        "--out",
        default=_DEFAULT_OUT,
        help="Output json path (default: data/runs_aggregated.json)",
    )
    parser.add_argument(
        "--include-debug",
        action="store_true",
        help="Keep _debug fields in output",
    )
    args = parser.parse_args()

    result = aggregate_runs(Path(args.runs_dir))

    if not args.include_debug:
        for sc, entry in result.get("totals_by_sc", {}).items():
            entry.pop("_debug", None)

    _safe_write_json(Path(args.out), result)
    logger.info("Aggregated %d evaluation_report.json files", result['processed_evaluation_reports'])
    logger.info("Saved: %s", args.out)
    if result["skipped"]:
        logger.warning("Skipped: %d files (see output JSON)", len(result['skipped']))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main()
