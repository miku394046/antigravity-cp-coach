"""Floating always-on-top countdown timer HUD for cp-coach.

Syncs every 400ms with ~/.gemini/config/cp-coach-data/sessions.json.
- Supports one-click Pause / Resume directly from the desktop overlay.
- Spoiler-safe in blind review mode: hides topic tag until hints are unlocked.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import tkinter as tk
from typing import Any

from coach_core import (
    MAX_STAMINA,
    compute_problem_timing,
    get_latest_active_session,
    get_session,
    load_store,
    pause_problem,
    resume_problem,
)

# Catppuccin Mocha palette
BG = "#181825"
CARD = "#1e1e2e"
BORDER = "#313244"
TEXT = "#cdd6f4"
SUBTEXT = "#a6adc8"
RED = "#f38ba8"
AMBER = "#fab387"
GREEN = "#a6e3a1"
BLUE = "#89b4fa"
MAUVE = "#cba6f7"
BTN_BG = "#313244"
BTN_HOVER = "#45475a"


def _acquire_single_instance_mutex() -> Any:
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Local\\AntigravityCpCoachTimerHUD")
    if not mutex:
        return True
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)
        return None
    return mutex


class CpTimerHUD:
    def __init__(self, conv_id: str | None = None) -> None:
        self.preferred_conv_id = conv_id
        self.active_conv_id: str | None = conv_id
        self.pinned = True
        self._drag_x = 0
        self._drag_y = 0

        self.root = tk.Tk()
        self.root.title("CP Coach 倒计时")
        self.root.overrideredirect(True)
        self.root.configure(bg=BORDER)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", 0.96)
        except Exception:
            pass

        width, height = 316, 128
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        pos_x = max(20, screen_w - width - 28)
        pos_y = max(20, screen_h - height - 76)
        self.root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

        self.frame = tk.Frame(self.root, bg=BG, padx=12, pady=10)
        self.frame.pack(fill="both", expand=True, padx=1, pady=1)

        header = tk.Frame(self.frame, bg=BG)
        header.pack(fill="x")

        self.title_lbl = tk.Label(
            header,
            text="算竞刷题计时器",
            bg=BG,
            fg=TEXT,
            font=("Microsoft YaHei UI", 9, "bold"),
            anchor="w",
        )
        self.title_lbl.pack(side="left", fill="x", expand=True)

        self.pin_btn = tk.Label(
            header,
            text="📌",
            bg=BG,
            fg=BLUE,
            font=("Segoe UI Emoji", 9),
            cursor="hand2",
            padx=4,
        )
        self.pin_btn.pack(side="right")
        self.pin_btn.bind("<Button-1>", lambda _e: self._toggle_pin())

        close_btn = tk.Label(
            header,
            text="✕",
            bg=BG,
            fg=SUBTEXT,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
            padx=4,
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.root.destroy())
        close_btn.bind("<Enter>", lambda _e: close_btn.configure(fg=RED))
        close_btn.bind("<Leave>", lambda _e: close_btn.configure(fg=SUBTEXT))

        self.clock_lbl = tk.Label(
            self.frame,
            text="☕ 等待开题",
            bg=BG,
            fg=BLUE,
            font=("Consolas", 20, "bold"),
            anchor="w",
        )
        self.clock_lbl.pack(fill="x", pady=(4, 0))

        self.sub_lbl = tk.Label(
            self.frame,
            text="发题目链接说「开始刷这题了」即可计时",
            bg=BG,
            fg=SUBTEXT,
            font=("Microsoft YaHei UI", 8),
            anchor="w",
        )
        self.sub_lbl.pack(fill="x", pady=(1, 6))

        footer = tk.Frame(self.frame, bg=BG)
        footer.pack(fill="x")

        self.toggle_btn = tk.Button(
            footer,
            text="⏸ 暂停",
            command=self._toggle_pause,
            bg=BTN_BG,
            fg=TEXT,
            activebackground=BTN_HOVER,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=12,
            pady=3,
            font=("Microsoft YaHei UI", 9, "bold"),
            cursor="hand2",
        )
        self.toggle_btn.pack(side="left")

        self.meta_lbl = tk.Label(
            footer,
            text="⚡ 4/6  🔥 0",
            bg=BG,
            fg=SUBTEXT,
            font=("Microsoft YaHei UI", 9),
            anchor="e",
        )
        self.meta_lbl.pack(side="right", fill="x", expand=True)

        for widget in (self.frame, header, self.title_lbl, self.clock_lbl, self.sub_lbl, footer, self.meta_lbl):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)

        self._tick()

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event: tk.Event) -> None:
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _toggle_pin(self) -> None:
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)
        self.pin_btn.configure(fg=BLUE if self.pinned else SUBTEXT)

    def _resolve_session(self, store: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        if self.preferred_conv_id:
            sess = get_session(store, self.preferred_conv_id)
            if sess and sess.get("current_problem"):
                return self.preferred_conv_id, sess
        cid, sess = get_latest_active_session(store)
        if cid and sess:
            return cid, sess
        if self.preferred_conv_id:
            sess = get_session(store, self.preferred_conv_id)
            if sess:
                return self.preferred_conv_id, sess
        return None, None

    def _toggle_pause(self) -> None:
        store = load_store()
        cid, sess = self._resolve_session(store)
        if not cid or not sess or not sess.get("current_problem"):
            return
        cur = sess["current_problem"]
        if cur.get("paused"):
            resume_problem(store, cid)
        else:
            pause_problem(store, cid)
        self._render(load_store())

    def _render(self, store: dict[str, Any]) -> None:
        cid, sess = self._resolve_session(store)
        self.active_conv_id = cid

        if not sess:
            self.title_lbl.configure(text="算竞刷题计时器（未激活）", fg=TEXT)
            self.clock_lbl.configure(text="☕ 未开启刷题", fg=SUBTEXT)
            self.sub_lbl.configure(text="发题目链接说「开始刷这题了」或「盲抽二刷」")
            self.meta_lbl.configure(text="")
            self.toggle_btn.configure(text="⏸ 暂停", state="disabled", bg=CARD, fg=SUBTEXT)
            return

        stamina = int(sess.get("stamina", 0))
        max_stamina = int(sess.get("max_stamina", MAX_STAMINA))
        streak = int(sess.get("independent_streak", 0))
        self.meta_lbl.configure(text=f"⚡ {stamina}/{max_stamina}   🔥 {streak}")

        cur = sess.get("current_problem")
        if not cur:
            self.title_lbl.configure(text="算竞刷题计时器 · 待开题", fg=TEXT)
            self.clock_lbl.configure(text="☕ 等待开题", fg=BLUE)
            self.sub_lbl.configure(text="发题目链接开新题，或发「盲抽二刷」")
            self.toggle_btn.configure(text="⏸ 暂停", state="disabled", bg=CARD, fg=SUBTEXT)
            return

        t = compute_problem_timing(cur, default_lock_min=sess.get("default_lock_min"))
        is_rev = bool(cur.get("is_review", False))
        # Anti-spoiler: NEVER display topic during blind review while tier == 0!
        if is_rev:
            title = f"🔁 盲抽二刷 · {cur['name']}"
            title_color = MAUVE
        else:
            topic = f" · {cur['topic']}" if cur.get("topic") else ""
            title = f"{cur['name']}{topic}"
            title_color = TEXT
        if len(title) > 28:
            title = title[:27] + "…"
        self.title_lbl.configure(text=title, fg=title_color)

        if t["paused"]:
            if t["next_tier"] and t["remaining"] > 0:
                self.clock_lbl.configure(text=f"⏸ {t['remaining_str']}", fg=AMBER)
                self.sub_lbl.configure(text=f"已暂停｜有效思考 {t['elapsed_str']}｜距 Tier {t['next_tier']}")
            else:
                self.clock_lbl.configure(text=f"⏸ {t['elapsed_str']}", fg=AMBER)
                self.sub_lbl.configure(text="已暂停｜点击继续恢复计时")
            self.toggle_btn.configure(text="▶ 继续", state="normal", bg=GREEN, fg="#11111b")
        elif t["phase"] == "initial_lock":
            self.clock_lbl.configure(text=f"🔒 {t['remaining_str']}", fg=RED)
            self.sub_lbl.configure(text=f"硬锁 {t['lock_min']}m｜已思考 {t['elapsed_str']}｜验假可用")
            self.toggle_btn.configure(text="⏸ 暂停", state="normal", bg=BTN_BG, fg=TEXT)
        elif t["phase"] == "cooldown":
            self.clock_lbl.configure(text=f"⏳ {t['remaining_str']}", fg=AMBER)
            self.sub_lbl.configure(text=f"Tier {t['tier']} 消化冷却｜已思考 {t['elapsed_str']}")
            self.toggle_btn.configure(text="⏸ 暂停", state="normal", bg=BTN_BG, fg=TEXT)
        elif t["phase"] == "hint_ready":
            self.clock_lbl.configure(text=f"✅ T{t['next_tier']} 已解锁", fg=GREEN)
            self.sub_lbl.configure(text=f"已思考 {t['elapsed_str']}｜交思考底稿可领提示")
            self.toggle_btn.configure(text="⏸ 暂停", state="normal", bg=BTN_BG, fg=TEXT)
        else:
            self.clock_lbl.configure(text=f"💡 {t['elapsed_str']}", fg=BLUE)
            self.sub_lbl.configure(text="Tier 3 全解锁｜零代码实现阶段")
            self.toggle_btn.configure(text="⏸ 暂停", state="normal", bg=BTN_BG, fg=TEXT)

    def _tick(self) -> None:
        try:
            self._render(load_store())
        except Exception:
            pass
        self.root.after(400, self._tick)

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Floating countdown HUD for cp-coach")
    parser.add_argument("--conv", default=None)
    args = parser.parse_args()

    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        return 0

    try:
        hud = CpTimerHUD(conv_id=args.conv)
        hud.run()
    finally:
        if os.name == "nt" and mutex and mutex is not True:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
