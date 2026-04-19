"""
Lighthouse baseline runner, executes Google Lighthouse via a Node.js
subprocess and returns its accessibility audit results as a Python list.

Used exclusively by the evaluation pipeline to compare agent results against
the Lighthouse tool as a baseline. Not part of the main audit flow.
"""

import subprocess
import json
import os

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
REPORT_DIR = os.path.join(BASE_DIR, "data", "reports")
LIGHTHOUSE_OUTPUT_FILE = os.path.join(REPORT_DIR, "lighthouse_results.json")

# Function to run Lighthouse and return results
def run_lighthouse(url, output_path=None):
    if output_path is None:
        output_path = LIGHTHOUSE_OUTPUT_FILE

    os.makedirs(REPORT_DIR, exist_ok=True)

    script_path = os.path.join(BASE_DIR, "src", "run_lighthouse.js")

    process = subprocess.run(
        ["node", script_path, url, output_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    if process.returncode != 0:
        raise RuntimeError(f"Lighthouse run failed:\n{process.stderr}")

    with open(output_path, "r") as f:
        data = json.load(f)

    return data
