#!/usr/bin/env python3
"""Orchestrator for automated Kimi-Claude company data audit loop."""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime

import claude_client
import kimi_client
import state

WORK_DIR = "/Users/a123/Downloads/新建公司/output/tracks_json"
OUTPUT_DIR = os.path.join(WORK_DIR, "audit_output")
SKILL_PATH = os.path.join(os.path.dirname(__file__), "skill.md")


def load_skill() -> str:
    with open(SKILL_PATH, "r", encoding="utf-8") as f:
        return f.read()


def ensure_output_dir() -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)


def build_kimi_audit_prompt(skill: str, files: list, task_description: str, round_num: int, report_path: str) -> str:
    file_list = "\n".join([f"- {fn}" for fn in files])
    return f"""你正在执行《公司数据核查协作手册》中的 Phase 3 审读任务（第 {round_num} 轮）。

## 你的角色
你是 **Kimi（审稿人）**。请逐字通读所有公司档案，按 skill 中的维度标记问题，并主动使用 SearchWeb 联网验证存疑数据。

## 任务说明
{task_description}

## 需要审读的文件
{file_list}

## 协作手册核心内容（摘要）
{skill}

## 本轮要求
1. 使用 ReadFile 工具读取以上每个 JSON 文件的全部内容。
2. 逐条审读所有公司档案，重点检查：
   - 语言质量（GLUE、TRUNCATION、DUPLICATE、MISSING_SUBJECT、TEMPLATE_RESIDUE、SYNTAX）
   - 数据一致性（CURRENCY_MISMATCH、DATA_MISMATCH、DATE_PARADOX、TRACK_MISMATCH）
   - 内容完整性（INCOMPLETE）
3. 对存疑数据**必须**使用 SearchWeb 工具联网验证，不猜测。
4. 输出一份**结构化审读报告**（JSON 格式），并使用 WriteFile 工具保存到以下路径：
   `{report_path}`

审读报告 JSON schema：
{{
  "round": {round_num},
  "summary": {{ "total_companies": 15, "issues": 4, "regressions": 0 }},
  "issues": [
    {{
      "company": "公司名",
      "severity": "high/medium/low",
      "category": "TRUNCATION",
      "field": "founders[0].background",
      "description": "背景以'京）科技有限公司'开头，明显截断",
      "suggested_fix": "补全为'北京XX（北京）科技有限公司'",
      "action": "auto_fixable"
    }}
  ],
  "verified_fixes": [{{ "company": "...", "fix": "...", "status": "OK/REGRESSED/MODIFIED" }}],
  "web_search_results": [{{ "query": "...", "result": "...", "source": "..." }}]
}}

action 取值：auto_fixable / needs_web_search / needs_enrichment / no_action

注意：
- 报告中 issues 必须具体、可定位。
- 所有联网验证结果必须附来源链接，放入 web_search_results。
- 如果本轮是复查轮次，请重点检查上一轮的问题是否真正修复。
- **除了保存报告文件外，不要输出任何额外解释文字。**
"""


def build_claude_fix_prompt(skill: str, files: list, report_path: str, changes_path: str) -> str:
    return f"""你正在执行《公司数据核查协作手册》中的 Phase 3 修复任务。

## 你的角色
你是 **Claude（工程师）**。请根据 Kimi 的审读报告，使用 WriteFile/StrReplaceFile/Shell 等工具直接修复数据文件，然后使用 WriteFile 工具输出变更清单到指定文件。

## 需要处理的文件
{chr(10).join(['- ' + f for f in files])}

## 审读报告路径
{report_path}

## 变更清单输出路径
{changes_path}

## 操作要求
1. 读取上述审读报告（JSON）。
2. 逐条处理 issues：直接修改对应 JSON 文件中的文本/数据。
3. 格式校验：确保所有修改后的 JSON 文件仍然可解析。
4. 反回退检查：确认之前轮次修复的项未被新改动破坏。
5. 使用 WriteFile 工具将变更清单保存为 Markdown 文件：{changes_path}

变更清单应包含：
- 逐条 issue 的处理结果
- 批量修复脚本的说明
- 格式校验结论
- 反回退检查结论

{skill}

注意：**除了执行修复和保存变更清单外，不要输出任何额外解释文字。**
"""


def build_kimi_review_prompt(skill: str, files: list, changes_path: str, prev_report_path: str, report_path: str) -> str:
    return f"""你正在执行《公司数据核查协作手册》中的 Phase 3 复查任务。

## 你的角色
你是 **Kimi（审稿人）**。请复查 Claude 修复后的文件，确认上一轮问题是否已修复、是否引入新问题、之前修复是否仍然有效。

## 需要复查的文件
{chr(10).join(['- ' + f for f in files])}

## 参考文件
- 上一轮审读报告：{prev_report_path}
- Claude 变更清单：{changes_path}

## 操作要求
1. 使用 ReadFile 工具重新读取修复后的文件。
2. 对照上一轮审读报告的 issues，逐条确认是否已修复。
3. 检查修复是否引入了新问题（语病、数据错位、格式损坏等）。
4. 检查之前轮次的修复是否仍然有效（反回退）。
5. **无论是否还有问题，都必须输出一份完整的结构化审读报告（JSON），并使用 WriteFile 工具保存到：**
   `{report_path}`

如果全部问题已清零且零回退，请在报告的 summary 中写："审读通过": true，issues 留空数组。

{skill}

注意：**除了保存复查报告外，不要输出任何额外解释文字。**
"""


