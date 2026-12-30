"""録画対象を囲む枠。細い4枚の窓で描き、クリックは下に通す。録画には写らない。"""
import tkinter as tk

import winutil

RED, ORANGE = "#ff2020", "#ff9800"
THICK = 5


def frame_rects(target, screen, thick=THICK):
    """対象の外側に接する4辺 [(x, y, 幅, 高さ)]。画面外にはみ出す辺は内側へ寄せる。"""
    left, top, right, bottom = target
    sl, st, sr, sb = screen
    x0, y0 = max(left - thick, sl), max(top - thick, st)
    x1, y1 = min(right + thick, sr), min(bottom + thick, sb)
    w, h = x1 - x0, y1 - y0
    if w <= 2 * thick or h <= 2 * thick:
        return []
    return [(x0, y0, w, thick), (x0, y1 - thick, w, thick),
            (x0, y0, thick, h), (x1 - thick, y0, thick, h)]


def overlaps(rect, target):
    x, y, w, h = rect
    left, top, right, bottom = target
    return x < right and x + w > left and y < bottom and y + h > top


class TargetFrame:
    def __init__(self, root):
        self.sides = []
        self.hidden_from_capture = True
        self.shown = None
        for _ in range(4):
            w = tk.Toplevel(root, bg=RED)
            w.withdraw()
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            w.update_idletasks()
            if not winutil.make_overlay(w.winfo_id()):
                self.hidden_from_capture = False
            self.sides.append(w)

    def show(self, target, color=RED, avoid_inside=False):
        """avoid_inside: 画面ごと録る方式で枠を録画から除けない場合、範囲に重なる辺を出さない"""
        rects = frame_rects(target, winutil.monitor_of(target))
        if avoid_inside and not self.hidden_from_capture:
            rects = [None if overlaps(r, target) else r for r in rects]
        if not rects:
            self.hide()
            return
        state = (tuple(rects), color)
        if state == self.shown:
            return
        for w, r in zip(self.sides, rects):
            if r is None:
                w.withdraw()
                continue
            w.configure(bg=color)
            w.geometry(f"{r[2]}x{r[3]}{r[0]:+d}{r[1]:+d}")
            w.deiconify()
        self.shown = state

    def hide(self):
        if self.shown is not None:
            for w in self.sides:
                w.withdraw()
            self.shown = None
