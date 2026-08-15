"""
Wilcoxon signed-rank test on per-page results.

Reads the per-page comparison reports under
data/runs/<page>/comparison/evaluation_report.json, builds paired per-page
violation counts for LADar (agent) vs each baseline (axe-core, Lighthouse),
and runs a Wilcoxon signed-rank test plus a matched-pairs rank-biserial
effect size.

The numbers are only as good as the runs present in --runs-dir. Re-run the
full evaluation (improved LADar + the complete real-world page set) and point
this script at that directory for the final paper numbers:

    python -m src.evaluation.wilcoxon_test --runs-dir data/runs
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
from scipy import stats

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
_DEFAULT_RUNS_DIR = _BASE_DIR / "data" / "runs"

# URLs that are not real-world pages (ACT test cases, local servers, placeholders).
_NON_REAL_PATTERNS = [
    "w3.org/wai/content-assets/wcag-act-rules",
    "localhost",
    "0.0.0.0",
    "example.com",
    "/test_pages/",
]


def _is_real_world(url: str) -> bool:
    u = (url or "").lower()
    if not u:
        return False
    return not any(p in u for p in _NON_REAL_PATTERNS)


def _page_totals(report_path: Path) -> Tuple[int, int, int]:
    """Sum per-page violation counts across SC groups: (agent, axe, lighthouse)."""
    data = json.loads(report_path.read_text(encoding="utf-8"))
    per_group = (data or {}).get("per_group", {}) or {}
    agent = axe = lh = 0
    for g in per_group.values():
        if not isinstance(g, dict):
            continue
        s = g.get("summary", {}) or {}
        agent += int(s.get("agent_total") or 0)
        axe += int(s.get("axe_total") or 0)
        lh += int(s.get("lighthouse_failed_auto_total") or 0)
    return agent, axe, lh


def load_real_world_pages(runs_dir: Path) -> Dict[str, Tuple[int, int, int]]:
    """Return {url: (agent, axe, lighthouse)} for real-world pages, deduped to the latest run."""
    by_url: Dict[str, Tuple[str, Path]] = {}  # url -> (run_dir_name, report_path)
    for run_dir in sorted(runs_dir.glob("*")):
        url_file = run_dir / "url.txt"
        report = run_dir / "comparison" / "evaluation_report.json"
        if not url_file.exists() or not report.exists():
            continue
        url = url_file.read_text(encoding="utf-8").strip()
        if not _is_real_world(url):
            continue
        # dedup: keep the latest run (dir names are timestamp-prefixed, so lexical sort works)
        prev = by_url.get(url)
        if prev is None or run_dir.name > prev[0]:
            by_url[url] = (run_dir.name, report)

    out: Dict[str, Tuple[int, int, int]] = {}
    for url, (_, report) in by_url.items():
        try:
            out[url] = _page_totals(report)
        except Exception:
            continue
    return out


def rank_biserial(diffs: List[float]) -> float:
    """Matched-pairs rank-biserial effect size (Kerby). Range -1..1; >0 favors LADar."""
    nz = [d for d in diffs if d != 0]
    if not nz:
        return 0.0
    ranks = stats.rankdata([abs(d) for d in nz])
    w_plus = sum(r for r, d in zip(ranks, nz) if d > 0)
    w_minus = sum(r for r, d in zip(ranks, nz) if d < 0)
    total = w_plus + w_minus
    return float((w_plus - w_minus) / total) if total else 0.0


def compare(agent: List[int], baseline: List[int], name: str) -> Dict[str, object]:
    diffs = [a - b for a, b in zip(agent, baseline)]
    nz = [d for d in diffs if d != 0]
    n = len(agent)
    wins = sum(1 for d in diffs if d > 0)
    losses = sum(1 for d in diffs if d < 0)
    ties = sum(1 for d in diffs if d == 0)

    print(f"\n--- LADar vs {name} ---")
    print(f"  pages (n)              : {n}")
    print(f"  median LADar / {name}: {np.median(agent):.1f} / {np.median(baseline):.1f}")
    print(f"  LADar higher/lower/tie : {wins}/{losses}/{ties}")

    result: Dict[str, object] = {
        "baseline": name, "n": n, "wins": wins, "losses": losses, "ties": ties,
        "median_agent": float(np.median(agent)), "median_baseline": float(np.median(baseline)),
    }

    if not nz:
        print("  Wilcoxon: not applicable (all per-page differences are zero).")
        result["wilcoxon"] = None
        return result

    try:
        res = stats.wilcoxon(agent, baseline, zero_method="wilcox")
        print(f"  Wilcoxon W             : {res.statistic:.3f}")
        print(f"  p-value                : {res.pvalue:.4g}")
        result["W"] = float(res.statistic)
        result["p_value"] = float(res.pvalue)
    except Exception as e:
        print(f"  Wilcoxon: could not compute ({e})")
        result["wilcoxon_error"] = str(e)

    r = rank_biserial(diffs)
    print(f"  rank-biserial r        : {r:+.3f}  (>0 favors LADar)")
    result["rank_biserial"] = r

    if n < 6:
        print("  WARNING: n is very small; the p-value is not reliable.")
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Wilcoxon signed-rank test on per-page results.")
    ap.add_argument("--runs-dir", default=str(_DEFAULT_RUNS_DIR),
                    help="Directory of run folders (default: data/runs).")
    args = ap.parse_args()
    runs_dir = Path(args.runs_dir).resolve()

    pages = load_real_world_pages(runs_dir)

    print("=" * 64)
    print("Wilcoxon signed-rank test on per-page violation counts")
    print(f"runs dir: {runs_dir}")
    print(f"real-world pages found: {len(pages)}")
    print("=" * 64)

    if not pages:
        print("No real-world pages with comparison reports found.")
        return

    print("\nPer-page totals (LADar / axe / Lighthouse):")
    urls = sorted(pages)
    for u in urls:
        a, x, l = pages[u]
        print(f"  {a:>4} / {x:>4} / {l:>4}   {u}")

    agent = [pages[u][0] for u in urls]
    axe = [pages[u][1] for u in urls]
    lh = [pages[u][2] for u in urls]

    compare(agent, axe, "axe-core")
    compare(agent, lh, "Lighthouse")

    if len(pages) < 18:
        print("\n[!] PRELIMINARY: this is fewer pages than the full real-world set (18+).")
        print("    Re-run the full evaluation and point --runs-dir at it for the paper numbers.")


if __name__ == "__main__":
    main()
