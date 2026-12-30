"""FSRS-inspired spaced repetition review queue & spoiler-safe blind-draw engine for cp-coach.

Key learning-science mechanics:
1. Initial interval by failure type (prevents 3-day episodic memory illusion on insight problems):
   - impl (implementation/edge-case bug): +3 days (execution fluency)
   - idea / model / knowledge (insight/transformation gap): +7 days (true reconstruction)
2. 4-grade dynamic scheduling (Again / Hard / Good / Easy) instead of rigid fixed intervals.
3. Anti-topic-clustering blind draw (Rohrer & Taylor interleaving):
   prioritizes due problems whose topic differs from recently practiced topics.
4. Spoiler-safe review_list.md: hides topic and saved cue behind collapsible <details> blocks.
"""

from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

FAIL_TYPE_LABELS: dict[str, str] = {
    "impl": "实现/细节坑",
    "idea": "思路/转化卡壳",
    "model": "模型识别",
    "knowledge": "知识盲区",
}

FAIL_TYPE_INIT_DAYS: dict[str, int] = {
    "impl": 3,
    "idea": 7,
    "model": 7,
    "knowledge": 7,
}

RATING_LABELS: dict[str, str] = {
    "again": "Again（卡住/需提示 → +3天重来）",
    "hard": "Hard（独立但吃力 → 5~7天巩固）",
    "good": "Good（正常独立做出 → 间隔拉长/毕业）",
    "easy": "Easy（一眼秒破 → 快速跳档/毕业）",
}


def get_data_dir() -> Path:
    override = os.environ.get("CP_COACH_DATA_DIR")
    if override:
        data_dir = Path(override)
    else:
        data_dir = Path.home() / ".gemini" / "config" / "cp-coach-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_review_queue_path() -> Path:
    return get_data_dir() / "review_queue.json"


def get_review_list_path() -> Path:
    return get_data_dir() / "review_list.md"


def normalize_problem_key(problem: str) -> str:
    return "".join(problem.strip().split()).upper()


