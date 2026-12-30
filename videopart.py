"""ウィンドウの中の「動画の部分」を見つける。

1. ブラウザの YouTube: 画面読み上げ用のしくみ（UI オートメーション）から、
   プレーヤーの位置をそのまま読む。シアター表示や全画面への切り替えにもついていける。
2. それ以外（Zoom など）: 2秒ほど画面を見て、動いている部分とその枠から推定する。
画面の内容は、このPCの中で位置を調べるためだけに使い、保存も送信もしない。
"""
import os
import subprocess
import threading
import time

import cv2
import numpy as np

import winutil

POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                          r"System32\WindowsPowerShell\v1.0\powershell.exe")
BROWSERS = ("Chrome_WidgetWin_1", "MozillaWindowClass")
MIN_SIZE = 64

ASPECTS = (16 / 9, 4 / 3, 16 / 10, 21 / 9, 1.0, 9 / 16)


def _lines(edge, start, stop, outward_low, limit, keep=10):
    """edge: 位置ごとの「境目らしさ」(0〜1)。種の外側にある目立つ境目を近い順でなく強い順に選ぶ"""
    span = range(0, start + 1) if outward_low else range(stop, limit)
    found = [(edge[i], i) for i in span
             if edge[i] >= 0.55 and edge[i] == edge[max(0, i - 2):i + 3].max()]
    return [i for _s, i in sorted(found, reverse=True)[:keep]]


