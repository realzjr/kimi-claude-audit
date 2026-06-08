"""Claude Code CLI wrapper for the audit orchestrator.

Calls `claude -p` in non-interactive mode. Prompt is piped via stdin
to avoid OS argument-length limits (the full SKILL.md + file list can
exceed 200 KB when combined with large audit reports).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Optional

CLAUDE_BIN = "claude"

# Maximum retries on transient failures (timeout, API errors)
MAX_RETRIES = 2
RETRY_DELAY_SECONDS = 5


def _find_claude() -> str:
    """Resolve full path to the claude binary."""
    from shutil import which
    path = which(CLAUDE_BIN)
    if path:
        return path
    # Common macOS install locations
    for candidate in [
        os.path.expanduser("~/.npm-global/bin/claude"),
        "/usr/local/bin/claude",
        "/opt/homebrew/bin/claude",
    ]:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError(
        f"claude CLI not found. Install with: npm install -g @anthropic-ai/claude-code"
    )


def run_claude(
    prompt: str,
    work_dir: str,
    system_hint: str = "",
    timeout_seconds: int = 600,
    verbose: bool = False,
) -> str:
    """Run Claude Code in non-interactive mode.

    Args:
        prompt: The task prompt to send.
        work_dir: Working directory; Claude gets --add-dir access.
        system_hint: Optional system-level prefix prepended to the prompt.
        timeout_seconds: Hard wall-clock timeout for the subprocess.
        verbose: If True, print progress/debug info to stderr.

    Returns:
        The text result from Claude (plain string).

    Raises:
        RuntimeError: If Claude returns an error after all retries.
        FileNotFoundError: If the claude binary is not found.
    """
    claude_path = _find_claude()
    full_prompt = f"{system_hint}\n\n{prompt}".strip() if system_hint else prompt

    # Write prompt to a temp file so we can pass it via stdin.
    # This avoids OS argument-length limits (~256 KB on macOS).
    prompt_file = None
    last_error = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            # Write prompt to temp file for piping
            prompt_file = tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", delete=False, encoding="utf-8"
            )
            prompt_file.write(full_prompt)
            prompt_file.close()

            cmd = [
                claude_path,
                "--dangerously-skip-permissions",
                "--add-dir", work_dir,
                "--output-format", "json",
                "-p", "-",  # read prompt from stdin
            ]

            if verbose:
                print(f"[Claude] Attempt {attempt}/{MAX_RETRIES}, timeout={timeout_seconds}s", file=sys.stderr)

            with open(prompt_file.name, "r", encoding="utf-8") as stdin_file:
                result = subprocess.run(
                    cmd,
                    stdin=stdin_file,
                    capture_output=True,
                    text=True,
                    cwd=work_dir,
                    timeout=timeout_seconds,
                )

            # Parse JSON output
            try:
                data = json.loads(result.stdout)
                is_error = data.get("is_error", False)
                text = data.get("result", "")
                cost = data.get("total_cost_usd", 0)
                turns = data.get("num_turns", 0)
                duration = data.get("duration_ms", 0)

                if verbose:
                    print(
                        f"[Claude] Done: {turns} turns, {duration/1000:.1f}s, ${cost:.4f}, "
                        f"error={is_error}",
                        file=sys.stderr,
                    )

                if is_error:
                    api_status = data.get("api_error_status")
                    # Retry on server-side errors (5xx, rate limit)
                    if api_status and api_status >= 500 and attempt < MAX_RETRIES:
                        last_error = f"API error {api_status}: {text[:200]}"
                        if verbose:
                            print(f"[Claude] Retryable error: {last_error}", file=sys.stderr)
                        time.sleep(RETRY_DELAY_SECONDS)
                        continue
                    if api_status == 429 and attempt < MAX_RETRIES:
                        last_error = f"Rate limited: {text[:200]}"
                        if verbose:
                            print(f"[Claude] Rate limited, retrying...", file=sys.stderr)
                        time.sleep(RETRY_DELAY_SECONDS * 2)
                        continue
                    raise RuntimeError(f"Claude returned error: {text[:500]}")

                return text

            except json.JSONDecodeError:
                # Fallback: if JSON parsing fails, return raw stdout
                if verbose:
                    print(f"[Claude] JSON parse failed, returning raw output", file=sys.stderr)
                if result.returncode != 0:
                    raise RuntimeError(
                        f"Claude failed (exit {result.returncode}): "
                        f"{result.stderr[:300]}"
                    )
                return result.stdout.strip()

        except subprocess.TimeoutExpired:
            last_error = f"Timeout after {timeout_seconds}s"
            if verbose:
                print(f"[Claude] {last_error}", file=sys.stderr)
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            raise RuntimeError(f"Claude timed out after {MAX_RETRIES} attempts ({timeout_seconds}s each)")

        except FileNotFoundError:
            raise  # Don't retry if binary not found

        except RuntimeError:
            raise  # Don't retry non-transient errors

        except Exception as e:
            last_error = str(e)
            if attempt < MAX_RETRIES:
                if verbose:
                    print(f"[Claude] Unexpected error: {last_error}, retrying...", file=sys.stderr)
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            raise RuntimeError(f"Claude failed after {MAX_RETRIES} attempts: {last_error}")

        finally:
            if prompt_file and os.path.exists(prompt_file.name):
                os.unlink(prompt_file.name)

    raise RuntimeError(f"Claude failed after {MAX_RETRIES} attempts: {last_error}")
