"""
Timing utilities, thin helpers for recording wall-clock timestamps.

Used by the agent to measure how long each tool step takes and to produce
the report_timing.json file that tracks overall run duration and per-step
performance.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

def now_s() -> float:
    return time.perf_counter()

def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()
