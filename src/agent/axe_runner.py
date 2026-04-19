"""
Axe-core baseline runner, executes the axe-core accessibility engine via a
Node.js subprocess and returns its findings as a Python list.

Used exclusively by the evaluation pipeline to compare agent results against
the axe-core tool as a baseline. Not part of the main audit flow.
"""

import subprocess
import json
import os

# Absolute base folder for project
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
REPORT_DIR = os.path.join(BASE_DIR, "data", "reports")
AXE_OUTPUT_FILE = os.path.join(REPORT_DIR, "axe_results.json")

# Function to run axe and return results
def run_axe(url, output_path=None):
    """
    Runs the Node.js axe script and returns parsed JSON results.
    """

    # If caller didn't pass custom path, use standard one
    if output_path is None:
        output_path = AXE_OUTPUT_FILE

    # Ensure reports folder exists
    os.makedirs(REPORT_DIR, exist_ok=True)

    # Path to run_axe.js
    script_path = os.path.join(BASE_DIR, "src", "run_axe.js")

    # Run Node script
    process = subprocess.run(
        ["node", script_path, url, output_path],     # pass correct output file
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True
    )

    if process.returncode != 0:
        raise RuntimeError(f"Axe run failed:\n{process.stderr}")

    # Load the JSON output file
    with open(output_path, "r") as f:
        data = json.load(f)

    return data
