""" This script runs the full evaluation pipeline for a batch of URLs specified in a file."""

import logging
import sys
import json
import subprocess
from pathlib import Path
from typing import List, Tuple, Optional, Any

logger = logging.getLogger(__name__)

from .run_one import run_one

# Helper functions to load URLs from different file formats (plain text and JSON).
def _load_urls_from_txt(path: Path) -> List[Tuple[str, Optional[str], Optional[str]]]:
    urls = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            urls.append((s, None, None))
    return urls

# The JSON file can be either a list of objects with "url", "domain", and "page_type" fields, or a dict mapping domains to lists of such objects.
def _load_urls_from_json(path: Path) -> List[Tuple[str, Optional[str], Optional[str]]]:
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    out: List[Tuple[str, Optional[str], Optional[str]]] = []

    if isinstance(data, list):
        for it in data:
            if isinstance(it, dict) and it.get("url"):
                out.append((it["url"], it.get("domain"), it.get("page_type")))
        return out

    if isinstance(data, dict):
        for domain, items in data.items():
            if isinstance(items, list):
                for it in items:
                    url = it.get("final_url") or it.get("url")
                    if url:
                        out.append((url, domain, it.get("page_type")))
        return out

    raise ValueError(f"Unsupported JSON root type: {type(data)}")

# Load URLs from the specified file, supporting both plain text and JSON formats.
def load_urls(path_str: str):
    path = Path(path_str)
    if not path.exists():
        raise FileNotFoundError(f"URLs file not found: {path}")

    if path.suffix.lower() == ".json":
        return _load_urls_from_json(path)

    return _load_urls_from_txt(path)

# Main entry point for running the batch evaluation pipeline.
def main():
    if len(sys.argv) < 2:
        print("Usage: python -m src.evaluation.run_batch <urls_file>")
        sys.exit(1)

    urls_file = sys.argv[1]
    jobs = load_urls(urls_file)

    logger.info("[Batch] Loaded %d URLs", len(jobs))

    for i, (url, domain, page_type) in enumerate(jobs, start=1):
        logger.info("[Batch] (%d/%d) Running: %s", i, len(jobs), url)
        try:
            run_one(url)
        except Exception as e:
            logger.error("[Batch] FAILED for %s: %s", url, e)

    logger.info("[Batch] Computing agent runtime statistics...")
    subprocess.run([sys.executable, "-m", "src.evaluation.compute_agent_runtime_stats"])

    logger.info("[Batch] Computing baseline runtime statistics...")
    subprocess.run([sys.executable, "-m", "src.evaluation.compute_baseline_runtime_stats"])

    logger.info("[Batch] Aggregating evaluation_report.json files...")
    subprocess.run([sys.executable, "-m", "src.evaluation.aggregate_runs"])

    logger.info("[Batch] Full pipeline completed successfully.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    main()