async def run_kimi_audit(batch_idx: int, round_num: int, files: list, task_description: str, skill: str, verbose: bool = False) -> str:
    report_path = os.path.join(OUTPUT_DIR, f"audit-report-batch{batch_idx}-round{round_num}.json")
    prompt = build_kimi_audit_prompt(skill, files, task_description, round_num, report_path)

    client = kimi_client.KimiWebClient(work_dir=WORK_DIR)
    client.start()
    try:
        result = await client.run_prompt(prompt, timeout_seconds=300, verbose=verbose)
        if os.path.exists(report_path):
            print(f"[Kimi] Audit report saved -> {report_path}")
        else:
            print(f"[Kimi] Warning: report file not created at {report_path}")
            fallback = report_path.replace(".json", ".txt")
            with open(fallback, "w", encoding="utf-8") as f:
                f.write(result.get("text", ""))
            print(f"[Kimi] Fallback text saved -> {fallback}")
        return report_path
    finally:
        client.stop()


def run_claude_fix(batch_idx: int, round_num: int, files: list, report_path: str, skill: str) -> str:
    changes_path = os.path.join(OUTPUT_DIR, f"changes-batch{batch_idx}-round{round_num}.md")
    prompt = build_claude_fix_prompt(skill, files, report_path, changes_path)
    print(f"[Claude] Starting fix for batch {batch_idx} round {round_num}...")
    output = claude_client.run_claude(prompt, work_dir=WORK_DIR, timeout_seconds=600)
    # Fallback: if Claude didn't use WriteFile, write its text output ourselves
    if not os.path.exists(changes_path):
        with open(changes_path, "w", encoding="utf-8") as f:
            f.write(output)
    print(f"[Claude] Fix complete -> {changes_path}")
    return changes_path


async def run_kimi_review(batch_idx: int, round_num: int, files: list, changes_path: str, prev_report_path: str, skill: str, verbose: bool = False) -> str:
    report_path = os.path.join(OUTPUT_DIR, f"audit-report-batch{batch_idx}-review-round{round_num}.json")
    prompt = build_kimi_review_prompt(skill, files, changes_path, prev_report_path, report_path)

    client = kimi_client.KimiWebClient(work_dir=WORK_DIR)
    client.start()
    try:
        result = await client.run_prompt(prompt, timeout_seconds=300, verbose=verbose)
        if os.path.exists(report_path):
            print(f"[Kimi] Review report saved -> {report_path}")
        else:
            print(f"[Kimi] Warning: review report file not created at {report_path}")
            fallback = report_path.replace(".json", ".txt")
            with open(fallback, "w", encoding="utf-8") as f:
                f.write(result.get("text", ""))
            print(f"[Kimi] Fallback text saved -> {fallback}")
        return report_path
    finally:
        client.stop()


def summarize_report(report_path: str) -> dict:
    """Load Kimi report and return summary for state machine."""
    try:
        with open(report_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        issues = data.get("issues", [])
        regressions = [r for r in data.get("verified_fixes", []) if r.get("status") == "REGRESSED"]
        text_pass = data.get("summary", {}).get("审读通过", False) or "审读通过" in json.dumps(data, ensure_ascii=False)
        return {"issues": issues, "regressions": regressions, "pass": len(issues) == 0 and len(regressions) == 0 and text_pass}
    except Exception as e:
        print(f"[State] Failed to parse report {report_path}: {e}")
        return {"issues": [], "regressions": [], "pass": False}


async def main():
    parser = argparse.ArgumentParser(description="Company data audit orchestrator")
    parser.add_argument("--files", nargs="+", required=True, help="JSON files to process")
    parser.add_argument("--task", required=True, help="Task description")
    parser.add_argument("--max-rounds", type=int, default=3, help="Max rounds per batch")
    parser.add_argument("--verbose", action="store_true", help="Print detailed agent progress")
    args = parser.parse_args()

    ensure_output_dir()
    skill = load_skill()

    st = state.load_state(WORK_DIR)
    if not st or st.get("task_description") != args.task or st.get("batches") is None:
        st = state.init_state(WORK_DIR, args.files, args.task)

    print(f"[Orchestrator] State loaded. Batches: {len(st['batches'])}, Current: batch {st['current_batch_idx']}, phase={st['phase']}, round={st['current_round']}")

    while st["phase"] != "done":
        batch_idx = st["current_batch_idx"]
        round_num = st["current_round"]
        phase = st["phase"]
        files = st["batches"][batch_idx]

        if round_num > args.max_rounds:
            print(f"[Orchestrator] Max rounds reached for batch {batch_idx}. Moving to next batch.")
            st = state.advance_state(WORK_DIR, st, {"issues": [], "regressions": [], "pass": True})
            continue

        print(f"\n{'='*60}")
        print(f"Batch {batch_idx} / Round {round_num} / Phase: {phase}")
        print(f"Files: {files}")
        print(f"{'='*60}")

        if phase == "kimi_audit":
            report_path = await run_kimi_audit(batch_idx, round_num, files, args.task, skill)
            st = state.advance_state(WORK_DIR, st)

        elif phase == "claude_fix":
            report_path = os.path.join(OUTPUT_DIR, f"audit-report-batch{batch_idx}-round{round_num}.json")
            changes_path = run_claude_fix(batch_idx, round_num, files, report_path, skill)
            st = state.advance_state(WORK_DIR, st)

        elif phase == "kimi_review":
            prev_report = os.path.join(OUTPUT_DIR, f"audit-report-batch{batch_idx}-round{round_num}.json")
            changes_path = os.path.join(OUTPUT_DIR, f"changes-batch{batch_idx}-round{round_num}.md")
            report_path = await run_kimi_review(batch_idx, round_num, files, changes_path, prev_report, skill)
            summary = summarize_report(report_path)
            st = state.advance_state(WORK_DIR, st, summary)

        else:
            raise ValueError(f"Unknown phase: {phase}")

    print("\n[Orchestrator] All batches done. Output directory:", OUTPUT_DIR)


if __name__ == "__main__":
    asyncio.run(main())
