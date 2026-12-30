"""Core state management, URL parsing, flexible lock timing, stamina, and review integration for cp-coach."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from review_store import (
    FAIL_TYPE_LABELS,
    apply_review_rating,
    enroll_review_item,
    get_data_dir,
    get_due_and_upcoming,
    get_review_list_path,
    normalize_fail_type,
    normalize_rating,
    pick_blind_review_item,
    record_recent_topic,
    rerating_last_review,
    suggest_review_rating,
    update_review_item_meta,
)

DEFAULT_LOCK_MIN = 15
MIN_LOCK_MIN = 5
MAX_LOCK_MIN = 90
INITIAL_STAMINA = 4
MAX_STAMINA = 6
TIER_COSTS: dict[int, int] = {1: 1, 2: 1, 3: 2}
TIER_NAMES: dict[int, str] = {
    1: "Tier 1（卡点破冰 / 方向纠偏）",
    2: "Tier 2（建模 / 状态骨架）",
    3: "Tier 3（完整思路推导，零代码）",
}

URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)
URL_TRAILING_PUNCT = ".,;:!?，。；：！？、】》」』）"

KNOWN_OJ_URL_RE = re.compile(
    r"https?://(?:www\.)?"
    r"(?:"
    r"luogu\.(?:com\.cn|org)/problem/"
    r"|codeforces\.(?:com|ml|es)/(?:problemset/problem|contest/\d+/problem|gym/\d+/problem)"
    r"|atcoder\.jp/contests/[^/\s]+/tasks/"
    r"|acwing\.com/problem/"
    r"|ac\.nowcoder\.com/acm/(?:problem|contest)"
    r"|loj\.ac/p/"
    r"|uoj\.ac/problem/"
    r"|qoj\.ac/problem/"
    r"|vjudge\.net/problem/"
    r"|hydro\.ac/"
    r"|leetcode\.(?:cn|com)/problems/"
    r")",
    re.IGNORECASE,
)


def extract_url(text: str) -> str:
    m = URL_RE.search(text or "")
    if not m:
        return ""
    return m.group(0).rstrip(URL_TRAILING_PUNCT)


def is_known_oj_url(url: str) -> bool:
    return bool(url and KNOWN_OJ_URL_RE.match(url))


def parse_problem_name_from_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").strip("/")
    parts = [p for p in path.split("/") if p]

    if "luogu." in host and len(parts) >= 2 and parts[0].lower() == "problem":
        return parts[1]

    if "codeforces." in host:
        m = re.search(r"problemset/problem/(\d+)/([A-Za-z0-9]+)", path, re.IGNORECASE)
        if m:
            return f"CF{m.group(1)}{m.group(2).upper()}"
        m = re.search(r"contest/(\d+)/problem/([A-Za-z0-9]+)", path, re.IGNORECASE)
        if m:
            return f"CF{m.group(1)}{m.group(2).upper()}"
        m = re.search(r"gym/(\d+)/problem/([A-Za-z0-9]+)", path, re.IGNORECASE)
        if m:
            return f"CF_GYM{m.group(1)}{m.group(2).upper()}"

    if "atcoder.jp" in host:
        m = re.search(r"tasks/([A-Za-z0-9_-]+)", path, re.IGNORECASE)
        if m:
            task = m.group(1)
            m2 = re.match(r"^(abc|arc|agc)(\d+)_([a-z0-9]+)$", task, re.IGNORECASE)
            if m2:
                return f"{m2.group(1).upper()}{m2.group(2)}{m2.group(3).upper()}"
            return f"AT_{task}"

    if "acwing.com" in host:
        m = re.search(r"/(\d+)$", "/" + path)
        if m:
            return f"AcWing{m.group(1)}"

    if "nowcoder.com" in host:
        m = re.search(r"problem/(\d+)", path, re.IGNORECASE)
        if m:
            return f"NC{m.group(1)}"

    if "loj.ac" in host and len(parts) >= 2:
        return f"LOJ{parts[-1]}"
    if "uoj.ac" in host and parts:
        return f"UOJ{parts[-1]}"
    if "qoj.ac" in host and parts:
        return f"QOJ{parts[-1]}"

    if "leetcode." in host:
        m = re.search(r"problems/([^/]+)", path, re.IGNORECASE)
        if m:
            return f"LC:{m.group(1)}"

    if parts:
        return parts[-1][:40]
    return host or "未命名题目"


def clamp_lock_min(lock_min: int | None) -> int:
    if lock_min is None:
        return DEFAULT_LOCK_MIN
    return max(MIN_LOCK_MIN, min(MAX_LOCK_MIN, int(lock_min)))


def build_timing_cfg(lock_min: int | None = None, legacy_mode: str | None = None) -> dict[str, int]:
    """Compute tier thresholds cleanly from a single customizable lock_min."""
    if lock_min is None:
        if legacy_mode == "push":
            lm = 20
        else:
            lm = DEFAULT_LOCK_MIN
    else:
        lm = clamp_lock_min(lock_min)
    cd = 10 if lm <= 20 else 15
    return {
        "lock_min": lm,
        "cooldown_min": cd,
        "tier1_sec": lm * 60,
        "tier2_sec": (lm + cd) * 60,
        "tier3_sec": (lm + 2 * cd) * 60,
        "cooldown_sec": cd * 60,
    }


def get_sessions_path() -> Path:
    return get_data_dir() / "sessions.json"


def get_history_path() -> Path:
    return get_data_dir() / "history.jsonl"


def get_practice_log_path() -> Path:
    return get_data_dir() / "practice_log.md"


def load_store() -> dict[str, Any]:
    path = get_sessions_path()
    if not path.exists():
        return {"version": 2, "sessions": {}}
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
            return {"version": 2, "sessions": {}}
        return data
    except Exception:
        return {"version": 2, "sessions": {}}


def save_store(store: dict[str, Any]) -> None:
    path = get_sessions_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def get_session(store: dict[str, Any], conv_id: str) -> dict[str, Any] | None:
    if not conv_id:
        return None
    sess = store.get("sessions", {}).get(conv_id)
    if isinstance(sess, dict) and sess.get("active"):
        return sess
    return None


def get_latest_active_session(store: dict[str, Any]) -> tuple[str, dict[str, Any]] | tuple[None, None]:
    sessions = store.get("sessions", {})
    candidates: list[tuple[float, str, dict[str, Any]]] = []
    for cid, sess in sessions.items():
        if not isinstance(sess, dict) or not sess.get("active"):
            continue
        cur = sess.get("current_problem")
        score = float(cur.get("start_ts", 0.0)) if isinstance(cur, dict) else 0.0
        updated = float(sess.get("updated_at") or sess.get("created_at") or 0.0)
        candidates.append((max(score, updated) + (1e12 if cur else 0.0), cid, sess))
    if not candidates:
        return None, None
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, cid, sess = candidates[0]
    return cid, sess


def ensure_session(
    store: dict[str, Any],
    conv_id: str,
    lock_min: int | None = None,
    stamina: int | None = None,
) -> dict[str, Any]:
    sessions = store.setdefault("sessions", {})
    existing = sessions.get(conv_id)
    now_ts = time.time()
    if isinstance(existing, dict) and existing.get("active"):
        if lock_min is not None:
            existing["default_lock_min"] = clamp_lock_min(lock_min)
        existing.setdefault("default_lock_min", DEFAULT_LOCK_MIN)
        existing.setdefault("recent_topics", [])
        existing["updated_at"] = now_ts
        return existing

    init_stamina = INITIAL_STAMINA if stamina is None else max(0, min(MAX_STAMINA, stamina))
    sess: dict[str, Any] = {
        "conversation_id": conv_id,
        "active": True,
        "created_at": now_ts,
        "updated_at": now_ts,
        "default_lock_min": clamp_lock_min(lock_min),
        "stamina": init_stamina,
        "max_stamina": MAX_STAMINA,
        "independent_streak": 0,
        "recent_topics": [],
        "last_finished_problem": None,
        "last_reviewed_problem": None,
        "stats": {
            "solved": 0,
            "independent_ac": 0,
            "tier1_ac": 0,
            "heavy_hint_ac": 0,
            "give_ups": 0,
            "reviews_passed": 0,
        },
        "current_problem": None,
    }
    sessions[conv_id] = sess
    return sess


def format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    minutes, rem = divmod(sec, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{rem:02d}"
    return f"{minutes:02d}:{rem:02d}"


def format_clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def _normalize_problem_timer(problem: dict[str, Any]) -> None:
    if "active_elapsed_sec" not in problem:
        problem["active_elapsed_sec"] = 0.0
    if "paused" not in problem:
        problem["paused"] = False
    if "segment_start_ts" not in problem:
        problem["segment_start_ts"] = None if problem["paused"] else float(problem["start_ts"])
    if "paused_at" not in problem:
        problem["paused_at"] = None
    if "pause_count" not in problem:
        problem["pause_count"] = 0
    if "total_paused_sec" not in problem:
        problem["total_paused_sec"] = 0.0
    if "last_hint_elapsed_sec" not in problem:
        if problem.get("last_hint_ts") is not None:
            problem["last_hint_elapsed_sec"] = max(
                0.0, float(problem["last_hint_ts"]) - float(problem["start_ts"])
            )
        else:
            problem["last_hint_elapsed_sec"] = None
    problem.setdefault("is_review", False)
    problem.setdefault("saved_cue", "")
    problem.setdefault("review_stage", 0)
    problem.setdefault("review_lapses", 0)


def compute_problem_timing(
    problem: dict[str, Any],
    now: float | None = None,
    default_lock_min: int | None = None,
) -> dict[str, Any]:
    _normalize_problem_timer(problem)
    now_ts = time.time() if now is None else now
    lm = problem.get("lock_min") if problem.get("lock_min") is not None else default_lock_min
    cfg = build_timing_cfg(lock_min=lm, legacy_mode=problem.get("mode"))
    paused = bool(problem.get("paused", False))

    base_active = float(problem.get("active_elapsed_sec", 0.0))
    if paused:
        active_elapsed = base_active
        current_pause_dur = max(0.0, now_ts - float(problem["paused_at"])) if problem.get("paused_at") else 0.0
    else:
        seg_start = float(problem.get("segment_start_ts") or problem["start_ts"])
        active_elapsed = base_active + max(0.0, now_ts - seg_start)
        current_pause_dur = 0.0

    total_paused = float(problem.get("total_paused_sec", 0.0)) + current_pause_dur
    tier = int(problem.get("tier", 0))
    last_hint_elapsed = problem.get("last_hint_elapsed_sec")

    if tier == 0:
        next_tier: int | None = 1
        target_active = float(cfg["tier1_sec"])
        underlying_phase = "initial_lock" if active_elapsed < target_active else "hint_ready"
    elif tier == 1:
        next_tier = 2
        base_target = float(cfg["tier2_sec"])
        cd_target = (float(last_hint_elapsed) + cfg["cooldown_sec"]) if last_hint_elapsed is not None else base_target
        target_active = max(base_target, cd_target)
        underlying_phase = "cooldown" if active_elapsed < target_active else "hint_ready"
    elif tier == 2:
        next_tier = 3
        base_target = float(cfg["tier3_sec"])
        cd_target = (float(last_hint_elapsed) + cfg["cooldown_sec"]) if last_hint_elapsed is not None else base_target
        target_active = max(base_target, cd_target)
        underlying_phase = "cooldown" if active_elapsed < target_active else "hint_ready"
    else:
        next_tier = None
        target_active = active_elapsed
        underlying_phase = "all_unlocked"

    remaining = max(0.0, target_active - active_elapsed)
    next_cost = TIER_COSTS[next_tier] if next_tier is not None else 0
    unlock_clock = "已暂停" if paused else format_clock(now_ts + remaining)

    return {
        "now_ts": now_ts,
        "paused": paused,
        "pause_count": int(problem.get("pause_count", 0)),
        "total_paused_sec": total_paused,
        "total_paused_str": format_duration(total_paused),
        "elapsed": active_elapsed,
        "elapsed_str": format_duration(active_elapsed),
        "tier": tier,
        "next_tier": next_tier,
        "next_tier_name": TIER_NAMES.get(next_tier, "") if next_tier else "",
        "next_cost": next_cost,
        "target_active_sec": target_active,
        "unlock_clock": unlock_clock,
        "remaining": remaining,
        "remaining_str": format_duration(remaining),
        "phase": underlying_phase,
        "lock_min": cfg["lock_min"],
        "tier2_min": cfg["tier2_sec"] // 60,
        "tier3_min": cfg["tier3_sec"] // 60,
        "cooldown_min": cfg["cooldown_min"],
        "can_give_up": active_elapsed >= cfg["tier1_sec"],
    }


def launch_timer_hud(conv_id: str | None = None) -> bool:
    if os.environ.get("CP_COACH_NO_GUI") == "1":
        return False
    timer_script = Path(__file__).resolve().parent / "cp_timer.py"
    if not timer_script.exists():
        return False

    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = str(pythonw if pythonw.exists() else exe)

    cmd = [launcher, "-X", "utf8", str(timer_script)]
    if conv_id:
        cmd.extend(["--conv", conv_id])

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs["creationflags"] = detached | new_group | no_win
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, **kwargs)
        return True
    except Exception:
        return False


def start_problem(
    store: dict[str, Any],
    conv_id: str,
    name: str = "",
    topic: str = "",
    url: str = "",
    lock_min: int | None = None,
    is_review: bool = False,
    saved_cue: str = "",
    review_stage: int = 0,
    review_lapses: int = 0,
    force: bool = False,
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    now_ts = time.time() if now is None else now
    clean_url = url.strip() or extract_url(name)
    clean_name = name.strip()
    if clean_url and (not clean_name or clean_name == clean_url or clean_name.startswith(("http://", "https://"))):
        clean_name = parse_problem_name_from_url(clean_url)
    if not clean_name:
        return False, "请提供题号、题名或题目链接。", {}

    sess = ensure_session(store, conv_id)
    cur = sess.get("current_problem")
    if cur and not force:
        timing = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
        if timing["phase"] == "initial_lock":
            return (
                False,
                (
                    f"当前题目「{cur['name']}」仍处于前 {timing['lock_min']} 分钟锁定期"
                    f"（有效思考 {timing['elapsed_str']}，剩余 {timing['remaining_str']}），"
                    "不能直接切题逃避。如开错题请先使用 `!cp cancel` 取消当前题。"
                ),
                sess,
            )
        return (
            False,
            (
                f"当前已有进行中的题目「{cur['name']}」（有效思考 {timing['elapsed_str']}）。"
                "请先用 `AC`、`!cp giveup` 结题，或用 `!cp cancel` 取消后再开新题。"
            ),
            sess,
        )

    chosen_lock = clamp_lock_min(lock_min if lock_min is not None else sess.get("default_lock_min", DEFAULT_LOCK_MIN))
    sess["updated_at"] = now_ts
    problem: dict[str, Any] = {
        "name": clean_name,
        "url": clean_url,
        "topic": topic.strip(),
        "lock_min": chosen_lock,
        "is_review": bool(is_review),
        "saved_cue": saved_cue.strip(),
        "review_stage": int(review_stage),
        "review_lapses": int(review_lapses),
        "start_ts": now_ts,
        "active_elapsed_sec": 0.0,
        "segment_start_ts": now_ts,
        "paused": False,
        "paused_at": None,
        "pause_count": 0,
        "total_paused_sec": 0.0,
        "tier": 0,
        "last_hint_ts": None,
        "last_hint_elapsed_sec": None,
        "hint_history": [],
        "verify_count": 0,
    }
    sess["current_problem"] = problem
    save_store(store)
    return True, "ok", sess


def start_blind_review(
    store: dict[str, Any],
    conv_id: str,
    lock_min: int | None = None,
    allow_upcoming: bool = False,
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any], dict[str, Any] | None]:
    now_ts = time.time() if now is None else now
    sess = ensure_session(store, conv_id)
    cur = sess.get("current_problem")
    if cur:
        timing = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
        return (
            False,
            f"当前已有进行中的题目「{cur['name']}」（有效思考 {timing['elapsed_str']}），请先结题或 `!cp cancel` 后再抽二刷题。",
            sess,
            None,
        )

    item, pick_note = pick_blind_review_item(
        avoid_topics=sess.get("recent_topics", []),
        allow_upcoming=allow_upcoming,
        now=now_ts,
    )
    if not item:
        return False, pick_note, sess, None

    ok, msg, updated = start_problem(
        store,
        conv_id,
        name=item["problem"],
        topic=item.get("topic", ""),
        url=item.get("url", ""),
        lock_min=lock_min,
        is_review=True,
        saved_cue=item.get("cue", ""),
        review_stage=int(item.get("stage", 0)),
        review_lapses=int(item.get("lapses", 0)),
        now=now_ts,
    )
    if not ok:
        return False, msg, updated, None
    return True, pick_note, updated, item


def pause_problem(
    store: dict[str, Any],
    conv_id: str,
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    now_ts = time.time() if now is None else now
    sess = get_session(store, conv_id)
    if not sess:
        return False, "当前会话未开启算竞刷题模式。", {}
    cur = sess.get("current_problem")
    if not cur:
        return False, "当前没有进行中的题目可以暂停。", sess

    _normalize_problem_timer(cur)
    if cur["paused"]:
        t = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
        return (
            False,
            f"题目「{cur['name']}」已经处于暂停状态（有效思考 {t['elapsed_str']}，距下一级还剩 {t['remaining_str']}）。",
            sess,
        )

    seg_start = float(cur.get("segment_start_ts") or cur["start_ts"])
    cur["active_elapsed_sec"] = float(cur.get("active_elapsed_sec", 0.0)) + max(0.0, now_ts - seg_start)
    cur["segment_start_ts"] = None
    cur["paused"] = True
    cur["paused_at"] = now_ts
    cur["pause_count"] = int(cur.get("pause_count", 0)) + 1
    sess["updated_at"] = now_ts
    save_store(store)

    t = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
    return (
        True,
        (
            f"已暂停「{cur['name']}」倒计时｜有效思考已定格在 {t['elapsed_str']}"
            + (f"，距解锁 {t['next_tier_name']} 还剩 {t['remaining_str']}" if t["next_tier"] else "")
            + "。回来后发「继续」或点击悬浮计时器上的「▶ 继续」即可恢复。"
        ),
        sess,
    )


def resume_problem(
    store: dict[str, Any],
    conv_id: str,
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    now_ts = time.time() if now is None else now
    sess = get_session(store, conv_id)
    if not sess:
        return False, "当前会话未开启算竞刷题模式。", {}
    cur = sess.get("current_problem")
    if not cur:
        return False, "当前没有进行中的题目可以恢复。", sess

    _normalize_problem_timer(cur)
    if not cur["paused"]:
        t = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
        return (
            False,
            f"题目「{cur['name']}」倒计时本来就在运行中（有效思考 {t['elapsed_str']}）。",
            sess,
        )

    paused_dur = max(0.0, now_ts - float(cur["paused_at"])) if cur.get("paused_at") else 0.0
    cur["total_paused_sec"] = float(cur.get("total_paused_sec", 0.0)) + paused_dur
    cur["segment_start_ts"] = now_ts
    cur["paused"] = False
    cur["paused_at"] = None
    sess["updated_at"] = now_ts
    save_store(store)

    t = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
    return (
        True,
        (
            f"已恢复「{cur['name']}」倒计时（本次暂停 {format_duration(paused_dur)}）｜"
            f"当前有效思考 {t['elapsed_str']}"
            + (
                f"，距解锁 {t['next_tier_name']} 还剩 {t['remaining_str']}（预计 {t['unlock_clock']}）"
                if t["next_tier"] and t["remaining"] > 0
                else (f"，{t['next_tier_name']} 已解锁" if t["next_tier"] else "")
            )
            + "。"
        ),
        sess,
    )


def record_hint(
    store: dict[str, Any],
    conv_id: str,
    note: str = "",
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    now_ts = time.time() if now is None else now
    sess = get_session(store, conv_id)
    if not sess:
        return False, "当前会话未开启算竞刷题模式。", {}
    cur = sess.get("current_problem")
    if not cur:
        return False, "当前没有正在进行的题目。", sess

    timing = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
    if timing["paused"]:
        return False, "当前计时处于暂停状态，请先发「继续」或 `!cp resume` 恢复倒计时。", sess
    if timing["next_tier"] is None:
        return False, "本题已解锁至最高级 Tier 3，无需再扣体力（依然严禁输出代码）。", sess
    if timing["remaining"] > 0:
        return (
            False,
            (
                f"尚未到达解锁时间：当前有效思考 {timing['elapsed_str']}，"
                f"距离解锁 {timing['next_tier_name']} 还剩 {timing['remaining_str']}。"
            ),
            sess,
        )

    cost = timing["next_cost"]
    stamina = int(sess.get("stamina", 0))
    if stamina < cost:
        return (
            False,
            (
                f"体力值不足：解锁 {timing['next_tier_name']} 需要 {cost} 点体力，"
                f"当前剩余 {stamina}/{sess.get('max_stamina', MAX_STAMINA)}。"
                "请先独立 AC 一道题回血（+2 体力），或使用「验假：」自检思路。"
            ),
            sess,
        )

    new_tier = int(timing["next_tier"])
    sess["stamina"] = stamina - cost
    cur["tier"] = new_tier
    cur["last_hint_ts"] = now_ts
    cur["last_hint_elapsed_sec"] = timing["elapsed"]
    cur.setdefault("hint_history", []).append(
        {
            "tier": new_tier,
            "ts": now_ts,
            "elapsed_sec": int(timing["elapsed"]),
            "cost": cost,
            "note": note.strip(),
        }
    )
    sess["updated_at"] = now_ts
    save_store(store)
    return True, f"已解锁 {TIER_NAMES[new_tier]}（扣除 {cost} 点体力，剩余 {sess['stamina']}/{sess['max_stamina']}）。", sess


def _problem_md_label(name: str, url: str) -> str:
    return f"[{name}]({url})" if url else name


def _append_practice_log(record: dict[str, Any]) -> None:
    hist_path = get_history_path()
    with hist_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    log_path = get_practice_log_path()
    if not log_path.exists():
        log_path.write_text(
            "# 算竞刷题记录\n\n"
            "| 日期 | 题目 | 专题 | 结果 | 有效耗时 | 最高提示 | 验假 | 错因与触发线索 |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n",
            encoding="utf-8",
        )
    date_str = datetime.fromtimestamp(record["finished_at"]).strftime("%Y-%m-%d %H:%M")
    topic = record.get("topic") or "-"
    ft_lbl = FAIL_TYPE_LABELS.get(record.get("fail_type", ""), "") if record.get("fail_type") else ""
    takeaway = (record.get("takeaway") or "").replace("|", "\\|").replace("\n", " ")
    note_cell = f"[{ft_lbl}] {takeaway}".strip() if ft_lbl and takeaway else (takeaway or ft_lbl or "-")
    tier_label = f"Tier {record['tier']}" if record["tier"] > 0 else "0（独立）"
    prob_label = _problem_md_label(record["problem"], record.get("url", ""))
    line = (
        f"| {date_str} | {prob_label} | {topic} | {record['result_label']} | "
        f"{format_duration(record['elapsed_sec'])} | {tier_label} | "
        f"{record['verify_count']} | {note_cell} |\n"
    )
    with log_path.open("a", encoding="utf-8") as f:
        f.write(line)


def finish_problem(
    store: dict[str, Any],
    conv_id: str,
    outcome: str,
    takeaway: str = "",
    fail_type: str = "",
    rating: str = "",
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Settle the current problem as 'ac', 'review_pass' (oral verification), or 'give_up'."""
    now_ts = time.time() if now is None else now
    sess = get_session(store, conv_id)
    if not sess:
        return False, "当前会话未开启算竞刷题模式。", {}
    cur = sess.get("current_problem")
    if not cur:
        return False, "当前没有正在进行的题目。", sess

    timing = compute_problem_timing(cur, now=now_ts, default_lock_min=sess.get("default_lock_min"))
    if outcome == "give_up" and not timing["can_give_up"]:
        return (
            False,
            (
                f"前 {timing['lock_min']} 分钟有效思考内禁止 Give Up！"
                f"（当前有效思考 {timing['elapsed_str']}，还剩 {timing['remaining_str']}）。"
                "如果是开题输错链接/题号，请用 `!cp cancel`。"
            ),
            sess,
        )

    is_review = bool(cur.get("is_review", False))
    if outcome == "review_pass" and not is_review:
        return False, "当前题目不是二刷盲抽题；普通刷题请完成代码后发「AC了」结题。", sess

    tier = int(cur.get("tier", 0))
    verify_count = int(cur.get("verify_count", 0))
    stats = sess.setdefault(
        "stats",
        {"solved": 0, "independent_ac": 0, "tier1_ac": 0, "heavy_hint_ac": 0, "give_ups": 0, "reviews_passed": 0},
    )
    stats.setdefault("reviews_passed", 0)
    max_stamina = int(sess.get("max_stamina", MAX_STAMINA))
    stamina_delta = 0
    needs_review = False
    review_msg = ""
    chosen_rating = ""
    norm_ft = normalize_fail_type(fail_type) if fail_type.strip() else "idea"

    if outcome in ("ac", "review_pass"):
        stats["solved"] += 1
        if is_review:
            stats["reviews_passed"] += 1
        if tier == 0:
            stats["independent_ac"] += 1
            stamina_delta = 2 if outcome == "ac" else 1
            sess["independent_streak"] = int(sess.get("independent_streak", 0)) + 1
            result_label = "二刷口胡通过" if outcome == "review_pass" else ("二刷独立 AC" if is_review else "独立 AC")
        elif tier == 1:
            stats["tier1_ac"] += 1
            stamina_delta = 1
            sess["independent_streak"] = 0
            result_label = "二刷轻提示通过" if is_review else "轻提示 AC"
        else:
            stats["heavy_hint_ac"] += 1
            stamina_delta = 0
            sess["independent_streak"] = 0
            needs_review = True
            result_label = "二刷重提示通过" if is_review else "重提示 AC [已入二刷]"
        sess["stamina"] = min(max_stamina, int(sess.get("stamina", 0)) + stamina_delta)
    else:
        stats["give_ups"] += 1
        sess["independent_streak"] = 0
        needs_review = True
        result_label = "二刷 Give Up" if is_review else "Give Up [已入二刷]"

    # Review queue integration
    if is_review:
        if outcome == "give_up" or tier > 0:
            chosen_rating = "again"
        else:
            chosen_rating = normalize_rating(rating) or suggest_review_rating(
                outcome, tier, timing["elapsed"], verify_count
            )
        _, review_msg, _ = apply_review_rating(
            problem=cur["name"],
            rating=chosen_rating,
            pass_mode="oral" if outcome == "review_pass" else outcome,
            cue=takeaway,
            elapsed_sec=int(timing["elapsed"]),
            tier=tier,
            now=now_ts,
        )
        sess["last_reviewed_problem"] = cur["name"]
    elif needs_review:
        item = enroll_review_item(
            problem=cur["name"],
            url=cur.get("url", ""),
            topic=cur.get("topic", ""),
            fail_type=norm_ft,
            cue=takeaway,
            reason=result_label,
            elapsed_sec=int(timing["elapsed"]),
            tier=tier,
            now=now_ts,
        )
        review_msg = (
            f"📅 已自动加入二刷队列（错因：{FAIL_TYPE_LABELS[item['fail_type']]} → "
            f"+{item['interval_days']} 天后 {item['next_due_date']} 首次盲抽）"
        )

    # Track recent topics for anti-clustering interleaving
    if cur.get("topic"):
        rt = list(sess.get("recent_topics", []))
        rt.append(cur["topic"])
        sess["recent_topics"] = rt[-6:]
        record_recent_topic(cur["topic"])

    record = {
        "problem": cur["name"],
        "url": cur.get("url", ""),
        "topic": cur.get("topic", ""),
        "lock_min": int(timing["lock_min"]),
        "is_review": is_review,
        "outcome": outcome,
        "result_label": result_label,
        "tier": tier,
        "verify_count": verify_count,
        "elapsed_sec": int(timing["elapsed"]),
        "paused_sec": int(timing["total_paused_sec"]),
        "pause_count": int(timing["pause_count"]),
        "started_at": cur["start_ts"],
        "finished_at": now_ts,
        "stamina_delta": stamina_delta,
        "needs_review": needs_review,
        "fail_type": norm_ft if (needs_review or fail_type.strip()) else "",
        "review_rating": chosen_rating,
        "takeaway": takeaway.strip(),
        "conversation_id": conv_id,
    }
    _append_practice_log(record)

    sess["last_finished_problem"] = {
        "problem": cur["name"],
        "url": cur.get("url", ""),
        "topic": cur.get("topic", ""),
        "elapsed_sec": int(timing["elapsed"]),
        "tier": tier,
    }
    sess["current_problem"] = None
    sess["updated_at"] = now_ts
    save_store(store)

    summary_parts = [
        f"已结算「{record['problem']}」：{result_label}",
        f"有效耗时 {format_duration(record['elapsed_sec'])}"
        + (f"（暂停 {format_duration(record['paused_sec'])}）" if record["paused_sec"] > 0 else ""),
        f"体力 {'+' if stamina_delta >= 0 else ''}{stamina_delta}（当前 {sess['stamina']}/{max_stamina}）",
        f"独立连胜 {sess['independent_streak']}",
    ]
    summary = "｜".join(summary_parts)
    if review_msg:
        summary += f"\n{review_msg}"
    return True, summary, sess


