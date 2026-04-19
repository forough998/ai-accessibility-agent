"""
Dynamic rules adapter, calls the dynamic rules engine and saves its output
to REPORT_DYNAMIC, matching the report-file convention used by the other
WCAG rule tools so the agent can treat all tools uniformly.
"""

from .dynamic_rules import run_dynamic_rules
from .tools import save_json_report
from .config import REPORT_DYNAMIC

def wcag_dynamic(url: str, llm=None):
    issues = run_dynamic_rules(url, llm=llm)
    save_json_report(issues, REPORT_DYNAMIC)
    return issues

