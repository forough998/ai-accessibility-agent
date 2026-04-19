"""
Report I/O utilities, resolves file paths relative to the shared output
directory and provides helpers for reading and writing JSON audit reports.

All rule modules write their findings through save_json_report() so that
output always lands in the same data/reports/ directory regardless of where
the process is invoked from.
"""

import json
import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA_DIR = os.path.join(BASE_DIR, "data")
REPORT_DIR = os.path.join(DATA_DIR, "reports")


def resolve_path(path):
    """Convert relative data/reports/... paths to absolute paths."""
    if os.path.isabs(path):
        return path
    return os.path.join(REPORT_DIR, os.path.basename(path))

#Save results in a formatted JSON file.
def save_json_report(data, path):
    final_path = resolve_path(path)
    os.makedirs(os.path.dirname(final_path), exist_ok=True)
    with open(final_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

#Read a JSON report and return a human-readable summary string.
def analyze_results(path="report.json"):
    final_path = resolve_path(path)

    if not os.path.exists(final_path):
        return f"No report found: {path}"

    with open(final_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not data:
        return "No issues found."

    if not isinstance(data, list):
        return "Report format is not a list of issues."

    total_issues = len(data)
    rule_counts = {}

    for item in data:
        rule = item.get("rule_name") or item.get("rule_id") or "Unknown"
        rule_counts[rule] = rule_counts.get(rule, 0) + 1

    lines = [f"Total issues: {total_issues}"]
    for rule, count in rule_counts.items():
        lines.append(f"- {rule}: {count}")

    return "\n".join(lines)
