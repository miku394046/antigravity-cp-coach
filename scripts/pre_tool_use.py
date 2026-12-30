"""PreToolUse lifecycle hook for cp-coach.

Conversation-scoped:
- Completely NO-OP ({}) for any conversation not activated for cp-coach.
- Inside an active cp-coach conversation ONLY:
  - Hard-denies all file-writing / code-editing tools so the AI can never write solution code.
  - Restricts `run_command` to clean invocations of `cp_coach.py` only (quote-aware so math
    symbols like `n <= 2e5` inside `--takeaway "..."` are safe while shell chaining/redirection
    is strictly blocked).
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

from coach_core import get_session, load_store

WRITE_TOOLS = {
    "write_file",
    "write_to_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "patch_file",
    "create_file",
    "delete_file",
}

ALLOWED_CMD_RE = re.compile(
    r'^\s*(?:python(?:\.exe)?|py(?:\.exe)?)\s+(?:-X\s+utf8\s+)?["\']?[^"\']*cp_coach\.py["\']?\s+'
    r"(?:bind|start|review-start|pause|resume|timer|status|hint|ac|review-pass|giveup|mark|rate|cancel|exit|note|review|log)(?:\s|$)",
    re.IGNORECASE,
)


def _has_unsafe_shell_syntax(cmd: str) -> bool:
    """Reject newlines, backticks, subshells, and unquoted shell operators."""
    if any(ch in cmd for ch in ("\r", "\n", "`")):
        return True
    if "$(" in cmd:
        return True

    in_single = False
    in_double = False
    for ch in cmd:
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if not in_single and not in_double and ch in ";&|<>":
            return True

    # Reject unbalanced quotes
    return in_single or in_double


def _out(payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    sys.stdout.buffer.write(raw.encode("utf-8"))
    sys.stdout.buffer.flush()


def _extract_command(args: dict[str, Any]) -> str:
    for key in ("CommandLine", "commandLine", "command", "cmd"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    return ""


def main() -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
        if not raw:
            _out({})
            return 0
        payload = json.loads(raw)
    except Exception:
        _out({})
        return 0

    conv_id = str(payload.get("conversationId") or "").strip()
    if not conv_id:
        _out({})
        return 0

    # CRITICAL ISOLATION: Pass through immediately for all non-CP conversations.
    store = load_store()
    sess = get_session(store, conv_id)
    if not sess:
        _out({})
        return 0

    tool_call = payload.get("toolCall") or {}
    tool_name = str(tool_call.get("name") or "").lower()
    args = tool_call.get("args") or {}

    if tool_name in WRITE_TOOLS:
        _out(
            {
                "decision": "deny",
                "reason": (
                    "🚫 【算竞刷题模式硬拦截】当前会话已启用算竞刷题助手，严禁 AI 编写或修改任何代码文件！"
                    "（如需恢复正常开发，请发 `!cp exit` 或另开一个普通会话）"
                ),
            }
        )
        return 0

    if tool_name == "run_command":
        cmd = _extract_command(args)
        if _has_unsafe_shell_syntax(cmd) or not ALLOWED_CMD_RE.match(cmd):
            _out(
                {
                    "decision": "deny",
                    "reason": (
                        "🚫 【算竞刷题模式硬拦截】刷题会话中仅允许调用 cp_coach.py 管理计时与战绩，"
                        "禁止执行其他终端命令（防绕过写代码/代跑）。"
                    ),
                }
            )
            return 0

    _out({"decision": "allow"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
