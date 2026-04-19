# This file defines the FastAPI application for the agent UI.
# It includes routes for the home page, starting the audit, and streaming events to the frontend.
import asyncio
import io
import json
import os
import queue
import signal
import sys
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from .agent_runner import run_agent_async
from .agent_state import AGENT_STATE
from .stream import EVENT_QUEUE

# Redirect standard output to the web logger to capture logs and send them to the frontend in real-time.
class WebLogger(io.TextIOBase):
    def write(self, buf):
        msg = buf.strip()
        if msg:
            EVENT_QUEUE.put({"type": "log", "message": msg})
        return sys.__stdout__.write(buf)

sys.stdout = WebLogger()

# Handle SIGINT (Ctrl+C) gracefully to ensure the server shuts down properly.
def signal_handler(sig, frame):
    os._exit(0)
signal.signal(signal.SIGINT, signal_handler)

app = FastAPI(title="AI Accessibility Agent UI")

@app.get('/favicon.ico', include_in_schema=False)
async def favicon():
    return HTMLResponse(content="", status_code=204)

# The home route serves the main HTML page of the application, which includes the UI for starting audits and viewing logs and results.
@app.get("/", response_class=HTMLResponse)
def home():
    return """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Accessibility Agent Audit</title>
  <style>
    :root { --primary: #008080; --bg: #f8fafc; --success: #059669; --error: #dc2626; }
    body { font-family: system-ui, -apple-system, sans-serif; background: var(--bg); margin: 0; padding: 20px; color: #1e293b; line-height: 1.5; }
    .container { max-width: 1200px; margin: 0 auto; }
    .card { background: white; border-radius: 12px; border: 1px solid #e2e8f0; padding: 20px; margin-bottom: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.1); }
    
    .log-container { 
        background: #0f172a; color: #38bdf8; border-radius: 8px; padding: 15px; 
        height: 500px; overflow-y: auto; font-family: 'Fira Code', monospace; font-size: 0.85rem;
    }
    
    .status-badge { padding: 4px 12px; border-radius: 99px; font-weight: bold; font-size: 0.8rem; background: #e2e8f0; }
    
    .result-item { border-bottom: 1px solid #f1f5f9; padding: 5px 0; }
    summary { 
        display: flex; justify-content: space-between; align-items: center; 
        padding: 12px; cursor: pointer; list-style: none; border-radius: 8px; transition: background 0.2s;
    }
    summary:hover { background: #f8fafc; }
    summary::-webkit-details-marker { display: none; }

    .details-box { 
        background: #f1f5f9; border-radius: 8px; padding: 15px; margin: 10px 0;
        font-family: monospace; font-size: 0.8rem; white-space: pre-wrap; color: #334155;
        border-left: 4px solid var(--error); overflow-x: auto;
    }
    
    input { flex: 1; padding: 12px; border-radius: 8px; border: 2px solid #e2e8f0; font-size: 1rem; }
    button { background: var(--primary); color: white; border: none; padding: 12px 24px; border-radius: 8px; font-weight: 600; cursor: pointer; }
    button:disabled { background: #94a3b8; cursor: not-allowed; }

    .grid {
        display: grid;
        grid-template-columns: 1fr;
        gap: 20px;
    }
    @media (min-width: 900px) {
        .grid {
            grid-template-columns: 1fr 1.5fr;
        }
    }
    .log-container {
        height: 50vh;
    }

    @media (min-width: 900px) {
        .log-container {
            height: 500px;
        }
    }
    button {
    background: #008080;
    color: #ffffff;
    border: none;
    padding: 12px 24px;
    border-radius: 8px;
    font-weight: 600;
    font-size: 1rem;
    cursor: pointer;

    transition:
        background-color 0.2s ease,
        box-shadow 0.2s ease,
        transform 0.05s ease;
    }

    /* Hover (mouse) */
    button:hover {
    background: #006666;
    }

    /* Active (click) */
    button:active {
    transform: translateY(1px);
    }

    /* Focus (keyboard accessibility) */
    button:focus-visible {
    outline: none;
    box-shadow:
        0 0 0 3px rgba(51, 181, 181, 0.6),
        0 0 0 6px rgba(0, 128, 128, 0.35);
    }

    /* Disabled */
    button:disabled {
    background: #7aa5a5;
    cursor: not-allowed;
    opacity: 0.8;
    }

  </style>
</head>
<body>
  <div class="container">
    <header style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px;">
        <h1 style="font-weight: 800; letter-spacing: -1px;">AI Accessibility Agent</h1>
        <span id="statusBadge" class="status-badge">IDLE</span>
    </header>

    <section class="card">
      <div style="display: flex; gap: 10px;">
        <input type="url" id="urlInput" placeholder="Enter target website (e.g. https://instagram.com)" value="">
        <button onclick="startAudit()" id="startBtn">Start Audit</button>
      </div>
    </section>

    <div class="grid">
      <section class="card">
        <h2 style="font-size: 1.1rem; margin-bottom: 15px;">Summary of Findings</h2>
        <div id="summaryList" style="color: #64748b;">Waiting for audit...</div>
      </section>
      <section class="card">
        <h2 style="font-size: 1.1rem; margin-bottom: 15px;">Live Logs</h2>
        <div id="log" class="log-container"></div>
      </section>
    </div>
  </div>

  <script>
    const logDiv = document.getElementById("log");
    const summaryList = document.getElementById("summaryList");
    const statusBadge = document.getElementById("statusBadge");
    const startBtn = document.getElementById("startBtn");

    async function startAudit() {
        const url = document.getElementById('urlInput').value;
        if(!url) return alert("Please enter a URL");
        
        startBtn.disabled = true;
        logDiv.innerHTML = "<div>[SYSTEM] Starting Agent...</div>";
        summaryList.innerHTML = "<div style='padding:10px'>Analyzing accessibility rules...</div>";
        
        const formData = new FormData();
        formData.append('url', url);

        try {
            await fetch('/run', { method: 'POST', body: formData });
        } catch (e) {
            logDiv.innerHTML += `<div style="color:red">Error: ${e}</div>`;
            startBtn.disabled = false;
        }
    }

    const es = new EventSource("/events");
    es.onmessage = (ev) => {
        const data = JSON.parse(ev.data);
        if (data.message === "(keep-alive)") return;

        if (data.type === "log" || data.type === "status") {
            const div = document.createElement("div");
            div.textContent = `> ${data.message}`;
            logDiv.appendChild(div);
            logDiv.scrollTop = logDiv.scrollHeight;
            
            if (data.type === "status") {
                statusBadge.textContent = data.message;
                statusBadge.style.background = data.message.includes("DONE") ? "#d1fae5" : "#dbeafe";
                if(data.message.includes("DONE")) startBtn.disabled = false;
            }
        }

        if (data.type === "result") {
            if (summaryList.innerText.includes("Waiting") || summaryList.innerText.includes("Analyzing")) summaryList.innerHTML = "";
            
            const isOk = data.data.count === 0;
            const color = isOk ? "var(--success)" : "var(--error)";
            
            const detailsHtml = isOk ? "" : `
                <div class="details-box">${JSON.stringify(data.data.items, null, 2)}</div>
            `;

            const item = document.createElement("div");
            item.className = "result-item";
            item.innerHTML = `
                <details ${isOk ? 'disabled' : ''}>
                    <summary style="cursor: ${isOk ? 'default' : 'pointer'}">
                        <strong style="color: ${color}">${isOk ? '✓' : '✗'} ${data.message}</strong>
                        <span class="status-badge" style="background: ${color}22; color: ${color}">${data.data.count} Issues</span>
                    </summary>
                    ${detailsHtml}
                </details>
            `;
            summaryList.appendChild(item);
        }
    };
    
    es.onerror = () => { console.log("SSE lost. Reconnecting..."); };
  </script>
</body>
</html>
    """

@app.post("/run")
async def run_audit(url: str = Form(...)):
    while not EVENT_QUEUE.empty():
        try: EVENT_QUEUE.get_nowait()
        except Exception: break
    run_agent_async(url)
    return {"status": "started"}

@app.get("/events")
async def events(request: Request):
    async def event_generator():
        while True:
            if await request.is_disconnected(): break
            try:
                event = EVENT_QUEUE.get(timeout=1.0)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except queue.Empty:
                yield f"data: {json.dumps({'type':'log','message':'(keep-alive)'})}\n\n"
                await asyncio.sleep(0.5)
            except Exception: break
    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.get("/status")
async def get_status():
    return AGENT_STATE