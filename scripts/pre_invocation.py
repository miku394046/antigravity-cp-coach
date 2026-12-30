"""PreInvocation lifecycle hook for cp-coach v1.2.

Conversation-scoped:
- Completely NO-OP ({}) for any conversation not activated for cp-coach
  (except explicit `!cp ...` commands, unmistakable OJ URL + start intent, or blind-review start).
- Universal difficulty-agnostic lock timer with custom per-problem duration (`锁25分钟` / `--lock 25`).
- Supports Pause / Resume synced with the floating desktop countdown HUD.
- Supports FSRS-inspired blind spaced-repetition review:
  - Anti-topic-clustering blind draw (`盲抽二刷` / `!cp review start`) with zero spoilers.
  - Self-cue playback on Tier 1 during review.
  - Code AC or Oral Walkthrough settlement (`!cp review-pass`) + 30s Feynman perturbation check.
  - Manual enrollment (`!cp mark`) & post-Feynman re-rating (`!cp rate`).
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from coach_core import (
    DEFAULT_LOCK_MIN,
    cancel_problem,
    clamp_lock_min,
    compute_problem_timing,
    deactivate_session,
    ensure_session,
    extract_url,
    format_status_text,
    get_session,
    is_known_oj_url,
    launch_timer_hud,
    load_store,
    manual_mark_review,
    parse_problem_name_from_url,
    pause_problem,
    resume_problem,
    save_store,
    start_blind_review,
    start_problem,
)
from review_store import (
    format_spoiler_safe_review_overview,
    normalize_fail_type,
    normalize_rating,
    rerating_last_review,
)

SCRIPT_PATH = str((Path(__file__).resolve().parent / "cp_coach.py")).replace("\\", "/")

ZERO_CODE_RULE = (
    "【绝对红线】\n"
    "1. 严禁输出任何代码、代码块（```）、伪代码、具体语法实现或可抄写的状态转移代码行。\n"
    "2. 严禁翻译题面（用户明确关闭了翻译豁免）。\n"
    "3. 严禁使用文件写入/编辑工具修改代码文件。"
)

EXIT_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+(?:exit|quit|stop|off)|退出刷题(?:模式)?|结束刷题(?:模式)?|关闭刷题(?:助手|模式)?|退出算竞(?:模式|助手)?|关闭算竞(?:模式|助手)?)\s*$",
    re.IGNORECASE,
)

PAUSE_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+pause|暂停|暂停计时|暂停倒计时|先暂停|暂停一下|暂停刷题)\s*[!！。.]?$",
    re.IGNORECASE,
)

RESUME_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+(?:resume|continue)|继续|恢复|恢复计时|恢复倒计时|继续计时|继续刷|继续刷题|回来了|我回来了)\s*[!！。.]?$",
    re.IGNORECASE,
)

TIMER_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+timer|打开倒计时|显示倒计时|开倒计时|打开计时器|显示计时器|倒计时窗口)\s*$",
    re.IGNORECASE,
)

STATUS_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+(?:status|stat|info)|状态|查看状态|刷题状态|战绩|查看战绩|剩余时间|还剩多久)\s*[？?]?\s*$",
    re.IGNORECASE,
)

REVIEW_LIST_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+review|二刷清单|查看二刷|今日二刷|到期二刷)\s*$",
    re.IGNORECASE,
)

LOG_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+(?:log|history)|刷题记录|查看刷题记录)\s*$",
    re.IGNORECASE,
)

REVIEW_START_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+(?:review[\s-]+start|review[\s-]+next)(?:\s+.*)?|(?:盲抽二刷|抽一道二刷|开始二刷|二刷盲抽)(?:.*)?)$",
    re.IGNORECASE,
)

REVIEW_PASS_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+review[\s-]+pass(?:\s+.*)?|(?:口胡通过|口胡验收|思路验收)(?:[\s:：,，].*)?)$",
    re.IGNORECASE,
)

MARK_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+mark(?:\s+.*)?|(?:加入二刷|标记二刷|收藏二刷)(?:[\s:：,，].*)?)$",
    re.IGNORECASE,
)

RATE_PATTERNS = re.compile(
    r"^[!！/]cp\s+rate\s+(\S+)\s*$",
    re.IGNORECASE,
)

CANCEL_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+cancel|取消当前题|取消这题|题号输错了)\s*$",
    re.IGNORECASE,
)

GIVEUP_PATTERNS = re.compile(
    r"^(?:[!！/]cp\s+giveup(?:\s+.*)?|(?:我)?(?:放弃|give\s*up)(?:这题|这道题)?(?:了)?)\s*$",
    re.IGNORECASE,
)

VERIFY_PREFIX_RE = re.compile(
    r"^(?:[!！/](?:verify|hack)|验假|查假|验思路|查思路|hack我|帮我hack)(?:[\s:：,，]|$)",
    re.IGNORECASE,
)

VERIFY_INLINE_RE = re.compile(
    r"(?:验假|查假|验思路|查思路|帮我看看(?:这个)?思路(?:对不对|有没有假|假不假)|帮我hack一下)",
    re.IGNORECASE,
)

AC_POSITIVE_RE = re.compile(
    r"^(?:[!！/]cp\s+ac(?:\s+.*)?|(?:我)?(?:已经)?(?:ac了|a了|过了|通过了|做出来了|切了|切掉了)(?:[!！。.\s].*)?)$",
    re.IGNORECASE,
)

AC_NEGATIVE_RE = re.compile(r"(?:怎么|为什么|为啥|没|不|无法|如何|？|\?)")

CP_START_RE = re.compile(r"^[!！/]cp\s+start(?:\s+(.+))?$", re.IGNORECASE)
CP_ON_RE = re.compile(r"^[!！/]cp\s+(?:on|bind|init)(?:\s+(.+))?$", re.IGNORECASE)

START_INTENT_RE = re.compile(
    r"(?:开始刷|开始做|开刷|开题|准备刷|准备做|我要刷|我来刷|刷这题|刷这道题|做这题|做这道题|开始这题|开始这道题|下一题)",
    re.IGNORECASE,
)

TOPIC_HINT_RE = re.compile(r"(?:专题|题单)[:：\s]*([^\s，。,.;；]+)")
LOCK_MIN_PATTERNS = [
    re.compile(r"--lock\s+(\d+)", re.IGNORECASE),
    re.compile(r"\block=(\d+)", re.IGNORECASE),
    re.compile(r"(?:锁|锁定|硬刚|倒计时)\s*(\d+)\s*(?:分钟|分|min|m)(?![a-zA-Z])", re.IGNORECASE),
    re.compile(r"(\d+)\s*(?:分钟|分|min|m)(?![a-zA-Z])\s*(?:锁|硬锁|硬刚)", re.IGNORECASE),
]


def _out(payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    sys.stdout.buffer.write(raw.encode("utf-8"))
    sys.stdout.buffer.flush()


def _terminate_with(message: str) -> None:
    _out(
        {
            "injectSteps": [{"errorMessage": {"userMessage": message}}],
            "terminationBehavior": "terminate",
        }
    )


def _inject_system(text: str) -> None:
    _out(
        {
            "injectSteps": [{"systemMessage": {"systemMessage": text}}],
            "terminationBehavior": "",
        }
    )


def _extract_lock_min(text: str) -> tuple[int | None, str]:
    cleaned = text
    for pat in LOCK_MIN_PATTERNS:
        m = pat.search(cleaned)
        if m:
            val = clamp_lock_min(int(m.group(1)))
            cleaned = (cleaned[: m.start()] + " " + cleaned[m.end() :]).strip()
            return val, cleaned
    if "--push" in cleaned.lower():
        cleaned = re.sub(r"--push", " ", cleaned, flags=re.IGNORECASE).strip()
        return 20, cleaned
    return None, cleaned


def _is_verify_request(text: str) -> bool:
    return bool(VERIFY_PREFIX_RE.search(text) or VERIFY_INLINE_RE.search(text))


def _is_ac_request(text: str) -> bool:
    if re.match(r"^[!！/]cp\s+ac(?:\s+|$)", text, re.IGNORECASE):
        return True
    return bool(AC_POSITIVE_RE.search(text) and not AC_NEGATIVE_RE.search(text))


def _parse_start_args(arg_str: str) -> tuple[str, str, str, int | None]:
    lock_min, rest = _extract_lock_min(arg_str)
    url = extract_url(rest)
    without_url = rest.replace(url, " ") if url else rest
    tokens = [t for t in without_url.strip().split() if t.lower() not in ("--green", "mode=green")]

    if url:
        problem = parse_problem_name_from_url(url)
        topic = " ".join(tokens)
        return problem, url, topic, lock_min

    if not tokens:
        return "", "", "", lock_min
    problem = tokens[0]
    topic = " ".join(tokens[1:]) if len(tokens) > 1 else ""
    return problem, "", topic, lock_min


def _parse_natural_url_start(text: str) -> tuple[str, str, str, int | None]:
    lock_min, rest = _extract_lock_min(text)
    url = extract_url(rest)
    problem = parse_problem_name_from_url(url)
    topic = ""
    m_topic = TOPIC_HINT_RE.search(rest)
    if m_topic:
        topic = m_topic.group(1).strip()
    return problem, url, topic, lock_min


def _handle_start_and_inject(
    store: dict[str, Any],
    conv_id: str,
    problem: str,
    url: str,
    topic: str,
    lock_min: int | None,
) -> None:
    ok, msg, updated = start_problem(store, conv_id, name=problem, topic=topic, url=url, lock_min=lock_min)
    if not ok:
        _terminate_with(f"🔒 {msg}")
        return
    hud_ok = launch_timer_hud(conv_id)
    timing = compute_problem_timing(updated["current_problem"], default_lock_min=updated.get("default_lock_min"))
    hud_note = (
        "桌面悬浮倒计时小窗已同步启动（支持随时点「⏸ 暂停 / ▶ 继续」）。"
        if hud_ok
        else "可随时发「暂停」/「继续」或 `!cp timer` 唤起桌面悬浮倒计时。"
    )
    _inject_system(
        "【算竞刷题助手 · 开题确认】\n"
        "已通过系统真实时钟开启题目计时！**严禁现在读取题面分析解法，严禁给出任何算法方向或暗示！**\n"
        f"{format_status_text(updated)}\n"
        f"锁定期结束时间：{timing['unlock_clock']}（前 {timing['lock_min']} 分钟有效思考硬锁定，期间仅允许「验假：」、暂停/继续、状态/AC/退出指令）。\n"
        f"{hud_note}\n"
        f"{ZERO_CODE_RULE}\n"
        "请用 3~5 行简短确认已开始计时（含题号、锁定时长、体力值、暂停/继续提示），绝不要提任何解法。"
    )


def _handle_blind_review_start(
    store: dict[str, Any],
    conv_id: str,
    user_input: str,
) -> None:
    lock_min, rest = _extract_lock_min(user_input)
    allow_upcoming = "--any" in rest.lower() or "提前" in rest
    ok, msg, updated, item = start_blind_review(
        store,
        conv_id,
        lock_min=lock_min,
        allow_upcoming=allow_upcoming,
    )
    if not ok or not item:
        _terminate_with(f"📚 {msg}")
        return
    hud_ok = launch_timer_hud(conv_id)
    timing = compute_problem_timing(updated["current_problem"], default_lock_min=updated.get("default_lock_min"))
    hud_note = (
        "桌面悬浮倒计时已同步（标题已隐藏专题防剧透）。"
        if hud_ok
        else "可随时发「暂停」/「继续」控制倒计时。"
    )
    # STRICT ANTI-SPOILER: Do NOT pass topic or saved_cue to the model on blind-review start!
    prob_md = f"[{item['problem']}]({item['url']})" if item.get("url") else item["problem"]
    _inject_system(
        "【算竞刷题助手 · 盲抽二刷开题（严格防剧透）】\n"
        f"抽取结果：{prob_md}（{msg}｜Stage {item.get('stage', 0)}）\n"
        "重要：本题为脱标签盲抽二刷！**严禁透露任何专题标签、算法方向或历史复盘！严禁现在读题面分析解法！**\n"
        f"{format_status_text(updated, hide_review_spoilers=True)}\n"
        f"锁定期：{timing['lock_min']} 分钟（预计 {timing['unlock_clock']} 解锁 Tier 1，到点后 Tier 1 会优先回放用户上次自己写的触发线索）。\n"
        f"{hud_note}\n"
        "二刷结题支持两种方式：① 写代码 AC 发「AC了」；② 蓝/紫大代码题可口胡核心转化、维护方式与复杂度后发「口胡验收」或 `!cp review-pass`。\n"
        f"{ZERO_CODE_RULE}\n"
        "请用 3~5 行简短把题目链接和倒计时交到用户手上，鼓励脱标签独立推出来！"
    )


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

    # Gate strictly on invocationNum == 0 so mid-turn follow-up calls after tool results never re-block.
    invocation_num = int(payload.get("invocationNum", 0) or 0)
    if invocation_num > 0:
        _out({})
        return 0

    conv_id = str(payload.get("conversationId") or "").strip()
    user_input = str(payload.get("lastUserInput") or "").strip()
    if not conv_id:
        _out({})
        return 0

    store = load_store()
    sess = get_session(store, conv_id)

    # 1. Explicit quick-command activation (`!cp on` / `!cp start` / `!cp review start` / `盲抽二刷`)
    m_on = CP_ON_RE.match(user_input)
    if m_on:
        arg_str = m_on.group(1) or ""
        lock_min, _ = _extract_lock_min(arg_str)
        sess = ensure_session(store, conv_id, lock_min=lock_min or DEFAULT_LOCK_MIN)
        save_store(store)
        _inject_system(
            "【算竞刷题助手 · 系统通知】\n"
            f"已为当前会话（conversationId={conv_id}）激活算竞刷题模式（默认锁时 {sess['default_lock_min']}m）。其他会话不受任何影响。\n"
            f"{format_status_text(sess)}\n"
            f"{ZERO_CODE_RULE}\n"
            "请简短确认已开启刷题模式，并提示用户发题目链接说「我开始刷这题了」（可附「锁25分钟」）或发「盲抽二刷」即可开刷。"
        )
        return 0

    m_start = CP_START_RE.match(user_input)
    if m_start:
        arg_str = (m_start.group(1) or "").strip()
        problem, url, topic, lock_min = _parse_start_args(arg_str)
        if not problem and not url:
            _terminate_with("用法：`!cp start <题目链接或题号> [专题] [--lock 25]`")
            return 0
        _handle_start_and_inject(store, conv_id, problem, url, topic, lock_min)
        return 0

    if REVIEW_START_PATTERNS.match(user_input):
        _handle_blind_review_start(store, conv_id, user_input)
        return 0

    # 2. Natural OJ URL + explicit start phrase (safe in unbound conversations!)
    url_in_msg = extract_url(user_input)
    if url_in_msg and is_known_oj_url(url_in_msg):
        is_idle_active = bool(sess and not sess.get("current_problem"))
        has_start_intent = bool(START_INTENT_RE.search(user_input))
        if has_start_intent or is_idle_active:
            problem, url, topic, lock_min = _parse_natural_url_start(user_input)
            _handle_start_and_inject(store, conv_id, problem, url, topic, lock_min)
            return 0

    # Allow `!cp review` / `!cp mark` even before binding? Only `!cp ...` explicit prefix, never natural Chinese!
    if re.match(r"^[!！/]cp\s+review\s*$", user_input, re.IGNORECASE) and not sess:
        _inject_system(
            "【算竞刷题助手 · 二刷队列（防剧透概览）】\n"
            f"{format_spoiler_safe_review_overview()}\n"
            "只展示以上防剧透概况，严禁剧透任何题目思路或专题。"
        )
        return 0

    # CRITICAL ISOLATION: Non-CP conversations return immediately with ZERO interference.
    if not sess:
        _out({})
        return 0

    # --- Active CP Coach Conversation Below ---

    # 3. Exit command: immediately unlock this conversation
    if EXIT_PATTERNS.match(user_input):
        _, snapshot = deactivate_session(store, conv_id)
        final_info = format_status_text(snapshot) if snapshot else ""
        _inject_system(
            "【算竞刷题助手 · 已退出】\n"
            "系统已立即解除当前会话的算竞刷题拦截与写代码限制，本会话现已恢复为正常开发模式。\n"
            f"本场最终战绩：\n{final_info}\n"
            "请简短向用户总结本场战绩并确认已恢复正常开发模式。"
        )
        return 0

    # 4. Open / reopen floating countdown HUD
    if TIMER_PATTERNS.match(user_input):
        launched = launch_timer_hud(conv_id)
        _inject_system(
            "【算竞刷题助手 · 悬浮倒计时】\n"
            f"{'已唤起桌面悬浮倒计时小窗（支持随时点击暂停/继续，与本会话实时同步）。' if launched else '当前环境无法启动图形窗口，可用「暂停」/「继续」指令控制计时。'}\n"
            f"{format_status_text(sess)}\n"
            "规则：只确认倒计时状态，严禁附带任何题目提示！"
        )
        return 0

    # 5. Cancel current problem
    if CANCEL_PATTERNS.match(user_input):
        ok, msg, updated = cancel_problem(store, conv_id)
        _inject_system(
            "【算竞刷题助手 · 取消题目】\n"
            f"{msg}\n{format_status_text(updated)}\n"
            "请简短确认即可，不要给任何题目提示。"
        )
        return 0

    # 6. Status / Spoiler-safe review overview / Log / Re-rate / Manual mark
    if STATUS_PATTERNS.match(user_input):
        _inject_system(
            "【算竞刷题助手 · 实时状态查询】\n"
            f"{format_status_text(sess)}\n"
            "规则：只向用户展示以上实时面板信息与可用指令，严禁附带任何当前题目的解法提示或专题剧透！"
        )
        return 0

    if REVIEW_LIST_PATTERNS.match(user_input):
        _inject_system(
            "【算竞刷题助手 · 二刷队列（防剧透概览）】\n"
            f"{format_spoiler_safe_review_overview()}\n"
            "规则：直接呈现以上防剧透二刷列表，严禁透露未展开题目的专题与复盘，严禁对当前题目给任何提示。"
        )
        return 0

    if LOG_PATTERNS.match(user_input):
        _inject_system(
            "【算竞刷题助手 · 查看刷题记录】\n"
            f"请调用 `python -X utf8 \"{SCRIPT_PATH}\" log` 展示刷题记录，严禁对当前进行中的题目给任何提示。"
        )
        return 0

    m_rate = RATE_PATTERNS.match(user_input)
    if m_rate:
        raw_r = m_rate.group(1)
        last_rev = sess.get("last_reviewed_problem") or ""
        if not last_rev:
            _terminate_with("本会话还没有最近完成的二刷题目可以重新评分。")
            return 0
        ok, msg, _ = rerating_last_review(last_rev, raw_r)
        _inject_system(
            "【算竞刷题助手 · 调整二刷评分】\n"
            f"{msg}\n"
            "请简短确认最新二刷排期，严禁对当前进行中的题目给任何提示。"
        )
        return 0

    if MARK_PATTERNS.match(user_input):
        # Parse optional fail_type & cue from `!cp mark [impl|idea|model|knowledge] [cue]`
        stripped = re.sub(r"^(?:[!！/]cp\s+mark|加入二刷|标记二刷|收藏二刷)[\s:：,，]*", "", user_input, flags=re.IGNORECASE).strip()
        mark_url = extract_url(stripped)
        rest = stripped.replace(mark_url, " ").strip() if mark_url else stripped
        tokens = rest.split()
        ft = "idea"
        cue = ""
        if tokens and tokens[0].lower() in ("impl", "idea", "model", "knowledge", "实现", "细节", "思路", "模型", "知识"):
            ft = normalize_fail_type(tokens[0])
            cue = " ".join(tokens[1:])
        else:
            cue = rest
        ok, msg = manual_mark_review(store, conv_id, url=mark_url, fail_type=ft, cue=cue)
        _inject_system(
            "【算竞刷题助手 · 手动收藏二刷】\n"
            f"{msg}\n"
            "请简短确认即可（提示：若为实现/细节坑可用 `!cp mark impl` 设 +3 天，思路/转化坑默认 +7 天），严禁剧透当前题目解法。"
        )
        return 0

    # 7. Pause / Resume
    if PAUSE_PATTERNS.match(user_input):
        ok, msg, updated = pause_problem(store, conv_id)
        _inject_system(
            "【算竞刷题助手 · 暂停计时】\n"
            f"{msg}\n"
            f"{format_status_text(updated) if updated else ''}\n"
            "规则：用 2 行简短确认已暂停（绝不要给任何题目提示）。"
        )
        return 0

    if RESUME_PATTERNS.match(user_input):
        ok, msg, updated = resume_problem(store, conv_id)
        _inject_system(
            "【算竞刷题助手 · 恢复计时】\n"
            f"{msg}\n"
            f"{format_status_text(updated) if updated else ''}\n"
            "规则：用 2 行简短确认已恢复倒计时并给一句鼓励（绝不要给任何题目提示）。"
        )
        return 0

    cur = sess.get("current_problem")

    # 8. Idle (active session, no running problem)
    if not cur:
        _inject_system(
            "【算竞刷题助手 · 待开题状态】\n"
            f"当前会话已绑定算竞刷题助手（conversationId={conv_id}），当前无进行中的题目。\n"
            f"{format_status_text(sess)}\n"
            f"• 若用户补充上一题的复盘线索/错因，调用 `python -X utf8 \"{SCRIPT_PATH}\" note --conv \"{conv_id}\" --fail-type \"<impl|idea|model|knowledge>\" --takeaway \"<触发线索>\"`；\n"
            f"• 若用户刚回答了二刷后的费曼魔改追问，点评其迁移理解是否到位（若暴露理解漏洞，可建议发 `!cp rate hard` 或 `!cp rate again` 加密排期）；\n"
            f"• 若用户发新题链接或报题名，调用 `python -X utf8 \"{SCRIPT_PATH}\" start --conv \"{conv_id}\" --problem \"<题号>\" --url \"<链接>\" --topic \"<专题>\"`（严禁开题时剧透）；\n"
            f"• 若用户想抽二刷题，调用 `python -X utf8 \"{SCRIPT_PATH}\" review-start --conv \"{conv_id}\"`。\n"
            f"{ZERO_CODE_RULE}"
        )
        return 0

    # 9. Active problem
    now_ts = time.time()
    timing = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
    stamina = int(sess.get("stamina", 0))
    max_stamina = int(sess.get("max_stamina", 6))
    is_review = bool(cur.get("is_review", False))
    url_hint = f"\n题目链接：{cur['url']}（需要核对题面细节时可自行读取，但严禁翻译或剧透）" if cur.get("url") else ""

    # 9a. Oral walkthrough pass for review problems (`!cp review-pass` / `口胡验收`)
    if REVIEW_PASS_PATTERNS.match(user_input):
        if not is_review:
            _terminate_with("当前题目是新题而非盲抽二刷题，请独立写代码通过后发「AC了」结题！（检查思路请用「验假：...」）")
            return 0
        saved_cue = cur.get("saved_cue") or "（无历史线索记录）"
        _inject_system(
            "【算竞刷题助手 · 二刷口胡验收 + 30 秒费曼魔改考】\n"
            f"当前状态：\n{format_status_text(sess, now=now_ts)}{url_hint}\n"
            f"历史专题：{cur.get('topic') or '未记录'}｜历史触发线索：{saved_cue}\n"
            "严格执行以下流程：\n"
            "1. **核查口胡完整度**：用户必须讲清核心转化/建模、数据结构或状态转移、时间复杂度与关键边界。如果用户还没讲或有明显逻辑漏洞：**严禁调用 `review-pass`**，若是漏洞则按验假规则只给反例 Hack，若没讲则让用户先讲完！\n"
            f"2. **核查通过后立刻结算**：调用 `python -X utf8 \"{SCRIPT_PATH}\" review-pass --conv \"{conv_id}\" --rating \"<easy|good|hard，若用了提示则留空自动again>\"`。\n"
            "3. **展示历史对照 + 30 秒费曼魔改追问**：亮出用户上次留下的触发线索对比进步，并顺手提 **1 个 30 秒魔改问题**（例如改约束、静态改带修、为什么贪心/转移这样成立）检验真迁移，同时告知可用 `!cp rate again|hard|good|easy` 微调下次排期。\n"
            f"{ZERO_CODE_RULE}"
        )
        return 0

    # 9b. AC settlement (normal OR review)
    if _is_ac_request(user_input):
        # Extract optional inline rating e.g. `AC了 easy`
        rating_hint = ""
        for tok in user_input.split():
            r_norm = normalize_rating(tok)
            if r_norm:
                rating_hint = r_norm
                break
        if is_review:
            saved_cue = cur.get("saved_cue") or "（无历史线索记录）"
            _inject_system(
                "【算竞刷题助手 · 二刷 AC 结算 + 30 秒费曼魔改考】\n"
                f"用户报告二刷题已 AC！当前真实状态：\n{format_status_text(sess, now=now_ts)}{url_hint}\n"
                f"历史专题：{cur.get('topic') or '未记录'}｜历史触发线索：{saved_cue}\n"
                "操作要求：\n"
                f"1. 立刻调用 `python -X utf8 \"{SCRIPT_PATH}\" ac --conv \"{conv_id}\""
                + (f' --rating "{rating_hint}"' if rating_hint else "")
                + "` 结算战绩与 FSRS 动态排期。\n"
                "2. 祝贺用户，展示体力、连胜、下次复习日期（或毕业！），并对照展示上次自己写下的触发线索。\n"
                "3. 顺手抛 **1 个极简 30 秒「费曼魔改追问」**（例如改一个约束/问为什么关键一步成立）确认不是靠背题面过的，并提醒可用 `!cp rate again|hard|good|easy` 微调排期。\n"
                f"{ZERO_CODE_RULE}"
            )
            return 0
        _inject_system(
            "【算竞刷题助手 · 结题 AC 流程】\n"
            f"用户报告本题已 AC！当前真实状态：\n{format_status_text(sess, now=now_ts)}\n"
            "操作要求：\n"
            f"1. 先调用 `python -X utf8 \"{SCRIPT_PATH}\" ac --conv \"{conv_id}\"` 结算战绩（若用户已写复盘与错因可一并传入 `--takeaway` / `--fail-type`）。\n"
            "2. 祝贺用户并展示体力回血、连胜与是否已自动入二刷队列（若是独立 AC 但题很妙，提醒可用 `!cp mark` 手动收藏二刷）。\n"
            "3. 顺手问一个 30 秒「脱标签复盘」（两句以内即可）：\n"
            "   ① **触发线索（Cue → Strategy）**：如果比赛里不带标签遇到它，题面哪句话或哪个数据范围最能提醒你往这个思路想？\n"
            "   ② （若已入二刷）这次主要卡在 **实现细节（+3天重敲）** 还是 **思路转化（+7天裸推）**？\n"
            "4. 核查用户是否真的已经 AC；若用户实际是在套解法，严禁给提示！\n"
            f"{ZERO_CODE_RULE}"
        )
        return 0

    # 9c. Give Up (requires >= lock_min active time)
    if GIVEUP_PATTERNS.match(user_input):
        if not timing["can_give_up"]:
            _terminate_with(
                f"🔒 【前 {timing['lock_min']} 分钟有效思考内禁止 Give Up】\n"
                f"当前题目：{cur['name']}｜有效思考 {timing['elapsed_str']} / {timing['lock_min']}:00（还剩 {timing['remaining_str']}）\n"
                "先硬撑满锁定期！中途有事可以发「暂停」或点悬浮计时器暂停。\n"
                "（如果是开题输错链接/题号，发 `!cp cancel` 取消）"
            )
            return 0
        _inject_system(
            "【算竞刷题助手 · Give Up 结算】\n"
            f"用户决定放弃本题（有效思考已满 {timing['lock_min']} 分钟）。当前状态：\n{format_status_text(sess, now=now_ts)}{url_hint}\n"
            f"1. 先调用 `python -X utf8 \"{SCRIPT_PATH}\" giveup --conv \"{conv_id}\" --fail-type \"idea\" --takeaway \"<简短卡壳点>\"` 完成结题并自动安排二刷。\n"
            "2. 用纯思路文字讲透核心转化与建模（零代码、零伪代码！），帮用户彻底搞懂。\n"
            "3. 最后请用户用 1 句话总结「触发线索（Cue → Strategy）」，并用 `note` 存进二刷队列。\n"
            f"{ZERO_CODE_RULE}"
        )
        return 0

    # 9d. Verify Mode ("验假") — EXEMPT during lock, cooldown & pause!
    if _is_verify_request(user_input):
        cur["verify_count"] = int(cur.get("verify_count", 0)) + 1
        save_store(store)
        v_count = cur["verify_count"]
        spam_warn = (
            f"\n⚠️ 注意：本题已验假 {v_count} 次。如果用户在用碎片猜想反复试探套方向，请严厉提醒其先自己手造小样例验证！"
            if v_count >= 3
            else ""
        )
        blind_warn = "\n⚠️ 本题为盲抽二刷：验假时严禁泄露专题名称或历史复盘！" if is_review else ""
        _inject_system(
            "【算竞刷题助手 · 严格验假模式（仅限思路核查）】\n"
            f"{format_status_text(sess, now=now_ts)}{url_hint}\n"
            "当前处于「验假豁免通道」，必须严格执行以下规则：\n"
            "1. **准入检查**：用户必须给出了具体、可执行的完整思路/策略/状态定义。如果用户只说了模糊想法、问方向、或者借机要求翻译题面，**立刻拒绝**并告知当前剩余锁定/冷却时间。\n"
            "2. **思路正确时**：只回复确认「思路没毛病，复杂度可行，去写吧！」（最多提醒一句常见边界如 `long long` / 边界 `n=1`，严禁展开实现细节）。\n"
            "3. **思路有漏洞（假了）时**：**只能给出一组具体的最小反例 Hack 数据**，并演示用户的做法在该反例上会得到什么错误结果（对比正确结果）。**严禁透露任何正解方向、正确算法、或“应该改成……”之类的提示！**\n"
            "4. 验假不扣体力，**严禁**调用 `cp_coach.py hint`。"
            f"{blind_warn}{spam_warn}\n"
            f"{ZERO_CODE_RULE}"
        )
        return 0

    # 9e. Paused gate
    if timing["paused"]:
        show_topic = bool(cur.get("topic")) and not (is_review and timing["tier"] == 0)
        topic_str = f"（{cur['topic']}）" if show_topic else ("（🔁 盲抽二刷）" if is_review else "")
        rem_info = (
            f"，距解锁 {timing['next_tier_name']} 还剩 {timing['remaining_str']}"
            if timing["next_tier"] and timing["remaining"] > 0
            else ""
        )
        _terminate_with(
            f"⏸️ 【倒计时已暂停】\n"
            f"当前题目：{cur['name']}{topic_str}\n"
            f"有效思考已定格在：{timing['elapsed_str']}{rem_info}\n\n"
            "暂停期间不发放提示。忙完回来请发「继续」（或点击悬浮计时器上的「▶ 继续」）恢复倒计时！\n"
            "（期间仍支持：「验假：...」、「AC了」、「!cp status」、「!cp exit」）"
        )
        return 0

    # 9f. Hard Lockout or Inter-Hint Cooldown
    if timing["phase"] == "initial_lock":
        show_topic = bool(cur.get("topic")) and not is_review
        topic_str = f"（{cur['topic']}）" if show_topic else ("（🔁 盲抽二刷）" if is_review else "")
        review_extra = "\n• 二刷口胡验收 → 发「口胡验收：你的完整思路」" if is_review else ""
        _terminate_with(
            f"🔒 【独立思考硬锁定期 · 禁止求助】\n"
            f"当前题目：{cur['name']}{topic_str}\n"
            f"有效思考：{timing['elapsed_str']} / {timing['lock_min']:02d}:00（还剩 {timing['remaining_str']} 解锁 Tier 1，预计 {timing['unlock_clock']}）\n"
            f"当前体力：{stamina}/{max_stamina}\n\n"
            "锁定期内直接拦截，不给任何思路提示也不给翻译。手玩小样例、列暴力瓶颈、找不变量！\n\n"
            "期间允许操作：\n"
            "• 中途有事暂停 → 发「暂停」或点悬浮计时器「⏸ 暂停」\n"
            "• 已有完整做法想查漏 → 以「验假：」开头写出你的思路（只 Hack 不剧透）"
            f"{review_extra}\n"
            "• 做出来了 → 发「AC了」或 `!cp ac`\n"
            "• 查状态 / 退出 → 发 `!cp status` 或 `!cp exit`"
        )
        return 0

    if timing["phase"] == "cooldown":
        show_topic = bool(cur.get("topic")) and not is_review
        topic_str = f"（{cur['topic']}）" if show_topic else ("（🔁 盲抽二刷）" if is_review else "")
        _terminate_with(
            f"⏳ 【Tier {timing['tier']} 消化冷却期】\n"
            f"当前题目：{cur['name']}{topic_str}\n"
            f"有效思考：{timing['elapsed_str']}｜距离解锁 {timing['next_tier_name']} 还剩 {timing['remaining_str']}（预计 {timing['unlock_clock']}）\n"
            f"当前体力：{stamina}/{max_stamina}\n\n"
            "顺着刚才的提示自己往下推，不要连环追问套完整题解！\n\n"
            "冷却期内允许操作：\n"
            "• 中途有事 → 发「暂停」或点悬浮计时器「⏸ 暂停」\n"
            "• 顺着推出完整做法了 → 以「验假：」开头来核查\n"
            "• 做出来了 → 发「AC了」或 `!cp ac`\n"
            "• 实在放弃 → 发 `!cp giveup`"
        )
        return 0

    # 9g. Hint Ready (Tier 1 / 2 / 3)
    if timing["phase"] == "hint_ready":
        next_tier = int(timing["next_tier"])
        cost = int(timing["next_cost"])
        if stamina < cost:
            _terminate_with(
                f"🪫 【提示体力不足】\n"
                f"当前题目：{cur['name']}｜解锁 {timing['next_tier_name']} 需要 {cost} 点体力，当前仅剩 {stamina}/{max_stamina}。\n\n"
                "本场提示配额已耗尽，进入自力更生模式！\n"
                "• 已有完整做法 → 用「验假：」免费查漏\n"
                "• 独立 AC 本题 → 奖励 +2 体力回血！发「AC了」结算\n"
                "• 实在卡死 → 发 `!cp giveup` 或 `!cp exit` 结束本场刷题"
            )
            return 0

        if is_review and next_tier == 1 and cur.get("saved_cue"):
            tier_guidance = (
                "【二刷专属 Tier 1：优先回放用户自己的触发线索！】\n"
                f"用户上次亲手写下的触发线索是：「{cur['saved_cue']}」\n"
                "请直接把用户上次留下的这句线索回放给他（可稍作 1 句自然过渡，严禁直接展开完整建模或转移方程），"
                "看看他能不能靠自己当年写下的线索把整道题重新推出来！同时提醒：二刷用了提示结题后会重置为 +3 天巩固。"
            )
        else:
            tier_guidance = {
                1: (
                    "【仅允许给 Tier 1：卡点破冰 / 方向纠偏】\n"
                    "严禁给空泛的废话算法标签！针对用户卡壳的地方，给 1~2 句克制的观察切入点或苏格拉底反问（打破死胡同），"
                    "绝不要直接说出完整建模、状态定义或转移方式！"
                ),
                2: (
                    "【仅允许给 Tier 2：建模 / 状态定义骨架】\n"
                    "给出核心等价转化、建图/数据结构维护方向或 DP 状态定义方向，但**严禁**给出完整转移方程、证明细节或实现步骤，"
                    "把最后的推导留给用户自己完成！"
                ),
                3: (
                    "【允许给 Tier 3：完整思路推导（依然严禁任何代码/伪代码）】\n"
                    "用清晰的自然语言与数学关系串起完整推导链条、复杂度分析与核心边界坑点，"
                    "绝对禁止输出任何代码块、代码片段或伪代码！并提醒本题将自动加入/重置二刷队列。"
                ),
            }[next_tier]

        _inject_system(
            "【算竞刷题助手 · 提示已解锁】\n"
            f"真实系统状态：\n{format_status_text(sess, now=now_ts)}{url_hint}\n"
            f"本次可解锁：{timing['next_tier_name']}（消耗 {cost} 点体力）。\n\n"
            "必须严格遵守的发放流程：\n"
            "1. **先验思考底稿（Thought Dump）**：检查用户本条消息是否具体说明了自己尝试过的方向/暴力瓶颈/卡在哪一步。"
            "如果用户只是空喊「给个提示」「不会做」「救命」，**先不要调用 `cp_coach.py hint` 也不要给任何提示**，"
            "要求用户用 1~2 句话汇报刚才的尝试后再发提示。\n"
            f"2. **先扣费再给提示**：确认用户已提交有效思考底稿后，**必须先运行** "
            f"`python -X utf8 \"{SCRIPT_PATH}\" hint --conv \"{conv_id}\" --note \"<简短卡点>\"` 扣减体力并启动 {timing['cooldown_min']} 分钟冷却，然后再回复提示！\n"
            f"3. {tier_guidance}\n"
            "4. 若用户本条其实是在问「WA / 调 Bug」而非要下一级思路提示：不扣体力，不给代码，只提供小数据边界 Hack 排查方向。\n"
            f"{ZERO_CODE_RULE}"
        )
        return 0

    # 9h. Tier 3 already unlocked: zero-code logic clarification & WA boundary Hack
    _inject_system(
        "【算竞刷题助手 · Tier 3 已全解锁（零代码实现阶段）】\n"
        f"{format_status_text(sess, now=now_ts)}{url_hint}\n"
        "本题所有思路提示已解锁。现在你可以：\n"
        "1. 帮用户理清推导细节、复杂度、边界条件（如 `long long`、多测清空、`n=1`、图不连通等）；\n"
        "2. 用户交题 WA/TLE 时，帮用户构造最小 Hack 数据或指出逻辑漏洞所在；\n"
        "3. 完成后提醒用户发「AC了」进行复盘与结算。\n"
        f"{ZERO_CODE_RULE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