def find_moving(frames, extra=()):
    """連続した画面から、動画らしい四角 (左, 上, 右, 下) を探す。見つからなければ None。

    動いている部分を種にし、それを囲む枠線のうち、線のはっきり度・縦横比・大きさが
    最も動画らしいものを選ぶ。extra は候補に加える四角（子ウィンドウなど）。
    """
    full_h, full_w = frames[0].shape[:2]
    scale = min(1.0, 960 / full_w)
    size = (max(1, round(full_w * scale)), max(1, round(full_h * scale)))
    small = [cv2.resize(f[:, :, :3], size, interpolation=cv2.INTER_AREA) for f in frames]
    w, h = size
    moved = np.zeros((h, w), np.uint8)
    for a, b in zip(small, small[1:]):
        moved += (cv2.absdiff(a, b).max(axis=2) > 12).astype(np.uint8)
    mask = (moved >= 2).astype(np.uint8)
    joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    count, _labels, stats, _c = cv2.connectedComponentsWithStats(joined)
    if count < 2:
        return None
    x, y, bw, bh, area = stats[1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))]
    if area < w * h * 0.002:
        return None
    left, top, right, bottom = x, y, x + bw, y + bh

    still = np.median(np.stack(small[::max(1, len(small) // 7)]), axis=0).astype(np.int16)
    ev = np.zeros((h, w + 1), np.float32)       # 縦線: x の左隣との差
    eh = np.zeros((h + 1, w), np.float32)
    ev[:, 1:w] = np.abs(np.diff(still, axis=1)).max(axis=2) > 6
    eh[1:h] = np.abs(np.diff(still, axis=0)).max(axis=2) > 6
    ev = np.maximum(ev, np.maximum(np.roll(ev, 1, 1), np.roll(ev, -1, 1)))
    eh = np.maximum(eh, np.maximum(np.roll(eh, 1, 0), np.roll(eh, -1, 0)))
    cv = np.vstack([np.zeros((1, w + 1)), np.cumsum(ev, axis=0)])
    ch = np.hstack([np.zeros((h + 1, 1)), np.cumsum(eh, axis=1)])

    def side_v(px, a, b):
        return 0.6 if px in (0, w) else (cv[b, px] - cv[a, px]) / (b - a)

    def side_h(py, a, b):
        return 0.6 if py in (0, h) else (ch[py, b] - ch[py, a]) / (b - a)

    vert = ev[top:bottom].mean(axis=0)
    horz = eh[:, left:right].mean(axis=1)
    slack = 4       # 種が枠を少しはみ出すことがある
    ls = _lines(vert, min(left + slack, w), 0, True, w + 1) + [0]
    rs = _lines(vert, 0, max(right - slack, 0), False, w + 1) + [w]
    ts = _lines(horz, min(top + slack, h), 0, True, h + 1) + [0]
    bs = _lines(horz, 0, max(bottom - slack, 0), False, h + 1) + [h]
    total = max(1, int(mask.sum()))
    cum = cv2.integral(mask)
    best, best_score = None, 0.0

    def judge(l, t, r, b, support):
        nonlocal best, best_score
        ratio = (r - l) / (b - t)
        aspect = max(np.exp(-abs(np.log(ratio / k)) / 0.03) for k in ASPECTS[:4])
        inside = (cum[b, r] - cum[t, r] - cum[b, l] + cum[t, l]) / total
        share = (r - l) * (b - t) / (w * h)
        score = support + 0.6 * aspect + 0.8 * inside + 0.4 * min(1.0, share / 0.35)
        if score > best_score:
            best, best_score = (l, t, r, b), score

    for l in set(ls):
        for r in set(rs):
            if r - l < w * 0.2:
                continue
            for t in set(ts):
                for b in set(bs):
                    if b - t < h * 0.2:
                        continue
                    sides = (side_v(l, t, b), side_v(r, t, b), side_h(t, l, r), side_h(b, l, r))
                    if min(sides) >= 0.45:
                        judge(l, t, r, b, sum(sides) / 4)
    for l, t, r, b in extra:
        l, t, r, b = (round(v * scale) for v in (l, t, r, b))
        l, t, r, b = max(l, 0), max(t, 0), min(r, w), min(b, h)
        if (l <= left + slack and t <= top + slack and r >= right - slack and b >= bottom - slack
                and 0.2 < (r - l) * (b - t) / (w * h) < 0.97):
            judge(l, t, r, b, 0.85)
    if best is None:
        if bw * bh < w * h * 0.15:
            return None
        best = (left, top, right, bottom)
    return tuple(int(min(max(round(v / scale), 0), m))
                 for v, m in zip(best, (full_w, full_h, full_w, full_h)))


def clip(rect, size):
    """ウィンドウの中に収める。小さすぎれば None"""
    left, top, right, bottom = rect
    left, top = max(0, left), max(0, top)
    right, bottom = min(size[0], right), min(size[1], bottom)
    if right - left < MIN_SIZE or bottom - top < MIN_SIZE:
        return None
    return left, top, right, bottom


class PlayerWatcher:
    """YouTube のプレーヤーの位置を、約0.5秒ごとに読み続ける"""

    SCRIPT = r"""
$ErrorActionPreference='Stop'; Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$A=[Windows.Automation.AutomationElement]; $e=$null
$w=$A::FromHandle([IntPtr][long]$env:SR_HWND)
$c=New-Object Windows.Automation.PropertyCondition($A::AutomationIdProperty,'movie_player')
while(Get-Process -Id $env:SR_PARENT -ErrorAction SilentlyContinue){
 $t='none'
 try{
  if(-not $e){ $e=$w.FindFirst([Windows.Automation.TreeScope]::Descendants,$c) }
  if($e){ $r=$e.Current.BoundingRectangle
   if($r.IsEmpty){ $e=$null } else { $t="$([int]$r.Left),$([int]$r.Top),$([int]$r.Right),$([int]$r.Bottom)" } }
 }catch{ $e=$null }
 [Console]::Out.WriteLine($t); [Console]::Out.Flush(); Start-Sleep -Milliseconds 500 }
"""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.found = None       # (ウィンドウ内の位置, ウィンドウの大きさ)。落ち着いた値だけを入れる
        self.answered = 0
        env = dict(os.environ, SR_HWND=str(hwnd), SR_PARENT=str(os.getpid()))
        env.pop("PSModulePath", None)
        self.proc = subprocess.Popen(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", self.SCRIPT], env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, creationflags=0x08000000)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        before = None
        for line in self.proc.stdout:
            now = None
            try:
                left, top, right, bottom = map(int, line.split(","))
                x, y, x2, y2 = winutil.window_rect(self.hwnd)
                size = (x2 - x, y2 - y)
                rect = clip((left - x, top - y, right - x, bottom - y), size)
                now = (rect, size) if rect else None
            except ValueError:
                pass
            # 動かしている途中の値で切り抜かないよう、2回続けて同じときだけ使う
            if now and now == before:
                self.found = now
            before = now
            self.answered += 1

    def stop(self):
        self.proc.kill()
        self.proc.wait()


def grab(hwnd, seconds=2.2, interval=0.12):
    """ウィンドウの画面を短い間だけ集める"""
    from recorder import WindowsCapture
    frames, last = [], [0.0]
    cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd)

    @cap.event
    def on_frame_arrived(frame, _control):
        now = time.perf_counter()
        if now - last[0] >= interval:
            last[0] = now
            frames.append(frame.frame_buffer.copy())

    @cap.event
    def on_closed():
        pass

    control = cap.start_free_threaded()
    time.sleep(seconds)
    control.stop()
    return [f for f in frames if f.shape == frames[-1].shape]


def by_motion(hwnd):
    """(ウィンドウ内の位置, ウィンドウの大きさ)。見つからなければ None"""
    frames = grab(hwnd)
    if len(frames) < 4:
        return None
    h, w = frames[-1].shape[:2]
    rect = find_moving(frames, winutil.child_rects(hwnd))
    rect = clip(rect, (w, h)) if rect else None
    return (rect, (w, h)) if rect else None
