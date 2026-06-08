#!/usr/bin/env python3
"""Simple web UI for the audit orchestrator."""
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from flask import Flask, render_template_string, request, Response

app = Flask(__name__)

# Path constants
BASE_DIR = Path(__file__).resolve().parent
# Use the directory where this script is placed as the work dir parent
# If placed inside a project, the project root is BASE_DIR.parent
# If placed standalone, fall back to BASE_DIR itself for demo
WORK_DIR = BASE_DIR.parent if (BASE_DIR.parent / "orchestrator.py").exists() else BASE_DIR
ORCHESTRATOR = BASE_DIR / "orchestrator.py"

HTML = """
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>公司数据审读调度台</title>
  <style>
    :root { --bg: #0f172a; --panel: #1e293b; --text: #e2e8f0; --accent: #38bdf8; --success: #22c55e; --warn: #f59e0b; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Microsoft YaHei", sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }
    .container { max-width: 960px; margin: 0 auto; padding: 24px; }
    h1 { font-size: 1.5rem; margin-bottom: 8px; }
    .subtitle { color: #94a3b8; font-size: 0.95rem; margin-bottom: 20px; }
    .card { background: var(--panel); border-radius: 12px; padding: 20px; margin-bottom: 20px; border: 1px solid #334155; }
    .row { display: flex; gap: 16px; flex-wrap: wrap; }
    .col { flex: 1; min-width: 260px; }
    label { display: block; font-size: 0.9rem; color: #cbd5e1; margin-bottom: 6px; }
    input[type="text"], input[type="number"], textarea, select { width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid #334155; background: #0f172a; color: var(--text); font-size: 0.95rem; }
    textarea { min-height: 80px; resize: vertical; }
    .checkbox { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
    .file-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 10px; margin-top: 8px; }
    .file-item { display: flex; align-items: center; gap: 8px; background: #0f172a; padding: 8px 10px; border-radius: 8px; border: 1px solid #334155; cursor: pointer; }
    .file-item:hover { border-color: var(--accent); }
    .file-item input { accent-color: var(--accent); }
    button { padding: 10px 18px; border-radius: 8px; border: none; background: var(--accent); color: #0f172a; font-weight: 600; cursor: pointer; }
    button:disabled { opacity: 0.6; cursor: not-allowed; }
    .actions { display: flex; gap: 10px; align-items: center; margin-top: 10px; }
    .status { font-size: 0.9rem; color: #94a3b8; }
    .status.running { color: var(--accent); }
    .status.done { color: var(--success); }
    .status.error { color: #ef4444; }
    .logs { background: #0b1120; border: 1px solid #1f2937; border-radius: 10px; padding: 16px; height: 420px; overflow: auto; white-space: pre-wrap; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace; font-size: 0.85rem; line-height: 1.6; }
    .log-line { border-bottom: 1px solid #132032; padding: 2px 0; }
    .tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; margin-right: 6px; }
    .tag-kimi { background: rgba(56,189,248,0.15); color: #7dd3fc; }
    .tag-claude { background: rgba(168,85,247,0.15); color: #d8b4fe; }
    .tag-info { background: rgba(148,163,184,0.15); color: #cbd5e1; }
    .empty { color: #64748b; text-align: center; padding: 40px 0; }
  </style>
</head>
<body>
  <div class="container">
    <h1>🏢 公司数据审读调度台</h1>
    <div class="subtitle">选择 JSON 文件，配置任务，自动运行 Kimi ↔ Claude 审读修复循环</div>

    <div class="card">
      <div class="row">
        <div class="col">
          <label for="task">任务描述</label>
          <textarea id="task" placeholder="例如：检查语病、数据一致性和融资信息完整性">检查语病和数据一致性</textarea>
        </div>
        <div class="col" style="flex:0.5; min-width:180px;">
          <label for="maxRounds">每批次最大轮次</label>
          <input id="maxRounds" type="number" min="1" max="10" value="3">
          <div class="checkbox">
            <input type="checkbox" id="verbose">
            <label for="verbose" style="margin:0;">显示详细事件流</label>
          </div>
        </div>
      </div>

      <label style="margin-top:12px;">选择文件（当前目录下的 JSON）</label>
      <div class="file-list" id="fileList">
        {% for f in files %}
        <label class="file-item">
          <input type="checkbox" class="file-check" value="{{ f }}">
          <span>{{ f }}</span>
        </label>
        {% endfor %}
      </div>

      <div class="actions">
        <button id="btnRun">▶ 开始执行</button>
        <button id="btnSelectAll" type="button">全选</button>
        <button id="btnClear" type="button">清空</button>
        <button id="btnReset" type="button" style="background:#334155;color:#e2e8f0">清除状态</button>
        <span class="status" id="status">就绪</span>
      </div>
    </div>

    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
        <strong>实时日志</strong>
        <button id="btnClearLog" type="button" style="background:#334155;color:#e2e8f0">清空日志</button>
      </div>
      <div class="logs" id="logs"><div class="empty">点击“开始执行”后日志将显示在这里</div></div>
    </div>
  </div>

  <script>
    const btnRun = document.getElementById('btnRun');
    const btnSelectAll = document.getElementById('btnSelectAll');
    const btnClear = document.getElementById('btnClear');
    const btnClearLog = document.getElementById('btnClearLog');
    const status = document.getElementById('status');
    const logs = document.getElementById('logs');

    function clearLogs() {
      logs.innerHTML = '<div class="empty">等待执行...</div>';
    }
    btnClearLog.addEventListener('click', clearLogs);

    btnSelectAll.addEventListener('click', () => {
      document.querySelectorAll('.file-check').forEach(c => c.checked = true);
    });
    btnClear.addEventListener('click', () => {
      document.querySelectorAll('.file-check').forEach(c => c.checked = false);
    });
    document.getElementById('btnReset').addEventListener('click', async () => {
      if (!confirm('确定要清除 .audit_state.json 和 audit_output 吗？')) return;
      const resp = await fetch('/reset', { method: 'POST' });
      const data = await resp.json();
      alert(data.message || data.error);
      status.textContent = '已重置，请刷新页面';
      status.className = 'status';
    });

    function appendLog(raw) {
      if (logs.querySelector('.empty')) logs.innerHTML = '';
      const div = document.createElement('div');
      div.className = 'log-line';
      let tag = 'INFO';
      let cls = 'tag-info';
      if (raw.includes('[Kimi]') || raw.includes('KimiClient')) { tag = 'KIMI'; cls = 'tag-kimi'; }
      else if (raw.includes('[Claude]')) { tag = 'CLAUDE'; cls = 'tag-claude'; }
      div.innerHTML = '<span class="tag ' + cls + '">' + tag + '</span>' + escapeHtml(raw);
      logs.appendChild(div);
      logs.scrollTop = logs.scrollHeight;
    }

    function escapeHtml(text) {
      const div = document.createElement('div');
      div.textContent = text;
      return div.innerHTML;
    }

    btnRun.addEventListener('click', async () => {
      const files = Array.from(document.querySelectorAll('.file-check:checked')).map(c => c.value);
      if (files.length === 0) { alert('请至少选择一个 JSON 文件'); return; }
      const task = document.getElementById('task').value.trim();
      const maxRounds = parseInt(document.getElementById('maxRounds').value, 10) || 3;
      const verbose = document.getElementById('verbose').checked;

      btnRun.disabled = true;
      status.textContent = '正在连接...';
      status.className = 'status running';
      clearLogs();

      try {
        const resp = await fetch('/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ files, task, max_rounds: maxRounds, verbose })
        });
        const data = await resp.json();
        if (data.error) {
          status.textContent = '启动失败：' + data.error;
          status.className = 'status error';
          btnRun.disabled = false;
          return;
        }
        const jobId = data.job_id;
        status.textContent = '运行中（Job ' + jobId + '）...';

        const es = new EventSource('/stream?job_id=' + encodeURIComponent(jobId));
        es.onmessage = (e) => {
          const obj = JSON.parse(e.data);
          if (obj.line !== undefined) appendLog(obj.line);
          if (obj.done) {
            es.close();
            status.textContent = '已完成';
            status.className = 'status done';
            btnRun.disabled = false;
          }
          if (obj.error) {
            es.close();
            status.textContent = '出错：' + obj.error;
            status.className = 'status error';
            btnRun.disabled = false;
          }
        };
        es.onerror = () => {
          es.close();
          status.textContent = '连接断开';
          status.className = 'status error';
          btnRun.disabled = false;
        };
      } catch (e) {
        status.textContent = '请求失败：' + e.message;
        status.className = 'status error';
        btnRun.disabled = false;
      }
    });
  </script>
</body>
</html>
"""

