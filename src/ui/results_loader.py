"""
Loads report data from JSON files in the data/reports directory for the UI.
"""

import json
import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REPORT_DIR = os.path.join(BASE_DIR, "data", "reports")

# Read a JSON report file and return its contents wrapped in a status dict.
def load_report(filename: str):
    path = os.path.join(REPORT_DIR, filename)

    if not os.path.exists(path):
        return {"_status": "missing"}

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "_status": "ok",
            "data": data
        }
    except Exception as e:
        return {
            "_status": "error",
            "error": str(e)
        }
