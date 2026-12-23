"""実機での映像・音声同期テスト。
白い画面の点滅とビープ音を同時に出しながら録画し、録画内での時刻差を測る。
使い方: python tests/sync_check.py 出力フォルダ
（小さめの音が数回鳴り、画面左上に白黒の窓が出る）
"""
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import numpy as np
import pyaudiowpatch as pyaudio

import recorder
import winutil

winutil.set_dpi_aware()
RATE = 48000
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
root = tk.Tk()
root.title("sync-check")
root.geometry("640x400+40+40")
root.attributes("-topmost", True)
root.configure(bg="black")
root.update()
result = {}


def job():
    time.sleep(1)
    hwnd = next(int(h) for h in [winutil.user32.FindWindowW(None, "sync-check")])
    rec = recorder.Recorder(out / "sync.mp4", hwnd=hwnd)
    rec.start()
    pa = pyaudio.PyAudio()
    beep = (np.sin(2 * np.pi * 1000 * np.arange(RATE // 5) / RATE) * 4000).astype(np.int16)
    time.sleep(3)      # 冒頭の無音区間も検証する
    for _ in range(5):
        # 無音区間中はストリームを閉じ、ループバックが止まる状況を再現
        s = pa.open(format=pyaudio.paInt16, channels=1, rate=RATE, output=True)
        root.after(0, lambda: root.configure(bg="white"))
        s.write(beep.tobytes())
        root.after(0, lambda: root.configure(bg="black"))
        s.stop_stream()
        s.close()
        time.sleep(2)
    pa.terminate()
    result["file"] = rec.stop()
    result["lag"] = rec.lag
    result["size"] = (rec.width, rec.height)
    root.after(0, root.destroy)


threading.Thread(target=job, daemon=True).start()
root.mainloop()
f, (w, h) = result["file"], result["size"]
raw = subprocess.run([recorder.ffmpeg(), "-v", "error", "-i", str(f), "-vf",
                      "crop=100:100:iw/2:ih/2,scale=1:1,format=gray", "-f", "rawvideo", "-"],
                     capture_output=True).stdout
v = np.frombuffer(raw, np.uint8) > 128
a = np.frombuffer(subprocess.run([recorder.ffmpeg(), "-v", "error", "-i", str(f), "-ac", "1",
                                  "-ar", "48000", "-f", "s16le", "-"], capture_output=True).stdout, np.int16)
vt = (np.flatnonzero(np.diff(v.astype(int)) == 1) + 1) / 30
loud = np.flatnonzero(np.abs(a.astype(int)) > 300) / 48000
at = loud[np.r_[True, np.diff(loud) > 0.5]] if loud.size else loud
print("size", w, h, "frames", len(v), "video_sec", len(v) / 30, "audio_sec", len(a) / 48000)
print("encoder", recorder.pick_encoder()[0][1], "lag", round(result["lag"], 3))
print("flash", np.round(vt, 3), "beep", np.round(at, 3))
if len(vt) == len(at) and len(vt):
    print("audio - video [ms]", np.round((at - vt) * 1000))