def manual_mark_review(
    store: dict[str, Any],
    conv_id: str,
    problem: str = "",
    url: str = "",
    topic: str = "",
    fail_type: str = "idea",
    cue: str = "",
    now: float | None = None,
) -> tuple[bool, str]:
    """Manually enroll current problem, last finished problem, or explicit problem into review_queue."""
    sess = get_session(store, conv_id)
    target_prob = problem.strip()
    target_url = url.strip() or extract_url(target_prob)
    target_topic = topic.strip()
    elapsed_sec = 0
    tier = 0

    if target_url and (not target_prob or target_prob.startswith(("http://", "https://"))):
        target_prob = parse_problem_name_from_url(target_url)

    if not target_prob and sess:
        cur = sess.get("current_problem")
        last = sess.get("last_finished_problem")
        if cur:
            target_prob = cur["name"]
            target_url = target_url or cur.get("url", "")
            target_topic = target_topic or cur.get("topic", "")
            tier = int(cur.get("tier", 0))
        elif isinstance(last, dict):
            target_prob = last["problem"]
            target_url = target_url or last.get("url", "")
            target_topic = target_topic or last.get("topic", "")
            elapsed_sec = int(last.get("elapsed_sec", 0))
            tier = int(last.get("tier", 0))

    if not target_prob:
        return False, "请指定要加入二刷的题号/链接，或先完成/开启一道题后再执行 `!cp mark`。"

    item = enroll_review_item(
        problem=target_prob,
        url=target_url,
        topic=target_topic,
        fail_type=fail_type,
        cue=cue,
        reason="手动收藏二刷",
        elapsed_sec=elapsed_sec,
        tier=tier,
        now=now,
    )
    return (
        True,
        (
            f"📌 已将「{item['problem']}」加入二刷队列（错因：{FAIL_TYPE_LABELS[item['fail_type']]} → "
            f"+{item['interval_days']} 天后 {item['next_due_date']} 首次盲抽）。"
        ),
    )