# In-memory job storage
jobs = {}


def discover_json_files():
    return sorted([f.name for f in WORK_DIR.iterdir() if f.is_file() and f.suffix.lower() == ".json" and not f.name.startswith(".")])


@app.route("/")
def index():
    files = discover_json_files()
    return render_template_string(HTML, files=files)


@app.route("/run", methods=["POST"])
def run_job():
    data = request.get_json(force=True)
    files = data.get("files", [])
    task = data.get("task", "")
    max_rounds = data.get("max_rounds", 3)
    verbose = data.get("verbose", False)

    if not files:
        return {"error": "No files selected"}, 400
    if not task:
        return {"error": "Task is empty"}, 400

    job_id = f"job_{len(jobs)+1}"
    log_queue = queue.Queue()
    jobs[job_id] = {"queue": log_queue, "done": False, "error": None}

    def target():
        try:
            cmd = [
                sys.executable,
                str(ORCHESTRATOR),
                "--files",
                *files,
                "--task",
                task,
                "--max-rounds",
                str(max_rounds),
            ]
            if verbose:
                cmd.append("--verbose")

            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=str(WORK_DIR),
                text=True,
                bufsize=1,
            )

            for line in process.stdout:
                log_queue.put(line.rstrip("\n"))
            process.stdout.close()
            returncode = process.wait()

            if returncode != 0:
                jobs[job_id]["error"] = f"Process exited with code {returncode}"
            jobs[job_id]["done"] = True
            log_queue.put(None)  # sentinel
        except Exception as e:
            jobs[job_id]["error"] = str(e)
            jobs[job_id]["done"] = True
            log_queue.put(None)

    threading.Thread(target=target, daemon=True).start()
    return {"job_id": job_id}