def normalize_fail_type(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in ("impl", "implementation", "code", "bug", "detail", "wa", "实现", "细节", "代码", "边界"):
        return "impl"
    if val in ("model", "modeling", "建模", "模型", "识别"):
        return "model"
    if val in ("knowledge", "algo", "algorithm", "知识", "盲区", "套路", "算法"):
        return "knowledge"
    return "idea"


def normalize_rating(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in ("again", "fail", "reset", "1", "重来", "不会", "忘了"):
        return "again"
    if val in ("hard", "2", "吃力", "困难", "勉强"):
        return "hard"
    if val in ("easy", "4", "秒", "秒杀", "简单", "轻松"):
        return "easy"
    if val in ("good", "3", "正常", "良好", "通过"):
        return "good"
    return ""


def _today_from_ts(now_ts: float) -> date:
    return datetime.fromtimestamp(now_ts).date()


def _date_str(d: date) -> str:
    return d.strftime("%Y-%m-%d")


def load_review_queue() -> dict[str, Any]:
    path = get_review_queue_path()
    if not path.exists():
        return {"version": 2, "recent_topics": [], "items": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            return {"version": 2, "recent_topics": [], "items": {}}
        data.setdefault("recent_topics", [])
        return data
    except Exception:
        return {"version": 2, "recent_topics": [], "items": {}}


def save_review_queue(queue: dict[str, Any]) -> None:
    path = get_review_queue_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    render_review_list_md(queue)


def record_recent_topic(topic: str) -> None:
    clean = topic.strip()
    if not clean:
        return
    q = load_review_queue()
    recent = [t for t in q.get("recent_topics", []) if isinstance(t, str) and t.strip()]
    recent.append(clean)
    q["recent_topics"] = recent[-8:]
    save_review_queue(q)


def enroll_review_item(
    problem: str,
    url: str = "",
    topic: str = "",
    fail_type: str = "idea",
    cue: str = "",
    reason: str = "",
    elapsed_sec: int = 0,
    tier: int = 0,
    now: float | None = None,
) -> dict[str, Any]:
    now_ts = time.time() if now is None else now
    today = _today_from_ts(now_ts)
    ft = normalize_fail_type(fail_type)
    init_days = FAIL_TYPE_INIT_DAYS[ft]
    due_date = today + timedelta(days=init_days)

    q = load_review_queue()
    key = normalize_problem_key(problem)
    existing = q["items"].get(key)

    if isinstance(existing, dict):
        item = existing
        item["problem"] = problem.strip() or item["problem"]
        if url.strip():
            item["url"] = url.strip()
        if topic.strip():
            item["topic"] = topic.strip()
        if cue.strip():
            item["cue"] = cue.strip()
        item["fail_type"] = ft
        item["status"] = "active"
        item["stage"] = 0
        item["interval_days"] = init_days
        item["next_due_date"] = _date_str(due_date)
        item["next_due_at"] = now_ts + init_days * 86400
        item["last_elapsed_sec"] = elapsed_sec
        item["last_tier"] = tier
        item["updated_at"] = now_ts
        item.setdefault("history", []).append(
            {
                "ts": now_ts,
                "event": "re-enrolled",
                "reason": reason,
                "fail_type": ft,
                "interval_days": init_days,
            }
        )
    else:
        item = {
            "key": key,
            "problem": problem.strip(),
            "url": url.strip(),
            "topic": topic.strip(),
            "fail_type": ft,
            "cue": cue.strip(),
            "status": "active",
            "stage": 0,
            "interval_days": init_days,
            "next_due_date": _date_str(due_date),
            "next_due_at": now_ts + init_days * 86400,
            "lapses": 0,
            "review_count": 0,
            "last_elapsed_sec": elapsed_sec,
            "last_tier": tier,
            "created_at": now_ts,
            "updated_at": now_ts,
            "history": [
                {
                    "ts": now_ts,
                    "event": "enrolled",
                    "reason": reason,
                    "fail_type": ft,
                    "interval_days": init_days,
                }
            ],
        }
        q["items"][key] = item

    save_review_queue(q)
    return item


def update_review_item_meta(
    problem: str,
    cue: str = "",
    fail_type: str = "",
    topic: str = "",
    now: float | None = None,
) -> dict[str, Any] | None:
    q = load_review_queue()
    key = normalize_problem_key(problem)
    item = q["items"].get(key)
    if not isinstance(item, dict):
        return None
    now_ts = time.time() if now is None else now
    if cue.strip():
        item["cue"] = cue.strip()
    if topic.strip():
        item["topic"] = topic.strip()
    if fail_type.strip():
        ft = normalize_fail_type(fail_type)
        old_ft = item.get("fail_type", "idea")
        item["fail_type"] = ft
        # If not reviewed yet (stage 0 & review_count == 0), adjust initial due date to match fail_type
        if int(item.get("review_count", 0)) == 0 and ft != old_ft and item.get("status") == "active":
            init_days = FAIL_TYPE_INIT_DAYS[ft]
            base_day = _today_from_ts(float(item.get("created_at") or now_ts))
            due_date = base_day + timedelta(days=init_days)
            item["interval_days"] = init_days
            item["next_due_date"] = _date_str(due_date)
            item["next_due_at"] = float(item.get("created_at") or now_ts) + init_days * 86400
    item["updated_at"] = now_ts
    save_review_queue(q)
    return item


def suggest_review_rating(outcome: str, tier: int, elapsed_sec: float, verify_count: int) -> str:
    if outcome == "give_up" or tier > 0:
        return "again"
    if elapsed_sec <= 6 * 60 and verify_count <= 1:
        return "easy"
    if elapsed_sec <= 18 * 60:
        return "good"
    return "hard"


def apply_review_rating(
    problem: str,
    rating: str,
    pass_mode: str = "ac",
    cue: str = "",
    elapsed_sec: int = 0,
    tier: int = 0,
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Apply FSRS-inspired dynamic scheduling for a reviewed item."""
    now_ts = time.time() if now is None else now
    today = _today_from_ts(now_ts)
    norm_r = normalize_rating(rating)
    if not norm_r:
        return False, "无效的评分，请使用 again / hard / good / easy。", None

    q = load_review_queue()
    key = normalize_problem_key(problem)
    item = q["items"].get(key)
    if not isinstance(item, dict):
        return False, f"二刷队列中未找到题目「{problem}」。", None

    prev_stage = int(item.get("stage", 0))
    prev_days = int(item.get("interval_days", 7))
    lapses = int(item.get("lapses", 0))

    # Save snapshot before applying so `!cp rate` can cleanly re-rate the same review!
    item["prev_snapshot"] = {
        "status": item.get("status", "active"),
        "stage": prev_stage,
        "interval_days": prev_days,
        "lapses": lapses,
        "next_due_date": item.get("next_due_date", ""),
        "next_due_at": item.get("next_due_at", now_ts),
    }

    graduated = False
    if norm_r == "again":
        lapses += 1
        new_stage = 0
        new_days = 3
        new_status = "active"
    elif norm_r == "hard":
        new_stage = prev_stage
        new_days = max(5, min(7, int(round(prev_days * 0.8)) or 5))
        new_status = "active"
    elif norm_r == "good":
        new_stage = prev_stage + 1
        if prev_stage == 0:
            new_days = 14 if prev_days <= 4 else 21
            new_status = "active"
        elif prev_stage == 1 and lapses >= 1:
            # Stubborn card gets one final +30d confirmation before graduating
            new_days = 30
            new_status = "active"
        else:
            new_days = 0
            new_status = "graduated"
            graduated = True
    else:  # easy
        if prev_stage == 0 and lapses == 0:
            new_stage = 1
            new_days = 30
            new_status = "active"
        elif prev_stage == 0 and lapses >= 1:
            new_stage = 1
            new_days = 21
            new_status = "active"
        else:
            new_stage = prev_stage + 1
            new_days = 0
            new_status = "graduated"
            graduated = True

    item["status"] = new_status
    item["stage"] = new_stage
    item["lapses"] = lapses
    item["interval_days"] = new_days
    item["review_count"] = int(item.get("review_count", 0)) + 1
    item["last_elapsed_sec"] = elapsed_sec
    item["last_tier"] = tier
    item["last_rating"] = norm_r
    item["last_pass_mode"] = pass_mode
    item["last_reviewed_at"] = now_ts
    item["updated_at"] = now_ts
    if cue.strip():
        item["cue"] = cue.strip()

    if graduated:
        item["next_due_date"] = ""
        item["next_due_at"] = 0
        item["graduated_at"] = now_ts
        msg = f"🎓 恭喜！「{item['problem']}」已正式毕业（评分：{norm_r.upper()}），移出复习队列！"
    else:
        due_date = today + timedelta(days=new_days)
        item["next_due_date"] = _date_str(due_date)
        item["next_due_at"] = now_ts + new_days * 86400
        stubborn_tag = f"｜顽固次数 {lapses}" if lapses > 0 else ""
        msg = (
            f"📅 二刷已排期（评分：{norm_r.upper()}）：「{item['problem']}」"
            f"将在 +{new_days} 天后（{item['next_due_date']}）再次盲抽复测"
            f"（Stage {new_stage}{stubborn_tag}）。"
        )

    item.setdefault("history", []).append(
        {
            "ts": now_ts,
            "event": f"review_{pass_mode}",
            "rating": norm_r,
            "new_stage": new_stage,
            "interval_days": new_days,
            "graduated": graduated,
        }
    )
    save_review_queue(q)
    return True, msg, item


def rerating_last_review(
    problem: str,
    new_rating: str,
    now: float | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Re-apply a different rating to the just-reviewed item using its saved pre-review snapshot."""
    q = load_review_queue()
    key = normalize_problem_key(problem)
    item = q["items"].get(key)
    if not isinstance(item, dict) or not isinstance(item.get("prev_snapshot"), dict):
        return False, f"「{problem}」没有可调整的最近一次二刷记录。", None

    snap = item["prev_snapshot"]
    item["status"] = snap["status"]
    item["stage"] = snap["stage"]
    item["interval_days"] = snap["interval_days"]
    item["lapses"] = snap["lapses"]
    item["next_due_date"] = snap["next_due_date"]
    item["next_due_at"] = snap["next_due_at"]
    item["review_count"] = max(0, int(item.get("review_count", 1)) - 1)
    save_review_queue(q)

    return apply_review_rating(
        problem=item["problem"],
        rating=new_rating,
        pass_mode=str(item.get("last_pass_mode", "ac")),
        elapsed_sec=int(item.get("last_elapsed_sec", 0)),
        tier=int(item.get("last_tier", 0)),
        now=now,
    )


def get_due_and_upcoming(now: float | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    now_ts = time.time() if now is None else now
    today_str = _date_str(_today_from_ts(now_ts))
    q = load_review_queue()
    due: list[dict[str, Any]] = []
    upcoming: list[dict[str, Any]] = []
    graduated: list[dict[str, Any]] = []

    for item in q.get("items", {}).values():
        if not isinstance(item, dict):
            continue
        if item.get("status") == "graduated":
            graduated.append(item)
        else:
            nd = str(item.get("next_due_date") or "")
            if not nd or nd <= today_str:
                due.append(item)
            else:
                upcoming.append(item)

    due.sort(key=lambda x: (str(x.get("next_due_date") or ""), -int(x.get("lapses", 0)), float(x.get("created_at", 0))))
    upcoming.sort(key=lambda x: (str(x.get("next_due_date") or ""), float(x.get("created_at", 0))))
    graduated.sort(key=lambda x: float(x.get("graduated_at", 0)), reverse=True)
    return due, upcoming, graduated


def pick_blind_review_item(
    avoid_topics: list[str] | None = None,
    allow_upcoming: bool = False,
    now: float | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Select 1 problem for blind review with Rohrer-Taylor anti-topic-clustering."""
    due, upcoming, _ = get_due_and_upcoming(now=now)
    q = load_review_queue()

    pool = due if due else (upcoming if allow_upcoming else [])
    if not pool:
        if upcoming:
            nxt = upcoming[0]
            return None, (
                f"今日暂无到期二刷题（下一道到期在 {nxt['next_due_date']}，共 {len(upcoming)} 道待复习）。"
                "如需提前盲抽，可发 `!cp review start --any`。"
            )
        return None, "二刷队列目前为空！用 Tier 2/3 或 Give Up 结题会自动入队，也可以用 `!cp mark` 手动收藏好题。"

    recent = list(avoid_topics or []) + list(q.get("recent_topics", []))
    last_topic = recent[-1].strip().lower() if recent else ""
    recent_set = {t.strip().lower() for t in recent[-2:] if t and t.strip()}

    def _score(item: dict[str, Any]) -> tuple[int, int, str, int]:
        topic_l = str(item.get("topic") or "").strip().lower()
        same_as_last = 1 if (last_topic and topic_l and topic_l == last_topic) else 0
        in_recent = 1 if (recent_set and topic_l and topic_l in recent_set) else 0
        return (
            same_as_last,
            in_recent,
            str(item.get("next_due_date") or ""),
            -int(item.get("lapses", 0)),
        )

    pool_sorted = sorted(pool, key=_score)
    chosen = pool_sorted[0]
    interleaved = bool(last_topic and str(chosen.get("topic") or "").strip().lower() != last_topic)
    note = "已自动避开刚刷过的同专题（异质穿插）" if interleaved else "按到期与顽固度优先抽取"
    return chosen, note


def format_spoiler_safe_review_overview(now: float | None = None) -> str:
    due, upcoming, graduated = get_due_and_upcoming(now=now)
    lines = [
        f"📚 二刷队列概况（已隐藏专题与复盘防剧透）：今日到期 **{len(due)}** 题｜即将到期 **{len(upcoming)}** 题｜已毕业 **{len(graduated)}** 题",
    ]
    if due:
        lines.append("\n🔥 **今日到期（建议今天盲抽 1~2 题，发「盲抽二刷」或 `!cp review start`）：**")
        for it in due[:10]:
            lbl = f"[{it['problem']}]({it['url']})" if it.get("url") else it["problem"]
            stub = f"｜顽固×{it['lapses']}" if int(it.get("lapses", 0)) > 0 else ""
            lines.append(f"- {lbl}（到期 {it['next_due_date']}｜Stage {it.get('stage', 0)}{stub}）")
        if len(due) > 10:
            lines.append(f"- ……还有 {len(due) - 10} 题")
    if upcoming:
        lines.append("\n📅 **即将到期：**")
        for it in upcoming[:6]:
            lbl = f"[{it['problem']}]({it['url']})" if it.get("url") else it["problem"]
            lines.append(f"- {lbl}（{it['next_due_date']}｜Stage {it.get('stage', 0)}）")
        if len(upcoming) > 6:
            lines.append(f"- ……还有 {len(upcoming) - 6} 题")
    if graduated:
        lines.append(f"\n🎓 **已毕业题目（最近 5 题）：**")
        for it in graduated[:5]:
            lbl = f"[{it['problem']}]({it['url']})" if it.get("url") else it["problem"]
            topic = f" · {it['topic']}" if it.get("topic") else ""
            lines.append(f"- {lbl}{topic}")
    return "\n".join(lines)


def render_review_list_md(queue: dict[str, Any] | None = None, now: float | None = None) -> None:
    """Regenerate spoiler-safe Markdown file review_list.md from review_queue.json."""
    now_ts = time.time() if now is None else now
    today_str = _date_str(_today_from_ts(now_ts))
    q = queue if queue is not None else load_review_queue()

    due: list[dict[str, Any]] = []
    upcoming: list[dict[str, Any]] = []
    graduated: list[dict[str, Any]] = []
    for item in q.get("items", {}).values():
        if not isinstance(item, dict):
            continue
        if item.get("status") == "graduated":
            graduated.append(item)
        else:
            nd = str(item.get("next_due_date") or "")
            if not nd or nd <= today_str:
                due.append(item)
            else:
                upcoming.append(item)

    due.sort(key=lambda x: (str(x.get("next_due_date") or ""), -int(x.get("lapses", 0))))
    upcoming.sort(key=lambda x: str(x.get("next_due_date") or ""))
    graduated.sort(key=lambda x: float(x.get("graduated_at", 0)), reverse=True)

    out: list[str] = [
        "# 算竞二刷清单（防剧透间隔重复）",
        "",
        "> 专题标签与历史复盘已折叠隐藏，防止点开清单就被剧透。在对话中发 `盲抽二刷` 或 `!cp review start` 即可跨专题脱标签开刷。",
        "",
        f"## 🔥 今日到期（{len(due)} 题）",
        "",
    ]
    if not due:
        out.append("_今日暂无到期题目。_")
        out.append("")
    else:
        for it in due:
            lbl = f"[{it['problem']}]({it['url']})" if it.get("url") else it["problem"]
            stub = f"｜⚠️ 顽固×{it['lapses']}" if int(it.get("lapses", 0)) > 0 else ""
            ft_lbl = FAIL_TYPE_LABELS.get(str(it.get("fail_type", "idea")), "思路/转化")
            topic = it.get("topic") or "未标专题"
            cue = it.get("cue") or "暂无记录"
            out.append(f"- [ ] **{lbl}**（到期 `{it['next_due_date']}`｜Stage {it.get('stage', 0)}{stub}）")
            out.append(
                f"  <details><summary>展开剧透信息（专题与上次触发线索）</summary>"
                f"专题：{topic}｜错因：{ft_lbl}｜触发线索：{cue}</details>"
            )
        out.append("")

    out.append(f"## 📅 即将到期（{len(upcoming)} 题）")
    out.append("")
    if not upcoming:
        out.append("_暂无后续排期题目。_")
        out.append("")
    else:
        for it in upcoming:
            lbl = f"[{it['problem']}]({it['url']})" if it.get("url") else it["problem"]
            ft_lbl = FAIL_TYPE_LABELS.get(str(it.get("fail_type", "idea")), "思路/转化")
            topic = it.get("topic") or "未标专题"
            cue = it.get("cue") or "暂无记录"
            out.append(f"- [ ] **{lbl}**（下次复习 `{it['next_due_date']}`｜Stage {it.get('stage', 0)}）")
            out.append(
                f"  <details><summary>展开剧透信息（专题与上次触发线索）</summary>"
                f"专题：{topic}｜错因：{ft_lbl}｜触发线索：{cue}</details>"
            )
        out.append("")

    out.append(f"## 🎓 已毕业（{len(graduated)} 题）")
    out.append("")
    if not graduated:
        out.append("_尚无已毕业题目，继续加油！_")
        out.append("")
    else:
        for it in graduated:
            lbl = f"[{it['problem']}]({it['url']})" if it.get("url") else it["problem"]
            topic = it.get("topic") or "-"
            cue = it.get("cue") or "-"
            out.append(f"- [x] **{lbl}**（{topic}｜复测 {it.get('review_count', 0)} 次毕业） — 线索：{cue}")
        out.append("")

    get_review_list_path().write_text("\n".join(out), encoding="utf-8")
