"""Kimi Code CLI web client with websocket streaming."""
import asyncio
import json
import os
import shutil
import signal
import subprocess
import time
import uuid
from typing import Any, Dict, List, Optional

import requests
import websockets

KIMI_BIN = "/Users/a123/Library/Application Support/Code/User/globalStorage/moonshot-ai.kimi-code/bin/kimi/kimi"
KIMI_CONFIG = os.path.expanduser("~/.kimi/config.toml")
KIMI_CONFIG_BAK = os.path.expanduser("~/.kimi/config.toml.bak.orchestrator")


def _enable_yolo() -> None:
    if os.path.exists(KIMI_CONFIG):
        shutil.copy2(KIMI_CONFIG, KIMI_CONFIG_BAK)
        with open(KIMI_CONFIG, "r", encoding="utf-8") as f:
            content = f.read()
        content = content.replace("default_yolo = false", "default_yolo = true")
        if "default_yolo" not in content:
            content = "default_yolo = true\n" + content
        with open(KIMI_CONFIG, "w", encoding="utf-8") as f:
            f.write(content)


def _restore_config() -> None:
    if os.path.exists(KIMI_CONFIG_BAK):
        shutil.copy2(KIMI_CONFIG_BAK, KIMI_CONFIG)
        os.remove(KIMI_CONFIG_BAK)


class KimiWebClient:
    def __init__(self, port: int = 0, work_dir: str = "."):
        self.port = port or self._find_free_port()
        self.work_dir = work_dir
        self.web_url = f"http://127.0.0.1:{self.port}"
        self.ws_url = f"ws://127.0.0.1:{self.port}"
        self.proc: Optional[subprocess.Popen] = None
        self.session_id: Optional[str] = None
        self._config_restored = False

    @staticmethod
    def _find_free_port() -> int:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def start(self) -> None:
        _enable_yolo()
        self._config_restored = False
        # Register atexit / signal handlers to ensure config restore
        import atexit
        atexit.register(self.stop)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._signal_handler)

        self.proc = subprocess.Popen(
            [KIMI_BIN, "web", "--port", str(self.port), "--no-open", "--dangerously-omit-auth"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/tmp",
        )
        for _ in range(30):
            try:
                r = requests.get(f"{self.web_url}/healthz", timeout=1)
                if r.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            self.stop()
            raise RuntimeError("kimi web failed to start")

    def _signal_handler(self, signum, frame):
        self.stop()
        raise SystemExit(0)

    def stop(self) -> None:
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)
            self.proc = None
        if not self._config_restored:
            _restore_config()
            self._config_restored = True

    def create_session(self) -> str:
        r = requests.post(f"{self.web_url}/api/sessions/", json={"work_dir": self.work_dir})
        r.raise_for_status()
        self.session_id = r.json()["session_id"]
        return self.session_id

    async def run_prompt(
        self,
        prompt: str,
        system_hint: str = "",
        timeout_seconds: int = 300,
        max_events: int = 5000,
        verbose: bool = False,
    ) -> Dict[str, Any]:
        if not self.session_id:
            self.create_session()
        assert self.session_id

        uri = f"{self.ws_url}/api/sessions/{self.session_id}/stream"
        full_prompt = f"{system_hint}\n\n{prompt}".strip() if system_hint else prompt

        text_parts: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        tool_results: List[Dict[str, Any]] = []
        events_log: List[Dict[str, Any]] = []

        async with websockets.connect(uri) as ws:
            init_id = str(uuid.uuid4())
            await ws.send(json.dumps({
                "jsonrpc": "2.0",
                "method": "initialize",
                "id": init_id,
                "params": {
                    "protocol_version": "1.9",
                    "client": {"name": "orchestrator", "version": "0.1"},
                    "capabilities": {"supports_question": True, "supports_plan_mode": True},
                },
            }))
            await asyncio.wait_for(ws.recv(), timeout=10)

            plan_id = str(uuid.uuid4())
            await ws.send(json.dumps({
                "jsonrpc": "2.0",
                "method": "set_plan_mode",
                "id": plan_id,
                "params": {"enabled": False},
            }))
            await asyncio.wait_for(ws.recv(), timeout=10)

            prompt_id = str(uuid.uuid4())
            await ws.send(json.dumps({
                "jsonrpc": "2.0",
                "method": "prompt",
                "id": prompt_id,
                "params": {"user_input": full_prompt},
            }))

            start = time.time()
            event_count = 0
            turn_ended = False
            last_event_type = None

            while event_count < max_events and (time.time() - start) < timeout_seconds:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=30)
                except asyncio.TimeoutError:
                    if verbose:
                        print(f"[KimiClient] ws.recv timeout after {event_count} events")
                    break

                data = json.loads(msg)
                event_count += 1

                if data.get("method") == "event":
                    evt = data.get("params", {})
                    events_log.append(evt)
                    kind = evt.get("type")
                    last_event_type = kind
                    if kind == "ContentPart":
                        text_parts.append(evt.get("payload", {}).get("text", ""))
                    elif kind == "ToolCall":
                        tool_calls.append(evt.get("payload", {}))
                    elif kind == "ToolResult":
                        tool_results.append(evt.get("payload", {}))
                        if verbose:
                            print(f"[KimiClient] ToolResult: {json.dumps(evt.get('payload', {}), ensure_ascii=False, indent=2)[:300]}")
                    elif kind == "TurnEnd":
                        turn_ended = True
                        if verbose:
                            print(f"[KimiClient] TurnEnd at event {event_count}")
                        break
                    elif kind == "StepEnd":
                        if verbose:
                            print(f"[KimiClient] StepEnd at event {event_count}")
                elif data.get("method") == "request":
                    req = data.get("params", {})
                    if req.get("type") == "ApprovalRequest":
                        payload = req.get("payload", {})
                        if verbose:
                            print(f"[KimiClient] ApprovalRequest (unexpected in yolo): {payload.get('action')}")
                        await ws.send(json.dumps({
                            "jsonrpc": "2.0",
                            "method": "approval_response",
                            "id": str(uuid.uuid4()),
                            "params": {
                                "request_id": payload.get("id"),
                                "approved": True,
                                "message": "Approved by orchestrator",
                            },
                        }))
                elif "result" in data:
                    pass
                else:
                    if verbose:
                        print(f"[KimiClient] other msg: {list(data.keys())}")

        if verbose:
            print(f"[KimiClient] Done. events={event_count}, turn_ended={turn_ended}, last_event={last_event_type}, duration={time.time()-start:.1f}s")
        return {
            "text": "".join(text_parts),
            "tool_calls": tool_calls,
            "tool_results": tool_results,
            "events_count": event_count,
            "turn_ended": turn_ended,
            "duration_seconds": time.time() - start,
            "events_log": events_log,
        }
