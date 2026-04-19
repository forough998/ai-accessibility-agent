""" This module compares the results of the Agent,
    axe-core, and Lighthouse audits by WCAG rule groups."""

from typing import Optional
from .rule_groups import RULE_GROUPS


#WCAG tag mapping
_AXE_WCAG_TAG_TO_SC = {
    "wcag111": "1.1.1",
    "wcag141": "1.4.1",
    "wcag211": "2.1.1",
    "wcag212": "2.1.2",
    "wcag243": "2.4.3",
    "wcag247": "2.4.7",
    "wcag321": "3.2.1",
    "wcag322": "3.2.2",
    "wcag312": "3.1.2",
}

#Helper functions to extract WCAG success criteria from axe-core tags and match them to the defined rule groups.
def _extract_sc_from_axe_tags(tags: list[str]) -> Optional[str]:
    for t in tags or []:
        t = t.lower().strip()
        if t in _AXE_WCAG_TAG_TO_SC:
            return _AXE_WCAG_TAG_TO_SC[t]
    return None

# Helper function to match a WCAG success criterion to a rule group based on the agent's rule code.
def _match_group_by_sc(sc: str) -> Optional[str]:
    for group, spec in RULE_GROUPS.items():
        if spec["agent_rules"]["rule_code"] == sc:
            return group
    return None


# axe-core
def count_axe_by_group(axe_json):
    out = {g: {"total": 0} for g in RULE_GROUPS}

    for v in (axe_json or {}).get("violations", []):
        if v.get("impact") in [None, "none"]:
            continue

        sc = _extract_sc_from_axe_tags(v.get("tags", []))
        if not sc:
            continue

        group = _match_group_by_sc(sc)
        if not group:
            continue

        nodes = v.get("nodes", [])
        out[group]["total"] += len(nodes)

    return out


# Lighthouse
def count_lighthouse_by_group(lh_json):

    out = {
        g: {
            "failed_auto_total": 0,
            "manual_ids": []
        }
        for g in RULE_GROUPS
    }

    audits = (lh_json or {}).get("audits", {})

    for audit_id, audit in audits.items():
        tags = (
            audit.get("tags", [])
            or audit.get("debugData", {}).get("tags", [])
            or audit.get("details", {}).get("debugData", {}).get("tags", [])
        )

        sc = _extract_sc_from_axe_tags(tags)

        if not sc:
            continue

        group = _match_group_by_sc(sc)
        if not group:
            continue

        score = audit.get("score")
        score_mode = audit.get("scoreDisplayMode")

        if score == 0:
            items = audit.get("details", {}).get("items", [])
            out[group]["failed_auto_total"] += len(items)

        elif score_mode == "manual":
            out[group]["manual_ids"].append(audit_id)

    return out


# Agent
def count_agent_by_group(agent_json):
    out = {g: {"total": 0} for g in RULE_GROUPS}

    rules = (agent_json or {}).get("rules", [])
    if not isinstance(rules, list):
        return out

    for rule in rules:
        if not isinstance(rule, dict):
            continue

        sc = rule.get("rule_id")
        if not sc:
            continue

        group = _match_group_by_sc(sc)
        if not group:
            continue

        failed_count = rule.get("summary", {}).get("failed_count", 0)
        out[group]["total"] += int(failed_count or 0)

    return out

# run comparison
def run_comparison(agent_json, axe_json, lighthouse_json):

    agent_counts = count_agent_by_group(agent_json)
    axe_counts = count_axe_by_group(axe_json)
    lh_counts = count_lighthouse_by_group(lighthouse_json)

    per_group = {}

    for g, spec in RULE_GROUPS.items():

        agent_total = agent_counts[g]["total"]
        axe_total = axe_counts[g]["total"]
        lh_auto_total = lh_counts[g]["failed_auto_total"]
        manual_ids = lh_counts[g]["manual_ids"]

        per_group[g] = {
            "wcag_rule_code": spec["agent_rules"]["rule_code"],
            "wcag_rule_name": spec["agent_rules"]["rule_name"],
            "summary": {
                "agent_total": agent_total,
                "axe_total": axe_total,
                "lighthouse_failed_auto_total": lh_auto_total,
                "lighthouse_manual_audits_in_report": manual_ids,
                "agent_minus_axe": agent_total - axe_total,
                "agent_minus_lighthouse_failed_auto": agent_total - lh_auto_total,
            },
        }

    return {"per_group": per_group}