def update_last_takeaway(
    conv_id: str,
    takeaway: str,
    fail_type: str = "",
    topic: str = "",
) -> tuple[bool, str]:
    clean = takeaway.strip().replace("|", "\\|").replace("\n", " ")
    if not clean and not fail_type.strip():
        return False, "复盘内容为空。"

    hist_path = get_history_path()
    if not hist_path.exists():
        return False, "暂无已结算的刷题记录。"

    lines = [ln for ln in hist_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    target_idx = -1
    records: list[dict[str, Any]] = []
    for idx, ln in enumerate(lines):
        rec = json.loads(ln)
        records.append(rec)
        if rec.get("conversation_id") == conv_id:
            target_idx = idx
    if target_idx < 0:
        return False, "本会话还没有已结算的题目记录。"

    rec = records[target_idx]
    if clean:
        rec["takeaway"] = takeaway.strip()
    if fail_type.strip():
        rec["fail_type"] = normalize_fail_type(fail_type)
    if topic.strip():
        rec["topic"] = topic.strip()

    hist_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )

    # Update practice_log.md
    prob_md = _problem_md_label(rec["problem"], rec.get("url", ""))
    ft_lbl = FAIL_TYPE_LABELS.get(rec.get("fail_type", ""), "") if rec.get("fail_type") else ""
    note_cell = f"[{ft_lbl}] {clean}".strip() if ft_lbl and clean else (clean or ft_lbl or "-")
    log_path = get_practice_log_path()
    if log_path.exists():
        log_lines = log_path.read_text(encoding="utf-8").splitlines()
        for i in range(len(log_lines) - 1, -1, -1):
            if f"| {prob_md} |" in log_lines[i] or f"| {rec['problem']} |" in log_lines[i]:
                parts = log_lines[i].split("|")
                if len(parts) >= 9:
                    parts[-2] = f" {note_cell} "
                    log_lines[i] = "|".join(parts)
                    log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
                    break

    # Sync cue & fail_type into review_queue.json if present (may also adjust 3d vs 7d initial interval!)
    updated_item = update_review_item_meta(
        problem=rec["problem"],
        cue=takeaway,
        fail_type=fail_type,
        topic=topic,
    )
    extra = ""
    if updated_item and updated_item.get("status") == "active":
        extra = f"（二刷排期已同步：{FAIL_TYPE_LABELS[updated_item['fail_type']]} → {updated_item['next_due_date']}）"
    return True, f"已更新「{rec['problem']}」复盘线索：{takeaway.strip() or ft_lbl}{extra}"


