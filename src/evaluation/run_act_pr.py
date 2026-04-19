""" This script runs a precision/recall evaluation of agent on the ACT PR dataset."""

import json
import logging
import os
import re
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict, Any, Tuple

logger = logging.getLogger(__name__)

from .act_manifest import ACT_SELECTED  # dict: {"1.1.1": [urls...], ...}
from .rule_groups import RULE_GROUPS
from ..agent.config import (
    REPORT_NON_TEXT_CONTENT,
    REPORT_USE_OF_COLOR,
    REPORT_LANGUAGE_OF_PARTS,
    REPORT_DYNAMIC,
    REPORT_COMBINED,
    AGENT_REPORT_FILES,
)

# Helpers

def _safe_filename_from_url(url: str) -> str:
    name = url.rstrip("/").split("/")[-1] or "index"
    return re.sub(r"[^a-zA-Z0-9._-]", "_", name)

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
ACT_INDEX_PATH = Path(__file__).resolve().parent / "data" / "testcases.json"

# set RUN_BASELINES=0 to skip axe/lighthouse comparison
RUN_BASELINES = os.getenv("RUN_BASELINES", "1") == "1"

SC_TO_TOOL = {
    "1.1.1": "wcag_1_1_1",
    "2.1.2": "wcag_dynamic",
    "2.1.1": "wcag_dynamic",
    "3.1.2": "wcag_3_1_2",
    "2.4.7": "wcag_dynamic",
    "2.4.3": "wcag_dynamic",
    "3.2.1": "wcag_dynamic",
    "3.2.2": "wcag_dynamic",
    "1.4.1": "wcag_1_4_1",
}

SC_TO_REPORT_FILE = {
    "1.1.1": REPORT_NON_TEXT_CONTENT,
    "2.1.2": REPORT_DYNAMIC,
    "2.1.1": REPORT_DYNAMIC,
    "3.1.2": REPORT_LANGUAGE_OF_PARTS,
    "2.4.7": REPORT_DYNAMIC,
    "2.4.3": REPORT_DYNAMIC,
    "3.2.1": REPORT_DYNAMIC,
    "3.2.2": REPORT_DYNAMIC,
    "1.4.1": REPORT_USE_OF_COLOR,
}

# ACT rule IDs supported per SC
SUPPORTED_ACT_RULE_IDS_BY_SC = {
    "1.1.1": {"23a2a8", "7d6734", "8fc3b6", "qt1vmo", "e88epe"},
    "2.1.2": {"80af7b"},
    "2.1.1": {"akn7bn", "0ssw9k"},
    "3.1.2": {"de46e4", "off6ek"},
    "2.4.7": {"oj04fd"},
    "2.4.3": {"f44_local", "f85_local"},
    "3.2.1": {"f55_local"},
    "3.2.2": {"f36_local", "f37_local"},
    "1.4.1": {"f13_local", "f73_local", "f81_local"},
}

# report files to clean before each test case (imported from config)

# Data loading
def load_act_index() -> Dict[str, dict]:
    data = json.loads(ACT_INDEX_PATH.read_text(encoding="utf-8"))
    out: Dict[str, dict] = {}
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("url"):
                out[item["url"]] = item
    return out

# Label extraction
def y_true_from_expected(expected: str) -> Optional[bool]:
    e = (expected or "").strip().lower()
    if e == "failed":
        return True
    if e == "passed":
        return False
    return None

def _safe_read_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))

# cleanup old reports to avoid confusion with current run
def _clean_reports_dir(report_dir: Path) -> None:
    for fname in AGENT_REPORT_FILES + [REPORT_COMBINED]:
        fp = report_dir / fname
        if fp.exists():
            fp.unlink()

