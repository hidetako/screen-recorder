"""画面録画 - ウィンドウまたは範囲を PC の再生音つきで MP4 に保存する"""
import json
import logging
import logging.handlers
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import overlay
import schedule
import transcribe
import updater
import winutil

__version__ = "1.1.0"
APP_NAME = "画面録画"
DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ScreenRecorderData"
SETTINGS = DATA / "settings.json"
MODEL_DIR = DATA / "models"
COUNTDOWN = 5
WHOLE, VIDEO, PICK = "ウィンドウ全体", "動画の部分だけ", "囲んで選ぶ"
UPDATE_INTERVAL = 24 * 3600 * 1000
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))


def load_settings():
    base = {"folder": str(Path.home() / "Videos" / "ScreenRecorder"), "fps": 30,
            "start_value": "", "stop_mode": schedule.MANUAL, "stop_value": "", "transcribe": False, "model": next(iter(transcribe.MODELS)),
            "cursor": False, "frame": True}
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        base.update({k: v for k, v in saved.items() if k in base})
        if saved.get("minutes") and "stop_mode" not in saved:   # 1.0.3 以前の「自動停止」
            base.update(stop_mode=schedule.FOR, stop_value=str(saved["minutes"]))
    except (OSError, ValueError, AttributeError):
        pass
    if base["model"] not in transcribe.MODELS:
        base["model"] = next(iter(transcribe.MODELS))
    if base["stop_mode"] != schedule.FOR:
        # 前回の終了時刻が残っていて、次の録画が途中で切れるのを防ぐ
        base["stop_mode"] = schedule.MANUAL
    return base


def hms(sec):
    sec = int(sec)
    return f"{sec // 3600}:{sec // 60 % 60:02}:{sec % 60:02}"


class RegionPicker(tk.Toplevel):
    """全画面を薄く覆い、ドラッグで範囲を選ばせる"""

    def __init__(self, master, done):
        super().__init__(master)
        self.done = done
        x, y, w, h = winutil.virtual_screen()
        self.overrideredirect(True)
        self.geometry(f"{w}x{h}{x:+d}{y:+d}")
        self.attributes("-alpha", 0.35, "-topmost", True)
        self.canvas = tk.Canvas(self, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(w // 2, 60, fill="white", font=("Yu Gothic UI", 20),
                                text="録画する範囲をドラッグ（Escで中止）")
        self.begin = self.rect = None
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.bind("<Escape>", lambda _e: self._finish(None))
        self.focus_force()

    def _press(self, e):
        self.begin = (e.x_root, e.y_root, e.x, e.y)
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y,
                                                 outline="#ff4040", width=4, fill="white")

    def _drag(self, e):
        if self.rect:
            self.canvas.coords(self.rect, self.begin[2], self.begin[3], e.x, e.y)

    def _release(self, e):
        if not self.begin:
            return
        x0, y0 = self.begin[:2]
        self._finish((min(x0, e.x_root), min(y0, e.y_root),
                      max(x0, e.x_root), max(y0, e.y_root)))

    def _finish(self, region):
        self.destroy()
        self.done(region)


