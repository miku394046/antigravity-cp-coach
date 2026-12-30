"""CLI helper invoked by the agent to manage cp-coach sessions, timing, and FSRS review queue."""

from __future__ import annotations

import argparse
import json
import sys

from coach_core import (
    DEFAULT_LOCK_MIN,
    cancel_problem,
    compute_problem_timing,
    deactivate_session,
    ensure_session,
    finish_problem,
    format_status_text,
    get_practice_log_path,
    get_session,
    launch_timer_hud,
    load_store,
    manual_mark_review,
    pause_problem,
    record_hint,
    resume_problem,
    save_store,
    start_blind_review,
    start_problem,
    update_last_takeaway,
)
from review_store import (
    format_spoiler_safe_review_overview,
    get_review_list_path,
    rerating_last_review,
)


def _emit(payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage cp-coach conversation state & review queue")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bind = sub.add_parser("bind", help="Activate cp-coach for a conversation")
    p_bind.add_argument("--conv", required=True)
    p_bind.add_argument("--lock", type=int, default=DEFAULT_LOCK_MIN)

    p_start = sub.add_parser("start", help="Start a problem timer with optional custom lock duration")
    p_start.add_argument("--conv", required=True)
    p_start.add_argument("--problem", default="")
    p_start.add_argument("--url", default="")
    p_start.add_argument("--topic", default="")
    p_start.add_argument("--lock", type=int, default=None)
    p_start.add_argument("--force", action="store_true")
    p_start.add_argument("--no-gui", action="store_true")

    p_rstart = sub.add_parser("review-start", help="Blind-draw 1 due review problem (interleaved, spoiler-free)")
    p_rstart.add_argument("--conv", required=True)
    p_rstart.add_argument("--lock", type=int, default=None)
    p_rstart.add_argument("--any", action="store_true", dest="allow_upcoming")
    p_rstart.add_argument("--no-gui", action="store_true")

    p_pause = sub.add_parser("pause", help="Pause the active problem countdown")
    p_pause.add_argument("--conv", required=True)

    p_resume = sub.add_parser("resume", help="Resume the paused problem countdown")
    p_resume.add_argument("--conv", required=True)

    p_timer = sub.add_parser("timer", help="Open the floating countdown HUD window")
    p_timer.add_argument("--conv", default="")

    p_status = sub.add_parser("status", help="Show current session status")
    p_status.add_argument("--conv", required=True)

    p_hint = sub.add_parser("hint", help="Consume stamina and unlock the next hint tier")
    p_hint.add_argument("--conv", required=True)
    p_hint.add_argument("--note", default="")

    p_ac = sub.add_parser("ac", help="Mark current problem as AC")
    p_ac.add_argument("--conv", required=True)
    p_ac.add_argument("--takeaway", default="")
    p_ac.add_argument("--fail-type", default="")
    p_ac.add_argument("--rating", default="")

    p_rpass = sub.add_parser("review-pass", help="Settle active blind-review problem via oral walkthrough verification")
    p_rpass.add_argument("--conv", required=True)
    p_rpass.add_argument("--rating", default="")
    p_rpass.add_argument("--takeaway", default="")

    p_giveup = sub.add_parser("giveup", help="Mark current problem as Give Up")
    p_giveup.add_argument("--conv", required=True)
    p_giveup.add_argument("--takeaway", default="")
    p_giveup.add_argument("--fail-type", default="")

    p_mark = sub.add_parser("mark", help="Manually enroll a problem into the spaced-repetition review queue")
    p_mark.add_argument("--conv", required=True)
    p_mark.add_argument("--problem", default="")
    p_mark.add_argument("--url", default="")
    p_mark.add_argument("--topic", default="")
    p_mark.add_argument("--fail-type", default="idea")
    p_mark.add_argument("--cue", default="")

    p_rate = sub.add_parser("rate", help="Re-rate the most recently reviewed problem (again/hard/good/easy)")
    p_rate.add_argument("--conv", required=True)
    p_rate.add_argument("--rating", required=True)
    p_rate.add_argument("--problem", default="")

    p_cancel = sub.add_parser("cancel", help="Cancel current problem without logging")
    p_cancel.add_argument("--conv", required=True)

    p_exit = sub.add_parser("exit", help="Deactivate cp-coach for this conversation")
    p_exit.add_argument("--conv", required=True)

    p_note = sub.add_parser("note", help="Update cue / fail-type / topic for the last finished problem")
    p_note.add_argument("--conv", required=True)
    p_note.add_argument("--takeaway", default="")
    p_note.add_argument("--fail-type", default="")
    p_note.add_argument("--topic", default="")

    sub.add_parser("review", help="Print spoiler-safe review queue overview")
    sub.add_parser("log", help="Print practice log")

    args = parser.parse_args()
    store = load_store()

    if args.cmd == "bind":
        sess = ensure_session(store, args.conv, lock_min=args.lock)
        save_store(store)
        _emit({"ok": True, "message": "已为当前会话开启算竞刷题模式。", "status": format_status_text(sess)})
        return 0

    if args.cmd == "start":
        ok, msg, sess = start_problem(
            store,
            args.conv,
            name=args.problem,
            topic=args.topic,
            url=args.url,
            lock_min=args.lock,
            force=args.force,
        )
        hud_launched = False
        if ok and not args.no_gui:
            hud_launched = launch_timer_hud(args.conv)
        out = {"ok": ok, "message": msg, "hud_launched": hud_launched}
        if sess:
            out["status"] = format_status_text(sess)
            if sess.get("current_problem"):
                out["timing"] = compute_problem_timing(
                    sess["current_problem"], default_lock_min=sess.get("default_lock_min")
                )
        _emit(out)
        return 0 if ok else 1

    if args.cmd == "review-start":
        ok, msg, sess, item = start_blind_review(
            store,
            args.conv,
            lock_min=args.lock,
            allow_upcoming=args.allow_upcoming,
        )
        hud_launched = False
        if ok and not args.no_gui:
            hud_launched = launch_timer_hud(args.conv)
        out = {
            "ok": ok,
            "message": msg,
            "hud_launched": hud_launched,
            "problem": item["problem"] if item else "",
            "url": item.get("url", "") if item else "",
            "status": format_status_text(sess) if sess else "",
        }
        _emit(out)
        return 0 if ok else 1

    if args.cmd == "pause":
        ok, msg, sess = pause_problem(store, args.conv)
        _emit({"ok": ok, "message": msg, "status": format_status_text(sess) if sess else ""})
        return 0 if ok else 1

    if args.cmd == "resume":
        ok, msg, sess = resume_problem(store, args.conv)
        _emit({"ok": ok, "message": msg, "status": format_status_text(sess) if sess else ""})
        return 0 if ok else 1

    if args.cmd == "timer":
        launched = launch_timer_hud(args.conv or None)
        _emit(
            {
                "ok": launched,
                "message": "已唤起桌面悬浮倒计时窗口（如果已打开则自动同步最新状态）。"
                if launched
                else "当前环境未启动图形倒计时窗口。",
            }
        )
        return 0

    if args.cmd == "status":
        sess = get_session(store, args.conv)
        if not sess:
            _emit({"ok": True, "active": False, "message": "当前会话未开启算竞刷题模式。"})
            return 0
        out = {"ok": True, "active": True, "status": format_status_text(sess)}
        if sess.get("current_problem"):
            out["timing"] = compute_problem_timing(
                sess["current_problem"], default_lock_min=sess.get("default_lock_min")
            )
        _emit(out)
        return 0

    if args.cmd == "hint":
        ok, msg, sess = record_hint(store, args.conv, note=args.note)
        out = {"ok": ok, "message": msg}
        if sess:
            out["status"] = format_status_text(sess)
            if sess.get("current_problem"):
                out["timing"] = compute_problem_timing(
                    sess["current_problem"], default_lock_min=sess.get("default_lock_min")
                )
        _emit(out)
        return 0 if ok else 1

    if args.cmd == "ac":
        ok, msg, sess = finish_problem(
            store,
            args.conv,
            outcome="ac",
            takeaway=args.takeaway,
            fail_type=args.fail_type,
            rating=args.rating,
        )
        _emit({"ok": ok, "message": msg, "status": format_status_text(sess) if sess else ""})
        return 0 if ok else 1

    if args.cmd == "review-pass":
        ok, msg, sess = finish_problem(
            store,
            args.conv,
            outcome="review_pass",
            takeaway=args.takeaway,
            rating=args.rating,
        )
        _emit({"ok": ok, "message": msg, "status": format_status_text(sess) if sess else ""})
        return 0 if ok else 1

    if args.cmd == "giveup":
        ok, msg, sess = finish_problem(
            store,
            args.conv,
            outcome="give_up",
            takeaway=args.takeaway,
            fail_type=args.fail_type,
        )
        _emit({"ok": ok, "message": msg, "status": format_status_text(sess) if sess else ""})
        return 0 if ok else 1

    if args.cmd == "mark":
        ok, msg = manual_mark_review(
            store,
            args.conv,
            problem=args.problem,
            url=args.url,
            topic=args.topic,
            fail_type=args.fail_type,
            cue=args.cue,
        )
        _emit({"ok": ok, "message": msg})
        return 0 if ok else 1

    if args.cmd == "rate":
        sess = get_session(store, args.conv)
        target_prob = args.problem.strip() or (sess.get("last_reviewed_problem") if sess else "") or ""
        if not target_prob:
            _emit({"ok": False, "message": "本会话暂无最近二刷记录可重新评分。"})
            return 1
        ok, msg, _ = rerating_last_review(target_prob, args.rating)
        _emit({"ok": ok, "message": msg})
        return 0 if ok else 1

    if args.cmd == "cancel":
        ok, msg, sess = cancel_problem(store, args.conv)
        _emit({"ok": ok, "message": msg, "status": format_status_text(sess) if sess else ""})
        return 0 if ok else 1

    if args.cmd == "exit":
        ok, snapshot = deactivate_session(store, args.conv)
        if not ok or not snapshot:
            _emit({"ok": True, "message": "当前会话原本未处于算竞刷题模式。"})
            return 0
        _emit(
            {
                "ok": True,
                "message": "已退出算竞刷题模式，当前会话已恢复为正常开发状态。",
                "final_status": format_status_text(snapshot),
            }
        )
        return 0

    if args.cmd == "note":
        ok, msg = update_last_takeaway(
            args.conv,
            takeaway=args.takeaway,
            fail_type=args.fail_type,
            topic=args.topic,
        )
        _emit({"ok": ok, "message": msg})
        return 0 if ok else 1

    if args.cmd == "review":
        _emit(
            {
                "ok": True,
                "path": str(get_review_list_path()),
                "overview": format_spoiler_safe_review_overview(),
            }
        )
        return 0

    if args.cmd == "log":
        p = get_practice_log_path()
        content = p.read_text(encoding="utf-8") if p.exists() else "目前还没有刷题记录。"
        _emit({"ok": True, "path": str(p), "content": content})
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