def cancel_problem(store: dict[str, Any], conv_id: str) -> tuple[bool, str, dict[str, Any]]:
    sess = get_session(store, conv_id)
    if not sess:
        return False, "当前会话未开启算竞刷题模式。", {}
    cur = sess.get("current_problem")
    if not cur:
        return False, "当前没有进行中的题目可取消。", sess
    name = cur["name"]
    sess["current_problem"] = None
    sess["updated_at"] = time.time()
    save_store(store)
    return True, f"已取消题目「{name}」（未计入战绩与二刷队列）。", sess


def deactivate_session(store: dict[str, Any], conv_id: str) -> tuple[bool, dict[str, Any] | None]:
    sess = get_session(store, conv_id)
    if not sess:
        return False, None
    snapshot = json.loads(json.dumps(sess))
    sess["active"] = False
    sess["ended_at"] = time.time()
    sess["current_problem"] = None
    save_store(store)
    return True, snapshot


def format_status_text(
    sess: dict[str, Any],
    now: float | None = None,
    hide_review_spoilers: bool = True,
) -> str:
    stats = sess.get("stats", {})
    lines = [
        (
            f"默认锁时：{sess.get('default_lock_min', DEFAULT_LOCK_MIN)}m｜"
            f"体力：{sess.get('stamina', 0)}/{sess.get('max_stamina', MAX_STAMINA)}｜"
            f"独立连胜：{sess.get('independent_streak', 0)}"
        ),
        (
            f"本场战绩：AC {stats.get('solved', 0)}（独立 {stats.get('independent_ac', 0)} / "
            f"轻提示 {stats.get('tier1_ac', 0)} / 重提示 {stats.get('heavy_hint_ac', 0)} / "
            f"二刷通过 {stats.get('reviews_passed', 0)}）｜Give Up {stats.get('give_ups', 0)}"
        ),
    ]
    cur = sess.get("current_problem")
    if cur:
        t = compute_problem_timing(cur, now=now, default_lock_min=sess.get("default_lock_min"))
        is_rev = bool(cur.get("is_review", False))
        # CRITICAL ANTI-SPOILER: hide topic during blind review while tier == 0
        show_topic = bool(cur.get("topic")) and not (is_rev and hide_review_spoilers and t["tier"] == 0)
        topic_str = f"（{cur['topic']}）" if show_topic else ("（🔁 盲抽二刷 · 专题已隐藏）" if is_rev else "")
        url_str = f" | {cur['url']}" if cur.get("url") else ""
        state_badge = "⏸️ 已暂停" if t["paused"] else "⏱️ 计时中"
        lines.append(f"当前题目：{cur['name']}{topic_str}{url_str}")
        pause_extra = f"｜累计暂停：{t['total_paused_str']}" if t["total_paused_sec"] > 0 else ""
        lines.append(
            f"状态：{state_badge}｜锁时 {t['lock_min']}m｜有效思考：{t['elapsed_str']}{pause_extra}｜"
            f"提示等级：Tier {t['tier']}｜验假：{cur.get('verify_count', 0)}"
        )
        if t["next_tier"] is not None:
            if t["remaining"] > 0:
                clock_note = "（已暂停）" if t["paused"] else f"（预计 {t['unlock_clock']}）"
                lines.append(
                    f"下一级：{t['next_tier_name']}（消耗 {t['next_cost']} 体力）— 还剩 {t['remaining_str']} 解锁{clock_note}"
                )
            else:
                lines.append(
                    f"下一级：{t['next_tier_name']}（消耗 {t['next_cost']} 体力）— 已解锁（提交 1~2 句思考底稿即可领取）"
                )
        else:
            lines.append("提示等级已满（Tier 3），可进行零代码思路核对与边界排查。")
    else:
        lines.append("当前题目：无（直接发题目链接说「我开始刷这题了」开始新题，可加「锁25分钟」自定锁时）")
        due, _, _ = get_due_and_upcoming(now=now)
        if due:
            lines.append(f"📌 今日到期二刷：{len(due)} 题（建议每天 1~2 题，发「盲抽二刷」或 `!cp review start` 脱标签开刷）")
    return "\n".join(lines)