# Running agent with RUN_ONLY
def run_agent_only(url: str, tool_name: str, sc_code: str) -> Tuple[Path, dict]:
    """
    Runs your agent with RUN_ONLY and returns:
      - report_dir path
      - metadata dict

    IMPORTANT:
      - For dynamic tool we set RUN_ONLY to the SC code (e.g. "2.1.2") so that
        wcag_dynamic(url, run_only={"2.1.2"}) happens inside your agent.
      - For static tools we set RUN_ONLY to the tool name (e.g. "wcag_1_1_1").
    """
    prev_enable = os.environ.get("RUN_ONLY_ENABLE")
    prev_run_only = os.environ.get("RUN_ONLY")

    os.environ["RUN_ONLY_ENABLE"] = "1"

    # for dynamic tool, restrict to the SC; for static, restrict to the tool
    os.environ["RUN_ONLY"] = sc_code if tool_name == "wcag_dynamic" else tool_name

    try:
        from ..agent.accessibility_agent import AccessibilityAgent
        from ..agent.tools import REPORT_DIR

        report_dir = Path(REPORT_DIR)
        report_dir.mkdir(parents=True, exist_ok=True)

        _clean_reports_dir(report_dir)

        agent = AccessibilityAgent(url)
        agent.run()

        meta = {
            "url": url,
            "tool": tool_name,
            "run_only": os.environ.get("RUN_ONLY"),
            "report_dir": str(report_dir),
        }
        return report_dir, meta

    finally:
        # restore env vars to avoid leaking into other runs
        if prev_enable is None:
            os.environ.pop("RUN_ONLY_ENABLE", None)
        else:
            os.environ["RUN_ONLY_ENABLE"] = prev_enable

        if prev_run_only is None:
            os.environ.pop("RUN_ONLY", None)
        else:
            os.environ["RUN_ONLY"] = prev_run_only

def y_pred_failed_from_report(report_dir: Path, sc_code: str) -> Tuple[bool, dict]:
    """
    Returns (pred_failed, debug)

    Supports two report formats:
    1) Grouped wrapper format (static tools):
       [{ "rule_id": "X.Y.Z", "summary": { "failed_count": N }, ... }, ...]

    2) Dynamic report format (report_dynamic.json):
       [ { "rule_id": "2.1.2", ... }, ... ]
       In this case: any issue with rule_id == sc_code => failed
    """
    report_file = SC_TO_REPORT_FILE.get(sc_code)
    if not report_file:
        return False, {"error": f"no report mapping for sc {sc_code}"}

    p = report_dir / report_file
    if not p.exists():
        return False, {"error": "report file not found", "report_file": report_file}

    data = _safe_read_json(p)

    # dynamic report: list of issues
    if report_file == REPORT_DYNAMIC:
        matched = 0
        total = 0
        seen_rule_ids = set()

        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                total += 1
                rid = str(item.get("rule_id", "")).strip()
                if rid:
                    seen_rule_ids.add(rid)
                if rid == sc_code:
                    matched += 1
        else:
            return False, {
                "error": "unexpected dynamic report type",
                "report_file": report_file,
                "type": str(type(data)),
            }

        pred_failed = matched > 0
        debug = {
            "report_file": report_file,
            "mode": "dynamic_list",
            "sc_code": sc_code,
            "matched_issues": matched,
            "total_issues": total,
            "seen_rule_ids": sorted(seen_rule_ids)[:20],
        }
        return pred_failed, debug

    # grouped wrapper reports (summary.failed_count)
    failed_count = 0
    rule_id_seen = None
    seen_rule_ids = set()

    if isinstance(data, list):
        if len(data) == 0:
            failed_count = 0
        else:
            # Prefer exact match on rule_id == sc_code
            for item in data:
                if not isinstance(item, dict):
                    continue
                rid = str(item.get("rule_id", "")).strip()
                if rid:
                    seen_rule_ids.add(rid)

                if rid == sc_code:
                    rule_id_seen = rid
                    failed_count = int(item.get("summary", {}).get("failed_count", 0) or 0)
                    break

            # Fallback: if no exact rule wrapper exists, be conservative
            if rule_id_seen is None:
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    failed_count = max(
                        failed_count,
                        int(item.get("summary", {}).get("failed_count", 0) or 0)
                    )

    elif isinstance(data, dict):
        rid = str(data.get("rule_id", "")).strip()
        if rid:
            seen_rule_ids.add(rid)
        rule_id_seen = rid or None
        failed_count = int(data.get("summary", {}).get("failed_count", 0) or 0)

    else:
        return False, {"error": "unexpected report json type", "type": str(type(data))}

    pred_failed = failed_count > 0
    debug = {
        "report_file": report_file,
        "mode": "grouped_summary",
        "sc_code": sc_code,
        "rule_id_seen": rule_id_seen,
        "failed_count": failed_count,
        "seen_rule_ids": sorted(seen_rule_ids)[:20],
    }
    return pred_failed, debug