def region_to_monitor(region, monitors):
    """画面座標の範囲を (モニター番号, モニター内の範囲) に直す。中心のあるモニターに収める。"""
    left, top, right, bottom = region
    cx, cy = (left + right) / 2, (top + bottom) / 2
    for i, (ml, mt, mr, mb) in enumerate(monitors, 1):
        if ml <= cx < mr and mt <= cy < mb:
            return i, (max(left, ml) - ml, max(top, mt) - mt,
                       min(right, mr) - ml, min(bottom, mb) - mt)
    return None


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_settings()
        self.state = "idle"          # idle / waiting / countdown / recording / saving
        self.rec = None
        self.start_time = self.stop_time = None
        self.region = None
        self.crop = None            # ウィンドウの中の録る部分 (左, 上, 右, 下)
        self.crop_size = None       # crop を決めたときのウィンドウの大きさ
        self.watcher = None
        self.detecting = False
        self.resized_at = None
        self.windows = []
        self.job = None              # 書き起こしプロセス
        self.job_status = None
        self.job_media = None
        self.pending = []
        self.events = queue.Queue()
        self.last_file = None
        self.quit_after_save = False
        self.warning = ""
        self.recovering = False
        self._build()
        self.frame = overlay.TargetFrame(root)
        self.refresh_windows()
        root.report_callback_exception = lambda *e: logging.error("callback", exc_info=e)
        threading.Thread(target=self.warm_up, daemon=True).start()
        self.hotkey = winutil.HotKey(lambda: self.events.put(("hotkey", None)))
        self.hotkey.start()
        self.hotkey.ready.wait(2)
        if not self.hotkey.ok:
            self.info.set("Ctrl+Alt+F9 は他のアプリが使用中のため、停止は画面のボタンで行ってください。")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self.tick)
        root.after(100, self.track_frame)
        root.after(600, self.offer_recovery)
        self.update_version = None
        self.update_file = None
        self.updating = False
        root.after(3000, self.check_update)

    @staticmethod
    def warm_up():
        """重い部品の読み込みを先に済ませ、開始ボタンから録画までの遅れを減らす"""
        try:
            import recorder
            recorder.pick_encoder()
        except Exception:
            logging.exception("warm up")

    # ---- 画面 ----
    def _build(self):
        r = self.root
        r.title(f"{APP_NAME} {__version__}")
        r.resizable(False, False)
        try:
            r.iconbitmap(str(HERE / "assets" / "app.ico"))
        except tk.TclError:
            pass
        style = ttk.Style(r)
        style.configure(".", font=("Yu Gothic UI", 10))
        style.configure("Big.TButton", font=("Yu Gothic UI", 13, "bold"), padding=8)
        f = ttk.Frame(r, padding=16)
        f.grid()
        f.columnconfigure(1, weight=1)
        self.inputs = []

        def add(w, **grid):
            w.grid(**grid)
            self.inputs.append(w)
            return w

        self.mode = tk.StringVar(value="window")
        add(ttk.Radiobutton(f, text="ウィンドウ", variable=self.mode, value="window"),
            row=0, column=0, sticky="nw")
        cell = ttk.Frame(f)
        cell.grid(row=0, column=1, sticky="ew")
        cell.columnconfigure(2, weight=1)
        self.combo = add(ttk.Combobox(cell, state="readonly", width=52),
                         row=0, column=0, columnspan=3, sticky="ew")
        self.combo.bind("<<ComboboxSelected>>", self.window_picked)
        ttk.Label(cell, text="録る部分").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.part = tk.StringVar(value=WHOLE)
        w = add(ttk.Combobox(cell, textvariable=self.part, values=[WHOLE, VIDEO, PICK], width=16,
                             state="readonly"), row=1, column=1, padx=6, pady=(4, 0), sticky="w")
        w.bind("<<ComboboxSelected>>", self.part_picked)
        self.part_text = tk.StringVar()
        ttk.Label(cell, textvariable=self.part_text).grid(row=1, column=2, sticky="w", pady=(4, 0))
        add(ttk.Button(f, text="一覧を更新", command=self.refresh_windows),
            row=0, column=2, padx=(6, 0), sticky="new")

        add(ttk.Radiobutton(f, text="範囲", variable=self.mode, value="region"),
            row=1, column=0, sticky="w", pady=6)
        self.region_text = tk.StringVar(value="未選択")
        ttk.Label(f, textvariable=self.region_text).grid(row=1, column=1, sticky="w")
        add(ttk.Button(f, text="範囲を選ぶ", command=self.pick_region),
            row=1, column=2, padx=(6, 0), sticky="ew")

        ttk.Label(f, text="保存先").grid(row=2, column=0, sticky="w")
        self.folder = tk.StringVar(value=self.cfg["folder"])
        ttk.Label(f, textvariable=self.folder, width=52).grid(row=2, column=1, sticky="w")
        add(ttk.Button(f, text="変更", command=self.pick_folder),
            row=2, column=2, padx=(6, 0), sticky="ew")

        ttk.Label(f, text="ファイル名").grid(row=3, column=0, sticky="w", pady=6)
        self.name = tk.StringVar()
        add(ttk.Entry(f, textvariable=self.name), row=3, column=1, sticky="ew")
        ttk.Label(f, text="空欄なら日時").grid(row=3, column=2, sticky="w", padx=(6, 0))

        box = ttk.Frame(f)
        box.grid(row=4, column=0, columnspan=3, sticky="w", pady=(2, 6))
        plan = ttk.Frame(box)
        plan.pack(anchor="w", pady=(0, 2))
        self.start_mode, self.start_value = self._plan_input(
            plan, "開始", schedule.START_MODES, schedule.NOW, self.cfg["start_value"])
        self.stop_mode, self.stop_value = self._plan_input(
            plan, "　　終了", schedule.STOP_MODES, self.cfg["stop_mode"], self.cfg["stop_value"])
        self.plan_text = tk.StringVar()
        ttk.Label(box, textvariable=self.plan_text, foreground="#205080").pack(anchor="w", pady=(0, 6))
        opt = ttk.Frame(box)
        opt.pack(anchor="w")
        ttk.Label(opt, text="なめらかさ").pack(side="left")
        self.fps = tk.StringVar(value=str(self.cfg["fps"]))
        w = ttk.Combobox(opt, textvariable=self.fps, values=["30", "60"], width=4, state="readonly")
        w.pack(side="left", padx=4)
        self.inputs.append(w)
        ttk.Label(opt, text="コマ/秒　　").pack(side="left")
        self.cursor = tk.BooleanVar(value=self.cfg["cursor"])
        w = ttk.Checkbutton(opt, text="マウスも映す", variable=self.cursor)
        w.pack(side="left")
        self.inputs.append(w)
        self.show_frame = tk.BooleanVar(value=self.cfg["frame"])
        ttk.Checkbutton(opt, text="赤枠を出す", variable=self.show_frame).pack(side="left", padx=(8, 0))

        tr = ttk.Frame(f)
        tr.grid(row=5, column=0, columnspan=3, sticky="w")
        self.auto_tr = tk.BooleanVar(value=self.cfg["transcribe"])
        w = ttk.Checkbutton(tr, text="録画後に書き起こす", variable=self.auto_tr)
        w.pack(side="left")
        self.model = tk.StringVar(value=self.cfg["model"])
        ttk.Combobox(tr, textvariable=self.model, values=list(transcribe.MODELS), width=28,
                     state="readonly").pack(side="left", padx=8)
        self.tr_button = ttk.Button(tr, text="保存済みの動画を書き起こす", command=self.on_tr_button)
        self.tr_button.pack(side="left")

        self.main = ttk.Button(f, text="録画開始", style="Big.TButton", command=self.toggle)
        self.main.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(14, 6))
        self.meter = ttk.Progressbar(f, maximum=100)
        self.meter.grid(row=7, column=0, columnspan=3, sticky="ew")
        self.status = tk.StringVar(value="待機中　　開始・停止: Ctrl+Alt+F9")
        ttk.Label(f, textvariable=self.status).grid(row=8, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.info = tk.StringVar()
        ttk.Label(f, textvariable=self.info, foreground="#a03000", wraplength=620,
                  justify="left").grid(row=9, column=0, columnspan=3, sticky="w")
        self.tr_status = tk.StringVar()
        ttk.Label(f, textvariable=self.tr_status, wraplength=620).grid(
            row=10, column=0, columnspan=3, sticky="w")
        ttk.Button(f, text="保存先を開く", command=self.open_folder).grid(
            row=11, column=2, sticky="ew", pady=(8, 0))
        self.update_bar = ttk.Frame(f)
        self.update_bar.grid(row=11, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.update_text = tk.StringVar()
        ttk.Label(self.update_bar, textvariable=self.update_text).pack(side="left")
        self.update_button = ttk.Button(self.update_bar, text="更新する", command=self.on_update)
        self.notes_button = ttk.Button(self.update_bar, text="変更点",
                                       command=lambda: webbrowser.open(updater.release_page(self.update_version)))

    def _plan_input(self, parent, label, modes, mode, value):
        """予約の種類と、分または時刻の入力欄"""
        kind, text = tk.StringVar(value=mode), tk.StringVar(value=value)
        ttk.Label(parent, text=label).pack(side="left")
        combo = ttk.Combobox(parent, textvariable=kind, values=modes, width=10, state="readonly")
        combo.pack(side="left", padx=4)
        entry = ttk.Entry(parent, textvariable=text, width=7, justify="right")
        hint = ttk.Label(parent, width=9)
        entry.pack(side="left")
        hint.pack(side="left", padx=(4, 0))
        self.inputs.append(combo)

        def update(*_):
            """選んだ種類に合わせて欄を切り替える"""
            chosen = kind.get()
            if chosen == modes[0]:
                hint.configure(text="")
            else:
                hint.configure(text="例 19:30" if chosen == "時刻" else "分")
            entry.configure(state="normal" if self.state == "idle" and chosen != modes[0] else "disabled")

        def picked(_e):
            text.set("")
            update()
            entry.focus_set()
        combo.bind("<<ComboboxSelected>>", picked)
        self.plan_updates = getattr(self, "plan_updates", []) + [update]
        update()
        return kind, text

    def plan(self, now):
        """入力から (開始, 終了) の日時を求める。おかしければ ScheduleError"""
        start = schedule.start_at(self.start_mode.get(), self.start_value.get(), now)
        return start, schedule.stop_at(self.stop_mode.get(), self.stop_value.get(), start or now)

    def show_plan(self):
        now = datetime.now()
        try:
            start, stop = self.plan(now)
            text = schedule.describe(start, stop, now)
        except schedule.ScheduleError:
            text = ""       # 入力の途中。開始するときに知らせる
        self.plan_text.set(text)
        label = "録画開始" if self.start_mode.get() == schedule.NOW else "録画を予約"
        if self.main.cget("text") != label:
            self.main.configure(text=label)

    def refresh_windows(self):
        keep = self.selected_hwnd()
        self.windows = winutil.list_windows()
        self.combo["values"] = [t if len(t) <= 70 else t[:69] + "…" for _h, t in self.windows]
        ids = [h for h, _t in self.windows]
        if keep in ids:
            self.combo.current(ids.index(keep))
        else:
            self.combo.set("")
            self.clear_part()

    def selected_hwnd(self):
        i = self.combo.current()
        return self.windows[i][0] if 0 <= i < len(self.windows) else None

    # ---- ウィンドウの中の録る部分 ----
    def window_picked(self, _e=None):
        self.mode.set("window")
        self.clear_part()

    def clear_part(self):
        if self.watcher:
            self.watcher.stop()
            self.watcher = None
        self.part.set(WHOLE)
        self.part_text.set("")
        self.crop = self.crop_size = self.resized_at = None
        self.detecting = False

    def part_picked(self, _e=None):
        choice, hwnd = self.part.get(), self.selected_hwnd()
        self.clear_part()
        self.mode.set("window")
        self.info.set("")
        if choice == WHOLE:
            return
        if not hwnd or not winutil.is_window(hwnd) or winutil.is_minimized(hwnd):
            self.info.set("先に、録画するウィンドウを一覧から選び、画面に表示してください。")
            return
        self.part.set(choice)
        if choice == VIDEO:
            self.find_video(hwnd)
        else:
            self.root.withdraw()
            self.root.after(250, lambda: RegionPicker(self.root, lambda r: self.part_drawn(hwnd, r)))

    def part_drawn(self, hwnd, region):
        import videopart
        self.root.deiconify()
        x, y, x2, y2 = winutil.window_rect(hwnd)
        size = (x2 - x, y2 - y)
        rect = region and videopart.clip(
            (region[0] - x, region[1] - y, region[2] - x, region[3] - y), size)
        if not rect:
            self.clear_part()
            if region:
                self.info.set("選んだウィンドウの中を囲んでください。")
            return
        self.set_part(rect, size)

    def set_part(self, rect, size):
        self.crop, self.crop_size, self.resized_at = rect, size, None
        self.part_text.set(f"{rect[2] - rect[0]} × {rect[3] - rect[1]}")

    def find_video(self, hwnd):
        """動画の位置を別スレッドで調べる。結果は part_found で受け取る"""
        import videopart
        self.detecting = True
        self.part_text.set("動画の位置を調べています…")
        if self.watcher is None and winutil.class_name(hwnd) in videopart.BROWSERS:
            self.watcher = videopart.PlayerWatcher(hwnd)
        watcher = self.watcher

        def work():
            found = None
            try:
                until = time.time() + 6
                while watcher and time.time() < until and watcher.answered < 8:
                    if watcher.found:
                        self.events.put(("part_found", (hwnd, watcher, watcher.found)))
                        return
                    time.sleep(0.1)
                found = videopart.by_motion(hwnd)
            except Exception:
                logging.exception("find video")
            self.events.put(("part_found", (hwnd, None, found)))
        threading.Thread(target=work, daemon=True).start()

    def part_found(self, value):
        hwnd, watcher, found = value
        if self.part.get() != VIDEO or hwnd != (self.rec.hwnd if self.rec else self.selected_hwnd()):
            return      # 調べている間に選び直された
        self.detecting = False
        if watcher is None and self.watcher:
            self.watcher.stop()     # YouTube ではないページ
            self.watcher = None
        if found:
            self.set_part(*found)
            if self.state == "idle":
                self.info.set("" if watcher else
                              "動いている部分から推定しました。赤枠が違っていたら「囲んで選ぶ」で囲んでください。")
        elif self.state == "idle":
            self.clear_part()
            self.info.set("動画が見つかりませんでした。再生しながらもう一度選ぶか、「囲んで選ぶ」で囲んでください。")
        else:
            self.resized_at = float("inf")      # 録画中は前の位置のまま続ける
            self.part_text.set("")

    def follow_part(self):
        """録る部分をいまの画面に合わせる。返り値は注意の文（なければ空）"""
        if self.mode.get() != "window" or self.part.get() == WHOLE:
            return ""
        hwnd = self.rec.hwnd if self.rec else self.selected_hwnd()
        if not hwnd or not winutil.is_window(hwnd) or winutil.is_minimized(hwnd):
            return ""
        if self.watcher and self.watcher.found and not self.detecting:
            if self.watcher.found != (self.crop, self.crop_size):
                self.set_part(*self.watcher.found)
        warn = ""
        size = self.window_size(hwnd)
        if not self.crop or size == self.crop_size or self.fills_monitor(hwnd):
            self.resized_at = None
        elif not self.watcher:
            now = time.time()
            if self.part.get() == VIDEO and not self.detecting:
                if self.resized_at is None:
                    self.resized_at = now
                elif now - self.resized_at > 1:     # 大きさが落ち着いてから調べ直す
                    self.find_video(hwnd)
            warn = "ウィンドウの大きさが変わったため、録る部分がずれている可能性があります。"
            if self.detecting:
                warn = ""
        if self.rec:
            self.rec.crop = self.current_crop(hwnd)
        return warn

    @staticmethod
    def window_size(hwnd):
        x, y, x2, y2 = winutil.window_rect(hwnd)
        return x2 - x, y2 - y

    @staticmethod
    def fills_monitor(hwnd):
        rect = winutil.window_rect(hwnd)
        return rect == winutil.monitor_of(rect)

    def current_crop(self, hwnd):
        """いま録る部分。決めたあとに全画面になったら、画面全体を動画とみなす"""
        if not self.crop:
            return None
        size = self.window_size(hwnd)
        if size != self.crop_size and self.fills_monitor(hwnd):
            return None
        import videopart
        return videopart.clip(self.crop, size)

    def pick_region(self):
        self.root.withdraw()
        self.root.after(250, lambda: RegionPicker(self.root, self._region_done))

    def _region_done(self, region):
        self.root.deiconify()
        if not region:
            return
        found = region_to_monitor(region, winutil.list_monitors())
        if not found or found[1][2] - found[1][0] < 64 or found[1][3] - found[1][1] < 64:
            messagebox.showwarning(APP_NAME, "範囲が小さすぎます。もう一度選んでください。")
            return
        self.region = found
        c = found[1]
        self.region_text.set(f"{c[2] - c[0]} × {c[3] - c[1]}（画面{found[0]}）")
        self.mode.set("region")

    def pick_folder(self):
        chosen = filedialog.askdirectory(initialdir=self.folder.get())
        if chosen:
            if "onedrive" in chosen.lower():
                messagebox.showwarning(APP_NAME, "OneDrive内は録画中の同期で失敗することがあります。別のフォルダを選んでください。")
                return
            self.folder.set(str(Path(chosen)))
            self.save_settings()

    def open_folder(self):
        folder = Path(self.folder.get())
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if self.last_file and Path(self.last_file).exists():
                subprocess.Popen(f'explorer /select,"{self.last_file}"')
            else:
                os.startfile(folder)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"フォルダを開けません。\n{e}")

    def save_settings(self):
        cfg = {"folder": self.folder.get(), "fps": int(self.fps.get()),
               "start_value": self.start_value.get(), "stop_mode": self.stop_mode.get(),
               "stop_value": self.stop_value.get(), "transcribe": self.auto_tr.get(),
               "model": self.model.get(), "cursor": self.cursor.get(),
               "frame": self.show_frame.get()}
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    # ---- 録画対象の枠 ----
    def target_rect(self):
        """いま選ばれている（録画している）部分の画面座標。見えていなければ None"""
        if self.mode.get() == "window":
            hwnd = self.rec.hwnd if self.rec else self.selected_hwnd()
            if hwnd and winutil.is_window(hwnd) and not winutil.is_minimized(hwnd):
                x, y, x2, y2 = winutil.window_rect(hwnd)
                crop = self.current_crop(hwnd)
                return (x + crop[0], y + crop[1], x + crop[2], y + crop[3]) if crop else (x, y, x2, y2)
        elif self.region:
            index, (left, top, right, bottom) = self.region
            monitors = winutil.list_monitors()
            if index <= len(monitors):
                x, y = monitors[index - 1][:2]
                return left + x, top + y, right + x, bottom + y
        return None

    def track_frame(self):
        try:
            active = self.state in ("waiting", "countdown", "recording") or (
                self.state == "idle" and self.root.state() == "normal")
            rect = self.target_rect() if active and self.show_frame.get() else None
            if rect:
                self.frame.show(rect, overlay.ORANGE if self.state in ("waiting", "recording") and self.warning
                                else overlay.RED, avoid_inside=self.mode.get() == "region")
            else:
                self.frame.hide()
        except Exception:
            logging.exception("frame")
        self.root.after(60, self.track_frame)

    # ---- 録画 ----
    def toggle(self):
        if self.state == "idle":
            self.begin()
        elif self.state == "waiting":
            self.cancel_wait("予約を取り消しました。")
        elif self.state == "countdown":
            self.set_state("idle")
            self.root.title(f"{APP_NAME} {__version__}")
            self.status.set("開始を取り消しました。")
        elif self.state == "recording":
            self.finish("停止しました。")

    def set_state(self, state):
        self.state = state
        for w in self.inputs:
            readonly = isinstance(w, ttk.Combobox)
            w.configure(state=("readonly" if readonly else "normal") if state == "idle" else "disabled")
        for update in self.plan_updates:
            update()
        self.main.configure(
            text={"idle": "録画開始", "waiting": "予約を取り消す", "countdown": "取り消す", "recording": "停止して保存",
                  "saving": "保存中…"}[state],
            state="disabled" if state == "saving" else "normal")

    def begin(self):
        self.info.set("")
        if self.mode.get() == "window":
            hwnd = self.selected_hwnd()
            if not hwnd or not winutil.is_window(hwnd):
                self.refresh_windows()
                self.info.set("録画するウィンドウを一覧から選んでください。")
                return
            if winutil.is_minimized(hwnd):
                self.info.set("対象のウィンドウが最小化されています。表示してから開始してください。")
                return
            if self.detecting:
                self.info.set("動画の位置を調べています。赤枠が出てから開始してください。")
                return
        elif not self.region:
            self.info.set("「範囲を選ぶ」で録画する範囲を指定してください。")
            return
        now = datetime.now()
        try:
            start, stop = self.plan(now)
        except schedule.ScheduleError as e:
            self.info.set(str(e))
            return
        doubt = schedule.doubts(start, stop, now)
        if doubt and not messagebox.askyesno(APP_NAME, doubt + "\nこのまま進めますか？", default="no"):
            return
        if self.state != "idle":
            return
        self.save_settings()
        try:
            Path(self.folder.get()).mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.folder.get()).free
        except OSError as e:
            self.info.set(f"保存先を使えません。別のフォルダを選んでください。\n{e}")
            return
        if free < 2e9:
            self.info.set(f"保存先の空きが {free / 1e9:.1f} GB しかありません。2 GB以上空けてください。")
            return
        if start:
            self.start_time, self.stop_time = start, stop
            self.warning = ""
            winutil.keep_awake(True)
            self.set_state("waiting")
            self.plan_text.set(schedule.describe(start, stop, now))
            return
        self.start_time = self.stop_time = None
        self.set_state("countdown")
        self.root.iconify()
        self.countdown(COUNTDOWN)

    # ---- 予約 ----
    def watch_waiting(self):
        left = (self.start_time - datetime.now()).total_seconds()
        if self.mode.get() == "window":
            hwnd = self.selected_hwnd()
            if not hwnd or not winutil.is_window(hwnd):
                self.cancel_wait("予約を取り消しました。")
                self.root.bell()
                self.info.set("録画するウィンドウが閉じられたため、予約を取り消しました。選び直してください。")
                return
            self.warning = ("対象のウィンドウが最小化されています。開始時に元の大きさへ戻します。"
                            if winutil.is_minimized(hwnd) else self.follow_part())
            self.info.set(self.warning)
        if left <= 1:       # 録画の準備に1秒ほどかかる
            self.start_reserved()
            return
        text = hms(left + 0.999)
        self.status.set(f"開始まで {text}　　今すぐ開始: Ctrl+Alt+F9")
        self.root.title(f"予約 {text} {APP_NAME}")

    def start_reserved(self):
        if self.mode.get() == "window" and winutil.is_minimized(self.selected_hwnd()):
            winutil.restore_window(self.selected_hwnd())
            time.sleep(0.5)
        self.root.iconify()
        self.set_state("countdown")
        self.start_recording()
        if self.state != "recording":
            winutil.keep_awake(False)
            self.root.bell()

    def cancel_wait(self, text):
        winutil.keep_awake(False)
        self.start_time = self.stop_time = None
        self.warning = ""
        self.set_state("idle")
        self.root.title(f"{APP_NAME} {__version__}")
        self.root.deiconify()
        self.info.set("")
        self.status.set(text)

    def countdown(self, n):
        if self.state != "countdown":
            return
        if n:
            self.status.set(f"{n} 秒後に録画を開始します")
            self.root.title(f"{n}… {APP_NAME}")
            self.root.after(1000, self.countdown, n - 1)
        else:
            self.start_recording()

    def output_path(self):
        from recorder import unique_path
        name = "".join("_" if c in '\\/:*?"<>|' or ord(c) < 32 else c for c in self.name.get())
        name = name.strip(" .")[:100] or datetime.now().strftime("録画_%Y%m%d_%H%M%S")
        folder = Path(self.folder.get())
        folder.mkdir(parents=True, exist_ok=True)
        path, n = unique_path(folder / f"{name}.mp4"), 2
        while (folder / f".recording_{path.stem}").exists():
            path, n = folder / f"{name}_{n}.mp4", n + 1
        return path

    def start_recording(self):
        from recorder import Recorder
        try:
            kw = {"fps": int(self.fps.get()), "cursor": self.cursor.get()}
            if self.mode.get() == "window":
                kw["hwnd"] = self.selected_hwnd()
                kw["crop"] = self.current_crop(kw["hwnd"])
            else:
                kw["monitor"], kw["crop"] = self.region
            rec = Recorder(self.output_path(), **kw)
            rec.start()
        except Exception as e:
            logging.exception("start")
            self.set_state("idle")
            self.root.title(f"{APP_NAME} {__version__}")
            self.root.deiconify()
            self.status.set("録画を開始できませんでした。")
            self.info.set(str(e))
            return
        self.rec = rec
        self.warning = ""
        self.disk_check = 0.0
        logging.info("start %s size=%sx%s audio=%s", kw, rec.width, rec.height,
                     rec.audio_error or rec.audio.device)
        # 「○分間」は実際に始まった時点から数える
        begun = datetime.now()
        if self.stop_mode.get() == schedule.UNTIL and self.stop_time:
            pass    # 予約したときに決めた日時のまま
        else:
            try:
                self.stop_time = schedule.stop_at(self.stop_mode.get(), self.stop_value.get(), begun)
            except schedule.ScheduleError:
                self.stop_time = None
        self.start_time = None
        self.start_mode.set(schedule.NOW)   # 次の録画で同じ予約が動かないように
        self.plan_text.set(schedule.describe(None, self.stop_time, begun))
        winutil.keep_awake(True)
        self.set_state("recording")

    def finish(self, reason):
        if self.state != "recording" or self.rec is None:
            return
        rec, self.rec = self.rec, None
        self.set_state("saving")
        self.status.set(f"{reason} MP4にまとめています…")
        self.root.title(f"保存中 - {APP_NAME}")
        self.root.deiconify()
        self.meter["value"] = 0
        winutil.keep_awake(False)

        def work():
            try:
                self.events.put(("saved", rec.stop()))
            except Exception as e:
                logging.exception("save")
                self.events.put(("save_failed", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def on_saved(self, path):
        self.last_file = path
        size = Path(path).stat().st_size / 1048576
        self.status.set(f"保存しました: {Path(path).name}（{size:,.1f} MB）")
        if Path(path).suffix == ".m4a":
            self.info.set("映像を保存できなかったため、音声だけを残しました。")
        if self.recovering:
            return
        self.name.set("")
        if self.auto_tr.get() and not self.quit_after_save:
            self.enqueue_transcription(path)

    def offer_recovery(self):
        from recorder import WORK_PREFIX, RecorderError, finalize, leftovers
        items = leftovers(self.folder.get())
        if not items or self.state != "idle":
            return
        if not messagebox.askyesno(APP_NAME, f"前回正常に終了しなかった録画が {len(items)} 件あります。復旧しますか？"):
            return
        if self.state != "idle":    # 確認中にホットキーで録画が始まった
            return
        self.recovering = True
        self.set_state("saving")
        self.status.set("復旧しています…")

        def work():
            for item in items:
                try:
                    self.events.put(("saved", finalize(item)))
                except Exception as e:
                    logging.exception("recover %s", item)
                    try:    # 起動のたびに同じ確認を出さない
                        kept = item.rename(item.with_name(item.name.replace(WORK_PREFIX, "復旧不可_", 1)))
                    except OSError:
                        kept = item
                    self.events.put(("save_failed", f"復旧できませんでした。データは {kept} にあります。\n{e}"
                                     if not isinstance(e, RecorderError) else
                                     f"復旧できませんでした。データは {kept} にあります。"))
            self.events.put(("recovered", None))
        threading.Thread(target=work, daemon=True).start()

    # ---- 書き起こし ----
    def on_tr_button(self):
        if self.job:
            self.job.kill()
            self.job.wait()
            self.job = None
            self.pending.clear()
            self.tr_done("書き起こしを中止しました。")
            return
        path = filedialog.askopenfilename(
            initialdir=self.folder.get(),
            filetypes=[("動画・音声", "*.mp4 *.mkv *.mov *.webm *.m4a *.mp3 *.wav"), ("すべて", "*.*")])
        if path:
            self.enqueue_transcription(path)

    def enqueue_transcription(self, path):
        base = Path(path)
        if base.with_suffix(".txt").exists() or base.with_suffix(".srt").exists():
            if not messagebox.askyesno(APP_NAME, f"{base.stem} の書き起こしは既にあります。上書きしますか？"):
                return
        self.pending.append(base)
        self.next_transcription()

    def next_transcription(self):
        if self.job or not self.pending:
            return
        self.save_settings()
        media = self.pending.pop(0)
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="transcribe_", suffix=".json", dir=DATA)
        os.close(fd)
        self.job_status, self.job_media = Path(name), media
        me = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, __file__]
        self.job = subprocess.Popen(
            [*me, "--transcribe", str(media), transcribe.MODELS[self.model.get()],
             str(MODEL_DIR), name],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000 | 0x4000)  # 画面なし・優先度低め
        self.job_started = time.time()
        self.tr_button.configure(text="書き起こしを中止")

    def tr_done(self, text):
        self.tr_status.set(text)
        self.tr_button.configure(text="保存済みの動画を書き起こす")
        if self.job_status:
            self.job_status.unlink(missing_ok=True)
            self.job_status = None

    def poll_transcription(self):
        ended = self.job.poll() is not None
        try:
            st = json.loads(self.job_status.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        state = st.get("state")
        if ended:
            self.job = None
            if state == "done":
                self.tr_done(f"書き起こし完了: {Path(st['txt']).name}（字幕 .srt も同じ場所に保存）")
            else:
                self.tr_done("書き起こしに失敗しました: " + st.get("message", "処理が途中で終了しました。"))
            self.next_transcription()
        elif state == "running":
            self.tr_status.set(f"書き起こし中: {self.job_media.name}　{st.get('progress', 0) * 100:.0f}%"
                               f"（経過 {hms(time.time() - self.job_started)}）")
        elif state == "downloading":
            self.tr_status.set("認識モデルをダウンロードしています（初回のみ・数分かかります）")
        else:
            self.tr_status.set("書き起こしを準備しています…")

    # ---- 更新 ----
    def check_update(self):
        """新しい版があるかだけを調べて知らせる。入れ替えは「更新する」を押したときだけ"""
        self.root.after(UPDATE_INTERVAL, self.check_update)

        def work():
            try:
                found = updater.find_update(__version__)
            except Exception as e:  # オフラインなど。使うじゃまをしない
                logging.info("update check: %s", e)
                return
            if found:
                self.events.put(("update_found", found))
        threading.Thread(target=work, daemon=True).start()

    def on_update(self):
        if not getattr(sys, "frozen", False):
            webbrowser.open(updater.release_page(self.update_version))
            return
        if self.update_file:
            self.install_update()
            return
        self.updating = True
        self.update_button.configure(state="disabled")
        version = self.update_version

        def work():
            shown = -1

            def progress(ratio):
                nonlocal shown
                if int(ratio * 100) != shown:
                    shown = int(ratio * 100)
                    self.events.put(("update_progress", shown))
            try:
                setup = updater.download(version, DATA / "update", progress)
                self.events.put(("update_ready", (setup, updater.verify(setup, sys.executable))))
            except Exception as e:
                logging.exception("update")
                self.events.put(("update_failed", str(e) if isinstance(e, updater.UpdateError)
                                 else "ダウンロードできませんでした。通信を確かめてください。"))
        threading.Thread(target=work, daemon=True).start()

    def handle_update(self, kind, value):
        if kind == "update_found":
            if self.updating or self.update_file:
                return
            self.update_version = value
            self.update_text.set(f"新しい版 {value} があります。")
            self.update_button.pack(side="left", padx=(8, 0))
            self.notes_button.pack(side="left", padx=(4, 0))
        elif kind == "update_progress":
            self.update_text.set(f"更新をダウンロードしています… {value}%"
                                 if value < 100 else "電子署名を確かめています…")
        elif kind == "update_failed":
            self.updating = False
            self.update_text.set("更新できませんでした。")
            self.info.set(value)
            self.update_button.configure(state="normal", text="もう一度")
        elif kind == "update_ready":
            self.updating = False
            self.update_file, publisher = value
            self.update_button.configure(state="normal", text="更新して開き直す")
            self.update_text.set(f"新しい版 {self.update_version} の準備ができました。")
            if publisher and not messagebox.askyesno(
                    APP_NAME, f"新しい版の発行元は「{publisher}」です。\n"
                    "いまの版とは発行元の登録が異なります。更新しますか？", default="no"):
                self.update_file = None
                self.update_text.set("更新を見送りました。")
                return
            if self.state == "idle" and not self.job:
                self.install_update()

    def install_update(self):
        if self.state != "idle" or self.job or self.pending:
            self.info.set("録画と書き起こしが終わってから更新してください。")
            return
        try:
            updater.install_after_exit(self.update_file, sys.executable, os.getpid())
        except OSError as e:
            self.info.set(f"更新を始められませんでした。\n{e}")
            return
        logging.info("update to %s", self.update_version)
        self.save_settings()
        self.frame.hide()
        self.clear_part()
        self.root.destroy()

    # ---- 定期処理 ----
    def tick(self):
        try:
            if self.handle_events():
                return
            if self.state == "idle":
                self.show_plan()
                self.follow_part()
            elif self.state == "waiting":
                self.watch_waiting()
            elif self.state == "recording":
                self.watch_recording()
            if self.job:
                self.poll_transcription()
        except Exception:   # 1回の失敗で自動停止やホットキーまで止めない
            logging.exception("tick")
        self.root.after(200, self.tick)

    def closed(self):
        try:
            return not self.root.winfo_exists()
        except tk.TclError:
            return True

    def handle_events(self):
        """他スレッドからの知らせを処理する。画面を閉じたら True"""
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "hotkey":
                    if self.state == "waiting":
                        self.start_reserved()
                    else:
                        self.toggle()
                    continue
                if kind == "part_found":
                    self.part_found(value)
                    continue
                if kind.startswith("update_"):
                    self.handle_update(kind, value)
                    if self.closed():
                        return True
                    continue
                if kind == "recovered":
                    self.recovering = False
                if not self.recovering:
                    self.set_state("idle")
                    self.root.title(f"{APP_NAME} {__version__}")
                if kind == "recovered":
                    if self.quit_after_save:
                        self.root.destroy()
                        return True
                elif kind == "saved":
                    self.on_saved(value)
                    if self.quit_after_save and not self.recovering:
                        self.root.destroy()
                        return True
                else:
                    self.quit_after_save = False
                    self.status.set("保存に失敗しました。")
                    self.info.set(value)
        except queue.Empty:
            return False

    def watch_recording(self):
        rec = self.rec
        sec = rec.elapsed()
        left = ""
        if self.stop_time:
            remain = max(0, (self.stop_time - datetime.now()).total_seconds())
            left = f"　　終了まで {hms(remain + 0.999)}"
        self.status.set(f"録画中　{hms(sec)}{left}　　停止: Ctrl+Alt+F9")
        self.root.title(f"● {hms(sec)} {APP_NAME}")
        if rec.audio:
            self.meter["value"] = min(100, rec.audio.current_level() ** 0.5 * 100)
        warn = ""
        if rec.audio_error:
            warn = rec.audio_error + " 映像のみ録画しています。"
        elif rec.audio.error or not rec.audio.alive():
            warn = "音声の録音が止まりました。いったん停止して録り直してください。"
        elif time.perf_counter() - rec.audio.last_sound > 15:
            warn = f"15秒以上、音が検出されていません（録音元: {rec.audio.device}）。"
        if rec.hwnd and winutil.is_minimized(rec.hwnd):
            warn = "対象のウィンドウが最小化されているため、映像が止まっています。"
        elif rec.lag > 1:
            warn = "PCの処理が追いついていません。60コマなら30コマに下げてください。"
        part_warn = self.follow_part()
        warn = warn or part_warn
        self.warning = warn
        self.info.set(warn)
        error = rec.check()
        if sec >= self.disk_check:
            self.disk_check = sec + 10
            if rec.low_disk():
                self.finish("保存先の空き容量が少なくなったため停止しました。")
                return
        if error:
            self.finish(error)
        elif rec.closed or (rec.hwnd and not winutil.is_window(rec.hwnd)):
            self.finish("対象のウィンドウが閉じられました。")
        elif self.stop_time and datetime.now() >= self.stop_time:
            self.finish("終了の時間になりました。")

    def on_close(self):
        if self.state == "recording":
            if messagebox.askyesno(APP_NAME, "録画を停止し、保存してから終了しますか？"):
                if self.state == "idle":    # 確認中に自動停止して保存まで済んだ
                    self.root.destroy()
                    return
                self.quit_after_save = True
                self.finish("終了処理中。")
            return
        if self.state == "saving":
            self.quit_after_save = True
            return
        if self.state == "waiting" and not messagebox.askyesno(
                APP_NAME, "録画の予約があります。取り消して終了しますか？"):
            return
        if self.job:
            if not messagebox.askyesno(APP_NAME, "書き起こしを中止して終了しますか？"):
                return
            self.job.kill()
            self.job.wait()
            self.tr_done("")
        self.save_settings()
        self.clear_part()
        self.root.destroy()


def setup_log():
    """不具合の調査用。ウィンドウ名や録画の内容は書かない。"""
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            DATA / "app.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)
    threading.excepthook = lambda a: logging.error(
        "thread", exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    logging.info("app %s", __version__)


def selftest(folder, seconds):
    """配布版の動作確認用: 画面1を指定秒数だけ録画する。結果は selftest.txt に書く。"""
    from recorder import Recorder
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        rec = Recorder(folder / "selftest.mp4", monitor=1)
        rec.start()
        time.sleep(float(seconds))
        out = rec.stop()
        text, code = f"OK {out} audio={rec.audio_error or rec.audio.device}", 0
    except Exception as e:
        text, code = f"NG {type(e).__name__}: {e}", 1
    (folder / "selftest.txt").write_text(text, encoding="utf-8")
    return code


def main():
    args = sys.argv[1:]
    if args[:1] == ["--version"]:
        return 0
    if args[:1] == ["--transcribe"] and len(args) == 5:
        return transcribe.run(*args[1:])
    winutil.set_dpi_aware()
    if args[:1] == ["--selftest"] and len(args) == 3:
        return selftest(*args[1:])
    root = tk.Tk()
    if not winutil.claim_single_instance("ScreenRecorderAppMutex"):
        root.withdraw()
        messagebox.showinfo(APP_NAME, "既に起動しています。タスクバーを確認してください。")
        return 0
    setup_log()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
