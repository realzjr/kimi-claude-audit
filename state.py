"""State management for the audit orchestrator."""
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

STATE_FILE = ".audit_state.json"


def load_state(work_dir: str) -> Dict[str, Any]:
    path = os.path.join(work_dir, STATE_FILE)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(work_dir: str, state: Dict[str, Any]) -> None:
    path = os.path.join(work_dir, STATE_FILE)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def init_state(work_dir: str, files: List[str], task_description: str) -> Dict[str, Any]:
    # Sort files into batches by size
    file_sizes = []
    for fn in files:
        p = os.path.join(work_dir, fn)
        try:
            size = os.path.getsize(p)
        except Exception:
            size = 0
        file_sizes.append((fn, size))
    file_sizes.sort(key=lambda x: -x[1])

    # Heuristic batching: large files alone or in pairs, small files grouped
    batches = []
    current_batch = []
    current_size = 0
    threshold = 30000  # ~30KB per batch target

    for fn, size in file_sizes:
        if size > threshold:
            if current_batch:
                batches.append(current_batch)
                current_batch = []
                current_size = 0
            batches.append([fn])
        else:
            if current_size + size > threshold and current_batch:
                batches.append(current_batch)
                current_batch = []
                current_size = 0
            current_batch.append(fn)
            current_size += size
    if current_batch:
        batches.append(current_batch)

    state = {
        "task_description": task_description,
        "batches": batches,
        "current_batch_idx": 0,
        "current_round": 1,
        "phase": "kimi_audit",  # kimi_audit -> claude_fix -> kimi_review -> done
        "history": [],  # list of round results
        "created_at": datetime.now().isoformat(),
        "updated_at": datetime.now().isoformat(),
    }
    save_state(work_dir, state)
    return state


def next_phase(state: Dict[str, Any]) -> str:
    phase = state.get("phase", "kimi_audit")
    if phase == "kimi_audit":
        return "claude_fix"
    elif phase == "claude_fix":
        return "kimi_review"
    elif phase == "kimi_review":
        return "kimi_audit"  # start next round
    return "kimi_audit"


def advance_state(work_dir: str, state: Dict[str, Any], round_summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    phase = state.get("phase", "kimi_audit")
    batches = state["batches"]
    batch_idx = state["current_batch_idx"]
    round_num = state["current_round"]

    if phase == "kimi_review":
        # After review, decide if batch converged
        converged = False
        if round_summary:
            issues = round_summary.get("issues", [])
            regressions = round_summary.get("regressions", [])
            converged = len(issues) == 0 and len(regressions) == 0

        if converged:
            batch_idx += 1
            round_num = 1
            phase = "kimi_audit"
        else:
            round_num += 1
            phase = "kimi_audit"

        if batch_idx >= len(batches):
            phase = "done"

    else:
        phase = next_phase(state)

    state["phase"] = phase
    state["current_batch_idx"] = batch_idx
    state["current_round"] = round_num
    state["updated_at"] = datetime.now().isoformat()

    if round_summary:
        state["history"].append(round_summary)

    save_state(work_dir, state)
    return state
