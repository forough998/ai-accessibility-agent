"""
Report combiner, merges all per-rule JSON reports into a single structured
accessibility report (agent_combined.json).

Reads each rule's output file, normalises issue format across rules,
deduplicates findings by CSS selector, and writes a unified report that
the evaluation pipeline and the UI both consume.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional, Union, Tuple

logger = logging.getLogger(__name__)

from .config import (
    REPORT_NON_TEXT_CONTENT,
    REPORT_USE_OF_COLOR,
    REPORT_LANGUAGE_OF_PARTS,
    REPORT_DYNAMIC,
    REPORT_TIMING,
    REPORT_COMBINED
)

# Compute absolute paths relative to the project root
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REPORT_DIR = os.path.join(BASE_DIR, "data", "reports")
os.makedirs(REPORT_DIR, exist_ok=True)

REPORT_PATHS = {
    "non_text_content": os.path.join(REPORT_DIR, REPORT_NON_TEXT_CONTENT),
    "use_of_color":     os.path.join(REPORT_DIR, REPORT_USE_OF_COLOR),
    "language_of_parts": os.path.join(REPORT_DIR, REPORT_LANGUAGE_OF_PARTS),
    "dynamic":          os.path.join(REPORT_DIR, REPORT_DYNAMIC),
}

TIMING_PATH = os.path.join(REPORT_DIR, REPORT_TIMING)


# Safely load JSON from a file, returning None if the file doesn't exist, is empty, or contains invalid JSON
def _safe_load_json(path: str) -> Union[List[Any], Dict[str, Any], None]:
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

# Normalize the loaded JSON data to a list of issues
def _normalize_to_list(data: Union[List[Any], Dict[str, Any], Any]) -> List[Any]:
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    return [data]

# Extract a timing summary from the timing report, including total time and per-tool breakdown
def _extract_timing_summary(timing_json: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(timing_json, dict):
        return None

    total_ms = timing_json.get("total_ms", None)
    steps_in = timing_json.get("steps", [])

    if not isinstance(steps_in, list):
        steps_in = []

    steps: List[Dict[str, Any]] = []
    per_tool_ms: Dict[str, int] = {}

    for s in steps_in:
        if not isinstance(s, dict):
            continue

        tool = (s.get("tool") or s.get("action") or "").strip()
        if not tool:
            continue

        dur = s.get("duration_ms", None)
        if dur is None:
            # fall back to start/end seconds if duration is missing
            start_s = s.get("start_s")
            end_s = s.get("end_s")
            try:
                if isinstance(start_s, (int, float)) and isinstance(end_s, (int, float)):
                    dur = int(round((end_s - start_s) * 1000))
            except Exception:
                dur = None

        if not isinstance(dur, int):
            try:
                dur = int(dur)
            except Exception:
                dur = 0

        ok = bool(s.get("ok", True))
        err = s.get("error", None)
        if err is not None:
            err = str(err)

        steps.append(
            {
                "tool": tool,
                "duration_ms": dur,
                "ok": ok,
                "error": err,
            }
        )

        per_tool_ms[tool] = per_tool_ms.get(tool, 0) + dur

    if not isinstance(total_ms, int):
        total_ms = sum(x.get("duration_ms", 0) for x in steps)

    return {
        "total_ms": total_ms,
        "per_tool_ms": per_tool_ms,
        "steps": steps,
    }

# Extract the rule ID from an issue
def _extract_rule_id(issue: Dict[str, Any]) -> str:
    rid = issue.get("rule_id") or ""
    return str(rid).strip()

# Extract the rule name from an issue
def _extract_rule_name(issue: Dict[str, Any], rid: str) -> str:
    rn = issue.get("rule_name") or ""
    rn = str(rn).strip()
    return rn if rn else (f"WCAG {rid}" if rid else "WCAG")


# Determine if an issue is already in the new grouped format
def _is_grouped_issue(issue: Dict[str, Any]) -> bool:
    return isinstance(issue, dict) and isinstance(issue.get("targets"), list) and isinstance(issue.get("summary"), dict)

# Convert an old-style issue to a target format for the new report structure
def _as_target_from_old_issue(issue: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(issue, dict):
        return None

    target = issue.get("target") or {}
    details = issue.get("details") or {}

    if not isinstance(target, dict):
        target = {}

    failure_code = None
    if isinstance(details, dict):
        fc = details.get("failure_code")
        if isinstance(fc, str) and fc.startswith("F"):
            failure_code = fc

    out = {
        **target,
        "failure_code": failure_code,
        "details": details if isinstance(details, dict) else {},
    }
    return out

# Merge the source information from an individual report into the aggregated rule object
def _merge_sources(existing: Dict[str, Any], source_key: str, source_path: str) -> None:
    sources = existing.setdefault("sources", [])
    sources.append({"report": source_key, "file": source_path})

# Remove duplicate sources based on report and file combination
def _dedupe_sources(rule_obj: Dict[str, Any]) -> None:
    seen: set[Tuple[str, str]] = set()
    out = []
    for s in rule_obj.get("sources", []) or []:
        key = (str(s.get("report", "")), str(s.get("file", "")))
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    rule_obj["sources"] = out

# Remove duplicate targets based on selector and failure code combination
def _dedupe_targets(rule_obj: Dict[str, Any]) -> None:
    targets = rule_obj.get("targets") or []
    if not isinstance(targets, list):
        return

    seen: set[Tuple[str, str]] = set()
    out = []

    for t in targets:
        if not isinstance(t, dict):
            continue

        selector = str(t.get("selector") or "").strip()
        failure_code = str(t.get("failure_code") or "").strip()

        if not selector:
            out.append(t)
            continue

        key = (selector, failure_code)
        if key in seen:
            continue
        seen.add(key)
        out.append(t)

    rule_obj["targets"] = out

# Recompute the summary for a rule based on its targets, counting total failed targets and occurrences of each failure code
def _recompute_summary(rule_obj: Dict[str, Any]) -> None:
    targets = rule_obj.get("targets")
    if not isinstance(targets, list):
        return

    failure_counts: Dict[str, int] = {}
    for t in targets:
        if not isinstance(t, dict):
            continue
        fc = t.get("failure_code")
        if isinstance(fc, str) and fc:
            failure_counts[fc] = failure_counts.get(fc, 0) + 1

    rule_obj["summary"] = {
        "failed_count": len(targets),
        "failure_counts": failure_counts
    }


# Main function to combine multiple agent reports into a single report, aggregating rules, targets, and timing information
def combine_agent_reports(output_filename: str = REPORT_COMBINED) -> Dict[str, Any]:
    output_path = os.path.join(REPORT_DIR, output_filename)

    timing_loaded = _safe_load_json(TIMING_PATH)
    timing_summary = _extract_timing_summary(timing_loaded) if timing_loaded else None

    rules_map: Dict[str, Dict[str, Any]] = {}

    for report_key, path in REPORT_PATHS.items():
        loaded = _safe_load_json(path)
        issues = _normalize_to_list(loaded)

        for issue in issues:
            if not isinstance(issue, dict):
                continue

            rid = _extract_rule_id(issue)
            if not rid:
                continue

            rn = _extract_rule_name(issue, rid)

            r = rules_map.setdefault(rid, {
                "rule_id": rid,
                "rule_name": rn,
                "summary": {"failed_count": 0, "failure_counts": {}},
                "failures": [],
                "targets": [],
                "sources": [],
            })

            if (not r.get("rule_name")) and rn:
                r["rule_name"] = rn

            _merge_sources(r, report_key, path)

            if _is_grouped_issue(issue):
                if isinstance(issue.get("failures"), list) and issue["failures"]:
                    existing_codes = {
                        f.get("failure_code")
                        for f in (r.get("failures") or [])
                        if isinstance(f, dict)
                    }
                    for f in issue["failures"]:
                        if not isinstance(f, dict):
                            continue
                        code = f.get("failure_code")
                        if code in existing_codes:
                            continue
                        r["failures"].append(f)
                        existing_codes.add(code)

                if isinstance(issue.get("targets"), list) and issue["targets"]:
                    for t in issue["targets"]:
                        if isinstance(t, dict):
                            r["targets"].append(t)

            else:
                t = _as_target_from_old_issue(issue)
                if t:
                    r["targets"].append(t)

    # final cleanup per rule
    rules: List[Dict[str, Any]] = []
    total_failed_targets = 0

    for rid, r in rules_map.items():
        _dedupe_sources(r)
        _dedupe_targets(r)
        _recompute_summary(r)

        total_failed_targets += int(r.get("summary", {}).get("failed_count", 0))
        rules.append(r)

    rules.sort(key=lambda x: x.get("rule_id", ""))

    report: Dict[str, Any] = {
        "format": "agent_combined_v3",
        "rules": rules,
        "summary": {
            "total_rules_failed": len(rules),
            "total_failed_targets": total_failed_targets,
        },
    }

    if timing_summary:
        report["timing"] = {
            **timing_summary,
            "source_file": TIMING_PATH,
        }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    logger.info("Combined agent report saved to: %s", output_path)
    logger.info("Total rules failed: %d", len(rules))
    logger.info("Total failed targets: %d", total_failed_targets)
    return report


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    combine_agent_reports()