# LADar: an LLM-based tool to detect web accessibility violations

LADar is an AI-powered web accessibility auditing agent that autonomously evaluates web pages against WCAG 2.2 success criteria. It covers a range of WCAG rules including non-text content (1.1.1), use of color (1.4.1), language of parts (3.1.2), and a suite of dynamic interaction checks such as keyboard accessibility (2.1.1), keyboard traps (2.1.2), focus order (2.4.3), focus visibility (2.4.7), unexpected context changes on focus (3.2.1), and on-input behavior (3.2.2). Results from all checks are aggregated into a combined JSON report saved under `data/reports/`.

## Prerequisites

### System dependencies

* **Python 3.10+**
* **Node.js 18+** and **npm**, required for running axe-core and Lighthouse audits
* **Chromium**, installed automatically by Playwright (see below)

### API key

LADar uses the OpenAI API. Create a `.env` file in the project root with your key:

```
OPENAI_API_KEY=your_key_here
```

## Installation

### 1. Clone the repository

```bash
git clone <repo-url>
cd ai_accessibility_agent
```

### 2. Install Python dependencies

```bash
python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Install Playwright browsers

```bash
playwright install chromium
```

### 4. Install Node.js dependencies

Installs `playwright`, `@axe-core/playwright`, `lighthouse`, and `chrome-launcher`:

```bash
npm install
```

### 5. Install Playwright browsers for Node.js

The axe-core runner (`src/run_axe.js`) uses the Node.js Playwright package, which requires its own browser binaries separate from the Python installation:

```bash
npx playwright install chromium
```

## Running the agent

> **All commands below must be run from the project root directory** (`ai-accessibility-agent/`), with your virtual environment active.

### Web UI

From the project root, with your virtual environment active, first start the agent UI server:

```bash
uvicorn src.ui.app:app --host 127.0.0.1 --port <port>
```

Then open `http://localhost:<port>` in your browser (e.g., `http://localhost:8010`). Enter a URL in the input field and click **Start Audit**. The UI shows live logs as the agent runs and displays a summary of findings grouped by WCAG rule when the audit is complete.

Reports are saved to `data/reports/`. The combined report is written to `data/reports/agent_combined.json`.

### Serve local test pages

The `data/` directory contains local HTML test pages. To run the agent against them, serve the directory over HTTP first:

```bash
cd data
python -m http.server <port>
```

Then use `http://localhost:<port>/<path-to-page>.html` as the target URL (e.g., `http://localhost:9090/...`). Keep the server running in a separate terminal while the agent runs.

### Run agent + baselines together

To run LADar alongside axe-core and Lighthouse on the same URL and compare their outputs, run from the project root:

```bash
python -m src.evaluation.run_one https://example.com
```

This runs all three tools and saves results to a directory under `data/runs/`, with subdirectories for `agent/`, `axe/`, `lighthouse/`, and `comparison/`.

### Run agent + baselines on a batch of URLs

To evaluate LADar across multiple URLs at once, pass a JSON file containing a list of URLs:

```bash
python -m src.evaluation.run_batch src/evaluation/data/real_urls.json
```

This runs the full evaluation pipeline (agent + axe-core + Lighthouse + comparison) for each URL in the file and saves each run's results under `data/runs/`.

### Precision/recall evaluation on ACT Rules test suite

To measure the agent's precision and recall against the [ACT Rules](https://act-rules.github.io/rules/) test suite for a specific WCAG Success Criterion:

```bash
python -m src.evaluation.run_act_pr <SC_code>
```

Replace `<SC_code>` with any supported SC code (e.g., `1.1.1`, `1.4.1`, `2.1.1`, `3.1.2`). This runs LADar on all test cases associated with the specified SC code, and its predictions are compared against the known expected outcomes. Results are saved under `data/act_pr_runs/`, and a precision/recall summary is reported at the end.

