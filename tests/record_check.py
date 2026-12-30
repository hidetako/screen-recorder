"""実際に画面を録る確認。大きさが偶数・奇数の窓、録画中の変化、途中終了、枠の写り込みを調べる。
使い方: python tests/record_check.py 出力フォルダ [--synthetic]
--synthetic: 画面を取得できない環境（GitHub の検査用 PC）で、作った映像を流し込んで
             変換・保存・異常時の処理だけを確かめる
"""
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))
import numpy as np

import overlay
import recorder
import winutil

SYNTHETIC = "--synthetic" in sys.argv
current = [400, 300]


class FakeCapture:
    def __init__(self, **_kw):
        self.stopped = threading.Event()

    def event(self, fn):
        setattr(self, fn.__name__, fn)
        return fn

    def start_free_threaded(self):
        def feed(n=0):
            while not self.stopped.wait(0.03):
                n += 1
                w, h = current
                img = np.full((h, w, 4), n % 200, np.uint8)
                self.on_frame_arrived(SimpleNamespace(frame_buffer=img), None)
        threading.Thread(target=feed, daemon=True).start()
        return SimpleNamespace(stop=self.stopped.set)


if SYNTHETIC:
    recorder.WindowsCapture = FakeCapture
winutil.set_dpi_aware()
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
root = tk.Tk()
root.overrideredirect(True)
root.attributes("-topmost", True)
root.configure(bg="#203040")
label = tk.Label(root)
label.pack()
frame = overlay.TargetFrame(root)
failures = []


def spin(n=0):
    label.config(text=str(n))
    root.after(30, spin, n + 1)


def on_ui(fn):
    done, box = threading.Event(), []
    root.after(0, lambda: (box.append(fn()), done.set()))
    done.wait(5)
    return box[0]


def size(w, h):
    current[:] = w, h
    on_ui(lambda: root.geometry(f"{w}x{h}+60+60"))
    time.sleep(0.6)


def hwnd():
    return on_ui(lambda: winutil.user32.GetAncestor(root.winfo_id(), 2))


def expect(ok, text):
    print("ok  " if ok else "FAIL", text, flush=True)
    if not ok:
        failures.append(text)


def pixels(path):
    r = subprocess.run([recorder.ffmpeg(), "-v", "error", "-i", str(path), "-f", "rawvideo",
                        "-pix_fmt", "rgb24", "-"], capture_output=True)
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, 3).astype(int)


def run():
    for w, h in ((400, 300), (400, 301), (401, 300), (401, 301)):
        size(w, h)
        r = recorder.Recorder(out / f"{w}x{h}.mp4", hwnd=hwnd())
        r.start()
        time.sleep(1.5)
        problem = r.check()
        path = r.stop()
        expect(problem is None and path.suffix == ".mp4" and r.frames > 30,
               f"{w}x{h} frames={r.frames} {problem or ''}")

    size(400, 300)
    r = recorder.Recorder(out / "resize.mp4", hwnd=hwnd())
    r.start()
    for w, h in ((401, 300), (555, 333), (300, 401)):
        size(w, h)
    before = r.frames
    time.sleep(0.6)
    expect(r.frames > before and r.stop().exists(), "録画中に大きさが変わる")

    size(400, 300)
    r = recorder.Recorder(out / "killed.mp4", hwnd=hwnd())
    r.start()
    time.sleep(4)
    r.proc.kill()
    time.sleep(0.5)
    problem = r.check()
    path = r.stop()
    expect(bool(problem) and path.suffix == ".mp4", f"変換が落ちても直前までを保存: {problem}")

    r = recorder.Recorder(out / "novideo.mp4", hwnd=hwnd())
    r.start()
    time.sleep(1.5)
    has_audio = r.audio is not None
    r.stopping.set()
    r.writer.join()
    r.proc.kill()
    r.proc.wait()
    (r.work / "video.mkv").write_bytes(b"broken")
    if has_audio:
        expect(r.stop().suffix == ".m4a", "映像が壊れても音声を残す")
    else:
        print("skip 音声機器なし")

    if SYNTHETIC:
        return
    # 範囲録画に枠が写らないこと
    box = (60, 60, 460, 360)
    on_ui(lambda: frame.show(box, avoid_inside=True))
    time.sleep(0.5)
    r = recorder.Recorder(out / "region.mp4", monitor=1, crop=(40, 40, 480, 380))
    r.start()
    time.sleep(1.5)
    px = pixels(r.stop())
    red = int(((px[:, 0] > 200) & (px[:, 1] < 80) & (px[:, 2] < 80)).sum())
    if frame.hidden_from_capture:
        expect(red == 0, f"枠が録画に写らない（赤い画素 {red}）")
    else:
        print("skip 枠の除外に対応しない Windows")


def main():
    try:
        time.sleep(1)
        run()
    except Exception:
        traceback.print_exc()
        failures.append("例外")
    root.after(0, root.destroy)


spin()
threading.Thread(target=main, daemon=True).start()
root.mainloop()
print("失敗:", failures or "なし")
sys.exit(1 if failures else 0)