# Baselines + comparison

def run_baselines_and_compare(url: str, report_dir: Path, out_case_dir: Path) -> dict:
    """
    Runs axe + lighthouse and writes results under out_case_dir.
    Builds/loads agent_combined.json from data/reports and writes evaluation_report.json.
    """
    from ..agent.combine_agent_reports import combine_agent_reports
    from ..agent.axe_runner import run_axe
    from ..agent.lighthouse_runner import run_lighthouse
    from .comparator import run_comparison

    # build combined
    combine_agent_reports(REPORT_COMBINED)

    # run baselines into per-case folder
    axe_out = out_case_dir / "axe_results.json"
    lh_out = out_case_dir / "lighthouse_results.json"
    axe_json = run_axe(url, output_path=str(axe_out))
    lh_json = run_lighthouse(url, output_path=str(lh_out))

    # load agent combined
    agent_combined_path = report_dir / REPORT_COMBINED
    agent_json = json.loads(agent_combined_path.read_text(encoding="utf-8"))

    comparison = run_comparison(agent_json, axe_json, lh_json)
    (out_case_dir / "evaluation_report.json").write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    return comparison

# Main function to run evaluation on ACT PR dataset for a given SC code
def main(sc_code: str):
    if sc_code not in ACT_SELECTED:
        raise SystemExit(f"No ACT_SELECTED for SC {sc_code}")

    tool_name = SC_TO_TOOL.get(sc_code)
    if not tool_name:
        raise SystemExit(f"No tool mapping for SC {sc_code}. Add it to SC_TO_TOOL.")

    supported_rule_ids = SUPPORTED_ACT_RULE_IDS_BY_SC.get(sc_code, set())

    act_index = load_act_index()
    urls = ACT_SELECTED[sc_code]

    tp = fp = fn = tn = 0
    axe_tp = axe_fp = axe_fn = axe_tn = 0
    lh_tp = lh_fp = lh_fn = lh_tn = 0

    used = 0
    skipped = 0
    cases = []

    out_dir = _BASE_DIR / "data" / "act_pr_runs" / f"{sc_code}_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)

    for url in urls:
        item = act_index.get(url)
        if not item:
            skipped += 1
            cases.append({"url": url, "skipped": True, "reason": "missing_in_local_testcases_json"})
            continue

        # skip unsupported rule IDs
        rule_id = (item.get("ruleId") or "").strip()
        if supported_rule_ids and rule_id not in supported_rule_ids:
            skipped += 1
            cases.append({
                "url": url,
                "skipped": True,
                "reason": "ruleId_not_supported_by_tool",
                "ruleId": rule_id,
            })
            continue

        expected = item.get("expected", "")
        y_true = y_true_from_expected(expected)
        if y_true is None:
            skipped += 1
            cases.append({"url": url, "expected": expected, "skipped": True, "reason": "not_passed_or_failed"})
            continue

        # per-case folder (isolated)
        safe = _safe_filename_from_url(url)
        case_dir = out_dir / safe
        case_dir.mkdir(parents=True, exist_ok=True)

        report_dir, meta = run_agent_only(url, tool_name, sc_code)
        pred, pred_debug = y_pred_failed_from_report(report_dir, sc_code)

        # determine outcome label
        if y_true and pred:
            label = "TP"
        elif (not y_true) and pred:
            label = "FP"
        elif y_true and (not pred):
            label = "FN"
        else:
            label = "TN"

        logger.info("[%s] expected=%s failed_count=%s url=%s", label, expected, pred_debug.get('failed_count'), url)
        if label in {"FN", "FP"}:
            logger.info("    debug=%s", json.dumps(pred_debug, ensure_ascii=False))

        # update agent confusion matrix
        if y_true and pred:
            tp += 1
        elif (not y_true) and pred:
            fp += 1
        elif y_true and (not pred):
            fn += 1
        else:
            tn += 1

        used += 1

        # Save per-case artifacts
        (case_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

        report_file = SC_TO_REPORT_FILE.get(sc_code)
        if report_file:
            rp = Path(meta["report_dir"]) / report_file
            if rp.exists():
                (case_dir / report_file).write_text(
                    rp.read_text(encoding="utf-8"),
                    encoding="utf-8"
                )

        case_rec = {
            "url": url,
            "ruleId": rule_id,
            "expected": expected,
            "y_true_failed": y_true,
            "y_pred_failed": pred,
            "pred_debug": pred_debug,
        }

        # Run baselines + comparison (optional)
        if RUN_BASELINES:
            try:
                run_baselines_and_compare(url, report_dir, case_dir)
            except Exception as e:
                (case_dir / "baselines_error.txt").write_text(str(e), encoding="utf-8")

            ac = report_dir / REPORT_COMBINED
            if ac.exists():
                (case_dir / REPORT_COMBINED).write_text(ac.read_text(encoding="utf-8"), encoding="utf-8")

            # read baseline predictions from comparison output
            try:
                comp_path = case_dir / "evaluation_report.json"
                if comp_path.exists():
                    comparison = json.loads(comp_path.read_text(encoding="utf-8"))

                    group_name = None
                    for g, spec in RULE_GROUPS.items():
                        if spec["agent_rules"]["rule_code"] == sc_code:
                            group_name = g
                            break

                    if group_name and group_name in comparison["per_group"]:
                        summary = comparison["per_group"][group_name]["summary"]

                        axe_pred = summary["axe_total"] > 0
                        lh_pred = summary["lighthouse_failed_auto_total"] > 0
                    else:
                        axe_pred = False
                        lh_pred = False
                else:
                    axe_pred = False
                    lh_pred = False

                case_rec["axe_pred_failed"] = axe_pred
                case_rec["lighthouse_pred_failed_auto"] = lh_pred

                # update Axe confusion matrix
                if y_true and axe_pred:
                    axe_tp += 1
                elif (not y_true) and axe_pred:
                    axe_fp += 1
                elif y_true and (not axe_pred):
                    axe_fn += 1
                else:
                    axe_tn += 1

                # update Lighthouse confusion matrix
                if y_true and lh_pred:
                    lh_tp += 1
                elif (not y_true) and lh_pred:
                    lh_fp += 1
                elif y_true and (not lh_pred):
                    lh_fn += 1
                else:
                    lh_tn += 1

            except Exception as e:
                (case_dir / "baseline_pred_error.txt").write_text(str(e), encoding="utf-8")


        cases.append(case_rec)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0

    baselines = None
    if RUN_BASELINES:
        axe_precision = axe_tp / (axe_tp + axe_fp) if (axe_tp + axe_fp) else 0.0
        axe_recall = axe_tp / (axe_tp + axe_fn) if (axe_tp + axe_fn) else 0.0

        lh_precision = lh_tp / (lh_tp + lh_fp) if (lh_tp + lh_fp) else 0.0
        lh_recall = lh_tp / (lh_tp + lh_fn) if (lh_tp + lh_fn) else 0.0

        baselines = {
            "axe": {
                "tp": axe_tp, "fp": axe_fp, "fn": axe_fn, "tn": axe_tn,
                "precision": axe_precision,
                "recall": axe_recall,
            },
            "lighthouse_failed_auto": {
                "tp": lh_tp, "fp": lh_fp, "fn": lh_fn, "tn": lh_tn,
                "precision": lh_precision,
                "recall": lh_recall,
            }
        }

    report = {
        "sc": sc_code,
        "tool": tool_name,
        "supported_ruleIds": sorted(list(supported_rule_ids)),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": precision,
        "recall": recall,
        "baselines": baselines,
        "used_cases": used,
        "skipped_cases": skipped,
        "cases": cases
    }

    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    logger.info(json.dumps(
        {k: report[k] for k in ["sc","tp","fp","fn","tn","precision","recall","used_cases","skipped_cases"]},
        indent=2
    ))

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m src.evaluation.run_act_pr <SC_CODE>  (e.g., 1.1.1)")
    main(sys.argv[1])