@app.route("/reset", methods=["POST"])
def reset_state():
    try:
        state_file = WORK_DIR / ".audit_state.json"
        output_dir = WORK_DIR / "audit_output"
        if state_file.exists():
            state_file.unlink()
        if output_dir.exists():
            import shutil
            shutil.rmtree(output_dir)
        return {"message": "状态已清除，audit_output 已删除"}
    except Exception as e:
        return {"error": str(e)}, 500


@app.route("/stream")
def stream():
    job_id = request.args.get("job_id", "")
    job = jobs.get(job_id)
    if not job:
        return {"error": "Job not found"}, 404

    def generate():
        q = job["queue"]
        while True:
            try:
                line = q.get(timeout=1)
            except queue.Empty:
                if job["done"]:
                    if job.get("error"):
                        yield f"data: {json.dumps({'error': job['error']})}\n\n"
                    else:
                        yield f"data: {json.dumps({'done': True})}\n\n"
                    break
                continue

            if line is None:
                if job.get("error"):
                    yield f"data: {json.dumps({'error': job['error']})}\n\n"
                else:
                    yield f"data: {json.dumps({'done': True})}\n\n"
                break

            yield f"data: {json.dumps({'line': line})}\n\n"

    return Response(generate(), mimetype="text/event-stream")


if __name__ == "__main__":
    print(f"Starting web UI for work dir: {WORK_DIR}")
    print(f"Open http://127.0.0.1:8080 in your browser")
    app.run(host="127.0.0.1", port=8080, debug=False, threaded=True)
